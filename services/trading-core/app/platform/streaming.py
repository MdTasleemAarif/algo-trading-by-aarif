"""Durable normalized events, dedup, restartable bars and explicit gap recovery."""
from datetime import datetime,timezone,timedelta
from decimal import Decimal
import hashlib,json
from app.platform.contracts import TradingError,aware,money
from app.platform.research import TIMEFRAMES,import_candles
from app.platform.store import canonical,now


class TickPipeline:
    def __init__(self,platform,timeframes=("1m","5m","15m"),source="VENUE_STREAM"):
        self.platform,self.store=platform,platform.store
        if source not in {"VENUE_STREAM","SYNTHETIC_REPLAY"}:raise TradingError("INVALID_TICK_SOURCE")
        self.source=source
        if any(t not in TIMEFRAMES for t in timeframes):
            raise TradingError("UNSUPPORTED_STREAM_TIMEFRAME")
        self.timeframes=timeframes
        with self.store._connection() as connection:
            if self.store.postgres:connection.execute("SELECT pg_advisory_xact_lock(74012639)")
            connection.execute("CREATE TABLE IF NOT EXISTS market_events(event_id TEXT PRIMARY KEY,venue TEXT NOT NULL,instrument TEXT NOT NULL,event_ts TEXT NOT NULL,received_at TEXT NOT NULL,payload TEXT NOT NULL,processed INTEGER NOT NULL DEFAULT 0)")
            connection.execute("CREATE INDEX IF NOT EXISTS market_events_pending ON market_events(processed,event_ts)")
            if self.store.postgres:connection.execute("ALTER TABLE market_events ENABLE ROW LEVEL SECURITY")
            connection.commit()

    def append(self,event):
        event=dict(event)
        event["data_source"]=self.source
        if event["venue"] not in {"UPSTOX","COINDCX"} or event["kind"] not in {"TRADE","BOOK","CANDLE"}:
            raise TradingError("INVALID_STREAM_EVENT")
        if not self.store.read("instruments",f'{event["venue"]}:{event["instrument_id"]}'):
            raise TradingError("STREAM_INSTRUMENT_NOT_REGISTERED")
        event["ts"]=aware(event["ts"]).isoformat()
        if aware(event["ts"])>datetime.now(timezone.utc)+timedelta(seconds=2):
            raise TradingError("FUTURE_STREAM_EVENT")
        if event["kind"]=="TRADE":
            money(event["price"],True)
            if money(event.get("quantity","0"))<0:raise TradingError("INVALID_TICK_QUANTITY")
        elif event["kind"]=="CANDLE":
            from app.platform.research import candle
            parsed=candle(event)
            if parsed.high<max(parsed.open,parsed.close) or parsed.low>min(parsed.open,parsed.close) or parsed.volume<0 or event["timeframe"] not in TIMEFRAMES or aware(event["ts"])+timedelta(seconds=TIMEFRAMES[event["timeframe"]])>datetime.now(timezone.utc):
                raise TradingError("INVALID_OR_OPEN_STREAM_CANDLE")
        else:
            if money(event["ask"],True)<money(event["bid"],True) or money(event.get("available_quantity","0"))<0:
                raise TradingError("INVALID_STREAM_BOOK")
        body=canonical(event)
        key=event.get("id") or hashlib.sha256(body.encode()).hexdigest()
        key=event["venue"]+":"+str(key)
        if len(key)>250:raise TradingError("STREAM_EVENT_ID_TOO_LONG")
        with self.store.transaction() as tx:
            old=tx.sql("SELECT payload FROM market_events WHERE event_id=?",(key,)).fetchone()
            if old:
                if old[0]!=body:raise TradingError("STREAM_EVENT_ID_CONFLICT")
                return {"id":key,"duplicate":True}
            pending=tx.sql("SELECT COUNT(*) FROM market_events WHERE processed=0").fetchone()[0]
            if pending>=4096:
                raise TradingError("STREAM_BACKPRESSURE_RECOVERY_REQUIRED")
            tx.sql("INSERT INTO market_events(event_id,venue,instrument,event_ts,received_at,payload) VALUES(?,?,?,?,?,?)",(key,event["venue"],event["instrument_id"],event["ts"],now(),body))
        return {"id":key,"duplicate":False}

    def mark_gap(self,venue,instrument,reason):
        key=f"{venue}:{instrument}"
        with self.store.transaction() as tx:
            old=tx.get("feed_health",key,{})
            row={**old,"venue":venue,"instrument_id":instrument,"state":"RECOVERY_REQUIRED","reason":reason,"gap_since":old.get("gap_since") or now(),"checked_at":now()}
            tx.put("feed_health",key,row)
            if old.get("state")!="RECOVERY_REQUIRED":tx.event("market-feed","STREAM_GAP_DETECTED",row)
            for bar in tx.all("stream_bars"):
                if bar["venue"]==venue and bar["instrument_id"]==instrument:
                    bar["complete"]=False;tx.put("stream_bars",bar["id"],bar)
                    tx.delete("stream_bucket_started",bar["id"])

    def recovered(self,venue,instrument,evidence):
        if evidence.get("source")!="VENUE_BACKFILL" or not evidence.get("received"):
            raise TradingError("VERIFIED_HISTORY_RECOVERY_REQUIRED")
        with self.store.transaction() as tx:
            key=f"{venue}:{instrument}"
            row=tx.get("feed_health",key,{})
            row.update(venue=venue,instrument_id=instrument,state="RECOVERED_WAITING_STREAM",recovered_at=now(),recovery_source="VENUE_BACKFILL",checked_at=now())
            row.pop("gap_since",None)
            tx.put("feed_health",key,row)
            tx.event("market-feed","STREAM_HISTORY_RECOVERED",{"venue":venue,"instrument_id":instrument})

    def drain(self,limit=500):
        with self.store.transaction(False) as tx:
            rows=tx.sql("SELECT event_id,payload FROM market_events WHERE processed=0 ORDER BY event_ts,event_id LIMIT ?",(min(1000,max(1,limit)),)).fetchall()
        completed=0
        for event_id,payload in rows:
            event=json.loads(payload);venue=event["venue"];instrument=event["instrument_id"];key=f"{venue}:{instrument}"
            instant=aware(event["ts"])
            if event["kind"]=="CANDLE":
                row={k:v for k,v in event.items() if k not in {"kind","id","data_source"}}
                import_candles(self.store,[row],event.get("data_source","VENUE_STREAM"),"official-stream-ohlc")
            if event["kind"]=="BOOK" and 0<=(datetime.now(timezone.utc)-instant).total_seconds()<=30:
                try:
                    if event.get("data_source")=="VENUE_STREAM" or self.platform.mode.value in {"PAPER","REPLAY"}:
                        self.platform.ingest_quote({**event,"event_id":event_id},event.get("data_source","VENUE_STREAM"))
                except TradingError as exc:
                    if exc.code!="OUT_OF_ORDER_QUOTE":raise
            with self.store.transaction() as tx:
                check=tx.sql("SELECT processed FROM market_events WHERE event_id=?",(event_id,)).fetchone()
                if not check or check[0]:continue
                health=tx.get("feed_health",key,{"state":"WARMING_UP"})
                old_sequence=health.get("sequence")
                seq=event.get("sequence")
                if seq is not None and old_sequence is not None:
                    if seq<old_sequence:
                        health.update(state="RECOVERY_REQUIRED",reason="REVERSED_SEQUENCE",gap_since=now())
                    elif event.get("contiguous_sequence") and seq>old_sequence+1:
                        health.update(state="RECOVERY_REQUIRED",reason="MISSING_SEQUENCE",gap_since=now())
                if seq is not None:health["sequence"]=max(seq,old_sequence or 0)
                if health.get("state")=="RECOVERED_WAITING_STREAM":health["state"]="HEALTHY"
                health.update(venue=venue,instrument_id=instrument,last_event_at=event["ts"],checked_at=now())
                tx.put("feed_health",key,health)
                if event["kind"]=="TRADE":
                    for timeframe in self.timeframes:
                        seconds=TIMEFRAMES[timeframe]
                        start=datetime.fromtimestamp(int(instant.timestamp())//seconds*seconds,timezone.utc)
                        bar_id=f"{key}:{timeframe}"
                        bar=tx.get("stream_bars",bar_id)
                        if bar and start<aware(bar["ts"]):
                            health.update(state="RECOVERY_REQUIRED",reason="LATE_TRADE_FOR_CLOSED_BAR",gap_since=now())
                            tx.put("feed_health",key,health)
                            continue
                        if bar and start>aware(bar["ts"]):
                            if bar["complete"] and aware(bar["ts"])+timedelta(seconds=seconds)<=datetime.now(timezone.utc):
                                candle={k:v for k,v in bar.items() if k not in {"id","complete","last_event_at"}}
                                candle.update(available_at=(aware(bar["ts"])+timedelta(seconds=seconds)).isoformat(),source=event.get("data_source","VENUE_STREAM"),ingested_at=now())
                                candle_key=f'{venue}:{instrument}:{timeframe}:{bar["ts"]}'
                                if not tx.get("candles",candle_key):
                                    tx.put("candles",candle_key,candle)
                                    from app.platform.research import touch_candle_generation
                                    touch_candle_generation(tx,venue,instrument,timeframe)
                                completed+=1
                            else:
                                tx.put("stream_partial_candles",bar_id+":"+bar["ts"],bar)
                            # No invented zero-volume candles across missing bars.
                            if start>aware(bar["ts"])+timedelta(seconds=seconds):
                                health.update(state="RECOVERY_REQUIRED",reason="MISSING_CANDLE_INTERVAL",gap_since=now())
                                tx.put("feed_health",key,health)
                            bar=None
                        price=money(event["price"]);quantity=money(event.get("quantity","0"))
                        if not bar:
                            previous=tx.get("stream_bucket_started",bar_id)
                            complete=bool(health["state"]=="HEALTHY" and previous and aware(previous["ts"])+timedelta(seconds=seconds)==start)
                            bar={"id":bar_id,"venue":venue,"instrument_id":instrument,"timeframe":timeframe,"ts":start.isoformat(),"open":str(price),"high":str(price),"low":str(price),"close":str(price),"volume":"0","complete":complete}
                        bar.update(high=str(max(money(bar["high"]),price)),low=str(min(money(bar["low"]),price)),close=str(price),volume=str(money(bar["volume"])+quantity),last_event_at=event["ts"])
                        # Once a complete preceding bucket rolls, the next is
                        # complete even if its first trade is after the boundary.
                        if health["state"]!="HEALTHY":bar["complete"]=False
                        if event.get("volume_quality")=="CUMULATIVE_DELTA_REQUIRES_GAP_BACKFILL":bar["complete"]=False
                        tx.put("stream_bucket_started",bar_id,{"ts":start.isoformat()})
                        tx.put("stream_bars",bar_id,bar)
                tx.sql("UPDATE market_events SET processed=1 WHERE event_id=?",(event_id,))
        return {"events_processed":len(rows),"closed_candles":completed}

    def prune(self,retention_hours=24,max_events=100000):
        cutoff=(datetime.now(timezone.utc)-timedelta(hours=max(1,retention_hours))).isoformat()
        with self.store.transaction() as tx:
            tx.sql("DELETE FROM market_events WHERE processed=1 AND received_at<?",(cutoff,))
            count=tx.sql("SELECT COUNT(*) FROM market_events").fetchone()[0]
            if count>max_events:
                tx.sql("DELETE FROM market_events WHERE event_id IN (SELECT event_id FROM market_events WHERE processed=1 ORDER BY received_at LIMIT ?)",(count-max_events,))
