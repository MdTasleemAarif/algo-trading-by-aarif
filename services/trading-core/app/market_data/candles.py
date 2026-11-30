from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal

from app.domain.market import Candle, Tick


_TIMEFRAME_SECONDS = {
    "1m": 60,
    "3m": 180,
    "5m": 300,
    "10m": 600,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "2h": 7200,
    "4h": 14400,
    "6h": 21600,
    "12h": 43200,
    "1d": 86400,
}


def timeframe_seconds(timeframe: str) -> int:
    try:
        return _TIMEFRAME_SECONDS[timeframe]
    except KeyError as exc:
        raise ValueError(f"Unsupported timeframe: {timeframe}") from exc


def floor_timestamp(ts: datetime, timeframe: str) -> datetime:
    if ts.tzinfo is None:
        raise ValueError("timezone-aware timestamp required")
    seconds = timeframe_seconds(timeframe)
    epoch = int(ts.timestamp())
    floored = epoch - (epoch % seconds)
    return datetime.fromtimestamp(floored, tz=timezone.utc)


class CandleBuilder:
    """Incrementally builds OHLCV candles from normalized ticks.

    Completed candles are returned from update(); the currently open candle remains internal.
    """

    def __init__(self, timeframes: tuple[str, ...] = ("1m", "5m", "15m", "1h")) -> None:
        self.timeframes = timeframes
        self._open: dict[tuple[str, str, str], Candle] = {}

    def update(self, tick: Tick) -> list[Candle]:
        completed: list[Candle] = []
        for timeframe in self.timeframes:
            key = (tick.venue.value, tick.instrument_id, timeframe)
            bucket = floor_timestamp(tick.exchange_ts.astimezone(timezone.utc), timeframe)
            current = self._open.get(key)
            if current is None or current.ts != bucket:
                if current is not None:
                    completed.append(current)
                self._open[key] = Candle(
                    venue=tick.venue,
                    instrument_id=tick.instrument_id,
                    timeframe=timeframe,
                    ts=bucket,
                    open=tick.price,
                    high=tick.price,
                    low=tick.price,
                    close=tick.price,
                    volume=tick.quantity,
                )
                continue
            self._open[key] = Candle(
                venue=current.venue,
                instrument_id=current.instrument_id,
                timeframe=current.timeframe,
                ts=current.ts,
                open=current.open,
                high=max(current.high, tick.price),
                low=min(current.low, tick.price),
                close=tick.price,
                volume=current.volume + tick.quantity,
            )
        return completed

    def snapshot(self) -> list[Candle]:
        return list(self._open.values())
