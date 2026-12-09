"""Read-only official feed transports and testable canonical decoders."""
import asyncio,hashlib,json,os
from datetime import datetime,timezone
from decimal import Decimal
from app.platform.broker_protocol import timestamp
from app.platform.contracts import TradingError,money
from app.platform.store import canonical


def upstox_events(message,state):
    if isinstance(message,(str,bytes)):message=json.loads(message,parse_float=Decimal)
    current=message.get("currentTs")
    if not current:return []
    result=[]
    for instrument,feed in message.get("feeds",{}).items():
        full=feed.get("fullFeed",{}).get("marketFF",{})
        for bar in full.get("marketOHLC",{}).get("ohlc",[]):
            frame={"I1":"1m","I30":"30m","1d":"1d"}.get(bar.get("interval"))
            if not frame or not bar.get("ts"):continue
            duration={"1m":60,"30m":1800,"1d":86400}[frame]
            opened=datetime.fromisoformat(timestamp(bar["ts"]))
            if opened.timestamp()+duration>float(current)/1000:continue
            candle={"venue":"UPSTOX","instrument_id":instrument,"kind":"CANDLE","timeframe":frame,"ts":opened.isoformat(),**{name:str(bar[name]) for name in ("open","high","low","close")},"volume":str(bar.get("vol",0))}
            candle["id"]=hashlib.sha256(canonical(candle).encode()).hexdigest();result.append(candle)
        ltpc=full.get("ltpc") or feed.get("ltpc") or {}
        base={"venue":"UPSTOX","instrument_id":instrument,"ts":timestamp(current)}
        depth=full.get("marketLevel",{}).get("bidAskQuote",[])
        if depth and money(depth[0].get("bidP",0))>0 and money(depth[0].get("askP",0))>0:
            first=depth[0]
            row={**base,"kind":"BOOK","bid":str(first["bidP"]),"ask":str(first["askP"]),"available_quantity":str(min(money(first.get("bidQ",0)),money(first.get("askQ",0))))}
            row["id"]=hashlib.sha256(canonical(row).encode()).hexdigest();result.append(row)
        if ltpc.get("ltp") is None or not ltpc.get("ltt"):continue
        fingerprint=canonical({"ltpc":ltpc,"vtt":full.get("vtt")})
        previous=state.get(instrument,{})
        if previous.get("fingerprint")==fingerprint:continue
        total=money(full["vtt"]) if full.get("vtt") is not None else None
        old=previous.get("vtt")
        qty=max(Decimal("0"),total-money(old)) if total is not None and old is not None and total>=money(old) else Decimal("0")
        state[instrument]={"fingerprint":fingerprint,"vtt":str(total) if total is not None else None}
        # LTPC is not a complete trade tape. Use cumulative-volume deltas where
        # provided; the initial/recovered bucket requires historical repair.
        row={**base,"ts":timestamp(ltpc["ltt"]),"kind":"TRADE","price":str(ltpc["ltp"]),"quantity":str(qty),"volume_quality":"CUMULATIVE_DELTA_REQUIRES_GAP_BACKFILL"}
        row["id"]=hashlib.sha256((instrument+fingerprint).encode()).hexdigest();result.append(row)
    return result


class CoinDecoder:
    def __init__(self,pair_to_market):
        self.mapping=pair_to_market;self.books={}
        self.aliases={}
        for pair,market in pair_to_market.items():
            self.aliases.update({pair:market,pair.replace("B-","").replace("G-",""):market,market:market})

    def decode(self,kind,response):
        if isinstance(response,str):response=json.loads(response,parse_float=Decimal)
        data=response.get("data",response)
        if isinstance(data,str):data=json.loads(data,parse_float=Decimal)
        market=self.aliases.get(str(data.get("s",data.get("symbol",""))))
        if not market:return []
        if kind=="new-trade":
            if data.get("p") is None or not data.get("T"):return []
            row={"venue":"COINDCX","instrument_id":market,"kind":"TRADE","ts":timestamp(data["T"]),"price":str(data["p"]),"quantity":str(data.get("q",0))}
            row["id"]=str(data.get("t") or data.get("id") or hashlib.sha256(canonical(data).encode()).hexdigest())
            return [row]
        if kind not in {"depth-snapshot","depth-update"} or not data.get("ts"):return []
        version=int(data["vs"]) if data.get("vs") is not None else None
        book=self.books.get(market)
        if kind=="depth-snapshot":book={"bids":{},"asks":{},"version":version}
        elif book is None:raise TradingError("COINDCX_DEPTH_SNAPSHOT_REQUIRED")
        elif version is not None and book["version"] is not None:
            if version<=book["version"]:return []
            if version>book["version"]+1:
                self.books.pop(market,None)
                raise TradingError("COINDCX_DEPTH_VERSION_GAP")
        for side in ("bids","asks"):
            for price,quantity in data.get(side,{}).items():
                p,q=money(price,True),money(quantity)
                if q<0:raise TradingError("NEGATIVE_BOOK_QUANTITY")
                if not q:book[side].pop(p,None)
                else:book[side][p]=q
        book["version"]=version;self.books[market]=book
        if not book["bids"] or not book["asks"]:return []
        bid,ask=max(book["bids"]),min(book["asks"])
        row={"venue":"COINDCX","instrument_id":market,"kind":"BOOK","ts":timestamp(data["ts"]),"bid":str(bid),"ask":str(ask),"available_quantity":str(min(book["bids"][bid],book["asks"][ask]))}
        if version is not None:row.update(sequence=version,contiguous_sequence=True)
        row["id"]=hashlib.sha256(canonical(row).encode()).hexdigest()
        return [row]


async def upstox_source(items,on_events,on_gap,access_token=None):
    import upstox_client
    token=os.getenv("UPSTOX_ACCESS_TOKEN","") if access_token is None else access_token
    if not token:raise TradingError("UPSTOX_AUTH_REQUIRED")
    loop=asyncio.get_running_loop();queue=asyncio.Queue(maxsize=256)
    config=upstox_client.Configuration();config.access_token=token
    streamer=upstox_client.MarketDataStreamerV3(upstox_client.ApiClient(config),[i["instrument_id"] for i in items],"full")
    streamer.auto_reconnect(False,1,1)
    state={};overflow=asyncio.Event()
    def enqueue(kind,value=None):
        if queue.full():overflow.set();return
        queue.put_nowait((kind,value))
    streamer.on("message",lambda message:loop.call_soon_threadsafe(enqueue,"message",message))
    for event in ("close","error","reconnecting","autoReconnectStopped"):
        streamer.on(event,lambda *args:loop.call_soon_threadsafe(enqueue,"disconnect"))
    await asyncio.to_thread(streamer.connect)
    try:
        while True:
            if overflow.is_set():raise TradingError("STREAM_INPUT_QUEUE_OVERFLOW")
            try:kind,message=await asyncio.wait_for(queue.get(),20)
            except asyncio.TimeoutError:raise TradingError("STREAM_HEARTBEAT_TIMEOUT")
            if kind!="message":raise TradingError("STREAM_DISCONNECTED")
            await on_events(upstox_events(message,state))
    finally:
        await asyncio.to_thread(streamer.disconnect)


async def coin_source(items,on_events,on_gap):
    import socketio
    mapping={i["metadata"]["pair"]:i["instrument_id"] for i in items if i.get("metadata",{}).get("pair")}
    if len(mapping)!=len(items):raise TradingError("COINDCX_PAIR_MAPPING_REQUIRED")
    decoder=CoinDecoder(mapping)
    sio=socketio.AsyncClient(reconnection=False,logger=False,engineio_logger=False)
    @sio.event
    async def connect():
        for pair in mapping:
            await sio.emit("join",{"channelName":pair+"@orderbook@20"})
            await sio.emit("join",{"channelName":pair+"@trades"})
    for event in ("depth-snapshot","depth-update","new-trade"):
        async def receive(response,kind=event):
            try:await on_events(decoder.decode(kind,response))
            except TradingError as exc:
                await on_gap(exc.code)
                await sio.disconnect()
        sio.on(event,handler=receive)
    try:
        await sio.connect("https://stream-spot.coindcx.com",transports=["websocket"],wait_timeout=10)
        await sio.wait()
        raise TradingError("STREAM_DISCONNECTED")
    finally:
        if sio.connected:await sio.disconnect()
