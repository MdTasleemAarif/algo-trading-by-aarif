import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.main import seed_demonstration
from app.domain.types import OrderPlan, OrderResult, OrderStatus, OrderType, Side, Venue
from app.platform.contracts import TradingError
from app.platform.engine import TradingPlatform
from app.platform.outbox import DurableBrokerOutbox
from app.platform.research import backtest, dataset, import_candles, model_predict, promote_paper, train
from app.platform.store import Store, now


class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name + "/research.db")
        self.engine = TradingPlatform(self.store)
        seed_demonstration(self.engine, "test")

    def tearDown(self):
        self.tmp.cleanup()

    def test_model_is_data_not_executable_pickle(self):
        model = train(self.store, "UPSTOX", "PAPER_EQ", "15m", 5, "test")
        self.assertIsInstance(model["artifact"]["weights"], list)
        self.assertFalse(model["live_eligible"])
        self.assertEqual(model["metrics"]["purge_bars"], 6)

    def test_model_prediction_reports_actual_binary_event(self):
        model = train(self.store, "COINDCX", "PAPER_COIN", "15m", 5, "test")
        result = model_predict(model, dataset(self.store, "COINDCX", "PAPER_COIN", "15m"))
        self.assertIn("net return", result["event"])
        self.assertGreaterEqual(result["probability_net_positive"], 0)
        self.assertLessEqual(result["probability_net_positive"], 1)

    def test_model_artifact_modification_detected(self):
        model = train(self.store, "UPSTOX", "PAPER_EQ", "15m", 5, "test")
        model["artifact"]["weights"][0] = 999
        with self.assertRaises(TradingError):
            model_predict(model, dataset(self.store, "UPSTOX", "PAPER_EQ", "15m"))

    def test_backtest_reports_costs_sources_and_uncertainty(self):
        report = backtest(self.store, "UPSTOX", "PAPER_EQ", "15m", "test")
        self.assertEqual(report["kind"], "BACKTEST")
        self.assertIn("SYNTHETIC_REPLAY", report["sources"])
        self.assertIn("cost_schedule", report)
        self.assertEqual(len(report["expectancy_95_interval"]), 2)

    def test_paper_promotion_does_not_imply_live_eligibility(self):
        model = train(self.store, "UPSTOX", "PAPER_EQ", "15m", 5, "test")
        promoted = promote_paper(self.store, model["id"], "test")
        self.assertEqual(promoted["status"], "PAPER_CHAMPION")
        self.assertFalse(promoted["live_eligible"])

    def test_corrections_do_not_rewrite_original_candle(self):
        row = dataset(self.store, "UPSTOX", "PAPER_EQ", "15m")[0]
        changed = {**row, "volume":"99999"}
        import_candles(self.store, [changed], "SYNTHETIC_REPLAY", "test")
        self.assertNotEqual(dataset(self.store, "UPSTOX", "PAPER_EQ", "15m")[0]["volume"], "99999")
        self.assertEqual(len(self.store.list("candle_revisions")), 1)

    def test_model_backtest_obeys_configured_signal_thresholds(self):
        model=train(self.store,"UPSTOX","PAPER_EQ","15m",5,"test")
        prediction={"ood":False,"probability_net_positive":.9,"expected_net_return_pct":.2}
        with patch("app.platform.research.model_predict",return_value=prediction):
            baseline=backtest(self.store,"UPSTOX","PAPER_EQ","15m","test",model["id"])
            self.engine.update_policy({"min_edge_pct":"0.25"},"test")
            strict=backtest(self.store,"UPSTOX","PAPER_EQ","15m","test",model["id"])
        self.assertGreater(baseline["trade_count"],0)
        self.assertEqual(strict["trade_count"],0)
        self.assertEqual(strict["signal_thresholds"]["minimum_net_return_pct"],.25)
        self.assertEqual(strict["signal_thresholds"]["policy_version"],self.store.read("configuration","risk")["version"])

    def test_open_future_candle_is_rejected(self):
        row = dataset(self.store, "UPSTOX", "PAPER_EQ", "15m")[0]
        row.update(ts=now(), available_at=(datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat())
        with self.assertRaises(TradingError):
            import_candles(self.store, [row], "USER_IMPORT_UNVERIFIED", "test")

    def test_repeated_resolved_backfill_does_not_invalidate_retrained_paper_model(self):
        original = dataset(self.store,"UPSTOX","PAPER_EQ","15m")[0]
        model={"id":"repair-fixture","venue":"UPSTOX","instrument_id":"PAPER_EQ","timeframe":"15m","status":"PAPER_CHAMPION","live_eligible":False}
        with self.store.transaction() as tx:tx.put("models",model["id"],model)
        correction={**original,"volume":"99999"}
        import_candles(self.store,[correction],"VENUE_BACKFILL","test")
        self.assertEqual(self.store.read("models",model["id"])["status"],"REVALIDATION_REQUIRED")
        with self.store.transaction() as tx:tx.put("models",model["id"],model)
        # The unchanged repair, including numeric formatting differences, is idempotent.
        import_candles(self.store,[{**correction,"volume":"99999.0000"}],"VENUE_BACKFILL","test")
        self.assertEqual(self.store.read("models",model["id"])["status"],"PAPER_CHAMPION")
        self.assertEqual(len(self.store.list("candle_revisions")),1)
        self.assertEqual(dataset(self.store,"UPSTOX","PAPER_EQ","15m")[0]["volume"],"99999")
        key=f'UPSTOX:PAPER_EQ:15m:{original["ts"]}'
        self.assertEqual(self.store.read("candles",key)["volume"],original["volume"])
        import_candles(self.store,[{**correction,"volume":"99998"}],"VENUE_BACKFILL","test")
        self.assertEqual(self.store.read("models",model["id"])["status"],"REVALIDATION_REQUIRED")


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name + "/outbox.db")
        self.outbox = DurableBrokerOutbox(self.store, "writer-a", lambda venue: True)
        self.epoch = self.outbox.lease("UPSTOX")
        self.plan = OrderPlan(uuid4(), uuid4(), uuid4(), Venue.UPSTOX, "TEST", Side.BUY, OrderType.LIMIT, Decimal("1"), Decimal("100"), "unique-client-id")
        self.snapshot = {"id":"snapshot-1", "source":"BROKER_RECONCILED", "healthy":True, "checked_at":now(), "available_cash":"1000"}

    def tearDown(self):
        self.tmp.cleanup()

    def test_preflight_reject_never_calls_transport(self):
        guarded = DurableBrokerOutbox(self.store, "writer-a", lambda venue: False)
        with self.assertRaises(TradingError):
            guarded.approve(self.plan, self.snapshot, self.epoch)

    def test_approved_duplicate_dispatch_only_calls_once(self):
        self.outbox.approve(self.plan, self.snapshot, self.epoch)
        calls = []
        async def submit(plan):
            calls.append(plan)
            return OrderResult(plan.internal_order_id, plan.client_order_id, "venue-1", OrderStatus.SUBMITTED)
        first = asyncio.run(self.outbox.dispatch(self.plan, self.epoch, submit))
        second = asyncio.run(self.outbox.dispatch(self.plan, self.epoch, submit))
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(len(calls), 1)

    def test_timeout_locks_without_retry_even_after_restart(self):
        self.outbox.approve(self.plan, self.snapshot, self.epoch)
        calls = []
        async def timeout(plan):
            calls.append(plan)
            raise TimeoutError()
        result = asyncio.run(self.outbox.dispatch(self.plan, self.epoch, timeout))
        restarted = DurableBrokerOutbox(self.store, "writer-a", lambda venue: True)
        again = asyncio.run(restarted.dispatch(self.plan, self.epoch, timeout))
        self.assertEqual(result["status"], "UNKNOWN")
        self.assertEqual(again["status"], "UNKNOWN")
        self.assertEqual(len(calls), 1)
        self.assertTrue(self.store.read("live_locks", "UPSTOX")["latched"])

    def test_plan_payload_change_invalidates_approval(self):
        self.outbox.approve(self.plan, self.snapshot, self.epoch)
        changed = replace(self.plan, quantity=Decimal("2"))
        async def never(plan):
            raise AssertionError("Must not execute")
        with self.assertRaises(TradingError):
            asyncio.run(self.outbox.dispatch(changed, self.epoch, never))

    def test_competing_writer_is_fenced(self):
        other = DurableBrokerOutbox(self.store, "writer-b", lambda venue: True)
        with self.assertRaises(TradingError):
            other.lease("UPSTOX")

    def test_unverified_snapshot_cannot_issue_approval(self):
        with self.assertRaises(TradingError):
            self.outbox.approve(self.plan, {**self.snapshot,"source":"CLIENT_REQUEST"}, self.epoch)

    def test_fresh_approval_is_single_use(self):
        self.outbox.approve(self.plan, self.snapshot, self.epoch)
        with self.assertRaises(TradingError):
            self.outbox.approve(self.plan, self.snapshot, self.epoch)


if __name__ == "__main__":
    unittest.main()
