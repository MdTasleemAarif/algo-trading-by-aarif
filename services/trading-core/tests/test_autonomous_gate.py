import unittest
from datetime import datetime, timezone
from decimal import Decimal

from app.domain.market import Candle, FeatureVector
from app.domain.types import Venue
from app.engines.autonomous import AutonomousConfig, AutonomousCoordinator
from app.engines.execution import ExecutionEngine
from app.engines.opportunity import OpportunityEngine
from app.engines.reconciliation import ReconciliationEngine
from app.engines.risk import RiskConfig, RiskGuardian
from app.market_data.features import FEATURE_VERSION
from app.models.router import ModelRouter


class AutonomousGateTests(unittest.IsolatedAsyncioTestCase):
    async def test_unvalidated_model_is_blocked_before_execution(self):
        router = ModelRouter()
        pred = router.predict(Venue.COINDCX, "BTCUSDT", {"momentum": 1.0, "trend": 1.0, "relative_volume": 2.0, "volatility": 0.02})
        now = datetime.now(timezone.utc)
        candle = Candle(Venue.COINDCX, "BTCUSDT", "5m", now, Decimal("100"), Decimal("101"), Decimal("99"), Decimal("100"), Decimal("10"))
        fv = FeatureVector(Venue.COINDCX, "BTCUSDT", "5m", now, FEATURE_VERSION, {})
        c = AutonomousCoordinator(
            repository=None, model_router=router, opportunity=OpportunityEngine(), risk=RiskGuardian(RiskConfig()),
            execution=ExecutionEngine(), reconciliation=ReconciliationEngine(), adapter_factory=lambda _: None,
            config=AutonomousConfig(enabled=True, entry_timeframe="5m", allow_unvalidated_model_live=False, fee_schedule_verified=True), live_enabled=True,
        )
        result = await c.on_prediction(pred, candle, fv)
        self.assertEqual(result["reason"], "MODEL_NOT_VALIDATED")


if __name__ == "__main__":
    unittest.main()
