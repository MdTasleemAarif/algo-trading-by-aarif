import sys
from pathlib import Path
from decimal import Decimal
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.domain.types import Prediction, Venue
from app.engines.opportunity import OpportunityEngine


class OpportunityTests(unittest.TestCase):
    def test_low_confidence_abstains(self):
        p = Prediction(
            venue=Venue.COINDCX,
            instrument_id="BTCINR",
            p_up=Decimal("0.40"), p_flat=Decimal("0.20"), p_down=Decimal("0.40"),
            expected_return_pct=Decimal("1"), expected_downside_pct=Decimal("0.4"), uncertainty=Decimal("0.2"),
        )
        self.assertIsNone(OpportunityEngine().to_intent(p, Decimal("100"), Decimal("1"), Decimal("0.1")))

    def test_good_signal_creates_intent(self):
        p = Prediction(
            venue=Venue.COINDCX,
            instrument_id="BTCINR",
            p_up=Decimal("0.72"), p_flat=Decimal("0.10"), p_down=Decimal("0.18"),
            expected_return_pct=Decimal("1.2"), expected_downside_pct=Decimal("0.4"), uncertainty=Decimal("0.2"),
        )
        intent = OpportunityEngine().to_intent(p, Decimal("100"), Decimal("1"), Decimal("0.1"))
        self.assertIsNotNone(intent)


if __name__ == "__main__":
    unittest.main()
