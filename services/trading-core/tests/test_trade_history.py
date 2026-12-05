from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fastapi.testclient import TestClient
from app.main import create_app
from app.platform.contracts import TradingError
from app.platform.engine import TradingPlatform
from app.platform.live_ledger import post_fill, statement_charge
from app.platform.store import Store, now
from app.platform.trade_history import history


class TradingHistoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.store = Store(self.temporary.name + "/history.db")
        TradingPlatform(self.store).add_instrument({"venue": "UPSTOX", "instrument_id": "HISTORY_EQ", "symbol": "HISTORY", "tick_size": "0.01", "qty_step": "1", "min_qty": "1", "min_notional": "1", "active": True}, "test")
        with self.store.transaction() as tx:
            tx.put("live_jobs", "trade-1", {"id": "trade-1", "venue": "UPSTOX", "instrument_id": "HISTORY_EQ", "state": "CLOSED", "exit_reason": "TARGET"})

    def tearDown(self):
        self.temporary.cleanup()

    def fill(self, identifier, side, quantity, price, fee="1", at=None):
        order = {"id": identifier + "-order", "job_id": "trade-1", "venue": "UPSTOX", "instrument_id": "HISTORY_EQ", "side": side, "venue_order_id": identifier + "-remote", "state": "FILLED", "purpose": "ENTRY" if side == "BUY" else "EXIT", "quantity": quantity, "filled_quantity": quantity}
        with self.store.transaction() as tx:
            tx.put("live_orders", order["id"], order)
        fill = {"id": identifier, "order_id": order["id"], "venue_order_id": order["venue_order_id"], "venue": "UPSTOX", "instrument_id": "HISTORY_EQ", "side": side, "quantity": quantity, "price": price, "ts": at or now(), "fee_asset": "INR", "fee_amount": fee, "tds_amount": "2", "source": "AUTHENTICATED_BROKER_TRADE"}
        post_fill(self.store, order, fill)

    def test_partial_fills_are_one_trade_and_tds_is_not_a_loss(self):
        self.fill("buy-1", "BUY", "1", "100")
        self.fill("buy-2", "BUY", "1", "100")
        self.fill("sell-1", "SELL", "2", "110")
        result = history(self.store)
        row = result["items"][0]
        self.assertEqual(result["summary"]["trades_closed"], 1)
        self.assertEqual(result["summary"]["fill_count"], 3)
        self.assertEqual(Decimal(row["gross_pnl"]), 20)
        self.assertEqual(Decimal(row["fees_inr"]), 3)
        self.assertEqual(Decimal(row["net_pnl"]), 17)
        self.assertEqual(Decimal(row["tds_credit_inr"]), 6)
        self.assertEqual(row["exit_reason"], "TARGET")

    def test_missing_fees_cannot_produce_a_final_result(self):
        self.fill("buy", "BUY", "1", "100", fee=None)
        self.fill("sell", "SELL", "1", "110")
        row = history(self.store)["items"][0]
        self.assertIsNone(row["net_pnl"])
        self.assertIsNone(row["fees_inr"])
        self.assertEqual(row["charges_status"], "PROVISIONAL")
        statement_charge(self.store, "buy", "statement-original-1", "2", "2", "test")
        statement_charge(self.store, "buy", "statement-correction-2", "3", "2", "test")
        row = history(self.store)["items"][0]
        self.assertEqual(Decimal(row["net_pnl"]), 6)
        self.assertEqual(Decimal(row["fees_inr"]), 4)
        self.assertEqual(Decimal(row["gross_pnl"]), 10)

    def test_open_trade_does_not_increase_closed_count_or_win_rate(self):
        self.fill("buy", "BUY", "2", "100")
        self.fill("partial-exit", "SELL", "1", "110")
        result = history(self.store)
        self.assertEqual(result["summary"]["trades_open"], 1)
        self.assertEqual(result["summary"]["trades_closed"], 0)
        self.assertIsNone(result["summary"]["win_rate_pct"])
        self.assertIsNone(result["items"][0]["net_pnl"])

    def test_statement_corrections_with_equal_or_backwards_clocks_use_booked_deltas(self):
        self.fill("buy", "BUY", "1", "100", fee=None)
        self.fill("sell", "SELL", "1", "110")
        timestamps=["2026-12-05T10:00:00+00:00"]*2+["2026-12-05T09:59:59+00:00"]
        for index,(fee,tax,ts) in enumerate(zip(("2","3","1"),("3","4","2"),timestamps)):
            with patch("app.platform.live_ledger.now",return_value=ts):
                result=statement_charge(self.store,"buy",f"clock-statement-{index}",fee,tax,"test")
                repeated=statement_charge(self.store,"buy",f"clock-statement-{index}",fee,tax,"test")
            self.assertEqual(result,repeated)
            row=history(self.store)["items"][0]
            self.assertEqual(Decimal(row["fees_inr"]),Decimal(fee)+1)
            self.assertEqual(Decimal(row["tds_credit_inr"]),Decimal(tax)+2)
            self.assertEqual(Decimal(row["net_pnl"]),Decimal("9")-Decimal(fee))
            self.assertEqual(Decimal(row["gross_pnl"]),10)
        self.assertEqual(len(self.store.list("live_adjustments")),3)

    def test_dates_use_india_time_and_filters_do_not_mix_paper(self):
        self.fill("buy", "BUY", "1", "100", at="2026-01-01T17:00:00+00:00")
        self.fill("sell", "SELL", "1", "110", at="2026-01-01T20:00:00+00:00")
        with self.store.transaction() as tx:
            tx.put("trades", "paper-trade", {"net_pnl": "999999"})
        self.assertEqual(history(self.store, from_date="2026-01-02", to_date="2026-01-02")["total"], 1)
        self.assertEqual(history(self.store, to_date="2026-01-01")["total"], 0)
        self.assertEqual(history(self.store, venue="COINDCX")["total"], 0)
        self.assertEqual(history(self.store)["daily"][0]["period"], "2026-01-02")

    def test_invalid_dates_and_ranges_are_rejected(self):
        for start, end in (("wrong", None), ("2026-01-03", "2026-01-01")):
            with self.assertRaises(TradingError):
                history(self.store, from_date=start, to_date=end)

    def test_authenticated_history_and_csv_preserve_private_collections(self):
        self.fill("buy", "BUY", "1", "100")
        self.fill("sell", "SELL", "1", "110")
        application = create_app(self.store, start_worker=False)
        application.state.auth.create_owner("owner", "test-only-password-2026")
        with TestClient(application) as client:
            for path in ("/live/history", "/live/history.csv"):
                self.assertEqual(client.get(path).status_code, 401)
            client.post("/auth/login", json={"username": "owner", "password": "test-only-password-2026"})
            self.assertEqual(client.get("/live/history").json()["total"], 1)
            response = client.get("/live/history.csv")
            self.assertEqual(response.status_code, 200)
            self.assertIn("net_pnl", response.text)
            self.assertIn("TARGET", response.text)
            self.assertNotIn("scrypt", response.text)
            self.assertNotIn("csrf", response.text)
