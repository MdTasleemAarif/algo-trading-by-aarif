from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac
import json
from typing import Awaitable, Callable

from app.domain.market import Tick
from app.domain.types import Venue


class CoinDCXSpotStream:
    """Official Socket.IO spot feed client with trade + order-book subscriptions.

    The pair-to-market mapping keeps provider stream identifiers separate from REST order markets.
    Order-book snapshots/updates are maintained so each trade tick can carry best bid/ask and a
    real spread estimate instead of assuming a zero spread.
    """

    ENDPOINT = "https://stream-spot.coindcx.com"

    def __init__(self, api_key: str = "", api_secret: str = "") -> None:
        self.api_key = api_key
        self.api_secret = api_secret
        self._sio = None
        self._books: dict[str, dict[str, dict[Decimal, Decimal]]] = {}

    @staticmethod
    def trade_channel(pair: str) -> str:
        return f"{pair}@trades"

    @staticmethod
    def orderbook_channel(pair: str) -> str:
        return f"{pair}@orderbook@20"

    @staticmethod
    def _apply_levels(book: dict[Decimal, Decimal], updates: dict | None) -> None:
        for price, qty in (updates or {}).items():
            p = Decimal(str(price)); q = Decimal(str(qty))
            if q <= 0:
                book.pop(p, None)
            else:
                book[p] = q

    def _update_book(self, market: str, data: dict, snapshot: bool) -> None:
        state = self._books.setdefault(market, {"bids": {}, "asks": {}})
        if snapshot:
            state["bids"].clear(); state["asks"].clear()
        self._apply_levels(state["bids"], data.get("bids"))
        self._apply_levels(state["asks"], data.get("asks"))

    def _best(self, market: str) -> tuple[Decimal | None, Decimal | None]:
        state = self._books.get(market)
        if not state:
            return None, None
        bid = max(state["bids"]) if state["bids"] else None
        ask = min(state["asks"]) if state["asks"] else None
        return bid, ask

    async def run(
        self,
        pair_to_market: dict[str, str] | list[str],
        on_tick: Callable[[Tick], Awaitable[None]],
    ) -> None:
        import socketio

        mapping = dict(pair_to_market) if isinstance(pair_to_market, dict) else {pair: pair for pair in pair_to_market}
        aliases: dict[str, str] = {}
        for pair, market in mapping.items():
            aliases[pair] = market
            aliases[pair.replace("G-", "").replace("B-", "")] = market
            aliases[market] = market

        def resolve(data: dict) -> str | None:
            raw_symbol = str(data.get("s") or "")
            normalized = raw_symbol.replace("G-", "").replace("B-", "")
            if aliases.get(raw_symbol) or aliases.get(normalized):
                return aliases.get(raw_symbol) or aliases.get(normalized)
            # Some depth events provide only the REST market name; match it explicitly.
            for market in mapping.values():
                if raw_symbol == market:
                    return market
            return None

        sio = socketio.AsyncClient(reconnection=True, logger=False, engineio_logger=False)
        self._sio = sio

        @sio.event
        async def connect():
            for pair in mapping:
                await sio.emit("join", {"channelName": self.trade_channel(pair)})
                await sio.emit("join", {"channelName": self.orderbook_channel(pair)})
            if self.api_key and self.api_secret:
                body = {"channel": "coindcx"}
                payload = json.dumps(body, separators=(",", ":"))
                signature = hmac.new(self.api_secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
                await sio.emit("join", {"channelName": "coindcx", "authSignature": signature, "apiKey": self.api_key})

        @sio.on("depth-snapshot")
        async def depth_snapshot(response):
            data = response.get("data", response)
            market = resolve(data)
            if market:
                self._update_book(market, data, snapshot=True)

        @sio.on("depth-update")
        async def depth_update(response):
            data = response.get("data", response)
            market = resolve(data)
            if market:
                # CoinDCX documents these as order-book updates; maintaining levels makes this
                # compatible with both incremental and snapshot-like payloads.
                self._update_book(market, data, snapshot=False)

        @sio.on("new-trade")
        async def new_trade(response):
            data = response.get("data", response)
            market = resolve(data)
            if not market or data.get("p") is None:
                return
            millis = int(data.get("T") or 0)
            ts = datetime.fromtimestamp(millis / 1000, tz=timezone.utc) if millis else datetime.now(timezone.utc)
            bid, ask = self._best(market)
            await on_tick(
                Tick(
                    venue=Venue.COINDCX,
                    instrument_id=market,
                    price=Decimal(str(data["p"])),
                    quantity=Decimal(str(data.get("q", 0))),
                    bid=bid,
                    ask=ask,
                    exchange_ts=ts,
                    raw=data,
                )
            )

        await sio.connect(self.ENDPOINT, transports=["websocket"])
        await sio.wait()

    async def stop(self) -> None:
        if self._sio is not None:
            await self._sio.disconnect()
