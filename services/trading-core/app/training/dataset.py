from __future__ import annotations

from dataclasses import asdict
from typing import Any

from app.domain.market import Candle
from app.market_data.features import compute_features


class CandleDatasetBuilder:
    def __init__(self, lookback: int = 40, horizon: int = 5, estimated_cost_pct: float = 0.10) -> None:
        if lookback < 20 or horizon < 1:
            raise ValueError("invalid lookback/horizon")
        self.lookback = lookback
        self.horizon = horizon
        self.estimated_cost_pct = estimated_cost_pct

    def build(self, candles: list[Candle]) -> list[dict[str, Any]]:
        ordered = sorted(candles, key=lambda c: c.ts)
        rows: list[dict[str, Any]] = []
        for i in range(self.lookback, len(ordered) - self.horizon):
            window = ordered[i - self.lookback : i]
            fv = compute_features(window)
            entry = float(ordered[i - 1].close)
            future = float(ordered[i + self.horizon - 1].close)
            if entry <= 0:
                continue
            gross_pct = (future / entry - 1.0) * 100.0
            rows.append({
                "timestamp": ordered[i - 1].ts.isoformat(),
                "venue": ordered[i - 1].venue.value,
                "instrument_id": ordered[i - 1].instrument_id,
                "features": fv.values,
                "future_gross_return_pct": gross_pct,
                "future_net_return_pct": gross_pct - self.estimated_cost_pct,
            })
        return rows
