from __future__ import annotations

import asyncio
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import quote

import httpx

from app.adapters.base import TradingVenueAdapter
from app.domain.market import Candle, Instrument
from app.domain.types import OrderPlan, OrderResult, OrderStatus, OrderType, Side, Venue


class UpstoxAdapter(TradingVenueAdapter):
    """Upstox REST adapter. Live streaming is implemented in streams/upstox_stream.py."""

    venue = Venue.UPSTOX
    BASE_URL = "https://api.upstox.com"
    HFT_BASE_URL = "https://api-hft.upstox.com"

    def __init__(self, access_token: str, algo_name: str = "", timeout: float = 10.0, *, market_data_only: bool = False, token_provider=None) -> None:
        self.access_token = access_token
        self.algo_name = algo_name
        self.market_data_only = market_data_only
        self.token_provider = token_provider
        self.client = httpx.AsyncClient(timeout=timeout)

    def _headers(self, token=None) -> dict[str, str]:
        headers = {"Accept": "application/json", "Content-Type": "application/json", "Authorization": f"Bearer {self.access_token if token is None else token}"}
        if self.algo_name:
            headers["X-Algo-Name"] = self.algo_name
        return headers

    async def _request_headers(self):
        token=await asyncio.to_thread(self.token_provider) if self.token_provider else self.access_token
        if not token:raise PermissionError('UPSTOX_AUTH_REQUIRED')
        return self._headers(token)

    async def close(self) -> None:
        await self.client.aclose()

    async def health(self) -> dict[str, Any]:
        if not self.access_token and not self.token_provider:
            return {"venue": self.venue.value, "healthy": False, "reason": "missing_access_token"}
        try:
            if self.market_data_only:
                # Analytics tokens do not need account/profile access to read data.
                quotes = await self.full_quotes(["NSE_EQ|INE002A01018"])
                valid = any(Decimal(str(q.get("last_price",0))) > 0 for q in quotes.values())
                return {"venue": self.venue.value, "healthy": valid, "status_code": 200,
                        "verified_endpoint":"MARKET_QUOTES", "account_auth_verified":False}
            response = await self.client.get(f"{self.BASE_URL}/v2/user/profile", headers=await self._request_headers())
            return {"venue": self.venue.value, "healthy": response.is_success, "status_code": response.status_code}
        except Exception as exc:
            return {"venue": self.venue.value, "healthy": False, "reason": type(exc).__name__}

    async def balances(self) -> dict[str, Decimal]:
        response = await self.client.get(f"{self.BASE_URL}/v2/user/get-funds-and-margin", headers=await self._request_headers())
        response.raise_for_status()
        data = response.json(parse_float=Decimal).get("data", {})
        equity = data.get("equity", {})
        available = equity.get("available_margin", 0)
        return {"INR": Decimal(str(available))}

    async def static_ips(self) -> dict[str, Any]:
        """Read the user-level registered IPs without changing account state."""
        response = await self.client.get(f"{self.BASE_URL}/v2/user/ip", headers=await self._request_headers())
        response.raise_for_status()
        payload = response.json()
        data = payload.get("data", {}) if isinstance(payload, dict) else {}
        return {
            "primary_ip": data.get("primary_ip"),
            "secondary_ip": data.get("secondary_ip"),
            "primary_ip_updated_at": data.get("primary_ip_updated_at"),
            "secondary_ip_updated_at": data.get("secondary_ip_updated_at"),
        }

    async def place_order(self, plan: OrderPlan) -> OrderResult:
        if self.market_data_only:
            raise PermissionError("MARKET_DATA_CREDENTIAL_CANNOT_TRADE")
        self.require_mutation_authority("place", plan.client_order_id)
        if not self.algo_name:
            raise PermissionError("UPSTOX_ALGO_NAME_REQUIRED")
        payload = {
            "quantity": int(plan.quantity),
            "product": "I",
            "validity": "DAY",
            "price": float(plan.price or Decimal("0")),
            "tag": plan.client_order_id[:40],
            "instrument_token": plan.instrument_id,
            "order_type": "LIMIT" if plan.order_type == OrderType.LIMIT else "MARKET",
            "transaction_type": "BUY" if plan.side == Side.BUY else "SELL",
            "disclosed_quantity": 0,
            "trigger_price": 0,
            "is_amo": False,
            "slice": False,
            "market_protection": -1 if plan.order_type == OrderType.MARKET else 0,
        }
        response = await self.client.post(f"{self.HFT_BASE_URL}/v3/order/place", headers=await self._request_headers(), json=payload)
        raw = response.json(parse_float=Decimal)
        if not response.is_success:
            return OrderResult(plan.internal_order_id, plan.client_order_id, None, OrderStatus.REJECTED, raw)
        data = raw.get("data", {})
        order_ids = data.get("order_ids") or []
        venue_order_id = str(order_ids[0]) if order_ids else (str(data.get("order_id")) if data.get("order_id") else None)
        return OrderResult(plan.internal_order_id, plan.client_order_id, venue_order_id, OrderStatus.SUBMITTED, raw)

    async def cancel_order(self, venue_order_id: str, client_order_id: str | None = None) -> dict[str, Any]:
        if self.market_data_only:
            raise PermissionError("MARKET_DATA_CREDENTIAL_CANNOT_TRADE")
        self.require_mutation_authority("cancel", client_order_id or venue_order_id)
        if not self.algo_name:
            raise PermissionError("UPSTOX_ALGO_NAME_REQUIRED")
        response = await self.client.delete(f"{self.HFT_BASE_URL}/v3/order/cancel", headers=await self._request_headers(), params={"order_id": venue_order_id})
        response.raise_for_status()
        return response.json(parse_float=Decimal)

    async def get_order(self, venue_order_id: str | None = None, client_order_id: str | None = None) -> dict[str, Any]:
        params: dict[str, str] = {}
        if venue_order_id:
            params["order_id"] = venue_order_id
        if client_order_id:
            params["tag"] = client_order_id[:40]
        if not params:
            return {"status": "unknown", "reason": "order_identifier_required"}
        response = await self.client.get(f"{self.BASE_URL}/v2/order/history", headers=await self._request_headers(), params=params)
        response.raise_for_status()
        return response.json(parse_float=Decimal)

    async def get_orders(self) -> list[dict[str, Any]]:
        response = await self.client.get(f"{self.BASE_URL}/v2/order/retrieve-all", headers=await self._request_headers())
        response.raise_for_status()
        payload = response.json(parse_float=Decimal)
        return payload.get("data", payload) if isinstance(payload, dict) else payload

    async def get_positions(self) -> list[dict[str, Any]]:
        response = await self.client.get(f"{self.BASE_URL}/v2/portfolio/short-term-positions", headers=await self._request_headers())
        response.raise_for_status()
        payload = response.json(parse_float=Decimal)
        return payload.get("data", []) if isinstance(payload, dict) else payload

    async def get_market_status(self) -> dict[str, Any]:
        response = await self.client.get(f"{self.BASE_URL}/v2/market/status/NSE", headers=await self._request_headers())
        response.raise_for_status()
        payload = response.json(parse_float=Decimal)
        return payload.get("data", payload) if isinstance(payload, dict) else {"status": "UNKNOWN"}

    async def full_quotes(self, instrument_ids: list[str]) -> dict[str, Any]:
        if not instrument_ids:
            return {}
        if len(instrument_ids) > 500:
            raise ValueError("Upstox full quote supports at most 500 instruments per request")
        response = await self.client.get(
            f"{self.BASE_URL}/v3/market-quote/quotes",
            headers=await self._request_headers(),
            params={"instrument_key": ",".join(instrument_ids)},
        )
        response.raise_for_status()
        payload = response.json(parse_float=Decimal)
        return payload.get("data", {}) if isinstance(payload, dict) else {}

    async def list_instruments(self) -> list[Instrument]:
        # Official NSE BOD instrument file; refreshed by Upstox around the start of the trading day.
        url = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
        response = await self.client.get(url, headers={"Accept": "application/json"})
        response.raise_for_status()
        try:
            data = response.json(parse_float=Decimal)  # normally transparently decompressed by httpx
        except Exception:
            import gzip, json
            data = json.loads(gzip.decompress(response.content).decode("utf-8"))
        result: list[Instrument] = []
        for item in data:
            if item.get("segment") != "NSE_EQ" or item.get("instrument_type") != "EQ":
                continue
            if item.get("security_type") not in {None, "NORMAL"}:
                continue
            result.append(Instrument(
                venue=Venue.UPSTOX,
                instrument_id=str(item["instrument_key"]),
                symbol=str(item.get("trading_symbol") or item["instrument_key"]),
                # The JSON BOD master publishes NSE tick sizes in paise.
                tick_size=Decimal(str(item["tick_size"])) / 100 if item.get("tick_size") is not None else None,
                qty_step=Decimal("1"),
                min_qty=Decimal("1"),
                active=True,
                metadata=item,
            ))
        return result

    async def search_instruments(self, query: str, records: int = 30) -> list[Instrument]:
        response = await self.client.get(
            f"{self.BASE_URL}/v2/instruments/search",
            headers=await self._request_headers(),
            params={"query": query, "exchanges": "NSE", "segments": "EQ", "records": min(records, 30)},
        )
        response.raise_for_status()
        payload = response.json(parse_float=Decimal)
        data = payload.get("data", payload) if isinstance(payload, dict) else payload
        result: list[Instrument] = []
        for item in data or []:
            if item.get("segment") != "NSE_EQ" or item.get("instrument_type") != "EQ":
                continue
            result.append(Instrument(
                venue=Venue.UPSTOX,
                instrument_id=str(item["instrument_key"]),
                symbol=str(item.get("trading_symbol") or item.get("short_name") or item["instrument_key"]),
                tick_size=Decimal(str(item.get("tick_size", 0))) if item.get("tick_size") is not None else None,
                qty_step=Decimal("1"),
                min_qty=Decimal("1"),
                active=True,
                metadata=item,
            ))
        return result

    async def historical_candles(
        self,
        instrument_id: str,
        timeframe: str,
        from_date: date | str,
        to_date: date | str,
        **_: Any,
    ) -> list[Candle]:
        mapping = {
            "1m": ("minutes", "1"), "3m": ("minutes", "3"), "5m": ("minutes", "5"), "10m": ("minutes", "10"),
            "15m": ("minutes", "15"), "30m": ("minutes", "30"), "1h": ("hours", "1"), "2h": ("hours", "2"),
            "4h": ("hours", "4"), "1d": ("days", "1"),
        }
        if timeframe not in mapping:
            raise ValueError(f"unsupported Upstox timeframe: {timeframe}")
        unit, interval = mapping[timeframe]
        fd = from_date.isoformat() if isinstance(from_date, date) else str(from_date)
        td = to_date.isoformat() if isinstance(to_date, date) else str(to_date)
        key = quote(instrument_id, safe="")
        url = f"{self.BASE_URL}/v3/historical-candle/{key}/{unit}/{interval}/{td}/{fd}"
        response = await self.client.get(url, headers=await self._request_headers())
        response.raise_for_status()
        return self._candles(response, instrument_id, timeframe)

    async def intraday_candles(self, instrument_id: str, timeframe: str) -> list[Candle]:
        mapping = {"1m":("minutes","1"), "3m":("minutes","3"), "5m":("minutes","5"), "10m":("minutes","10"),
                   "15m":("minutes","15"), "30m":("minutes","30"), "1h":("hours","1"), "2h":("hours","2"),
                   "4h":("hours","4"), "1d":("days","1")}
        if timeframe not in mapping:
            raise ValueError(f"unsupported Upstox intraday timeframe: {timeframe}")
        unit, interval = mapping[timeframe]
        key = quote(instrument_id, safe="")
        response = await self.client.get(f"{self.BASE_URL}/v3/historical-candle/intraday/{key}/{unit}/{interval}", headers=await self._request_headers())
        response.raise_for_status()
        return self._candles(response, instrument_id, timeframe)

    @staticmethod
    def _candles(response: httpx.Response, instrument_id: str, timeframe: str) -> list[Candle]:
        rows = response.json(parse_float=Decimal).get("data", {}).get("candles", [])
        result: list[Candle] = []
        for row in rows:
            result.append(Candle(Venue.UPSTOX, instrument_id, timeframe, datetime.fromisoformat(row[0]), Decimal(str(row[1])), Decimal(str(row[2])), Decimal(str(row[3])), Decimal(str(row[4])), Decimal(str(row[5]))))
        return sorted(result, key=lambda c: c.ts)
