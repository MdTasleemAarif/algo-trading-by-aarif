from datetime import datetime,timedelta,timezone
from decimal import Decimal
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.platform.engine import TradingPlatform
from app.platform.research import dataset,datasets,import_candles
from app.platform.store import Store,Transaction


class BatchedStoreTests(unittest.TestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory()
        self.store=Store(str(Path(self.temporary.name)/'batch.db'))

    def tearDown(self):self.temporary.cleanup()

    def test_prefetch_preserves_order_defaults_and_isolates_mutable_results(self):
        with self.store.transaction() as tx:
            tx.put('fixture','z',{'nested':[2]});tx.put('fixture','a',{'nested':[1]})
        with self.store.transaction(False) as tx:
            tx.prefetch(('fixture','empty'))
            self.assertEqual(tx.all('fixture'),[{'nested':[1]},{'nested':[2]}])
            tx.get('fixture','a')['nested'].append(99)
            tx.all('fixture')[0]['nested'].append(99)
            self.assertEqual(tx.get('fixture','a'),{'nested':[1]})
            default={'nested':[]};tx.get('empty','missing',default)['nested'].append(99)
            self.assertEqual(default,{'nested':[]})

    def test_prefetched_reads_follow_upserts_and_deletes_in_the_same_transaction(self):
        with self.store.transaction() as tx:
            tx.prefetch(('fixture',))
            tx.put_many('fixture',[('b',{'amount':'1'}),('a',{'amount':'2'}),('b',{'amount':'3'})])
            self.assertEqual(tx.all('fixture'),[{'amount':'2'},{'amount':'3'}])
            tx.put('fixture','b',{'amount':Decimal('4')})
            self.assertEqual(tx.get('fixture','b'),{'amount':'4'})
            tx.delete('fixture','a')
            self.assertIsNone(tx.get('fixture','a'))
        self.assertEqual(self.store.list('fixture'),[{'amount':'4'}])

    def test_bulk_mutations_roll_back_atomically(self):
        with self.assertRaisesRegex(RuntimeError,'abort'):
            with self.store.transaction() as tx:
                tx.put_many('fixture',[('one',{'amount':'1'}),('two',{'amount':'2'})])
                raise RuntimeError('abort')
        self.assertEqual(self.store.list('fixture'),[])

    def test_invalid_bulk_payload_does_not_publish_a_partial_batch(self):
        with self.assertRaises(ValueError):
            with self.store.transaction() as tx:
                tx.put_many('fixture',[('one',{'value':1}),('two',{'value':float('nan')})])
        self.assertEqual(self.store.list('fixture'),[])

    def test_history_import_has_bounded_database_round_trips_and_remains_idempotent(self):
        rows=[]
        start=datetime(2026,1,1,tzinfo=timezone.utc)
        for index in range(100):
            rows.append({'venue':'COINDCX','instrument_id':'TESTINR','timeframe':'15m','ts':(start+timedelta(minutes=15*index)).isoformat(),'open':'100','high':'101','low':'99','close':'100','volume':'10'})
        original=Transaction.sql;queries=[]
        def observe(tx,query,args=()):queries.append(query);return original(tx,query,args)
        with patch.object(Transaction,'sql',observe):import_candles(self.store,rows,'SYNTHETIC_REPLAY','test')
        self.assertLessEqual(len(queries),5)
        import_candles(self.store,rows,'SYNTHETIC_REPLAY','test')
        self.assertEqual(len(dataset(self.store,'COINDCX','TESTINR','15m')),100)
        self.assertEqual(self.store.list('candle_revisions'),[])

    def test_verified_repairs_have_bounded_round_trips_and_preserve_raw_evidence(self):
        start=datetime(2026,1,1,tzinfo=timezone.utc)
        rows=[{'venue':'COINDCX','instrument_id':'TESTINR','timeframe':'15m','ts':(start+timedelta(minutes=15*i)).isoformat(),'open':'100','high':'101','low':'99','close':'100','volume':'10'} for i in range(500)]
        import_candles(self.store,rows,'SYNTHETIC_REPLAY','test')
        repairs=[{**r,'volume':'11'} for r in rows]
        original=Transaction.sql;queries=[]
        def observe(tx,query,args=()):queries.append(query);return original(tx,query,args)
        with patch.object(Transaction,'sql',observe):import_candles(self.store,repairs,'VENUE_BACKFILL','test')
        self.assertLessEqual(len(queries),5)
        self.assertEqual(len(self.store.list('candle_revisions')),500)
        self.assertEqual(len(self.store.list('candle_resolutions')),500)
        self.assertEqual({r['volume'] for r in self.store.list('candles')},{'10'})
        self.assertEqual({r['volume'] for r in dataset(self.store,'COINDCX','TESTINR','15m')},{'11'})
        self.assertTrue(self.store.integrity()['healthy'])

    def test_revision_resolution_cannot_mix_instruments_with_the_same_ingestion_time(self):
        stamp=datetime(2026,1,1,tzinfo=timezone.utc).isoformat()
        a={'venue':'COINDCX','instrument_id':'AAA','timeframe':'15m','ts':stamp,'open':'100','high':'101','low':'99','close':'100','volume':'10'}
        b={**a,'instrument_id':'BBB','open':'200','high':'201','low':'199','close':'200'}
        import_candles(self.store,[a,b],'SYNTHETIC_REPLAY','test')
        with patch('app.platform.research.now',return_value='2026-01-02T00:00:00+00:00'):
            import_candles(self.store,[{**a,'close':'100.5'},{**b,'close':'200.5'}],'VENUE_BACKFILL','test')
        self.assertEqual(dataset(self.store,'COINDCX','AAA','15m')[0]['close'],'100.5')
        self.assertEqual(dataset(self.store,'COINDCX','BBB','15m')[0]['close'],'200.5')

    def test_account_snapshot_reads_all_required_collections_in_one_query(self):
        platform=TradingPlatform(self.store)
        original=Transaction.sql;queries=[]
        def observe(tx,query,args=()):queries.append(query);return original(tx,query,args)
        with patch.object(Transaction,'sql',observe):snapshot=platform.snapshot()
        self.assertEqual(snapshot['equity'],'2000')
        self.assertEqual(snapshot['available_cash'],'2000')
        self.assertEqual(len(queries),1)

    def test_history_snapshot_keeps_timeframes_separate_and_applies_repairs(self):
        base={'venue':'COINDCX','instrument_id':'TESTINR','ts':'2026-01-01T00:00:00+00:00','open':'100','high':'101','low':'99','close':'100','volume':'10'}
        import_candles(self.store,[{**base,'timeframe':'15m'},{**base,'timeframe':'1m'}],'SYNTHETIC_REPLAY','test')
        import_candles(self.store,[{**base,'timeframe':'15m','volume':'20'}],'VENUE_BACKFILL','test')
        history=datasets(self.store,'COINDCX','TESTINR')
        self.assertEqual(set(history),{'1m','15m'})
        self.assertEqual(history['15m'][0]['volume'],'20')
        self.assertEqual(history['1m'][0]['volume'],'10')
        self.assertEqual(dataset(self.store,'COINDCX','OTHERINR','15m'),[])

    def test_quote_risk_checks_do_not_repeat_remote_collection_reads(self):
        platform=TradingPlatform(self.store)
        platform.add_instrument({'venue':'COINDCX','instrument_id':'TESTINR','symbol':'TEST','tick_size':'0.01','qty_step':'1','min_qty':'1','min_notional':'1'})
        original=Transaction.sql;reads=[]
        def observe(tx,query,args=()):
            if query.startswith('SELECT'):reads.append(query)
            return original(tx,query,args)
        with patch.object(Transaction,'sql',observe):
            result=platform.ingest_quote({'venue':'COINDCX','instrument_id':'TESTINR','bid':'99.98','ask':'100','available_quantity':'1000','event_id':'batch-fixture','ts':datetime.now(timezone.utc).isoformat()})
        self.assertEqual(result['fills'],0)
        self.assertLessEqual(len(reads),3)
        self.assertEqual(platform.snapshot()['equity'],'2000')

    def test_analysis_reads_market_history_worker_and_orders_in_one_snapshot(self):
        from app.main import seed_demonstration
        from app.platform.analysis_api import report
        platform=TradingPlatform(self.store)
        seed_demonstration(platform,'test')
        original=Transaction.sql;queries=[]
        def observe(tx,query,args=()):queries.append(query);return original(tx,query,args)
        with patch.object(Transaction,'sql',observe):result=report(self.store,'COINDCX','PAPER_COIN','15m')
        self.assertEqual(result['closed_candles'],640)
        self.assertEqual(result['venue'],'COINDCX')
        self.assertEqual(len(queries),1)
