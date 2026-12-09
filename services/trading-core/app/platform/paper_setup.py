"""Prepare real market history and start bounded, virtual-only automation."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from app.platform.contracts import ACTIVE_ORDERS, Mode, TradingError, aware, money
from app.platform.market_selection import CORE_CRYPTO,CORE_EQUITIES,book_quality,minimum_trade
from app.platform.portfolio import validate_watchlist
from app.platform.research import backtest, promote_paper, train
from app.platform.store import now


class PaperSetup:
    def __init__(self, platform, venues):
        self.platform, self.store, self.venues = platform, platform.store, venues
        self.task = None
        self.selection = {}
        # The local launcher runs one API process; a restarted setup cannot resume.
        if os.getenv("APP_ENV") != "production":
            previous = self.status()
            if previous.get("state") == "RUNNING":
                previous.update(state="INTERRUPTED", stage="The local backend restarted during setup", finished_at=now())
                self.save(previous)

    def status(self):
        return self.store.read("paper_setup", "latest", {})

    def start(self, venues, limit, actor):
        if self.platform.mode != Mode.PAPER:
            raise TradingError("PAPER_MODE_REQUIRED")
        if os.getenv("APP_ENV") != "production" and os.getenv("PAPER_MARKET_DATA_ENABLED", "false").lower() != "true":
            raise TradingError("PAPER_MARKET_DATA_DISABLED", "Set PAPER_MARKET_DATA_ENABLED=true and restart the local stack")
        if not venues or set(venues) - {"UPSTOX", "COINDCX"} or len(set(venues)) != len(venues) or not 1 <= limit <= 10:
            raise TradingError("INVALID_PAPER_SETUP")
        if self.task and not self.task.done():
            raise TradingError("PAPER_SETUP_ALREADY_RUNNING")
        if any(money(p["quantity"]) > 0 for p in self.store.list("positions")) or any(o["status"] in ACTIVE_ORDERS for o in self.store.list("orders")):
            raise TradingError("PAPER_SETUP_REQUIRES_FLAT_ACCOUNT")
        config = self.store.read("configuration", "automation", {"enabled": False, "watchlist": []})
        if config.get("enabled"):
            raise TradingError("PAUSE_AUTOMATION_BEFORE_PREPARING")
        job = {"id": uuid4().hex, "state": "RUNNING", "started_at": now(), "updated_at": now(), "venues": venues,
               "timeframe": "15m", "limit_per_venue": limit, "stage": "Checking market data", "results": [], "selected": [],
               "previous_configuration": config}
        self.save(job)
        self.task = asyncio.create_task(self.prepare(job, actor))
        return job

    def save(self, job):
        job["updated_at"] = now()
        with self.store.transaction() as tx:
            tx.put("paper_setup", "latest", job)

    async def save_async(self,job):
        await asyncio.to_thread(self.save,job)

    async def candidates(self, venue, limit):
        with self.store.transaction(False) as tx:
            tx.prefetch(("configuration","accounts","costs"))
            policy=tx.get("configuration","risk");account=tx.get("accounts",venue);costs=tx.get("costs",venue)
        risk_budget=money(account["initial_capital"])*money(policy["risk_per_trade_pct"])/100
        reserve=money(account["initial_capital"])*money(policy["minimum_cash_reserve_pct"])/100
        affordable=min(Decimal("500"),max(Decimal(0),money(account["cash"])-reserve))
        unit_risk_fraction=Decimal("0.005")+money(costs["fee_bps"])/5000+money(policy["slippage_bps"])/10000
        affordable=min(affordable,max(Decimal(0),risk_budget-money(costs["fixed_fee"])*2)/unit_risk_fraction)
        adapter = self.venues.adapter(venue)
        try:
            if venue == "UPSTOX":
                health = await adapter.health()
                if not health.get("healthy"):
                    raise TradingError("UPSTOX_AUTH_REQUIRED")
            instruments = [i for i in await adapter.list_instruments() if i.active and
                ((venue=="COINDCX" and i.quote_asset=="INR" and i.base_asset in CORE_CRYPTO) or
                 (venue=="UPSTOX" and i.symbol in CORE_EQUITIES))]
            by_id = {i.instrument_id: i for i in instruments}
            ranked = []
            if venue == "COINDCX":
                for tick in await adapter.market_tickers():
                    info = by_id.get(str(tick.get("market", "")))
                    price, volume = money(tick.get("last_price", "0")), money(tick.get("volume", "0"))
                    if not info or price<=0 or volume<=0 or minimum_trade(info,price)>affordable:continue
                    try:
                        if hasattr(self.venues,"throttle"):await self.venues.throttle(venue)
                        book=await adapter.public_orderbook(info.metadata["pair"])
                        quality=book_quality(book,policy,enforce_spread=False)
                        minimum=minimum_trade(info,quality["ask"])
                        if minimum>affordable:continue
                        blockers=[]
                        if quality["spread_pct"]>money(policy["max_spread_pct"]):blockers.append("SPREAD_TOO_WIDE")
                        if quality["top_quantity"]*quality["ask"]*money(policy["participation_pct"])/100<minimum:blockers.append("INSUFFICIENT_EXECUTABLE_DEPTH")
                        self.selection[(venue,info.instrument_id)]={"screen":"ACTIVE_AFFORDABLE_CORE_ASSET_WITH_CURRENT_BOOK",**{k:str(v) for k,v in quality.items() if k!="top_quantity"},"minimum_order_inr":str(minimum),"profitability":"UNPROVEN","entry_liquidity":"WATCH_ONLY" if blockers else "READY","entry_blockers":blockers}
                        ranked.append(((not blockers,quality["depth_inr"],-quality["spread_pct"]),info))
                    except Exception:
                        continue  # A missing/invalid book is ineligible, never fabricated.
            else:
                ordered = sorted(instruments, key=lambda i: i.instrument_id)
                for start in range(0, len(ordered), 100):
                    await self.venues.throttle(venue)
                    quotes = await adapter.full_quotes([i.instrument_id for i in ordered[start:start + 100]])
                    for quote in quotes.values():
                        info = by_id.get(str(quote.get("instrument_token", "")))
                        price, volume = money(quote.get("last_price", "0")), money(quote.get("volume", "0"))
                        if info and 0 < price <= affordable and volume > 0:
                            depth=quote.get("depth",{})
                            stamp=quote.get("timestamp") or quote.get("last_trade_time")
                            if not stamp:continue
                            stamp=float(stamp) if isinstance(stamp,(int,float)) or str(stamp).isdigit() else aware(stamp).timestamp()*1000
                            try:
                                book={"bids":{str(r["price"]):str(r["quantity"]) for r in depth.get("buy",[])},"asks":{str(r["price"]):str(r["quantity"]) for r in depth.get("sell",[])},"timestamp":stamp}
                                quality=book_quality(book,policy)
                                if minimum_trade(info,quality["ask"])>affordable:continue
                                self.selection[(venue,info.instrument_id)]={"screen":"AFFORDABLE_CORE_NSE_CASH_EQUITY_WITH_CURRENT_BOOK","spread_pct":str(quality["spread_pct"]),"depth_inr":str(quality["depth_inr"]),"profitability":"UNPROVEN"}
                                ranked.append(((True,quality["depth_inr"],-quality["spread_pct"]),info))
                            except Exception:continue
            ranked.sort(key=lambda item: item[0], reverse=True)
            return [info for _, info in ranked[:limit * 3]]
        finally:
            await adapter.close()

    async def prepare(self, job, actor):
        try:
            for venue in job["venues"]:
                job["stage"] = f"Discovering {venue} instruments"
                await self.save_async(job)
                try:
                    candidates = await self.candidates(venue, job["limit_per_venue"])
                    if not candidates:
                        raise TradingError("NO_AFFORDABLE_INR_MARKETS")
                except Exception as error:
                    job["results"].append({"venue": venue, "state": "BLOCKED", "reason": self.reason(error)})
                    await self.save_async(job)
                    continue
                prepared = 0
                for info in candidates:
                    if prepared >= job["limit_per_venue"]:
                        break
                    item = {"venue": venue, "instrument_id": info.instrument_id, "timeframe": "15m"}
                    try:
                        meta = info.metadata
                        tick = info.tick_size or Decimal("1").scaleb(-int(meta.get("base_currency_precision", 2)))
                        await asyncio.to_thread(self.platform.add_instrument,{**item, "symbol": info.symbol, "tick_size": str(tick), "qty_step": str(info.qty_step or 1),
                            "min_qty": str(info.min_qty or 1), "min_notional": str(info.min_notional or meta.get("min_notional") or 1),
                            "active": True, "metadata": meta, "source": "VENUE_METADATA", "quote_asset": "INR"}, actor)
                        job["stage"] = f"Importing closed candles: {venue} {info.symbol}"
                        await self.save_async(job)
                        today = datetime.now(ZoneInfo("Asia/Kolkata")).date()
                        await self.venues.backfill(venue, info.instrument_id, "15m", actor, (today - timedelta(days=29)).isoformat(), today.isoformat())
                        job["stage"] = f"Training and backtesting: {venue} {info.symbol}"
                        await self.save_async(job)
                        model = await asyncio.to_thread(train, self.store, venue, info.instrument_id, "15m", 5, actor)
                        report = await asyncio.to_thread(backtest, self.store, venue, info.instrument_id, "15m", actor, model["id"])
                        await asyncio.to_thread(promote_paper, self.store, model["id"], actor)
                        job["selected"].append(item)
                        job["results"].append({**item, "symbol": info.symbol, "state": "READY", "model_id": model["id"], "backtest_id": report["id"],
                            "holdout_samples": model["metrics"]["holdout_samples"], "backtest_trades": report["trade_count"], "live_eligible": False,"market_quality":self.selection.get((venue,info.instrument_id),{})})
                        prepared += 1
                    except Exception as error:
                        job["results"].append({**item, "state": "BLOCKED", "reason": self.reason(error)})
                    await self.save_async(job)
            if job["selected"]:
                with self.store.transaction() as tx:
                    from app.platform.execution_mode import mode_allowed
                    if self.platform.mode!=Mode.PAPER or not mode_allowed(tx,live=False):
                        raise TradingError("PAPER_MODE_REQUIRED")
                    current = tx.get("configuration", "automation", {"enabled": False, "watchlist": []})
                    if current != job.get("previous_configuration", current):
                        raise TradingError("AUTOMATION_CHANGED_DURING_SETUP")
                    # Preparing stocks must preserve the existing crypto watchlist.
                    prepared_venues = {i["venue"] for i in job["selected"]}
                    retained = [i for i in current.get("watchlist", []) if i["venue"] not in prepared_venues]
                    combined = retained + job["selected"]
                    validate_watchlist(combined)
                    if job["limit_per_venue"]>1:
                        tx.put("configuration","paper_portfolio",{"enabled":True,"max_positions_venue":2,"max_positions_total":2,"maximum_open_risk_pct":"0.50","actor":actor,"ts":now(),"live_limits_unchanged":True})
                    tx.put("configuration", "automation", {"enabled": True, "watchlist": combined})
                    tx.event(actor, "AUTOMATIC_PAPER_PREPARED", {"setup_id": job["id"], "watchlist": combined, "mode": "PAPER"})
                counts={venue:sum(i["venue"]==venue for i in job["selected"]) for venue in job["venues"]}
                job["prepared_counts"]=counts
                job["state"] = "READY" if all(n==job["limit_per_venue"] for n in counts.values()) else "PARTIAL"
                job["stage"] = "Automatic PAPER decisions enabled; orders require an eligible signal and risk approval"
            else:
                job.update(state="BLOCKED", stage="No instruments prepared; check the results below")
        except asyncio.CancelledError:
            job.update(state="INTERRUPTED", stage="Setup stopped before completion")
            raise
        except Exception as error:
            job.update(state="BLOCKED", stage="Setup could not finish", reason=self.reason(error))
        finally:
            job["finished_at"] = now()
            await self.save_async(job)

    @staticmethod
    def reason(error):
        if isinstance(error, httpx.HTTPStatusError):
            return f"MARKET_DATA_HTTP_{error.response.status_code}"
        return getattr(error, "code", type(error).__name__)

    async def stop(self):
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
