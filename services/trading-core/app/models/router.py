from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.domain.types import Prediction, Venue
from app.models.baseline import BaselineEnsemble


@dataclass(frozen=True)
class ModelSlot:
    model: Any
    validated: bool
    status: str


class ModelRouter:
    """Routes each venue to its independently validated production model.

    Baseline models remain available for pipeline verification, but are marked unvalidated so
    autonomous live execution can fail closed until a champion has passed acceptance gates.
    """

    def __init__(self) -> None:
        baseline = BaselineEnsemble()
        self._slots: dict[Venue, ModelSlot] = {
            Venue.UPSTOX: ModelSlot(baseline, False, "BASELINE_UNVALIDATED"),
            Venue.COINDCX: ModelSlot(baseline, False, "BASELINE_UNVALIDATED"),
            Venue.MOCK: ModelSlot(baseline, True, "MOCK_BASELINE"),
        }

    def predict(self, venue: Venue, instrument_id: str, features: dict[str, float]) -> Prediction:
        return self._slots[venue].model.predict(venue, instrument_id, features)

    def is_validated(self, venue: Venue) -> bool:
        return self._slots[venue].validated

    def status(self) -> dict[str, dict[str, str | bool]]:
        out = {}
        for venue, slot in self._slots.items():
            out[venue.value] = {
                "validated": slot.validated,
                "status": slot.status,
                "model_version": str(getattr(slot.model, "model_version", "unknown")),
                "feature_version": str(getattr(slot.model, "feature_version", "unknown")),
            }
        return out

    def promote(self, venue: Venue, model: Any, status: str = "CHAMPION") -> None:
        self._slots[venue] = ModelSlot(model=model, validated=True, status=status)
