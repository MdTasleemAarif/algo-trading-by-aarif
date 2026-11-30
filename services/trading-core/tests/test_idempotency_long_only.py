import sys
from pathlib import Path
from decimal import Decimal
import asyncio
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.mock import MockTradingVenueAdapter
from app.domain.types import Prediction, RiskDecision, RiskDecisionType, Side, TradeIntent, Venue
from app.engines.execution import ExecutionEngine
from app.engines.opportunity import OpportunityEngine


class IdempotencyLongOnlyTests(unittest.TestCase):
    def test_same_trade_same_order(self):
        async def run():
            engine = ExecutionEngine(); adapter = MockTradingVenueAdapter()
            intent = TradeIntent(Venue.MOCK, "X", Side.BUY, Decimal("100"), Decimal("1"), Decimal("99"), Decimal("102"), Decimal("1"), Decimal("0.2"))
            risk = RiskDecision(RiskDecisionType.ALLOW, "OK", approved_quantity=Decimal("1"))
            a = await engine.execute(adapter, intent, risk, True)
            b = await engine.execute(adapter, intent, risk, True)
            self.assertEqual(a.client_order_id, b.client_order_id)
            self.assertEqual(a.venue_order_id, b.venue_order_id)
        asyncio.run(run())

    def test_coindcx_short_entry_rejected(self):
        p = Prediction(Venue.COINDCX, "BTCUSDT", Decimal("0.1"), Decimal("0.05"), Decimal("0.85"), Decimal("1.0"), Decimal("0.2"), Decimal("0.1"))
        self.assertIsNone(OpportunityEngine().to_intent(p, Decimal("100"), Decimal("1"), Decimal("0.1")))


if __name__ == "__main__":
    unittest.main()
