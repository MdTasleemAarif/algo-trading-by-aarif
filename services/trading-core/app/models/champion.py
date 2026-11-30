from __future__ import annotations

from decimal import Decimal
import pickle
from pathlib import Path

import numpy as np

from app.domain.types import Prediction, Venue


class ChampionModel:
    def __init__(self, classifier_path: str, return_model_path: str, model_version: str) -> None:
        cls_payload = pickle.loads(Path(classifier_path).read_bytes())
        ret_payload = pickle.loads(Path(return_model_path).read_bytes())
        self.classifier = cls_payload["model"]
        self.return_model = ret_payload["model"]
        self.feature_names: list[str] = list(cls_payload["features"])
        if list(ret_payload["features"]) != self.feature_names:
            raise ValueError("classifier/return model feature mismatch")
        self.model_version = model_version
        self.feature_version = str(cls_payload.get("feature_version", "features-1.0"))

    def predict(self, venue: Venue, instrument_id: str, features: dict[str, float]) -> Prediction:
        x = np.asarray([[float(features.get(name, 0.0)) for name in self.feature_names]], dtype=float)
        p_up = float(self.classifier.predict_proba(x)[0, 1])
        expected = float(self.return_model.predict(x)[0])
        p_flat = max(0.05, min(0.30, 0.20 * (1.0 - abs(p_up - 0.5) * 2.0)))
        directional = 1.0 - p_flat
        p_up_scaled = p_up * directional
        p_down_scaled = (1.0 - p_up) * directional
        uncertainty = max(0.05, min(0.95, 1.0 - abs(p_up_scaled - p_down_scaled)))
        directional_expected = max(expected, 0.0) if p_up >= 0.5 else max(-expected, 0.0)
        downside = max(abs(expected) * 0.6, float(features.get("atr_pct", 0.005)) * 100.0)
        return Prediction(
            venue=venue,
            instrument_id=instrument_id,
            p_up=Decimal(str(round(p_up_scaled, 6))),
            p_flat=Decimal(str(round(p_flat, 6))),
            p_down=Decimal(str(round(p_down_scaled, 6))),
            expected_return_pct=Decimal(str(round(directional_expected, 6))),
            expected_downside_pct=Decimal(str(round(downside, 6))),
            uncertainty=Decimal(str(round(uncertainty, 6))),
            model_version=self.model_version,
            feature_version=self.feature_version,
        )
