"""Lineage, unattended recovery and entry-fencing regression tests."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.main import seed_demonstration
from app.platform.contracts import Mode, TradingError, aware
from app.platform.engine import TradingPlatform
from app.platform.paper_recovery import PaperModelRecovery
from app.platform.research import dataset, import_candles, model_uses_candle, promote_paper, train
from app.platform.store import Store, now
from app.platform.training_jobs import training_environment


class ResearchStartupTests(unittest.TestCase):
    def test_postgres_child_uses_existing_schema_without_taking_ddl_locks(self):
        from app.retrain import main
        with patch.dict(os.environ,{"DATABASE_URL":"postgresql://fixture:fixture@database.example.test/research","PLATFORM_DB_PATH":"unused.db"}),patch("app.retrain.Store") as constructor:
            constructor.return_value.read.return_value=None
            with self.assertRaises(SystemExit):main("missing-job")
            constructor.assert_called_once_with("unused.db","postgresql://fixture:fixture@database.example.test/research",initialize=False)

    def test_sqlite_child_still_initializes_its_local_schema(self):
        from app.retrain import main
        with patch.dict(os.environ,{"DATABASE_URL":"","PLATFORM_DB_PATH":"fixture.db"}),patch("app.retrain.Store") as constructor:
            constructor.return_value.read.return_value=None
            with self.assertRaises(SystemExit):main("missing-job")
            constructor.assert_called_once_with("fixture.db","",initialize=True)


ITEM={"venue":"COINDCX", "instrument_id":"PAPER_COIN", "timeframe":"15m"}


class LineageTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store(str(Path(self.tmp.name)/"paper.db"))
        self.platform=TradingPlatform(self.store)
        seed_demonstration(self.platform,"test")

    def tearDown(self):
        self.tmp.cleanup()

    def model(self):
        return train(self.store,"COINDCX","PAPER_COIN","15m",5,"test")

    def enable(self):
        with self.store.transaction() as tx:
            tx.put("configuration","automation",{"enabled":True,"watchlist":[ITEM]})

    def test_correction_to_post_training_candle_retains_paper_champion(self):
        model=self.model()
        promote_paper(self.store,model["id"],"test")
        row=dataset(self.store,"COINDCX","PAPER_COIN","15m")[-1]
        later={**row,"ts":(aware(row["ts"])+timedelta(minutes=15)).isoformat(),"available_at":(aware(row["available_at"])+timedelta(minutes=15)).isoformat()}
        import_candles(self.store,[later],"VENUE_BACKFILL","test")
        import_candles(self.store,[{**later,"volume":"99999"}],"VENUE_BACKFILL","test")
        self.assertEqual(self.store.read("models",model["id"])["status"],"PAPER_CHAMPION")
        self.assertNotEqual(dataset(self.store,"COINDCX","PAPER_COIN","15m")[-1]["volume"],row["volume"])

    def test_correction_to_captured_data_invalidates_and_cannot_be_repromoted(self):
        model=self.model()
        promote_paper(self.store,model["id"],"test")
        row=dataset(self.store,"COINDCX","PAPER_COIN","15m")[20]
        import_candles(self.store,[{**row,"volume":"99999"}],"VENUE_BACKFILL","test")
        self.assertEqual(self.store.read("models",model["id"])["status"],"REVALIDATION_REQUIRED")
        with self.assertRaisesRegex(TradingError,"MODEL_REVALIDATION_REQUIRED"):
            promote_paper(self.store,model["id"],"test")

    def test_live_approved_models_remain_conservative_for_future_repairs(self):
        row={**ITEM,"ts":"2026-12-05T09:00:00+00:00","available_at":"2026-12-05T09:15:00+00:00"}
        scope={"first_ts":"2026-12-01T00:00:00+00:00","last_ts":"2026-12-02T00:00:00+00:00"}
        self.assertTrue(model_uses_candle({"status":"APPROVED_CHAMPION","data_scope":scope},row))
        self.assertFalse(model_uses_candle({"status":"PAPER_CHAMPION","data_scope":scope},row))
        self.assertFalse(model_uses_candle({"status":"PAPER_CHAMPION","ts":"2026-12-05T08:00:00+00:00"},row))
        for broken in ({},{"ts":"broken"},{"data_scope":{"first_ts":"broken"}}):
            self.assertTrue(model_uses_candle(broken,row))

    def test_promotion_detects_correction_during_training_not_just_after_model_creation(self):
        model=self.model()
        # Simulate a revision committed between reading the dataset and storing the model.
        with self.store.transaction() as tx:
            tx.delete("models",model["id"])
        row=dataset(self.store,"COINDCX","PAPER_COIN","15m")[10]
        import_candles(self.store,[{**row,"volume":"99999"}],"VENUE_BACKFILL","test")
        with self.store.transaction() as tx:
            tx.put("models",model["id"],model)
        with self.assertRaisesRegex(TradingError,"MODEL_REVALIDATION_REQUIRED"):
            promote_paper(self.store,model["id"],"test")
        self.assertEqual(self.store.read("models",model["id"])["status"],"REVALIDATION_REQUIRED")

    def test_filled_historical_gap_invalidates_captured_model(self):
        rows=dataset(self.store,"COINDCX","PAPER_COIN","15m")
        row=rows[100]
        key=f'COINDCX:PAPER_COIN:15m:{row["ts"]}'
        with self.store.transaction() as tx:
            tx.delete("candles",key)
        model=self.model()
        promote_paper(self.store,model["id"],"test")
        import_candles(self.store,[row],"VENUE_BACKFILL","test")
        self.assertEqual(self.store.read("models",model["id"])["revalidation_reason"],"CAPTURED_HISTORY_GAP_FILLED")

    def test_added_future_bars_do_not_prevent_candidate_promotion(self):
        model=self.model()
        row=dataset(self.store,"COINDCX","PAPER_COIN","15m")[-1]
        later={**row,"ts":(aware(row["ts"])+timedelta(minutes=15)).isoformat(),"available_at":(aware(row["available_at"])+timedelta(minutes=15)).isoformat()}
        import_candles(self.store,[later],"VENUE_BACKFILL","test")
        self.assertEqual(promote_paper(self.store,model["id"],"test")["status"],"PAPER_CHAMPION")

    def test_model_invalidated_after_submission_cannot_fill_more_entry_quantity(self):
        self.enable()
        model=self.model()
        promote_paper(self.store,model["id"],"test")
        quote=self.store.read("quotes","COINDCX:PAPER_COIN")
        price=quote["ask"]
        from decimal import Decimal
        order=self.platform.request_entry({**ITEM,"request_id":uuid4().hex,"limit_price":price,"quantity":"1","stop_price":str(Decimal(price)*Decimal("0.99")),"target_price":str(Decimal(price)*Decimal("1.02")),"model_version":model["id"]})
        self.assertEqual(order["status"],"ACKNOWLEDGED")
        with self.store.transaction() as tx:
            model.update(status="REVALIDATION_REQUIRED")
            tx.put("models",model["id"],model)
        self.platform.ingest_quote({**quote,"event_id":uuid4().hex,"ts":now()})
        self.assertEqual(self.store.read("orders",order["id"])["status"],"CANCELLED")
        self.assertEqual(self.store.list("fills"),[])
        rejected=self.platform.request_entry({**ITEM,"request_id":uuid4().hex,"limit_price":price,"quantity":"1","stop_price":"1","target_price":"100000","model_version":model["id"]})
        self.assertEqual(rejected["reason"],"PAPER_MODEL_OR_AUTOMATION_NOT_CURRENT")


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store(str(Path(self.tmp.name)/"paper.db"))
        self.platform=TradingPlatform(self.store)
        seed_demonstration(self.platform,"test")
        with self.store.transaction() as tx:
            tx.put("configuration","automation",{"enabled":True,"watchlist":[ITEM]})
        self.recovery=PaperModelRecovery(self.platform)

    async def asyncTearDown(self):
        await self.recovery.stop()
        self.tmp.cleanup()

    async def test_real_subprocess_recovery_trains_backtests_and_only_promotes_paper(self):
        starting_accounts=self.store.list("accounts")
        status=await self.recovery.ensure(ITEM)
        self.assertEqual(status["state"],"RUNNING")
        await asyncio.wait_for(self.recovery.task,30)
        state=self.store.read("paper_recovery",self.recovery.key(ITEM))
        self.assertEqual(state["state"],"READY",state)
        model=self.store.read("models",state["model_id"])
        self.assertEqual(model["status"],"PAPER_CHAMPION")
        self.assertFalse(model["live_eligible"])
        self.assertEqual(self.store.read("backtests",state["backtest_id"])["model_id"],model["id"])
        self.assertEqual(self.store.list("accounts"),starting_accounts)
        self.assertEqual(self.store.list("orders"),[])
        self.assertEqual(self.store.list("live_orders"),[])
        self.assertEqual((await self.recovery.ensure(ITEM))["state"],"READY")
        self.assertEqual(len(self.store.list("training_jobs")),1)

    async def test_paused_or_live_mode_cannot_start_recovery(self):
        self.platform.mode=Mode.LIVE
        self.assertEqual((await self.recovery.ensure(ITEM))["state"],"WAITING")
        self.platform.mode=Mode.PAPER
        with self.store.transaction() as tx:
            tx.put("configuration","automation",{"enabled":False,"watchlist":[ITEM]})
        self.assertEqual((await self.recovery.ensure(ITEM))["state"],"WAITING")
        self.assertEqual(self.store.list("training_jobs"),[])

    async def test_shared_lease_prevents_duplicate_recovery_and_reclaims_expired_jobs(self):
        job=self.recovery._begin(ITEM)
        other=PaperModelRecovery(self.platform)
        self.assertEqual((await other.ensure(ITEM))["reason"],"SERVICE_LEASE_HELD")
        with self.store.transaction() as tx:
            expired=(datetime.now(timezone.utc)-timedelta(minutes=1)).isoformat()
            row=tx.get("service_leases",self.recovery.lease.name)
            row["expires_at"]=expired
            tx.put("service_leases",self.recovery.lease.name,row)
            job["deadline"]=expired
            tx.put("training_jobs",job["id"],job)
        successor=other._begin(ITEM)
        self.assertNotEqual(successor["id"],job["id"])
        self.recovery._failed(job,"OLD_WORKER_FAILURE")
        self.assertEqual(self.store.read("paper_recovery",job["key"])["job_id"],successor["id"])
        self.assertEqual(self.store.read("training_jobs",job["id"])["state"],"FAILED")
        other._failed(successor,"TEST_CLEANUP")
        other.lease.release()

    async def test_failed_training_is_visible_and_retry_is_bounded(self):
        with patch("app.platform.paper_recovery.asyncio.create_subprocess_exec",side_effect=OSError("deliberately private error detail")):
            await self.recovery.ensure(ITEM)
            await self.recovery.task
        state=self.store.read("paper_recovery",self.recovery.key(ITEM))
        self.assertEqual(state["state"],"BLOCKED")
        self.assertEqual(state["reason"],"OSError")
        self.assertIn("retry_at",state)
        self.assertEqual((await self.recovery.ensure(ITEM))["state"],"BLOCKED")
        self.assertEqual(len(self.store.list("training_jobs")),1)
        self.assertEqual(self.store.list("models"),[])

    async def test_pause_during_training_prevents_promotion(self):
        job=self.recovery._begin(ITEM)
        from app.retrain import main
        with patch.dict("os.environ",{"PLATFORM_DB_PATH":self.store.path,"DATABASE_URL":""}):
            await asyncio.to_thread(main,job["id"])
        with self.store.transaction() as tx:
            tx.put("configuration","automation",{"enabled":False,"watchlist":[ITEM]})
        with self.assertRaisesRegex(TradingError,"PAPER_RECOVERY_NOT_AUTHORIZED"):
            self.recovery._promote(job)
        self.assertFalse(any(m["status"]=="PAPER_CHAMPION" for m in self.store.list("models")))
        self.recovery._failed(job,"PAUSED")
        self.recovery.lease.release()

    async def test_runtime_mode_change_during_training_blocks_final_activation(self):
        job=self.recovery._begin(ITEM)
        from app.retrain import main
        with patch.dict("os.environ",{"PLATFORM_DB_PATH":self.store.path,"DATABASE_URL":""}):
            await asyncio.to_thread(main,job["id"])
        with self.store.transaction() as tx:
            tx.put("configuration","execution_mode",{"mode":"LIVE"})
        with patch.dict("os.environ",{"RUNTIME_MODE_SWITCH_ENABLED":"true"}):
            with self.assertRaisesRegex(TradingError,"PAPER_RECOVERY_NOT_AUTHORIZED"):
                self.recovery._promote(job)
        self.assertFalse(any(m["status"]=="PAPER_CHAMPION" for m in self.store.list("models")))
        self.recovery._failed(job,"MODE_CHANGED")
        self.recovery.lease.release()

    async def test_timeout_kills_child_and_never_promotes(self):
        class SlowProcess:
            returncode=None
            killed=False
            async def wait(self):
                if self.killed:
                    return -1
                await asyncio.sleep(10)
            def kill(self):
                self.killed=True
                self.returncode=-1
        process=SlowProcess()
        self.recovery.timeout_seconds=.05
        with patch("app.platform.paper_recovery.asyncio.create_subprocess_exec",return_value=process):
            await self.recovery.ensure(ITEM)
            await self.recovery.task
        self.assertTrue(process.killed)
        state=self.store.read("paper_recovery",self.recovery.key(ITEM))
        self.assertEqual(state["reason"],"PAPER_RECOVERY_TIMED_OUT")
        self.assertEqual(self.store.list("models"),[])

    async def test_training_environment_excludes_private_trading_credentials(self):
        with patch.dict("os.environ",{"COINDCX_API_SECRET":"private-test-secret","DATABASE_URL":"unrelated-database","ADMIN_PASSWORD":"private-test-password"}):
            environment=training_environment(self.store)
        self.assertNotIn("COINDCX_API_SECRET",environment)
        self.assertNotIn("ADMIN_PASSWORD",environment)
        self.assertNotIn("DATABASE_URL",environment)


if __name__ == "__main__":
    unittest.main()
