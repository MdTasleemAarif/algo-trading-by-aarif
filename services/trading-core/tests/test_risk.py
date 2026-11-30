import sys
from pathlib import Path
from decimal import Decimal
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.domain.types import AccountState, Side, TradeIntent, Venue, RiskDecisionType
from app.engines.risk import RiskConfig, RiskGuardian


class RiskGuardianTests(unittest.TestCase):
    def setUp(self):
        self.guard = RiskGuardian(RiskConfig())

    def intent(self, venue=Venue.UPSTOX):
        return TradeIntent(
            venue=venue,
            instrument_id="TEST",
            side=Side.BUY,
            reference_price=Decimal("100"),
            proposed_quantity=Decimal("10"),
            stop_price=Decimal("99"),
            target_price=Decimal("102"),
            expected_net_return_pct=Decimal("0.8"),
            uncertainty=Decimal("0.2"),
        )

    def account(self, venue=Venue.UPSTOX):
        return AccountState(
            venue=venue,
            equity=Decimal("1000"),
            available_cash=Decimal("1000"),
            peak_equity=Decimal("1000"),
        )

    def test_risk_caps_stock_quantity(self):
        result = self.guard.evaluate(self.intent(), self.account())
        self.assertEqual(result.decision, RiskDecisionType.REDUCE_SIZE)
        self.assertEqual(result.approved_quantity, Decimal("2"))

    def test_daily_loss_lock(self):
        acc = AccountState(
            venue=Venue.UPSTOX,
            equity=Decimal("1000"),
            available_cash=Decimal("1000"),
            daily_pnl=Decimal("-25"),
            peak_equity=Decimal("1000"),
        )
        result = self.guard.evaluate(self.intent(), acc)
        self.assertEqual(result.decision, RiskDecisionType.REJECT)
        self.assertEqual(result.reason_code, "DAILY_LOSS_LOCK")

    def test_reconciliation_blocks_trade(self):
        acc = AccountState(
            venue=Venue.UPSTOX,
            equity=Decimal("1000"),
            available_cash=Decimal("1000"),
            peak_equity=Decimal("1000"),
            reconciled=False,
        )
        result = self.guard.evaluate(self.intent(), acc)
        self.assertEqual(result.reason_code, "RECONCILIATION_REQUIRED")

    def test_crypto_fractional_quantity_allowed(self):
        intent = TradeIntent(
            venue=Venue.COINDCX,
            instrument_id="BTCINR",
            side=Side.BUY,
            reference_price=Decimal("100"),
            proposed_quantity=Decimal("0.04"),
            stop_price=Decimal("90"),
            target_price=Decimal("120"),
            expected_net_return_pct=Decimal("1"),
            uncertainty=Decimal("0.2"),
        )
        result = self.guard.evaluate(intent, self.account(Venue.COINDCX))
        self.assertGreater(result.approved_quantity, Decimal("0"))


if __name__ == "__main__":
    unittest.main()
