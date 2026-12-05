from decimal import Decimal
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

from app.platform.contracts import TradingError
from app.platform.engine import TradingPlatform
from app.platform.store import Store, now


class RiskExtensionTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(str(Path(self.temp.name)/"test.db"));self.platform=TradingPlatform(self.store)
        self.platform.add_instrument({"venue":"COINDCX","instrument_id":"TESTINR","symbol":"TEST","tick_size":"0.01","qty_step":"0.001","min_qty":"0.001","min_notional":"1"})
        self.platform.ingest_quote({"venue":"COINDCX","instrument_id":"TESTINR","bid":"99.98","ask":"100","available_quantity":"1000","event_id":uuid4().hex,"ts":now()})

    def tearDown(self):self.temp.cleanup()

    def request(self,**changes):return {"venue":"COINDCX","instrument_id":"TESTINR","request_id":uuid4().hex,"limit_price":"100.10","quantity":"1000","stop_price":"99","target_price":"102",**changes}

    def test_daily_trade_limit_counts_filled_entries(self):
        self.platform.update_policy({"max_trades_per_day":1},"owner")
        with self.store.transaction() as tx:tx.put("orders","previous",{"id":"previous","side":"BUY","status":"FILLED","filled_quantity":"1","venue":"COINDCX","ts":now()})
        self.assertEqual(self.platform.request_entry(self.request())["reason"],"MAX_DAILY_TRADES")

    def test_price_reward_risk_rejects_weak_target(self):
        self.assertEqual(self.platform.request_entry(self.request(stop_price="99.90",target_price="100.20"))["reason"],"INSUFFICIENT_PRICE_REWARD_RISK")

    def test_cash_reserve_is_kept_after_reservation(self):
        self.platform.update_policy({"minimum_cash_reserve_pct":"90"},"owner")
        result=self.platform.request_entry(self.request())
        self.assertEqual(result["status"],"ACKNOWLEDGED")
        self.assertLessEqual(Decimal(result["reserved_cash"]),100)

    def test_signal_floors_and_capital_envelope_cannot_be_weakened(self):
        for change in ({"signal_probability_threshold":"0.1"},{"risk_per_trade_pct":"5"},{"minimum_cash_reserve_pct":"10"},{"monthly_loss_pct":"50"}):
            with self.subTest(change=change),self.assertRaises(TradingError):self.platform.update_policy(change,"owner")

    def test_policy_change_requires_live_model_revalidation(self):
        with self.store.transaction() as tx:tx.put("models","champion",{"id":"champion","status":"APPROVED_CHAMPION","live_eligible":True})
        self.platform.update_policy({"min_edge_pct":"0.20"},"owner")
        self.assertFalse(self.store.read("models","champion")["live_eligible"])

    def test_monthly_pnl_can_lock_after_older_losses_outside_weekly_window(self):
        class Frozen(datetime):
            @classmethod
            def now(cls,tz=None):return datetime(2026,12,20,12,tzinfo=timezone.utc)
        with self.store.transaction() as tx:
            # Isolated P&L-window fixture, not a claimed executed trade/ledger.
            tx.put("fills","older-loss",{"venue":"COINDCX","pnl_component":"-60","fee":"0","ts":"2026-12-08T12:00:00+00:00"})
        with patch("app.platform.engine.datetime",Frozen),self.store.transaction() as tx:
            account=self.platform._account(tx,"COINDCX")
            self.assertEqual(account["weekly_pnl"],"0")
            self.assertEqual(account["monthly_pnl"],"-60")
            self.platform._risk_lock(tx)
            self.assertEqual(tx.get("controls","COINDCX")["reason"],"MONTHLY_PNL_LOCK")
