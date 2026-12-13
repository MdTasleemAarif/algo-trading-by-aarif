from __future__ import annotations

import asyncio
import hashlib
import os
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

from app.adapters.coindcx import CoinDCXAdapter
from app.adapters.upstox import UpstoxAdapter
from app.domain.types import Venue
from app.platform.contracts import ACTIVE_ORDERS, TradingError, aware, money
from app.platform.engine import TradingPlatform
from app.platform.research import TIMEFRAMES, dataset, import_candles, model_predict
from app.platform.store import canonical, now


def token_expiry(generated_at: datetime | None = None) -> datetime:
    current = (generated_at or datetime.now(timezone.utc)).astimezone(ZoneInfo("Asia/Kolkata"))
    expiry = current.replace(hour=3, minute=30, second=0, microsecond=0)
    if current >= expiry:
        expiry += timedelta(days=1)
    return expiry.astimezone(timezone.utc)


class VenueService:
    def __init__(self, platform: TradingPlatform) -> None:
        self.platform = platform
        self.store = platform.store
        self._last_calls: dict[str, float] = {}
        self._rate_locks = {}
        self._rate_loop = None

    def adapter(self, venue: str):
        if venue == "UPSTOX":
            credential = self.upstox_credential()
            managed=credential.get('source') in {'SERVER_ENVIRONMENT','ENCRYPTED_AUTOMATIC_RENEWAL'}
            return UpstoxAdapter(credential["token"], os.getenv("UPSTOX_ALGO_NAME", ""),market_data_only=credential.get("credential_kind")=="ANALYTICS",
                                 token_provider=(lambda:self.upstox_trading_credential()['token']) if managed else None)
        if venue == "COINDCX":
            return CoinDCXAdapter(os.getenv("COINDCX_API_KEY", ""), os.getenv("COINDCX_API_SECRET", ""))
        raise TradingError("INVALID_VENUE")

    def upstox_credential(self):
        from app.platform.paper_credentials import upstox_credential
        paper=upstox_credential(self.platform)
        if paper and paper.get('credential_kind')=='ANALYTICS':return paper
        trading=self.upstox_trading_credential()
        return trading if trading['source']=='ENCRYPTED_AUTOMATIC_RENEWAL' else paper or trading

    def upstox_trading_credential(self):
        from app.platform.upstox_auth import managed_credential
        return managed_credential(self.platform) or {"token": os.getenv("UPSTOX_ACCESS_TOKEN", ""),
            "expires_at": os.getenv("UPSTOX_TOKEN_EXPIRES_AT", ""), "source": "SERVER_ENVIRONMENT","credential_kind":"DAILY"}

    async def throttle(self, venue: str) -> None:
        loop=asyncio.get_running_loop()
        if self._rate_loop is not loop:
            self._rate_loop=loop;self._rate_locks={};self._last_calls={}
        lock=self._rate_locks.setdefault(venue,asyncio.Lock())
        async with lock:
            delay = max(0, 0.35 - (time.monotonic() - self._last_calls.get(venue, 0)))
            if delay:
                await asyncio.sleep(delay)
            self._last_calls[venue] = time.monotonic()

    async def status(self, venue: str) -> dict:
        adapter = self.adapter(venue)
        try:
            await self.throttle(venue)
            health = await adapter.health()
            if venue == "UPSTOX":
                credential = self.upstox_credential()
                expiry = credential["expires_at"]
                configured_ip = os.getenv("UPSTOX_STATIC_IP", "").strip()
                health["auth_state"] = "AUTH_EXPIRED" if expiry and aware(expiry) <= datetime.now(timezone.utc) else "AUTH_REQUIRED" if not credential["token"] else "AUTH_REJECTED" if not health.get("healthy") else "AUTH_EXPIRY_UNVERIFIED" if not expiry else "AUTH_VALID"
                health["expires_at"] = expiry or None
                health["credential_source"] = credential["source"]
                health["credential_kind"] = credential.get("credential_kind","DAILY")
                health["renewal_policy"] = "ANNUAL" if health["credential_kind"]=="ANALYTICS" else "DAILY"
                health["static_ip_configured"] = bool(configured_ip)
                health["algo_name_configured"] = bool(os.getenv("UPSTOX_ALGO_NAME", "").strip())
                health["static_ip_registration_state"] = "UNVERIFIED"
                if health.get("healthy") and configured_ip and credential.get("credential_kind")!="ANALYTICS":
                    try:
                        registered = await adapter.static_ips()
                        allowed = {str(value).strip() for value in (registered.get("primary_ip"), registered.get("secondary_ip")) if value}
                        health["static_ip_registration_state"] = "MATCHED" if configured_ip in allowed else "MISMATCH"
                        health["static_ip_registered"] = configured_ip in allowed
                        health["static_ip_has_secondary"] = bool(registered.get("secondary_ip"))
                        health["static_ip_primary_updated_at"] = registered.get("primary_ip_updated_at")
                        health["static_ip_secondary_updated_at"] = registered.get("secondary_ip_updated_at")
                    except Exception as exc:
                        health["static_ip_registration_state"] = "CHECK_FAILED"
                        health["static_ip_check_error"] = getattr(exc, "code", type(exc).__name__)
            else:
                health["auth_state"] = "AUTH_REQUIRED" if not os.getenv("COINDCX_API_KEY") else "AUTH_NOT_YET_VERIFIED"
            health.update(checked_at=now(), venue=venue)
            with self.store.transaction() as tx:
                tx.put("venue_health", venue, health)
            return health
        finally:
            await adapter.close()

    async def sync(self, venue: str, actor: str) -> dict:
        adapter = self.adapter(venue)
        try:
            await self.throttle(venue)
            items = await adapter.list_instruments()
            count = 0
            for item in items:
                # The executable runtime is INR-denominated. Do not compare a
                # USDT quote balance to an INR risk budget without verified FX.
                if venue == "COINDCX" and item.quote_asset != "INR":
                    continue
                meta = item.metadata
                tick = item.tick_size or Decimal("1").scaleb(-int(meta.get("base_currency_precision", 2)))
                min_notional = item.min_notional or money(meta.get("min_notional", "1") or "1")
                if tick <= 0 or min_notional <= 0:
                    continue
                self.platform.add_instrument({"venue": venue, "instrument_id": item.instrument_id, "symbol": item.symbol, "tick_size": str(tick), "qty_step": str(item.qty_step or 1), "min_qty": str(item.min_qty or 1), "min_notional": str(min_notional), "active": item.active, "metadata": meta, "source": "VENUE_METADATA", "base_asset":item.base_asset, "quote_asset": "INR"}, actor)
                count += 1
            return {"synced": count, "venue": venue, "scope": "INR quoted; no automatic subscription or live activation"}
        finally:
            await adapter.close()

    async def backfill(self, venue: str, instrument: str, timeframe: str, actor: str, from_date: str | None = None, to_date: str | None = None, limit: int = 1000) -> dict:
        info = self.store.read("instruments", f"{venue}:{instrument}")
        if not info:
            raise TradingError("INSTRUMENT_NOT_ELIGIBLE")
        adapter = self.adapter(venue)
        try:
            await self.throttle(venue)
            if venue == "UPSTOX":
                if not from_date or not to_date:
                    raise TradingError("DATE_RANGE_REQUIRED")
                start, end = datetime.fromisoformat(from_date), datetime.fromisoformat(to_date)
                if end < start or (end - start).days > 30:
                    raise TradingError("MAX_30_DAYS_PER_HISTORY_REQUEST")
                today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
                cs = []
                if start.date() < today:
                    historical_end = min(end.date(), today - timedelta(days=1)).isoformat()
                    cs = await adapter.historical_candles(instrument, timeframe, from_date, historical_end)
                if start.date() <= today <= end.date():
                    await self.throttle(venue)
                    cs += await adapter.intraday_candles(instrument, timeframe)
            else:
                pair = info.get("metadata", {}).get("pair")
                if not pair:
                    raise TradingError("STREAM_PAIR_NOT_VERIFIED")
                cs = await adapter.historical_candles(instrument, timeframe, pair=pair, limit=max(40,min(1000,limit)))
            complete = [c for c in cs if c.ts + timedelta(seconds=TIMEFRAMES[c.timeframe]) <= datetime.now(timezone.utc)]
            rows = [{"venue": venue, "instrument_id": instrument, "timeframe": timeframe, "ts": c.ts.isoformat(), **{k: str(getattr(c, k)) for k in ("open", "high", "low", "close", "volume")}} for c in complete]
            if not rows:
                raise TradingError("NO_CLOSED_CANDLES_RETURNED")
            return await asyncio.to_thread(import_candles,self.store,rows,"VENUE_BACKFILL",actor)
        finally:
            await adapter.close()

    async def discover(self, venue: str, limit: int = 10) -> dict:
        """Coarse liquidity scan; executable spread/depth is checked later."""
        if not 1 <= limit <= 10:
            raise TradingError("WATCHLIST_LIMIT_EXCEEDED")
        adapter = self.adapter(venue)
        try:
            instruments = [i for i in self.store.list("instruments") if i["venue"] == venue and i.get("active") and i.get("source") == "VENUE_METADATA"]
            by_id = {i["instrument_id"]: i for i in instruments}
            ranked = []
            if venue == "COINDCX":
                await self.throttle(venue)
                for tick in await adapter.market_tickers():
                    instrument = str(tick.get("market") or "")
                    info = by_id.get(instrument)
                    if not info:
                        continue
                    price = money(tick.get("last_price", 0))
                    volume = money(tick.get("volume", 0))
                    if price <= 0 or volume <= 0 or price * money(info["min_qty"]) > 500:
                        continue
                    ranked.append({"venue":venue,"instrument_id":instrument,"turnover":str(price*volume),"last_price":str(price),"eligibility":"COARSE_ONLY; DEPTH_NOT_YET_VERIFIED","timeframe":"15m"})
            else:
                # Bound requests and scan size; never pretend an unlimited full
                # market subscription fits a tiny local deployment budget.
                instruments.sort(key=lambda i:i["instrument_id"])
                cursor=self.store.read("scanner_cursors",venue,{"offset":0})["offset"] % max(1,len(instruments))
                batch_size=min(len(instruments),500)
                scan=(instruments+instruments)[cursor:cursor+batch_size]
                for start in range(0, len(scan), 100):
                    await self.throttle(venue)
                    quotes = await adapter.full_quotes([i["instrument_id"] for i in scan[start:start+100]])
                    for q in quotes.values():
                        instrument = str(q.get("instrument_token") or "")
                        if instrument not in by_id:
                            continue
                        price, volume = money(q.get("last_price",0)), money(q.get("volume",0))
                        if price <= 0 or price > 500 or volume <= 0:
                            continue
                        ranked.append({"venue":venue,"instrument_id":instrument,"turnover":str(price*volume),"last_price":str(price),"eligibility":"COARSE_ONLY; DEPTH_NOT_YET_VERIFIED","timeframe":"15m"})
            selected = sorted(ranked,key=lambda x: money(x["turnover"]),reverse=True)[:limit]
            result = {"venue":venue,"selected":selected,"count_scanned":len(instruments) if venue == "COINDCX" else len(scan),"universe_size":len(instruments),"scan_policy":"rotating bounded REST snapshots","ts":now(),"limit":limit}
            with self.store.transaction() as tx:
                if venue == "UPSTOX":
                    tx.put("scanner_cursors",venue,{"offset":(cursor+batch_size) % max(1,len(instruments))})
                tx.put("universes",venue,result)
                tx.event("universe-scanner","UNIVERSE_RANKED",{"venue":venue,"selected_count":len(selected)})
            return result
        finally:
            await adapter.close()

    async def calendar(self, actor="automation"):
        day=datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
        old=self.store.read("market_sessions",day,{}) or self.store.read("market_closed_days",day,{})
        if old.get("checked_at") and (datetime.now(timezone.utc)-aware(old["checked_at"])).total_seconds()<1800:
            return old
        adapter=self.adapter("UPSTOX")
        try:
            await self.throttle("UPSTOX")
            response=await adapter.client.get(adapter.BASE_URL+"/v2/market/timings/"+day,headers=adapter._headers())
            response.raise_for_status()
            rows=[r for r in response.json().get("data",[]) if r.get("exchange")=="NSE"]
            if len(rows)!=1:
                record={"date":day,"closed":True,"checked_at":now(),"source":"BROKER_MARKET_TIMINGS"}
            else:
                start=datetime.fromtimestamp(float(rows[0]["start_time"])/1000,timezone.utc)
                end=datetime.fromtimestamp(float(rows[0]["end_time"])/1000,timezone.utc)
                if end<=start or start.astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat()!=day:
                    raise TradingError("MARKET_TIMINGS_UNVERIFIED")
                record={"date":day,"entry_start":(start+timedelta(minutes=10)).isoformat(),"entry_end":(end-timedelta(minutes=30)).isoformat(),"exit_start":(end-timedelta(minutes=20)).isoformat(),"market_end":end.isoformat(),"checked_at":now(),"source":"BROKER_MARKET_TIMINGS","closed":(end-start).total_seconds()<3600}
            with self.store.transaction() as tx:
                if not record["closed"]:
                    tx.put("market_sessions",day,record)
                else:
                    tx.delete("market_sessions",day)
                    tx.put("market_closed_days",day,record)
                tx.event(actor,"NSE_SESSION_OBSERVED",record)
            return record
        finally:
            await adapter.close()

    async def quote(self, venue: str, instrument: str) -> dict:
        info = await asyncio.to_thread(self.store.read,"instruments",f"{venue}:{instrument}")
        if not info:
            raise TradingError("INSTRUMENT_NOT_ELIGIBLE")
        adapter = self.adapter(venue)
        try:
            await self.throttle(venue)
            if venue == "UPSTOX":
                values = await adapter.full_quotes([instrument])
                q = next((v for v in values.values() if v.get("instrument_token") == instrument), None)
                if q is None:
                    raise TradingError("QUOTE_INSTRUMENT_MAPPING_UNVERIFIED")
                depth = q.get("depth", {})
                bids, asks = depth.get("buy", []), depth.get("sell", [])
                if not bids or not asks:
                    raise TradingError("EXECUTABLE_BOOK_REQUIRED")
                bid, ask = bids[0]["price"], asks[0]["price"]
                quantity = min(money(bids[0].get("quantity", 0)), money(asks[0].get("quantity", 0)))
                timestamp = q.get("timestamp") or q.get("last_trade_time")
                if not timestamp:
                    raise TradingError("QUOTE_TIMESTAMP_REQUIRED")
                if isinstance(timestamp, (int, float)) or str(timestamp).isdigit():
                    ts = datetime.fromtimestamp(float(timestamp) / 1000, timezone.utc)
                else:
                    ts = aware(timestamp)
            else:
                pair = info.get("metadata", {}).get("pair")
                if not pair:
                    raise TradingError("PAIR_NOT_VERIFIED")
                response = await adapter.client.get(f"{adapter.BASE_URL}/market_data/orderbook", params={"pair": pair})
                response.raise_for_status()
                q = response.json()
                bids, asks = q.get("bids", {}), q.get("asks", {})
                if not bids or not asks:
                    raise TradingError("EXECUTABLE_BOOK_REQUIRED")
                bid_key, ask_key = max(bids, key=Decimal), min(asks, key=Decimal)
                bid, ask = Decimal(bid_key), Decimal(ask_key)
                quantity = min(money(bids[bid_key]), money(asks[ask_key]))
                timestamp = q.get("timestamp") or q.get("ts")
                if not timestamp:
                    # An undated REST snapshot cannot prove exchange freshness.
                    raise TradingError("QUOTE_TIMESTAMP_REQUIRED")
                ts = datetime.fromtimestamp(float(timestamp) / 1000, timezone.utc)
            record = {"venue": venue, "instrument_id": instrument, "bid": str(bid), "ask": str(ask), "available_quantity": str(quantity), "ts": ts.isoformat(), "event_id": hashlib.sha256(canonical(q).encode()).hexdigest()}
            return await asyncio.to_thread(self.platform.ingest_quote,record,"VENUE_SNAPSHOT")
        finally:
            await adapter.close()


# Preserve the public import used by the API and existing integrations.
from app.platform.automation import AutomationWorker
