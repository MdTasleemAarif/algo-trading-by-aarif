"""Bounded, paginated broker history; no interpolation or invented bars."""
import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from app.platform.contracts import TradingError
from app.platform.research import TIMEFRAMES, import_candles


async def collect(venues, venue, instrument, timeframe, days, actor, checkpoint=None):
    if timeframe not in TIMEFRAMES or not 7 <= days <= 60:
        raise TradingError("INVALID_RESEARCH_HISTORY_RANGE")
    seconds=TIMEFRAMES[timeframe]
    if days*86400/seconds>6000:
        raise TradingError("RESEARCH_HISTORY_RESOURCE_BUDGET")
    info=venues.store.read("instruments",f"{venue}:{instrument}")
    if not info or not info.get("active") or info.get("source")!="VENUE_METADATA":
        raise TradingError("VERIFIED_INSTRUMENT_REQUIRED")
    if venue=="UPSTOX" and not venues.upstox_credential()["token"]:
        raise TradingError("UPSTOX_MARKET_DATA_TOKEN_REQUIRED")
    end=datetime.now(timezone.utc);start=end-timedelta(days=days);bars={};pages=0
    adapter=venues.adapter(venue)
    async def before():
        if checkpoint:await asyncio.to_thread(checkpoint)
        await venues.throttle(venue)
    def capture(batch):
        for bar in batch:
            if start<=bar.ts and bar.ts+timedelta(seconds=seconds)<=end:
                existing=bars.get(bar.ts)
                if existing and existing!=bar:raise TradingError("CONFLICTING_HISTORY_PAGE")
                bars[bar.ts]=bar
        if len(bars)>6000:raise TradingError("RESEARCH_HISTORY_RESOURCE_BUDGET")
    try:
        if venue=="COINDCX":
            pair=info.get("metadata",{}).get("pair")
            if not pair:raise TradingError("STREAM_PAIR_NOT_VERIFIED")
            cursor=end
            for _ in range(8):
                await before()
                batch=await adapter.historical_candles(instrument,timeframe,pair=pair,limit=1000,
                    start_time=int(start.timestamp()*1000),end_time=int(cursor.timestamp()*1000))
                pages+=1
                if not batch:break
                # A provider ignoring its range cannot silently supply a shorter study.
                if any(b.ts>cursor for b in batch):raise TradingError("HISTORY_PAGINATION_NOT_HONOURED")
                capture(batch)
                oldest=min(b.ts for b in batch)
                if oldest<=start:break
                next_cursor=oldest-timedelta(milliseconds=1)
                if next_cursor>=cursor:raise TradingError("HISTORY_CURSOR_DID_NOT_ADVANCE")
                cursor=next_cursor
                if len(batch)<1000:break
            else:raise TradingError("RESEARCH_HISTORY_PAGE_LIMIT")
        elif venue=="UPSTOX":
            today=end.astimezone(ZoneInfo("Asia/Kolkata")).date()
            cursor=start.astimezone(ZoneInfo("Asia/Kolkata")).date()
            while cursor<today:
                last=min(cursor+timedelta(days=29),today-timedelta(days=1))
                await before()
                capture(await adapter.historical_candles(instrument,timeframe,cursor.isoformat(),last.isoformat()))
                pages+=1;cursor=last+timedelta(days=1)
            await before();capture(await adapter.intraday_candles(instrument,timeframe));pages+=1
        else:raise TradingError("INVALID_VENUE")
        if not bars:raise TradingError("NO_CLOSED_CANDLES_RETURNED")
        rows=[{"venue":venue,"instrument_id":instrument,"timeframe":timeframe,"ts":bar.ts.isoformat(),
               **{key:str(getattr(bar,key)) for key in ("open","high","low","close","volume")}} for _,bar in sorted(bars.items())]
        if checkpoint:await asyncio.to_thread(checkpoint)
        imported=await asyncio.to_thread(import_candles,venues.store,rows,"VENUE_BACKFILL",actor)
        return {"bars":len(rows),"pages":pages,"first_ts":rows[0]["ts"],"last_ts":rows[-1]["ts"],"requested_days":days,"import":imported}
    finally:await adapter.close()
