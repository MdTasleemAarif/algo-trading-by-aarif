from __future__ import annotations

import hashlib
import hmac
import json
import time
from datetime import datetime, timezone
from decimal import Decimal
from typing import Protocol
from zoneinfo import ZoneInfo

from app.platform.contracts import TradingError, aware, money
from app.platform.store import canonical, now


TERMINAL = {"FILLED", "CANCELLED", "REJECTED", "EXPIRED"}


def exact_json(value) -> bytes:
    """Encode Decimal as a JSON number without an intermediate binary float."""
    def encode(item):
        if isinstance(item, Decimal):
            money(item)
            return format(item, "f")
        if isinstance(item, dict):
            return "{" + ",".join(json.dumps(str(k)) + ":" + encode(v) for k, v in item.items()) + "}"
        if isinstance(item, (list, tuple)):
            return "[" + ",".join(encode(v) for v in item) + "]"
        return json.dumps(item, allow_nan=False, separators=(",", ":"))
    return encode(value).encode()


def timestamp(value) -> str:
    if isinstance(value, (int, float)) or str(value).isdigit():
        seconds = float(value)
        return datetime.fromtimestamp(seconds / 1000 if seconds > 10**11 else seconds, timezone.utc).isoformat()
    try:
        return aware(value).isoformat()
    except TradingError:
        try:
            parsed = datetime.strptime(str(value), "%d-%b-%Y %H:%M:%S").replace(tzinfo=ZoneInfo("Asia/Kolkata"))
            return parsed.astimezone(timezone.utc).isoformat()
        except ValueError as exc:
            raise TradingError("UNRECOGNISED_BROKER_TIMESTAMP") from exc


def normalise_order(raw: dict, fallback: dict | None = None) -> dict:
    fallback = fallback or {}
    payload = raw.get("data", raw)
    if isinstance(payload, list):
        if not payload:
            raise TradingError("ORDER_NOT_FOUND")
        payload = payload[-1]
    if not isinstance(payload, dict):
        raise TradingError("INVALID_BROKER_ORDER")
    status = str(payload.get("status", "unknown")).lower().replace(" ", "_")
    statuses = {"complete":"FILLED", "filled":"FILLED", "open":"ACKNOWLEDGED", "init":"ACKNOWLEDGED", "pending":"ACKNOWLEDGED", "trigger_pending":"ACKNOWLEDGED", "partially_filled":"PARTIALLY_FILLED", "cancelled":"CANCELLED", "partially_cancelled":"CANCELLED", "canceled":"CANCELLED", "rejected":"REJECTED", "expired":"EXPIRED"}
    filled = payload.get("filled_quantity", payload.get("filled_qty"))
    if filled is None and payload.get("remaining_quantity") is not None:
        filled = money(payload["total_quantity"]) - money(payload["remaining_quantity"])
    # Missing actual fill quantity remains unknown; do not substitute the order size.
    return {"id":str(payload.get("order_id") or payload.get("id") or fallback.get("venue_order_id") or ""), "client_order_id":str(payload.get("client_order_id") or payload.get("tag") or fallback.get("client_order_id") or ""), "status":statuses.get(status, "UNKNOWN"), "filled_quantity":str(money(filled)) if filled is not None else None, "quantity":str(payload.get("quantity", payload.get("total_quantity", fallback.get("quantity", "0")))), "raw_hash":hashlib.sha256(canonical(raw).encode()).hexdigest()}


class BrokerPort(Protocol):
    venue: str
    async def submit(self, spec: dict) -> dict: ...
    async def cancel(self, order: dict) -> None: ...
    async def order(self, order: dict) -> dict: ...
    async def fills(self, order: dict) -> list[dict]: ...
    async def snapshot(self, instruments: list[dict]) -> dict: ...
    async def close(self) -> None: ...


class VenueBrokerPort:
    """Canonical spot/equity transport. Never calls a derivatives endpoint.

    Mutation permission is supplied by the isolated supervisor for one durable
    operation. Merely constructing a read-only adapter does not grant it.
    """
    def __init__(self, adapter, store, authorize=None):
        self.adapter, self.store = adapter, store
        self.venue = adapter.venue.value
        self.authorize = authorize or (lambda operation, identifier: False)

    async def close(self):
        await self.adapter.close()

    async def _coin(self, path: str, body: dict):
        content = exact_json({**body, "timestamp":int(time.time()*1000)})
        signature = hmac.new(self.adapter.api_secret.encode(), content, hashlib.sha256).hexdigest()
        response = await self.adapter.client.post(self.adapter.BASE_URL + path, content=content, headers={"Content-Type":"application/json","X-AUTH-APIKEY":self.adapter.api_key,"X-AUTH-SIGNATURE":signature})
        response.raise_for_status()
        return response.json(parse_float=Decimal)

    async def submit(self, spec: dict) -> dict:
        if not self.authorize("place", spec["client_order_id"]):
            raise TradingError("LIVE_MUTATION_NOT_AUTHORISED")
        qty, price = money(spec["quantity"], True), money(spec["price"], True)
        if spec["side"] not in {"BUY","SELL"} or spec["kind"] not in {"LIMIT","STOP_LIMIT"}:
            raise TradingError("UNSUPPORTED_ORDER_KIND")
        if self.venue == "UPSTOX":
            if qty != qty.to_integral_value():
                raise TradingError("EQUITY_INTEGER_QUANTITY_REQUIRED")
            if not getattr(self.adapter, "algo_name", ""):
                raise TradingError("UPSTOX_ALGO_NAME_REQUIRED")
            body = {"quantity":int(qty),"product":"I","validity":"DAY","price":price,"tag":spec["client_order_id"],"instrument_token":spec["instrument_id"],"order_type":"SL" if spec["kind"] == "STOP_LIMIT" else "LIMIT","transaction_type":spec["side"],"disclosed_quantity":0,"trigger_price":money(spec["trigger_price"], True) if spec["kind"] == "STOP_LIMIT" else 0,"is_amo":False,"slice":False,"market_protection":0}
            response = await self.adapter.client.post(self.adapter.HFT_BASE_URL + "/v3/order/place", headers=self.adapter._headers(), content=exact_json(body))
            response.raise_for_status()
            payload = response.json(parse_float=Decimal)
            ids = payload.get("data", {}).get("order_ids", [])
            if len(ids) != 1:
                raise TradingError("AMBIGUOUS_ORDER_ACKNOWLEDGEMENT")
            return {"id":str(ids[0]),"client_order_id":spec["client_order_id"],"status":"ACKNOWLEDGED","filled_quantity":"0"}
        capability = self.store.read("broker_capabilities", "COINDCX", {})
        body = {"side":spec["side"].lower(),"market":spec["instrument_id"],"total_quantity":qty,"price_per_unit":price,"order_type":"limit_order","client_order_id":spec["client_order_id"]}
        if spec["kind"] == "STOP_LIMIT":
            if not capability.get("native_stop_verified") or capability.get("spot_stop_order_type") != "stop_limit" or capability.get("spot_trigger_field") != "stop_price":
                raise TradingError("SPOT_NATIVE_STOP_CAPABILITY_UNVERIFIED")
            body.update(order_type="stop_limit",stop_price=money(spec["trigger_price"],True))
        payload = await self._coin("/exchange/v1/orders/create",body)
        item = payload.get("orders",[payload])[0] if isinstance(payload,dict) else payload[0]
        if not item.get("id"):
            raise TradingError("AMBIGUOUS_ORDER_ACKNOWLEDGEMENT")
        return normalise_order(item,spec)

    async def order(self, order: dict) -> dict:
        remote_id = order.get("venue_order_id")
        client_id = order["client_order_id"]
        if self.venue == "UPSTOX":
            if not remote_id:
                rows = await self.adapter.get_orders()
                rows = [r for r in rows if r.get("tag") == client_id]
                if len(rows) != 1:
                    raise TradingError("ORDER_STILL_UNCERTAIN")
                return normalise_order(rows[0],order)
            return normalise_order(await self.adapter.get_order(remote_id),order)
        return normalise_order(await self.adapter.get_order(remote_id, client_id),order)

    async def cancel(self, order: dict) -> None:
        if not self.authorize("cancel", order["client_order_id"]):
            raise TradingError("LIVE_MUTATION_NOT_AUTHORISED")
        if not order.get("venue_order_id"):
            raise TradingError("CANCEL_REQUIRES_KNOWN_ORDER")
        self.adapter.mutation_authorizer = lambda op, identifier: op == "cancel" and self.authorize("cancel", order["client_order_id"])
        await self.adapter.cancel_order(order["venue_order_id"],order["client_order_id"])

    async def fills(self, order: dict) -> list[dict]:
        if not order.get("venue_order_id"):
            return []
        if self.venue == "UPSTOX":
            response = await self.adapter.client.get(self.adapter.BASE_URL+"/v2/order/trades",headers=self.adapter._headers(),params={"order_id":order["venue_order_id"]})
            response.raise_for_status()
            rows = response.json(parse_float=Decimal).get("data",[])
        else:
            rows=[]
            cursor = None
            for page in range(100):
                # Trade history is account/symbol scoped; order_id and page are
                # NOT documented filters. Traverse the documented ID cursor.
                body = {"symbol":order["instrument_id"],"limit":500,"sort":"asc","from_timestamp":int(aware(order["ts"]).timestamp()*1000)-60000}
                if cursor is not None:
                    body["from_id"] = cursor
                payload = await self._coin("/exchange/v1/orders/trade_history",body)
                batch = payload if isinstance(payload,list) else payload.get("trades",[])
                rows.extend(batch)
                if len(batch)<500:
                    break
                next_cursor = batch[-1].get("id")
                if next_cursor is None or next_cursor == cursor:
                    raise TradingError("TRADE_HISTORY_CURSOR_STALLED")
                cursor = next_cursor
            else:
                raise TradingError("TRADE_HISTORY_PAGINATION_LIMIT")
        result=[]
        for row in rows:
            rid=str(row.get("order_id") or row.get("o") or "")
            if rid != str(order["venue_order_id"]):
                continue
            trade_id=row.get("trade_id") or row.get("id")
            if trade_id is None:
                raise TradingError("ACTUAL_EXECUTION_ID_REQUIRED")
            quantity=row.get("quantity",row.get("total_quantity"))
            price=row.get("price",row.get("average_price",row.get("price_per_unit")))
            if quantity is None or price is None:
                raise TradingError("ACTUAL_FILL_PRICE_AND_QUANTITY_REQUIRED")
            fee=row.get("fee_amount")
            fee_asset=row.get("fee_currency") or row.get("fee_currency_short_name")
            # Fees without a documented currency cannot be booked as a known INR fee.
            known_fee=fee is not None and (fee_asset is not None or self.venue == "UPSTOX")
            result.append({"id":f'{self.venue}:{trade_id}',"venue":self.venue,"order_id":order["id"],"venue_order_id":rid,"instrument_id":order["instrument_id"],"side":order["side"],"quantity":str(money(quantity,True)),"price":str(money(price,True)),"fee_amount":str(money(fee)) if known_fee else None,"fee_asset":fee_asset or "INR" if known_fee else None,"tds_amount":str(money(row["tds_amount"])) if row.get("tds_amount") is not None else None,"ts":timestamp(row.get("exchange_timestamp") or row.get("timestamp") or row.get("created_at")),"source":"AUTHENTICATED_BROKER_TRADE"})
        return result

    async def snapshot(self, instruments: list[dict]) -> dict:
        if self.venue == "UPSTOX":
            response=await self.adapter.client.get(self.adapter.BASE_URL+"/v3/user/get-funds-and-margin",headers={**self.adapter._headers(),"Api-Version":"3.0"})
            response.raise_for_status()
            funds=response.json(parse_float=Decimal).get("data",{}).get("available_to_trade",{}).get("cash_available_to_trade",{})
            if "total" not in funds:
                raise TradingError("UNBORROWED_CASH_FIELD_NOT_VERIFIED")
            cash=max(Decimal("0"),money(funds["total"]))
            positions=await self.adapter.get_positions()
            holdings={}
            for position in positions:
                if position.get("product") == "I":
                    key=str(position.get("instrument_token") or "")
                    holdings[key]=str(money(position.get("quantity",0)))
            orders=await self.adapter.get_orders()
            balances={"INR":{"free":str(cash),"total":str(cash),"locked":"0"}}
        else:
            rows=await self._coin("/exchange/v1/users/balances",{})
            balances={}
            for row in rows:
                asset=str(row.get("currency") or row.get("currency_short_name"))
                free,locked=money(row.get("balance",0)),money(row.get("locked_balance",0))
                balances[asset]={"free":str(free),"locked":str(locked),"total":str(free+locked)}
            holdings={i["instrument_id"]:balances.get(i.get("base_asset"),{}).get("total","0") for i in instruments}
            orders=[]
            for instrument in instruments:
                for page in range(1,101):
                    payload=await self._coin("/exchange/v1/orders/active_orders",{"market":instrument["instrument_id"],"page":page,"size":200})
                    batch=payload if isinstance(payload,list) else payload.get("orders",[])
                    orders.extend(batch)
                    if len(batch)<200:
                        break
                else:
                    raise TradingError("ACTIVE_ORDER_PAGINATION_LIMIT")
        return {"id":hashlib.sha256((self.venue+now()).encode()).hexdigest(),"venue":self.venue,"source":"AUTHENTICATED_BROKER_SNAPSHOT","balances":balances,"holdings":holdings,"orders":orders,"checked_at":now()}
