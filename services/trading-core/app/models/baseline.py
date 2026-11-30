from __future__ import annotations

from decimal import Decimal
from math import exp

from app.domain.types import Prediction, Venue
from app.market_data.features import FEATURE_VERSION


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + exp(-max(min(x, 30.0), -30.0)))


class BaselineEnsemble:
    """Deterministic baseline model used to prove the pipeline.

    This is NOT presented as a profitable trading model. Replace it with validated champion
    artifacts after the historical/training pipeline has produced evidence.
    """

    model_version = "baseline-ensemble-0.1"
    feature_version = FEATURE_VERSION

    def predict(self, venue: Venue, instrument_id: str, features: dict[str, float]) -> Prediction:
        momentum = float(features.get("momentum", 0.0))
        trend = float(features.get("trend", 0.0))
        relative_volume = float(features.get("relative_volume", 1.0))
        volatility = max(float(features.get("volatility", 0.01)), 1e-6)
        spread_pct = max(float(features.get("spread_pct", 0.0)), 0.0)

        score = 1.8 * momentum + 1.2 * trend + 0.25 * (relative_volume - 1.0) - 2.5 * spread_pct
        p_up = _sigmoid(score)
        p_down = 1.0 - p_up
        p_flat = max(0.05, min(0.35, 0.12 + volatility * 2.0))
        scale = 1.0 - p_flat
        p_up *= scale
        p_down *= scale
        expected = abs(score) * volatility * 100.0 * 0.25
        downside = volatility * 100.0 * 0.50
        uncertainty = max(0.05, min(0.95, 1.0 - abs(p_up - p_down)))

        return Prediction(
            venue=venue,
            instrument_id=instrument_id,
            p_up=Decimal(str(round(p_up, 6))),
            p_flat=Decimal(str(round(p_flat, 6))),
            p_down=Decimal(str(round(p_down, 6))),
            expected_return_pct=Decimal(str(round(expected, 6))),
            expected_downside_pct=Decimal(str(round(downside, 6))),
            uncertainty=Decimal(str(round(uncertainty, 6))),
            model_version=self.model_version,
            feature_version=self.feature_version,
        )
