import asyncio,hashlib
from datetime import datetime,timezone
from app.platform.contracts import TradingError,aware
from app.platform.feed_sources import upstox_source,coin_source
from app.platform.leadership import ServiceLease
from app.platform.streaming import TickPipeline
from app.platform.store import canonical,now


class FeedManager:
    def __init__(self,platform,venues):
        self.platform,self.store,self.venues=platform,platform.store,venues
        self.pipeline=TickPipeline(platform)
        self.stop_event=None;self.async_loop=None;self.task=None;self.tasks={};self.signatures={}

    def _ensure_async_primitives(self):
        loop=asyncio.get_running_loop()
        if self.async_loop is loop:return
        if self.task and not self.task.done():raise TradingError("FEED_EVENT_LOOP_CHANGED")
        self.async_loop=loop;self.stop_event=asyncio.Event();self.tasks={};self.signatures={}

    async def recover(self,venue,items):
        for item in items:
            self.pipeline.mark_gap(venue,item["instrument_id"],"RECONNECT_OR_RESTART")
            day=datetime.now(timezone.utc).date().isoformat()
            evidence=await self.venues.backfill(venue,item["instrument_id"],item.get("timeframe","15m"),"feed-recovery",day,day)
            self.pipeline.recovered(venue,item["instrument_id"],evidence)
            await self.venues.quote(venue,item["instrument_id"])

    async def venue_loop(self,venue,items):
        self._ensure_async_primitives()
        lease=ServiceLease(self.store,"FEED:"+venue,ttl_seconds=15)
        failures=0
        while not self.stop_event.is_set():
            source_task=None
            try:
                lease.acquire()
                await self.recover(venue,items)
                async def events(batch):
                    if not lease.valid():raise TradingError("FEED_FENCE_LOST")
                    for event in batch:self.pipeline.append(event)
                    self.pipeline.drain(1000)
                async def gap(reason):
                    for item in items:self.pipeline.mark_gap(venue,item["instrument_id"],reason)
                token=(await asyncio.to_thread(self.venues.upstox_credential))['token'] if venue=='UPSTOX' else None
                source = upstox_source(items,events,gap,access_token=token) if venue=="UPSTOX" else coin_source(items,events,gap)
                source_task=asyncio.create_task(source)
                while not source_task.done() and not self.stop_event.is_set():
                    lease.acquire()
                    try:await asyncio.wait_for(asyncio.shield(source_task),3)
                    except asyncio.TimeoutError:pass
                    if venue=='UPSTOX' and (await asyncio.to_thread(self.venues.upstox_credential))['token']!=token:
                        raise TradingError('UPSTOX_STREAM_CREDENTIAL_CHANGED')
                    self.pipeline.drain(500)
                    self.pipeline.prune()
                if source_task.done():await source_task
                failures=0
            except asyncio.CancelledError:
                lease.release()
                raise
            except Exception as exc:
                failures+=1
                code=getattr(exc,"code",type(exc).__name__)
                if code!="SERVICE_LEASE_HELD":
                    for item in items:self.pipeline.mark_gap(venue,item["instrument_id"],code)
                with self.store.transaction() as tx:
                    tx.put("feed_workers",venue,{"venue":venue,"state":"STANDBY" if code=="SERVICE_LEASE_HELD" else "RETRY_BACKOFF","error":code,"ts":now(),"retry_seconds":min(30,2**min(failures,5))})
            finally:
                if source_task:
                    source_task.cancel()
                    try:await source_task
                    except (asyncio.CancelledError,Exception):pass
            try:await asyncio.wait_for(self.stop_event.wait(),min(30,2**min(failures,5)))
            except asyncio.TimeoutError:pass
        lease.release()

    async def refresh(self):
        self._ensure_async_primitives()
        config=self.store.read("configuration","streaming",{"enabled":False})
        watch=self.store.read("configuration","automation",{"watchlist":[]})["watchlist"]
        desired={}
        if config["enabled"]:
            for venue in ("UPSTOX","COINDCX"):
                items=[]
                for item in [i for i in watch if i["venue"]==venue][:10]:
                    if item["venue"]==venue:
                        info=self.store.read("instruments",f'{venue}:{item["instrument_id"]}')
                        if info:items.append({**info,"timeframe":item.get("timeframe","15m")})
                if items:desired[venue]=items
        for venue in list(self.tasks):
            signature=hashlib.sha256(canonical(desired.get(venue,[])).encode()).hexdigest()
            if venue not in desired or signature!=self.signatures.get(venue) or self.tasks[venue].done():
                self.tasks[venue].cancel()
                try:await self.tasks.pop(venue)
                except (asyncio.CancelledError,Exception):pass
        for venue,items in desired.items():
            if venue not in self.tasks:
                self.signatures[venue]=hashlib.sha256(canonical(items).encode()).hexdigest()
                self.tasks[venue]=asyncio.create_task(self.venue_loop(venue,items))

    async def start(self):
        self._ensure_async_primitives()
        async def loop():
            while not self.stop_event.is_set():
                await self.refresh()
                try:await asyncio.wait_for(self.stop_event.wait(),3)
                except asyncio.TimeoutError:pass
        self.task=asyncio.create_task(loop())

    async def stop(self):
        if self.stop_event is None:return
        self.stop_event.set()
        if self.task:await self.task
        for task in self.tasks.values():task.cancel()
        if self.tasks:await asyncio.gather(*self.tasks.values(),return_exceptions=True)
