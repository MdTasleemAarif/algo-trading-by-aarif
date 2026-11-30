from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Iterable


@dataclass(frozen=True)
class PromotionDecision:
    promote: bool
    reason: str


@dataclass(frozen=True)
class ModelAcceptancePolicy:
    min_test_samples: int = 200
    max_brier_score: float = 0.25
    min_precision: float = 0.52
    max_return_mae: float | None = None

    def evaluate(self, candidate: dict, champion: dict | None = None) -> PromotionDecision:
        n = int(candidate.get("test_samples", candidate.get("holdout_samples", 0)))
        if n < self.min_test_samples:
            return PromotionDecision(False, "INSUFFICIENT_TEST_SAMPLES")
        brier = float(candidate.get("brier_score", candidate.get("brier", 1.0)))
        if not math.isfinite(brier) or brier > self.max_brier_score:
            return PromotionDecision(False, "BRIER_SCORE_TOO_HIGH")
        precision = float(candidate.get("precision", 0.0))
        if not math.isfinite(precision) or precision < self.min_precision:
            return PromotionDecision(False, "PRECISION_TOO_LOW")
        if self.max_return_mae is not None:
            mae = float(candidate.get("return_mae", float("inf")))
            if not math.isfinite(mae) or mae > self.max_return_mae:
                return PromotionDecision(False, "RETURN_MAE_TOO_HIGH")
        if champion:
            # Require non-inferior calibration and precision. Real production promotion may add
            # P&L/drawdown gates when cost-adjusted replay metrics are available.
            if brier > float(champion.get("brier_score", champion.get("brier", 1.0))):
                return PromotionDecision(False, "CALIBRATION_WORSE_THAN_CHAMPION")
            if precision < float(champion.get("precision", 0.0)):
                return PromotionDecision(False, "PRECISION_WORSE_THAN_CHAMPION")
        return PromotionDecision(True, "ACCEPTANCE_GATES_PASSED")


@dataclass(frozen=True)
class DriftResult:
    drifted: bool
    score: float
    reason: str


class DriftMonitor:
    """Small dependency-free population-drift detector using standardized mean shift.

    This intentionally does not auto-deploy or retrain; it only produces a health signal.
    """

    def __init__(self, threshold: float = 1.0) -> None:
        self.threshold = threshold

    @staticmethod
    def _mean(xs: Iterable[float]) -> float:
        values = list(xs)
        if not values:
            raise ValueError("empty sample")
        return sum(values) / len(values)

    @staticmethod
    def _std(xs: Iterable[float], mean: float) -> float:
        values = list(xs)
        if len(values) < 2:
            return 0.0
        var = sum((x - mean) ** 2 for x in values) / (len(values) - 1)
        return math.sqrt(var)

    def compare(self, reference: Iterable[float], recent: Iterable[float]) -> DriftResult:
        ref = list(reference); cur = list(recent)
        if len(ref) < 20 or len(cur) < 20:
            return DriftResult(False, 0.0, "INSUFFICIENT_SAMPLES")
        rmean = self._mean(ref); cmean = self._mean(cur)
        rstd = self._std(ref, rmean)
        denom = rstd if rstd > 1e-12 else max(abs(rmean), 1e-9)
        score = abs(cmean - rmean) / denom
        return DriftResult(score >= self.threshold, score, "DRIFT_DETECTED" if score >= self.threshold else "STABLE")
