from __future__ import annotations

import asyncio
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

from app.domain.market import Candle, Tick
from app.infra.postgres import PostgresRepository
from app.market_data.candles import CandleBuilder
from app.market_data.features import compute_features
from app.streams.coindcx_stream import CoinDCXSpotStream
from app.streams.upstox_stream import UpstoxMarketStream


@dataclass
class StreamStatus:
    running: bool = False
    last_error: str | None = None
    instruments: int = 0
    ticks: int = 0
    completed_candles: int = 0
    predictions: int = 0


class MarketRuntime:
    """Transforms live ticks into persisted candles, features and model predictions."""

    def __init__(self, repository: PostgresRepository, model: Any, tick_handler: Any = None, prediction_handler: Any = None) -> None:
        self.repository = repository
        self.model = model
        self.tick_handler = tick_handler
        self.prediction_handler = prediction_handler
        self.builder = CandleBuilder(("1m", "5m", "15m", "1h"))
        self.history: dict[tuple[str, str, str], deque[Candle]] = defaultdict(lambda: deque(maxlen=300))
        self.status = {"UPSTOX": StreamStatus(), "COINDCX": StreamStatus()}

    async def on_tick(self, tick: Tick) -> None:
        st = self.status[tick.venue.value]
        st.ticks += 1
        if self.tick_handler is not None:
            await self.tick_handler(tick)
        completed = self.builder.update(tick)
        if not completed:
            return
        await self.repository.save_candles(completed)
        st.completed_candles += len(completed)
        for candle in completed:
            key = (candle.venue.value, candle.instrument_id, candle.timeframe)
            hist = self.history[key]
            hist.append(candle)
            if len(hist) < 20:
                continue
            try:
                fv = compute_features(list(hist), float(tick.spread_pct))
                await self.repository.save_feature(fv)
                prediction = self.model.predict(candle.venue, candle.instrument_id, fv.values)
                await self.repository.save_prediction(prediction)
                st.predictions += 1
                if self.prediction_handler is not None:
                    await self.prediction_handler(prediction, candle, fv, tick.spread_pct)
            except ValueError:
                continue


class StreamSupervisor:
    def __init__(self, runtime: MarketRuntime, upstox_token: str = "", coindcx_key: str = "", coindcx_secret: str = "") -> None:
        self.runtime = runtime
        self.upstox_token = upstox_token
        self.coindcx_key = coindcx_key
        self.coindcx_secret = coindcx_secret
        self._tasks: dict[str, asyncio.Task] = {}
        self._clients: dict[str, Any] = {}

    def snapshot(self) -> dict[str, dict[str, Any]]:
        return {k: vars(v) for k, v in self.runtime.status.items()}

    async def start_upstox(self, instrument_keys: list[str]) -> None:
        if not self.upstox_token:
            raise ValueError("UPSTOX_ACCESS_TOKEN required")
        await self.stop("UPSTOX")
        client = UpstoxMarketStream(self.upstox_token)
        self._clients["UPSTOX"] = client
        st = self.runtime.status["UPSTOX"]
        st.running = True; st.last_error = None; st.instruments = len(instrument_keys)

        async def runner():
            try:
                await client.run(instrument_keys, self.runtime.on_tick, "ltpc")
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                st.last_error = f"{type(exc).__name__}: {exc}"
            finally:
                st.running = False

        self._tasks["UPSTOX"] = asyncio.create_task(runner(), name="upstox-market-stream")

    async def start_coindcx(self, pair_to_market: dict[str, str]) -> None:
        await self.stop("COINDCX")
        client = CoinDCXSpotStream(self.coindcx_key, self.coindcx_secret)
        self._clients["COINDCX"] = client
        st = self.runtime.status["COINDCX"]
        st.running = True; st.last_error = None; st.instruments = len(pair_to_market)

        async def runner():
            try:
                await client.run(pair_to_market, self.runtime.on_tick)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                st.last_error = f"{type(exc).__name__}: {exc}"
            finally:
                st.running = False

        self._tasks["COINDCX"] = asyncio.create_task(runner(), name="coindcx-market-stream")

    async def stop(self, venue: str) -> None:
        task = self._tasks.pop(venue, None)
        client = self._clients.pop(venue, None)
        if client is not None:
            try: await client.stop()
            except Exception: pass
        if task is not None:
            task.cancel()
            try: await task
            except (asyncio.CancelledError, Exception): pass
        if venue in self.runtime.status:
            self.runtime.status[venue].running = False

    async def stop_all(self) -> None:
        for venue in list(self._tasks):
            await self.stop(venue)
