import unittest
from decimal import Decimal

from app.domain.types import Venue
from app.engines.costs import CostEngine, CostSchedule
from app.training.governance import DriftMonitor, ModelAcceptancePolicy


class CostsGovernanceTests(unittest.TestCase):
    def test_cost_engine_adds_fee_spread_slippage(self):
        engine = CostEngine(CostSchedule(
            upstox_round_trip_fee_pct=Decimal("0.10"),
            coindcx_round_trip_fee_pct=Decimal("0.20"),
            default_slippage_pct=Decimal("0.05"),
        ))
        est = engine.estimate(Venue.UPSTOX, Decimal("0.02"))
        self.assertEqual(est.total_pct, Decimal("0.17"))

    def test_bad_candidate_not_promoted(self):
        p = ModelAcceptancePolicy(min_test_samples=100)
        d = p.evaluate({"test_samples": 200, "brier_score": 0.4, "precision": 0.8})
        self.assertFalse(d.promote)

    def test_good_candidate_can_promote(self):
        p = ModelAcceptancePolicy(min_test_samples=100, min_precision=0.51)
        d = p.evaluate({"test_samples": 300, "brier_score": 0.20, "precision": 0.60})
        self.assertTrue(d.promote)

    def test_drift_detection(self):
        monitor = DriftMonitor(threshold=1.0)
        ref = [float(i % 5) for i in range(100)]
        cur = [10.0 + float(i % 5) for i in range(100)]
        self.assertTrue(monitor.compare(ref, cur).drifted)


if __name__ == "__main__":
    unittest.main()
