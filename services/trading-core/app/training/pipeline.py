from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import pickle
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.calibration import CalibratedClassifierCV
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.metrics import accuracy_score, brier_score_loss, mean_absolute_error, precision_score
from sklearn.model_selection import TimeSeriesSplit


@dataclass(frozen=True)
class TrainingResult:
    model_version: str
    classifier_path: str
    return_model_path: str
    metrics: dict[str, float]
    feature_names: tuple[str, ...]
    sha256: str


class WalkForwardTrainer:
    """Chronological training + expanding-window validation.

    There is no random train/test split. A final untouched holdout is retained, while an
    expanding-window walk-forward evaluation measures stability inside the development period.
    """

    def __init__(self, artifact_dir: str = "/tmp/trading-models") -> None:
        self.artifact_dir = Path(artifact_dir)
        self.artifact_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _arrays(rows: list[dict[str, Any]], feature_names: list[str]):
        x = np.asarray([[float(r["features"].get(name, 0.0)) for name in feature_names] for r in rows], dtype=float)
        y_cls = np.asarray([1 if float(r["future_net_return_pct"]) > 0 else 0 for r in rows], dtype=int)
        y_ret = np.asarray([float(r["future_net_return_pct"]) for r in rows], dtype=float)
        return x, y_cls, y_ret

    @staticmethod
    def _classifier() -> CalibratedClassifierCV:
        base = HistGradientBoostingClassifier(max_depth=5, learning_rate=0.05, max_iter=250, random_state=42)
        # TimeSeriesSplit preserves chronology inside calibration as well.
        return CalibratedClassifierCV(base, method="sigmoid", cv=TimeSeriesSplit(n_splits=3))

    @staticmethod
    def _regressor() -> HistGradientBoostingRegressor:
        return HistGradientBoostingRegressor(max_depth=5, learning_rate=0.05, max_iter=250, random_state=42)

    def _walk_forward(self, rows: list[dict[str, Any]], feature_names: list[str]) -> dict[str, float]:
        x, y, returns = self._arrays(rows, feature_names)
        splitter = TimeSeriesSplit(n_splits=4)
        probs: list[float] = []
        labels: list[int] = []
        pred_returns: list[float] = []
        actual_returns: list[float] = []
        used_folds = 0
        for train_idx, test_idx in splitter.split(x):
            y_train = y[train_idx]
            if len(set(y_train.tolist())) < 2 or len(train_idx) < 50:
                continue
            cls = self._classifier(); reg = self._regressor()
            cls.fit(x[train_idx], y_train)
            reg.fit(x[train_idx], returns[train_idx])
            p = cls.predict_proba(x[test_idx])[:, 1]
            r = reg.predict(x[test_idx])
            probs.extend(float(v) for v in p)
            labels.extend(int(v) for v in y[test_idx])
            pred_returns.extend(float(v) for v in r)
            actual_returns.extend(float(v) for v in returns[test_idx])
            used_folds += 1
        if not probs:
            raise ValueError("walk-forward validation produced no valid folds")
        prob_arr = np.asarray(probs)
        label_arr = np.asarray(labels)
        return {
            "walk_forward_accuracy": float(accuracy_score(label_arr, (prob_arr >= 0.5).astype(int))),
            "walk_forward_precision": float(precision_score(label_arr, (prob_arr >= 0.5).astype(int), zero_division=0)),
            "walk_forward_brier": float(brier_score_loss(label_arr, prob_arr)),
            "walk_forward_return_mae": float(mean_absolute_error(actual_returns, pred_returns)),
            "walk_forward_folds": float(used_folds),
            "walk_forward_samples": float(len(probs)),
        }

    def train(self, rows: list[dict[str, Any]], feature_names: list[str], venue: str) -> TrainingResult:
        if len(rows) < 200:
            raise ValueError("at least 200 chronological samples required")
        cut = int(len(rows) * 0.8)
        development_rows, holdout_rows = rows[:cut], rows[cut:]
        walk_metrics = self._walk_forward(development_rows, feature_names)
        x_train, y_train, r_train = self._arrays(development_rows, feature_names)
        x_test, y_test, r_test = self._arrays(holdout_rows, feature_names)
        if len(set(y_train.tolist())) < 2:
            raise ValueError("training labels contain only one class")
        cls = self._classifier(); reg = self._regressor()
        cls.fit(x_train, y_train)
        reg.fit(x_train, r_train)
        prob = cls.predict_proba(x_test)[:, 1]
        pred = (prob >= 0.5).astype(int)
        predicted_return = reg.predict(x_test)
        metrics = {
            "accuracy": float(accuracy_score(y_test, pred)),
            "precision": float(precision_score(y_test, pred, zero_division=0)),
            "brier": float(brier_score_loss(y_test, prob)),
            "return_mae": float(mean_absolute_error(r_test, predicted_return)),
            "samples": float(len(rows)),
            "holdout_samples": float(len(holdout_rows)),
            **walk_metrics,
        }
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        version = f"{venue.lower()}-hgb-{stamp}"
        cls_path = self.artifact_dir / f"{version}-classifier.pkl"
        ret_path = self.artifact_dir / f"{version}-return.pkl"
        cls_path.write_bytes(pickle.dumps({"model": cls, "features": feature_names}))
        ret_path.write_bytes(pickle.dumps({"model": reg, "features": feature_names}))
        digest = hashlib.sha256(cls_path.read_bytes() + ret_path.read_bytes()).hexdigest()
        meta = {"version": version, "metrics": metrics, "features": feature_names, "sha256": digest}
        (self.artifact_dir / f"{version}.json").write_text(json.dumps(meta, indent=2))
        return TrainingResult(version, str(cls_path), str(ret_path), metrics, tuple(feature_names), digest)
