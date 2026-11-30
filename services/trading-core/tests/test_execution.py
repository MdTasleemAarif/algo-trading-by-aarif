import sys
from pathlib import Path
from decimal import Decimal
import asyncio
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.adapters.mock import MockTradingVenueAdapter
from app.domain.types import RiskDecision, RiskDecisionType, Side, TradeIntent, Venue
from app.engines.execution import ExecutionEngine, ExecutionError


class ExecutionTests(unittest.TestCase):
    def intent(self):
        return TradeIntent(
            venue=Venue.MOCK,
            instrument_id="BTCINR",
            side=Side.BUY,
            reference_price=Decimal("100"),
            proposed_quantity=Decimal("1"),
            stop_price=Decimal("99"),
            target_price=Decimal("102"),
            expected_net_return_pct=Decimal("1"),
            uncertainty=Decimal("0.2"),
        )

    def test_rejected_risk_never_executes(self):
        async def run():
            engine = ExecutionEngine()
            adapter = MockTradingVenueAdapter()
            risk = RiskDecision(RiskDecisionType.REJECT, "TEST_REJECT")
            with self.assertRaises(ExecutionError):
                await engine.execute(adapter, self.intent(), risk, live_enabled=True)
        asyncio.run(run())

    def test_approved_mock_executes(self):
        async def run():
            engine = ExecutionEngine()
            adapter = MockTradingVenueAdapter()
            risk = RiskDecision(RiskDecisionType.ALLOW, "OK", approved_quantity=Decimal("1"))
            result = await engine.execute(adapter, self.intent(), risk, live_enabled=True)
            self.assertEqual(result.status.value, "FILLED")
            self.assertTrue(result.venue_order_id.startswith("MOCK-"))
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
