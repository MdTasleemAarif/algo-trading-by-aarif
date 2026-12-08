from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import hmac
import json
import time
from typing import Any

import httpx

from app.adapters.base import TradingVenueAdapter
from app.domain.market import Candle, Instrument
from app.domain.types import OrderPlan, OrderResult, OrderStatus, OrderType, Side, Venue


class CoinDCXAdapter(TradingVenueAdapter):
    """CoinDCX Spot REST adapter using the documented HMAC-SHA256 signing scheme."""

    venue = Venue.COINDCX
    BASE_URL = "https://api.coindcx.com"

    def __init__(self, api_key: str, api_secret: str, timeout: float = 10.0) -> None:
        self.api_key = api_key
        self.api_secret = api_secret
        self.client = httpx.AsyncClient(timeout=timeout)

    async def close(self) -> None:
        await self.client.aclose()

    def _signed(self, body: dict[str, Any]) -> tuple[bytes, dict[str, str]]:
        payload = json.dumps(body, separators=(",", ":"), sort_keys=False).encode()
        signature = hmac.new(self.api_secret.encode(), payload, hashlib.sha256).hexdigest()
        return payload, {"Content-Type": "application/json", "X-AUTH-APIKEY": self.api_key, "X-AUTH-SIGNATURE": signature}

    async def _post_signed(self, path: str, body: dict[str, Any]) -> httpx.Response:
        payload, headers = self._signed(body)
        return await self.client.post(f"{self.BASE_URL}{path}", content=payload, headers=headers)

    async def health(self) -> dict[str, Any]:
        try:
            response = await self.client.get(f"{self.BASE_URL}/exchange/ticker")
            return {"venue": self.venue.value, "healthy": response.is_success, "public_api": response.is_success, "credentials_configured": bool(self.api_key and self.api_secret), "status_code": response.status_code}
        except Exception as exc:
            return {"venue": self.venue.value, "healthy": False, "reason": type(exc).__name__}

    async def balances(self) -> dict[str, Decimal]:
        body = {"timestamp": int(round(time.time() * 1000))}
        response = await self._post_signed("/exchange/v1/users/balances", body)
        response.raise_for_status()
        balances: dict[str, Decimal] = {}
        for item in response.json(parse_float=Decimal):
            currency = item.get("currency") or item.get("currency_short_name")
            if currency:
                balances[str(currency)] = Decimal(str(item.get("balance", 0)))
        return balances

    async def place_order(self, plan: OrderPlan) -> OrderResult:
        self.require_mutation_authority("place", plan.client_order_id)
        body: dict[str, Any] = {
            "side": "buy" if plan.side == Side.BUY else "sell",
            "order_type": "limit_order" if plan.order_type == OrderType.LIMIT else "market_order",
            "market": plan.instrument_id,
            "total_quantity": float(plan.quantity),
            "timestamp": int(round(time.time() * 1000)),
            "client_order_id": plan.client_order_id,
        }
        if plan.order_type == OrderType.LIMIT:
            body["price_per_unit"] = float(plan.price or Decimal("0"))
        response = await self._post_signed("/exchange/v1/orders/create", body)
        raw = response.json(parse_float=Decimal)
        if not response.is_success:
            return OrderResult(plan.internal_order_id, plan.client_order_id, None, OrderStatus.REJECTED, raw)
        if isinstance(raw, dict) and isinstance(raw.get("orders"), list):
            order = raw["orders"][0]
        elif isinstance(raw, list):
            order = raw[0]
        else:
            order = raw
        venue_order_id = str(order.get("id")) if isinstance(order, dict) and order.get("id") is not None else None
        status_raw = str(order.get("status", "open")) if isinstance(order, dict) else "open"
        mapped = {"filled": OrderStatus.FILLED, "rejected": OrderStatus.REJECTED, "cancelled": OrderStatus.CANCELLED, "partially_filled": OrderStatus.PARTIALLY_FILLED}
        return OrderResult(plan.internal_order_id, plan.client_order_id, venue_order_id, mapped.get(status_raw, OrderStatus.SUBMITTED), raw if isinstance(raw, dict) else {"orders": raw})

    async def cancel_order(self, venue_order_id: str, client_order_id: str | None = None) -> dict[str, Any]:
        self.require_mutation_authority("cancel", client_order_id or venue_order_id)
        body: dict[str, Any] = {"timestamp": int(round(time.time() * 1000))}
        if client_order_id: body["client_order_id"] = client_order_id
        else: body["id"] = int(venue_order_id) if str(venue_order_id).isdigit() else venue_order_id
        response = await self._post_signed("/exchange/v1/orders/cancel", body)
        response.raise_for_status()
        return response.json(parse_float=Decimal)

    async def get_order(self, venue_order_id: str | None = None, client_order_id: str | None = None) -> dict[str, Any]:
        body: dict[str, Any] = {"timestamp": int(round(time.time() * 1000))}
        if client_order_id: body["client_order_id"] = client_order_id
        elif venue_order_id: body["id"] = int(venue_order_id) if str(venue_order_id).isdigit() else venue_order_id
        else: return {"status": "unknown", "reason": "order_identifier_required"}
        response = await self._post_signed("/exchange/v1/orders/status", body)
        response.raise_for_status()
        return response.json(parse_float=Decimal)

    async def active_orders(self, market: str, side: str | None = None) -> list[dict[str, Any]]:
        body: dict[str, Any] = {"market": market, "timestamp": int(round(time.time() * 1000))}
        if side: body["side"] = side
        response = await self._post_signed("/exchange/v1/orders/active_orders", body)
        response.raise_for_status()
        payload = response.json(parse_float=Decimal)
        return payload if isinstance(payload, list) else payload.get("orders", [])

    async def market_tickers(self) -> list[dict[str, Any]]:
        response = await self.client.get(f"{self.BASE_URL}/exchange/ticker")
        response.raise_for_status()
        payload = response.json(parse_float=Decimal)
        return payload if isinstance(payload, list) else []

    async def public_orderbook(self, pair: str) -> dict[str, Any]:
        response=await self.client.get(f"{self.BASE_URL}/market_data/orderbook",params={"pair":pair})
        response.raise_for_status()
        return response.json(parse_float=Decimal)

    async def list_instruments(self) -> list[Instrument]:
        response = await self.client.get(f"{self.BASE_URL}/exchange/v1/markets_details")
        response.raise_for_status()
        result: list[Instrument] = []
        for item in response.json(parse_float=Decimal):
            if not item.get("coindcx_name"):
                continue
            target_precision = int(item.get("target_currency_precision", 8) or 8)
            precision_qty = Decimal("1").scaleb(-target_precision)
            min_qty = max(Decimal(str(item.get("min_quantity", 0) or 0)), precision_qty)
            order_types = item.get("order_types") or []
            active = bool(item.get("status") not in {"inactive", "disabled"})
            result.append(Instrument(
                venue=Venue.COINDCX,
                instrument_id=str(item["coindcx_name"]),
                symbol=str(item["coindcx_name"]),
                base_asset=item.get("target_currency_short_name"),
                quote_asset=item.get("base_currency_short_name"),
                qty_step=precision_qty,
                min_qty=min_qty,
                active=active,
                metadata={**item, "order_types": order_types},
            ))
        return result

    async def historical_candles(self, instrument_id: str, timeframe: str, **kwargs: Any) -> list[Candle]:
        interval_map = {"1m": "1m", "15m": "15m", "1h": "1h", "1d": "1d"}
        if timeframe not in interval_map:
            raise ValueError("CoinDCX public spot candles support 1m, 15m, 1h, 1d")
        pair = kwargs.get("pair") or instrument_id
        params: dict[str, Any] = {"pair": pair, "interval": interval_map[timeframe], "limit": min(int(kwargs.get("limit", 1000)), 1000)}
        if kwargs.get("start_time") is not None: params["startTime"] = int(kwargs["start_time"])
        if kwargs.get("end_time") is not None: params["endTime"] = int(kwargs["end_time"])
        response = await self.client.get(f"{self.BASE_URL}/market_data/candles", params=params)
        response.raise_for_status()
        result = []
        for row in response.json(parse_float=Decimal):
            result.append(Candle(Venue.COINDCX, instrument_id, timeframe, datetime.fromtimestamp(int(row["time"]) / 1000, tz=timezone.utc), Decimal(str(row["open"])), Decimal(str(row["high"])), Decimal(str(row["low"])), Decimal(str(row["close"])), Decimal(str(row.get("volume", 0)))))
        return sorted(result, key=lambda c: c.ts)
