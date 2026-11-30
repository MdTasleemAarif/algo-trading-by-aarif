from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from decimal import Decimal
from typing import Awaitable, Callable

from app.domain.market import Tick
from app.domain.types import Venue


class UpstoxMarketStream:
    """Wrapper around the official Upstox MarketDataStreamerV3/protobuf implementation."""

    def __init__(self, access_token: str) -> None:
        self.access_token = access_token
        self._streamer = None
        self._loop = None

    async def run(self, instrument_keys: list[str], on_tick: Callable[[Tick], Awaitable[None]], mode: str = "ltpc") -> None:
        import upstox_client
        loop = asyncio.get_running_loop()
        self._loop = loop
        config = upstox_client.Configuration()
        config.access_token = self.access_token
        api_client = upstox_client.ApiClient(config)
        streamer = upstox_client.MarketDataStreamerV3(api_client, instrument_keys, mode)
        self._streamer = streamer

        def handle(message):
            feeds = message.get("feeds", {}) if isinstance(message, dict) else {}
            current_ms = int(message.get("currentTs", 0)) if isinstance(message, dict) else 0
            for key, feed in feeds.items():
                ltpc = feed.get("ltpc") or feed.get("firstLevelWithGreeks", {}).get("ltpc")
                if not ltpc:
                    full = feed.get("fullFeed", {})
                    ltpc = (full.get("marketFF") or full.get("indexFF") or {}).get("ltpc")
                if not ltpc or ltpc.get("ltp") is None:
                    continue
                ltt = int(ltpc.get("ltt") or current_ms or 0)
                ts = datetime.fromtimestamp(ltt / 1000, tz=timezone.utc) if ltt else datetime.now(timezone.utc)
                tick = Tick(Venue.UPSTOX, key, Decimal(str(ltpc["ltp"])), Decimal(str(ltpc.get("ltq", 0))), exchange_ts=ts, raw=feed)
                asyncio.run_coroutine_threadsafe(on_tick(tick), loop)

        streamer.on("message", handle)
        await asyncio.to_thread(streamer.connect)
        try:
            while True:
                await asyncio.sleep(3600)
        finally:
            try:
                streamer.disconnect()
            except Exception:
                pass

    async def stop(self) -> None:
        if self._streamer is not None:
            await asyncio.to_thread(self._streamer.disconnect)
