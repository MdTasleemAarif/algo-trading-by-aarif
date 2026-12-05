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

    def adapter(self, venue: str):
        if venue == "UPSTOX":
            return UpstoxAdapter(os.getenv("UPSTOX_ACCESS_TOKEN", ""), os.getenv("UPSTOX_ALGO_NAME", ""))
        if venue == "COINDCX":
            return CoinDCXAdapter(os.getenv("COINDCX_API_KEY", ""), os.getenv("COINDCX_API_SECRET", ""))
        raise TradingError("INVALID_VENUE")

    async def throttle(self, venue: str) -> None:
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
                expiry = os.getenv("UPSTOX_TOKEN_EXPIRES_AT", "")
                configured_ip = os.getenv("UPSTOX_STATIC_IP", "").strip()
                health["auth_state"] = "AUTH_REQUIRED" if not os.getenv("UPSTOX_ACCESS_TOKEN") else "AUTH_EXPIRY_UNVERIFIED" if not expiry else "AUTH_VALID" if aware(expiry) > datetime.now(timezone.utc) else "AUTH_EXPIRED"
                health["expires_at"] = expiry or None
                health["static_ip_configured"] = bool(configured_ip)
                health["algo_name_configured"] = bool(os.getenv("UPSTOX_ALGO_NAME", "").strip())
                health["static_ip_registration_state"] = "UNVERIFIED"
                if health.get("healthy") and configured_ip:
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

    async def backfill(self, venue: str, instrument: str, timeframe: str, actor: str, from_date: str | None = None, to_date: str | None = None) -> dict:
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
                cs = await adapter.historical_candles(instrument, timeframe, from_date, to_date)
            else:
                pair = info.get("metadata", {}).get("pair")
                if not pair:
                    raise TradingError("STREAM_PAIR_NOT_VERIFIED")
                cs = await adapter.historical_candles(instrument, timeframe, pair=pair, limit=1000)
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


class AutomationWorker:
    """Bounded paper/shadow market polling and scheduled position supervision."""

    def __init__(self, platform: TradingPlatform, venues: VenueService, deployment=None) -> None:
        self.platform, self.venues, self.store = platform, venues, platform.store
        self.deployment=deployment
        self.run_lock = None
        self.stop_event = None
        self.async_loop = None
        from app.platform.leadership import ServiceLease
        self.leadership=ServiceLease(self.store,"AUTOMATION",ttl_seconds=90)
        from app.platform.paper_recovery import PaperModelRecovery
        self.paper_recovery = PaperModelRecovery(platform)
        self.task = None

    def _ensure_async_primitives(self) -> None:
        loop = asyncio.get_running_loop()
        if self.async_loop is loop:
            return
        if self.task and not self.task.done():
            raise TradingError("AUTOMATION_EVENT_LOOP_CHANGED")
        self.async_loop = loop
        self.run_lock = asyncio.Lock()
        self.stop_event = asyncio.Event()

    async def run_once(self) -> dict:
        self._ensure_async_primitives()
        if self.run_lock.locked():
            return {"enabled":False,"reason":"WORKER_ALREADY_RUNNING","outcomes":[]}
        async with self.run_lock:
            return await self._run_once()

    def _configuration_and_exposure(self):
        with self.store.transaction(False) as tx:
            tx.prefetch(("configuration","positions","orders"))
            return tx.get("configuration","automation",{"enabled":False,"watchlist":[]}),tx.all("positions"),tx.all("orders")

    async def _run_once(self) -> dict:
        if hasattr(self.platform, "execution_mode"):
            self.platform.execution_mode.sync()
        try:
            await asyncio.to_thread(self.leadership.acquire)
        except TradingError:
            return {"enabled":False,"reason":"STANDBY_WORKER","outcomes":[]}
        from app.platform.reports import maintenance
        await asyncio.to_thread(maintenance,self.platform)
        from app.platform.operations import operations_once
        from app.platform.news_pipeline import poll_news
        from app.platform.training_jobs import schedule_training
        for operation in (operations_once(self.platform),poll_news(self.store),schedule_training(self.store)):
            try:
                await operation
            except Exception as exc:
                with self.store.transaction() as tx:
                    tx.put("worker_status","auxiliary",{"healthy":False,"ts":now(),"error":getattr(exc,"code",type(exc).__name__)})
        config,positions,orders = await asyncio.to_thread(self._configuration_and_exposure)
        outcomes = []
        watchlist = []
        if self.platform.mode.value == "PAPER":
            exposed = [p for p in positions if money(p["quantity"]) > 0]
            exposed += [o for o in orders if o["status"] in ACTIVE_ORDERS]
            watchlist.extend({"venue":r["venue"],"instrument_id":r["instrument_id"],"timeframe":"15m"} for r in exposed)
        if config["enabled"]:
            watchlist.extend(config["watchlist"])
        unique = {}
        for item in watchlist:
            unique.setdefault((item["venue"],item["instrument_id"]), item)
        watchlist = list(unique.values())
        for item in watchlist[:10]:
            await asyncio.to_thread(self.leadership.acquire)
            venue, instrument, timeframe = item["venue"], item["instrument_id"], item.get("timeframe", "15m")
            try:
                if venue == "UPSTOX":
                    await self.venues.calendar()
                await self.venues.quote(venue, instrument)
                if not config["enabled"]:
                    outcomes.append({"venue":venue,"instrument":instrument,"decision":"MONITOR_ONLY","reason":"NEW_AUTOMATIC_ENTRIES_PAUSED"})
                    continue
                latest_rows = await asyncio.to_thread(dataset,self.store,venue,instrument,timeframe)
                if not latest_rows or (datetime.now(timezone.utc) - aware(latest_rows[-1]["available_at"])).total_seconds() > TIMEFRAMES.get(timeframe, 900):
                    today = datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
                    await self.venues.backfill(venue, instrument, timeframe, "automation", today, today)
                    latest_rows = await asyncio.to_thread(dataset,self.store,venue,instrument,timeframe)
                if self.platform.mode.value == "PAPER" and venue == "UPSTOX":
                    session = self.store.read("market_sessions", datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat(), {})
                    if not session or not aware(session["entry_start"]) <= datetime.now(timezone.utc) < aware(session["entry_end"]):
                        outcomes.append({"venue":venue,"instrument":instrument,"decision":"NO_TRADE","reason":"MARKET_CLOSED_OR_ENTRY_WINDOW_CLOSED"})
                        continue
                if self.platform.mode.value in {"LIVE","LIVE_CANARY"}:
                    if self.deployment is None:
                        raise TradingError("LIVE_PLANNER_UNAVAILABLE")
                    outcomes.append(await self.deployment.evaluate(venue,instrument,timeframe,"automation"))
                    continue
                models = [m for m in await asyncio.to_thread(self.store.list,"models") if m["venue"] == venue and m["instrument_id"] == instrument and m["timeframe"] == timeframe and m["status"] == "PAPER_CHAMPION"]
                if not models:
                    recovery = await self.paper_recovery.ensure(item) if self.platform.mode.value == "PAPER" else {}
                    outcomes.append({"venue": venue, "instrument": instrument, "decision": "NO_TRADE",
                                     "reason": "PAPER_MODEL_RECOVERY_" + recovery["state"] if recovery else "NO_PAPER_CHAMPION",
                                     "recovery": recovery})
                    continue
                model = models[-1]
                rows = latest_rows
                window = rows[-40:]
                if venue == "COINDCX" and any((aware(b["ts"])-aware(a["ts"])).total_seconds()!=TIMEFRAMES[timeframe] for a,b in zip(window,window[1:])):
                    outcomes.append({"venue":venue,"instrument":instrument,"decision":"NO_TRADE","reason":"MISSING_OR_DUPLICATE_CANDLES"})
                    continue
                if not rows or (datetime.now(timezone.utc) - aware(rows[-1]["available_at"])).total_seconds() > TIMEFRAMES[timeframe] * 2:
                    outcomes.append({"venue": venue, "instrument": instrument, "decision": "NO_TRADE", "reason": "STALE_FEATURES"})
                    continue
                request_id = f'{model["id"]}:{rows[-1]["ts"]}'
                if self.store.read("requests", request_id):
                    outcomes.append({"venue":venue,"instrument":instrument,"decision":"NO_TRADE","reason":"BAR_ALREADY_EVALUATED"})
                    continue
                prediction = model_predict(model, rows)
                from app.platform.news_pipeline import news_guard
                news=news_guard(self.store,instrument)
                with self.store.transaction() as tx:
                    tx.put("drift",f'{venue}:{instrument}:{model["id"]}',{"venue":venue,"instrument_id":instrument,"model_id":model["id"],"ts":now(),"ood":prediction["ood"],"max_standard_deviations":prediction["drift_max_standard_deviations"],"news_guard":news})
                if news["blocked"]:
                    outcomes.append({"venue":venue,"instrument":instrument,"decision":"NO_TRADE",**news})
                    continue
                policy = await asyncio.to_thread(self.store.read,"configuration","risk")
                from app.platform.signal_validation import validate_signal
                signal = validate_signal(prediction,policy)
                if "INVALID_MODEL_OUTPUT" in signal["blockers"]:
                    raise TradingError("INVALID_MODEL_OUTPUT")
                if not signal["eligible"]:
                    outcomes.append({"venue": venue, "instrument": instrument, "decision": "NO_TRADE", "reason": "NO_VALIDATED_EDGE", "prediction": prediction, "signal_validation":signal})
                    continue
                if self.platform.mode.value == "SHADOW":
                    outcomes.append({"venue": venue, "instrument": instrument, "decision": "SHADOW_ONLY", "prediction": prediction, "signal_validation":signal})
                    continue
                quote = await asyncio.to_thread(self.store.read,"quotes",f"{venue}:{instrument}")
                info = await asyncio.to_thread(self.store.read,"instruments",f"{venue}:{instrument}")
                if self.platform.mode.value != "PAPER":
                    outcomes.append({"venue":venue,"instrument":instrument,"decision":"NO_TRADE","reason":"PAPER_MODE_REQUIRED"})
                    continue
                from app.platform.contracts import floor_step
                tick = money(info["tick_size"])
                price = floor_step(money(quote["ask"]) * Decimal("1.001"), tick) + tick
                from app.platform.execution_learning import advise
                execution=await asyncio.to_thread(advise,self.store,venue,instrument,quote,Decimal("1000")/price,price)
                if execution["reject"]:
                    outcomes.append({"venue":venue,"instrument":instrument,"decision":"NO_TRADE","reason":execution["reason"]})
                    continue
                price=money(execution["limit_price"])
                stop = floor_step(price * Decimal("0.995"), tick)
                target = floor_step(price * Decimal("1.01"), tick)
                if not 0 < stop < price < target:
                    outcomes.append({"venue":venue,"instrument":instrument,"decision":"NO_TRADE","reason":"TICK_SIZE_TOO_LARGE_FOR_STOP"})
                    continue
                result = await asyncio.to_thread(self.platform.request_entry,{"venue": venue, "instrument_id": instrument, "request_id": request_id, "limit_price": str(price), "quantity": execution["quantity"], "stop_price": str(stop), "target_price": str(target), "strategy_version": "validated-paper-model-thresholds-1", "model_version": model["id"]})
                result = {**result, "prediction":prediction, "signal_validation":signal}
                outcomes.append(result)
            except Exception as exc:
                # Preserve the other venue's processing, with no secret-bearing URL/error text.
                outcomes.append({"venue": venue, "instrument": instrument, "decision": "NO_TRADE", "reason": getattr(exc, "code", type(exc).__name__)})
        for item, outcome in zip(watchlist[:10],outcomes):
            outcome.setdefault("venue",item["venue"])
            outcome.setdefault("instrument",item["instrument_id"])
            outcome.setdefault("timeframe",item.get("timeframe","15m"))
        report = {"enabled": config["enabled"], "ts": now(), "outcomes": outcomes}
        with self.store.transaction() as tx:
            tx.put("worker_status", "automation", report)
            for outcome in outcomes:
                prediction=outcome.get("prediction",{})
                cutoff=prediction.get("data_cutoff") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
                identity={"mode":self.platform.mode.value,"venue":outcome.get("venue"),"instrument":outcome.get("instrument") or outcome.get("instrument_id"),"cutoff":cutoff,"model":prediction.get("model_id"),"decision":outcome.get("decision") or outcome.get("status"),"reason":outcome.get("reason")}
                key="automatic:"+hashlib.sha256(canonical(identity).encode()).hexdigest()
                if not tx.get("decisions",key):
                    record={**outcome,"id":key,"source_record_id":outcome.get("id"),"ts":now(),"mode":self.platform.mode.value,"instrument_id":identity["instrument"],"decision":identity["decision"] or "NO_TRADE","analysis_cutoff":cutoff}
                    tx.put("decisions",key,record)
                    tx.event("automation","AUTOMATIC_DECISION_RECORDED",{"id":key,"venue":identity["venue"],"instrument_id":identity["instrument"],"decision":record["decision"],"reason":identity["reason"]})
        return report

    async def start(self) -> None:
        self._ensure_async_primitives()
        async def loop():
            while not self.stop_event.is_set():
                try:
                    await self.run_once()
                except Exception as exc:
                    with self.store.transaction() as tx:
                        tx.put("worker_status","automation",{"ts":now(),"healthy":False,"error":getattr(exc,"code",type(exc).__name__)})
                try:
                    await asyncio.wait_for(self.stop_event.wait(), timeout=10)
                except asyncio.TimeoutError:
                    continue
        self.task = asyncio.create_task(loop())

    async def stop(self) -> None:
        if self.stop_event is None:
            return
        self.stop_event.set()
        if self.task:
            await self.task
        await self.paper_recovery.stop()
        self.leadership.release()
