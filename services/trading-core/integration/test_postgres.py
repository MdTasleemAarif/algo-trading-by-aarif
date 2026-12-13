"""Dedicated CI PostgreSQL contracts. Explicit disposable DSN is mandatory."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
import hashlib
import os,sys,unittest
from pathlib import Path
from urllib.parse import urlparse,urlunparse,parse_qsl,urlencode,quote
from uuid import uuid4
from threading import Event
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import psycopg
from psycopg import sql
from app.platform.store import Store,canonical
from app.platform.engine import TradingPlatform
from app.platform.leadership import ServiceLease
from app.platform.streaming import TickPipeline
from app.platform.contracts import TradingError


class PostgresContracts(unittest.TestCase):
    def setUp(self):
        self.dsn=os.environ.get("POSTGRES_TEST_URL")
        if not self.dsn:raise RuntimeError("A dedicated POSTGRES_TEST_URL is required")
        self.schema="arixa_test_"+uuid4().hex
        with psycopg.connect(self.dsn,autocommit=True) as connection:connection.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        url=urlparse(self.dsn);query=dict(parse_qsl(url.query));query["options"]="-c search_path="+self.schema
        self.test_dsn=urlunparse(url._replace(query=urlencode(query,quote_via=quote)))
        self.store=Store(database_url=self.test_dsn)

    def tearDown(self):
        with psycopg.connect(self.dsn,autocommit=True) as connection:connection.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))

    def test_concurrent_money_updates_are_serialized(self):
        with self.store.transaction() as tx:tx.put("counter","cash",{"value":0})
        def increment(_):
            client=Store(database_url=self.test_dsn)
            with client.transaction() as tx:
                row=tx.get("counter","cash");row["value"]+=1;tx.put("counter","cash",row)
        with ThreadPoolExecutor(max_workers=6) as pool:list(pool.map(increment,range(30)))
        self.assertEqual(self.store.read("counter","cash")["value"],30)

    def test_transaction_rollback_does_not_publish_state(self):
        with self.assertRaises(ValueError):
            with self.store.transaction() as tx:tx.put("money","broken",{"cash":"1000"});raise ValueError("rollback")
        self.assertIsNone(self.store.read("money","broken"))

    def test_upstox_renewal_encrypts_credentials_and_fences_replicas(self):
        from unittest.mock import patch
        from cryptography.fernet import Fernet
        from app.platform.upstox_auth import UpstoxAuthRenewal,managed_credential
        from app.platform.venues import token_expiry
        with patch.dict(os.environ,{'APP_ENCRYPTION_KEY':Fernet.generate_key().decode(),'UPSTOX_AUTO_TOKEN_RENEWAL_ENABLED':'false'}):
            platform=TradingPlatform(self.store);renewal=UpstoxAuthRenewal(platform)
            renewal.configure('disposable-ci-upstox-key','123456','JBSWY3DPEHPK3PXP',True,'ci-owner')
            job=renewal._begin()
            other=UpstoxAuthRenewal(platform)
            with self.assertRaisesRegex(TradingError,'SERVICE_LEASE_HELD'):other._begin()
            token='disposable-ci-renewed-token-never-real'
            renewal._save(job,token,token_expiry(),'disposable-account-hash')
            self.assertEqual(managed_credential(platform)['token'],token)
            self.assertNotIn(token,canonical(self.store.list('broker_credentials')))
            renewal.disable('ci-owner')
            with self.assertRaisesRegex(TradingError,'FENCE_LOST'):renewal._save(job,token,token_expiry(),'disposable-account-hash')
            renewal.lease.release()
            self.assertEqual(self.store.list('live_orders'),[])

    def test_readers_run_during_a_writer_and_keep_a_consistent_snapshot(self):
        self.store.enable_pool(2)
        with self.store.transaction() as tx:tx.put("read-concurrency","value",{"value":0})
        writing=Event();release=Event();finished=Event()
        def write():
            try:
                with self.store.transaction() as tx:
                    tx.put("read-concurrency","value",{"value":1})
                    writing.set();release.wait(5)
            finally:finished.set()
        try:
            with ThreadPoolExecutor(max_workers=1) as pool:
                task=pool.submit(write)
                self.assertTrue(writing.wait(5))
                try:
                    with self.store.transaction(False) as tx:
                        # A reader sees the committed version without waiting
                        # for the local writer's process lock or its commit.
                        self.assertEqual(tx.get("read-concurrency","value"),{"value":0})
                        release.set();self.assertTrue(finished.wait(5))
                        self.assertEqual(tx.get("read-concurrency","value"),{"value":0})
                finally:release.set()
                task.result(timeout=10)
            self.assertEqual(self.store.read("read-concurrency","value"),{"value":1})
        finally:self.store.close()

    def test_read_snapshot_cannot_mutate_financial_state(self):
        with self.assertRaises(psycopg.errors.ReadOnlySqlTransaction):
            with self.store.transaction(False) as tx:tx.put("read-concurrency","forbidden",{"value":1})
        self.assertIsNone(self.store.read("read-concurrency","forbidden"))

    def test_api_pool_reuses_connections_rolls_back_and_replaces_a_closed_connection(self):
        self.store.enable_pool(2)
        try:
            identities=[]
            for _ in range(8):
                with self.store.transaction(False) as tx:
                    identities.append(tx.sql("SELECT pg_backend_pid()").fetchone()[0])
            # A pool can alternate members; it must reuse its bounded set.
            self.assertLessEqual(len(set(identities)),2)
            self.assertLess(len(set(identities)),len(identities))
            with self.assertRaises(RuntimeError):
                with self.store.transaction() as tx:
                    tx.put("pooled","aborted",{"value":1})
                    raise RuntimeError("rollback fixture")
            self.assertIsNone(self.store.read("pooled","aborted"))
            self.assertLessEqual(self.store._pool.get_stats()["pool_size"],2)
            # Simulate an idle connection lost before the next operation, not an
            # uncertain submitted order. The checkout check must replace it.
            # A single-member pool makes replacement deterministic.
            self.store.close()
            self.store.enable_pool(1)
            with self.store._pool.connection() as connection:
                lost=connection.execute("SELECT pg_backend_pid()").fetchone()[0]
                connection.commit()
                connection.close()
            with self.store.transaction(False) as tx:
                second=tx.sql("SELECT pg_backend_pid()").fetchone()[0]
            self.assertNotEqual(lost,second)
            self.assertLessEqual(self.store._pool.get_stats()["pool_size"],1)
        finally:
            self.store.close()

    def test_batched_upserts_prefetch_and_rollback(self):
        with self.store.transaction() as tx:
            tx.prefetch(("bulk-fixture",))
            tx.put_many("bulk-fixture",[(str(i),{"value":i}) for i in range(100)])
            self.assertEqual(len(tx.all("bulk-fixture")),100)
            tx.put("bulk-fixture","0",{"value":999})
            tx.delete("bulk-fixture","1")
            self.assertEqual(tx.get("bulk-fixture","0"),{"value":999})
            self.assertIsNone(tx.get("bulk-fixture","1"))
        self.assertEqual(len(self.store.list("bulk-fixture")),99)
        with self.assertRaises(RuntimeError):
            with self.store.transaction() as tx:
                tx.put_many("bulk-fixture",[("0",{"value":-1}),("new",{"value":1})])
                raise RuntimeError("rollback fixture")
        self.assertEqual(self.store.read("bulk-fixture","0"),{"value":999})
        self.assertIsNone(self.store.read("bulk-fixture","new"))

    def test_database_clock_fences_expired_leader(self):
        a=ServiceLease(self.store,"EXECUTION:UPSTOX","a");first=a.acquire()
        b=ServiceLease(Store(database_url=self.test_dsn),"EXECUTION:UPSTOX","b")
        with self.assertRaises(TradingError):b.acquire()
        self.assertEqual(a.renew(first["epoch"])["epoch"],first["epoch"])
        with self.store.transaction() as tx:
            row=tx.get("service_leases","EXECUTION:UPSTOX");row["expires_at"]=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat();tx.put("service_leases","EXECUTION:UPSTOX",row)
        with self.assertRaisesRegex(TradingError,"SERVICE_LEASE_LOST"):a.renew(first["epoch"])
        self.assertGreater(b.acquire()["epoch"],first["epoch"]);self.assertFalse(a.valid())
        with self.assertRaisesRegex(TradingError,"SERVICE_LEASE_LOST"):a.renew(first["epoch"])
        a.release();self.assertTrue(b.valid())

    def test_paper_promotion_lineage_and_recovery_use_postgres_fences(self):
        from app.platform.paper_recovery import PaperModelRecovery
        from app.platform.research import dataset,import_candles,promote_paper
        platform=TradingPlatform(self.store)
        item={"venue":"COINDCX","instrument_id":"FIXTURE","timeframe":"15m"}
        ts=(datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
        row={**item,"ts":ts,"open":"100","high":"101","low":"99","close":"100","volume":"100"}
        import_candles(self.store,[row],"VENUE_BACKFILL","test")
        rows=dataset(self.store,"COINDCX","FIXTURE","15m")
        model={**item,"id":"lineage-fixture","status":"CANDIDATE","live_eligible":False,
               "data_scope":{"first_ts":ts,"last_ts":ts},"metrics":{"holdout_samples":50},
               "dataset_sha256":hashlib.sha256(canonical(rows).encode()).hexdigest()}
        with self.store.transaction() as tx:
            tx.put("models",model["id"],model)
            tx.put("configuration","automation",{"enabled":True,"watchlist":[item]})
        self.assertEqual(promote_paper(self.store,model["id"],"test")["status"],"PAPER_CHAMPION")
        import_candles(self.store,[{**row,"volume":"200"}],"VENUE_BACKFILL","test")
        self.assertEqual(self.store.read("models",model["id"])["status"],"REVALIDATION_REQUIRED")
        # A candidate written after the correction must still be checked under lock.
        with self.store.transaction() as tx:
            tx.put("models",model["id"],model)
        with self.assertRaisesRegex(TradingError,"MODEL_REVALIDATION_REQUIRED"):
            promote_paper(self.store,model["id"],"test")
        self.assertEqual(self.store.read("models",model["id"])["status"],"REVALIDATION_REQUIRED")
        recovery=PaperModelRecovery(platform)
        job=recovery._begin(item)
        other=PaperModelRecovery(TradingPlatform(Store(database_url=self.test_dsn)))
        with self.assertRaisesRegex(TradingError,"SERVICE_LEASE_HELD"):
            other._begin(item)
        recovery._failed(job,"TEST_COMPLETE")
        recovery.lease.release()

    def test_durable_market_events_and_audit(self):
        platform=TradingPlatform(self.store)
        platform.add_instrument({"venue":"UPSTOX","instrument_id":"EQ","symbol":"EQ","tick_size":"0.01","qty_step":"1","min_qty":"1","min_notional":"1","active":True})
        pipeline=TickPipeline(platform,source="SYNTHETIC_REPLAY")
        event={"id":"one","venue":"UPSTOX","instrument_id":"EQ","kind":"TRADE","ts":datetime.now(timezone.utc).isoformat(),"price":"100","quantity":"1"}
        pipeline.append(event);self.assertTrue(pipeline.append(event)["duplicate"])
        self.assertEqual(pipeline.drain()["events_processed"],1)
        self.assertTrue(self.store.integrity()["healthy"])

    def test_concurrent_schema_initialization(self):
        def initialize(_):return Store(database_url=self.test_dsn).postgres
        with ThreadPoolExecutor(max_workers=6) as pool:self.assertTrue(all(pool.map(initialize,range(12))))

    def test_backend_tables_enable_row_level_security(self):
        TickPipeline(TradingPlatform(self.store),source="SYNTHETIC_REPLAY")
        with self.store.transaction(False) as tx:
            rows=tx.sql("SELECT relname,relrowsecurity FROM pg_class WHERE oid IN ('platform_records'::regclass,'market_events'::regclass)").fetchall()
        self.assertEqual(dict(rows),{"platform_records":True,"market_events":True})

    def test_multi_market_history_headers_and_batched_audit_on_postgres(self):
        from app.platform.research import import_candles
        platform=TradingPlatform(self.store)
        current=datetime.now(timezone.utc)-timedelta(days=1)
        items=[{'venue':venue,'instrument_id':f'FIXTURE_{index}','timeframe':'15m'} for venue in ('COINDCX','UPSTOX') for index in range(10)]
        rows=[{**item,'ts':(current+timedelta(minutes=15*bar)).isoformat(),'open':'100','high':'101','low':'99','close':'100','volume':'10'} for item in items for bar in range(3)]
        import_candles(self.store,rows,'SYNTHETIC_REPLAY','fixture')
        with self.store.transaction() as tx:
            tx.put('models','active-fixture',{**items[0],'status':'PAPER_CHAMPION','approved_at':current.isoformat(),'ts':current.isoformat()})
            tx.put('models','inactive-fixture',{**items[1],'status':'REVALIDATION_REQUIRED'})
            selected=tx.recent_candles(items,2)
            self.assertEqual(len(selected),40)
            self.assertEqual(tx.model_headers()[0]['id'],'active-fixture')
            self.assertEqual(len(tx.model_headers()),1)
            tx.events('test',[('PAIR_CHECKED',{'instrument':item['instrument_id']}) for item in items])
        self.assertTrue(self.store.integrity()['healthy'])
        self.assertEqual(len(self.store.list('candle_generations')),20)

    def test_recent_window_ignores_database_locale_sorting(self):
        with self.store.transaction() as tx:
            available=tx.sql("SELECT collname FROM pg_collation WHERE collname IN ('en-US-x-icu','en-x-icu','en_US.utf8','en_US.UTF-8') ORDER BY collname LIMIT 1").fetchone()
            if not available:self.skipTest('No English collation installed on this disposable database')
            tx.connection.execute(sql.SQL('ALTER TABLE platform_records ALTER COLUMN record_key TYPE TEXT COLLATE {}').format(sql.Identifier('pg_catalog',available[0])))
            item={'venue':'COINDCX','instrument_id':'BTCINR','timeframe':'15m'}
            for minute in (0,15,30):
                stamp=f'2026-12-01T00:{minute:02d}:00+00:00'
                tx.put('candles',f'COINDCX:BTCINR:15m:{stamp}',{**item,'ts':stamp})
            rows=tx.recent_candles([item],2)
            self.assertEqual([r['ts'] for r in rows],['2026-12-01T00:30:00+00:00','2026-12-01T00:15:00+00:00'])
