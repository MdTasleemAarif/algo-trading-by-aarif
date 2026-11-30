from __future__ import annotations

from math import sqrt
from statistics import mean, pstdev
from typing import Sequence

from app.domain.market import Candle, FeatureVector


FEATURE_VERSION = "features-1.1"


def _ema(values: list[float], period: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (period + 1.0)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def _rsi(closes: list[float], period: int = 14) -> float:
    if len(closes) < 2:
        return 50.0
    diffs = [b - a for a, b in zip(closes[:-1], closes[1:])]
    window = diffs[-period:]
    gains = sum(max(x, 0.0) for x in window) / max(len(window), 1)
    losses = sum(max(-x, 0.0) for x in window) / max(len(window), 1)
    if losses == 0:
        return 100.0 if gains > 0 else 50.0
    rs = gains / losses
    return 100.0 - 100.0 / (1.0 + rs)


def compute_features(candles: Sequence[Candle], spread_pct: float = 0.0) -> FeatureVector:
    if len(candles) < 20:
        raise ValueError("at least 20 candles required")
    ordered = sorted(candles, key=lambda c: c.ts)
    last = ordered[-1]
    closes = [float(c.close) for c in ordered]
    highs = [float(c.high) for c in ordered]
    lows = [float(c.low) for c in ordered]
    volumes = [float(c.volume) for c in ordered]

    returns = [(b / a - 1.0) if a else 0.0 for a, b in zip(closes[:-1], closes[1:])]
    ema_fast = _ema(closes[-20:], 5)
    ema_slow = _ema(closes[-20:], 20)
    trend = (ema_fast / ema_slow - 1.0) if ema_slow else 0.0
    momentum = (closes[-1] / closes[-6] - 1.0) if len(closes) >= 6 and closes[-6] else 0.0
    volatility = pstdev(returns[-20:]) if len(returns) >= 2 else 0.0
    avg_volume = mean(volumes[-20:]) if volumes[-20:] else 0.0
    relative_volume = (volumes[-1] / avg_volume) if avg_volume > 0 else 1.0
    true_ranges = []
    for i in range(max(1, len(ordered) - 14), len(ordered)):
        prev_close = closes[i - 1]
        true_ranges.append(max(highs[i] - lows[i], abs(highs[i] - prev_close), abs(lows[i] - prev_close)))
    atr = mean(true_ranges) if true_ranges else 0.0
    atr_pct = atr / closes[-1] if closes[-1] else 0.0
    range_pct = (highs[-1] - lows[-1]) / closes[-1] if closes[-1] else 0.0
    rsi = _rsi(closes)

    # Candle shapes are encoded as bounded, explainable features. They are
    # inputs for validation, not hard-coded claims that a named pattern works.
    current_range = max(highs[-1] - lows[-1], 0.0)
    body = abs(closes[-1] - float(last.open))
    upper_wick = max(0.0, highs[-1] - max(float(last.open), closes[-1]))
    lower_wick = max(0.0, min(float(last.open), closes[-1]) - lows[-1])
    body_to_range = body / current_range if current_range else 0.0
    candle_direction = 1.0 if closes[-1] > float(last.open) else -1.0 if closes[-1] < float(last.open) else 0.0
    previous = ordered[-2]
    bullish_engulfing = float(
        previous.close < previous.open
        and last.close > last.open
        and last.open <= previous.close
        and last.close >= previous.open
    )
    bearish_engulfing = float(
        previous.close > previous.open
        and last.close < last.open
        and last.open >= previous.close
        and last.close <= previous.open
    )
    effective_body = max(body, current_range * 0.02)
    return FeatureVector(
        venue=last.venue,
        instrument_id=last.instrument_id,
        timeframe=last.timeframe,
        ts=last.ts,
        feature_version=FEATURE_VERSION,
        values={
            "momentum": momentum,
            "trend": trend,
            "relative_volume": relative_volume,
            "volatility": volatility,
            "spread_pct": max(spread_pct, 0.0) / 100.0,
            "rsi_norm": (rsi - 50.0) / 50.0,
            "atr_pct": atr_pct,
            "range_pct": range_pct,
            "return_1": returns[-1] if returns else 0.0,
            "return_5": (closes[-1] / closes[-6] - 1.0) if len(closes) >= 6 and closes[-6] else 0.0,
            "candle_direction": candle_direction,
            "body_to_range": body_to_range,
            "upper_wick_to_range": upper_wick / current_range if current_range else 0.0,
            "lower_wick_to_range": lower_wick / current_range if current_range else 0.0,
            "doji": float(bool(current_range) and body_to_range <= 0.10),
            "hammer": float(bool(current_range) and lower_wick >= 2.0 * effective_body and upper_wick <= effective_body),
            "shooting_star": float(bool(current_range) and upper_wick >= 2.0 * effective_body and lower_wick <= effective_body),
            "bullish_engulfing": bullish_engulfing,
            "bearish_engulfing": bearish_engulfing,
            "inside_bar": float(last.high <= previous.high and last.low >= previous.low),
        },
    )
