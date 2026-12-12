"""Read-only decision explanations; research features do not authorize trades."""
from datetime import datetime, timezone

from app.platform.contracts import TradingError, aware
from app.platform.research import TIMEFRAMES, transaction_datasets
from app.platform.technical_analysis import analyse


def resample(rows, source_seconds, target_seconds, timeframe):
    """Derive only full, contiguous UTC crypto buckets; never fill missing bars."""
    if target_seconds < source_seconds or target_seconds % source_seconds:
        return []
    groups={}
    for row in rows:
        bucket=int(aware(row["ts"]).timestamp())//target_seconds*target_seconds
        groups.setdefault(bucket,[]).append(row)
    result=[]
    expected=target_seconds//source_seconds
    for bucket,items in sorted(groups.items()):
        items.sort(key=lambda r:r["ts"])
        if len(items)!=expected or [int(aware(r["ts"]).timestamp()) for r in items]!=list(range(bucket,bucket+target_seconds,source_seconds)):
            continue
        result.append({**items[0],"timeframe":timeframe,"ts":datetime.fromtimestamp(bucket,timezone.utc).isoformat(),
            "available_at":max(r["available_at"] for r in items),"open":items[0]["open"],"close":items[-1]["close"],
            "high":str(max(float(r["high"]) for r in items)),"low":str(min(float(r["low"]) for r in items)),
            "volume":str(sum(float(r["volume"]) for r in items)),"source":"DERIVED_CLOSED_CANDLES","lineage_sources":sorted({r["source"] for r in items})})
    return result


def report(store, venue, instrument, timeframe):
    with store.transaction(False) as tx:
        tx.prefetch(("candles","candle_resolutions","candle_revisions","worker_status","orders","instruments","configuration"))
        info=tx.get("instruments",f"{venue}:{instrument}")
        policy=tx.get("configuration","risk")
        if not info:
            raise TradingError("INVALID_ANALYSIS_INSTRUMENT_OR_TIMEFRAME")
        histories = transaction_datasets(tx,venue,instrument)
        worker = tx.get("worker_status", "automation", {})
        orders = sorted([o for o in tx.all("orders") if o["venue"]==venue and o["instrument_id"]==instrument],key=lambda o:o["ts"],reverse=True)
    rows = histories.get(timeframe,[])
    result = analyse(rows, timeframe)
    from app.platform.strategy_context import context, exit_plan
    try:
        details=context(rows,timeframe)
        result["contextual_analysis"]=details["summary"]
        try:
            result["contextual_plan"]=exit_plan(details["summary"],rows[-1]["close"],info["tick_size"],policy)
        except TradingError as error:result["contextual_plan"]={"blocked":error.code}
    except TradingError as error:result["contextual_analysis"]={"blockers":[error.code],"entry_confirmed":False}
    alignment=[]
    for target in ("1m","3m","5m","15m","30m","1h","4h","1d"):
        history=histories.get(target,[])
        derived=False
        if not history and venue=="COINDCX" and TIMEFRAMES[target]>TIMEFRAMES[timeframe]:
            history=resample(rows,TIMEFRAMES[timeframe],TIMEFRAMES[target],target)
            derived=True
        if len(history)<52:
            alignment.append({"timeframe":target,"status":"INSUFFICIENT_HISTORY","observed_bars":len(history)})
        else:
            facts=result if target==timeframe else analyse(history,target)
            alignment.append({"timeframe":target,"status":"AVAILABLE","derived":derived,"direction":facts["trend"]["direction"],"regime":facts["trend"]["regime"],"data_cutoff":facts["data_cutoff"]})
    alignment.extend({"timeframe":target,"status":"LONGER_HISTORY_AND_CALENDAR_AGGREGATION_REQUIRED"} for target in ("1w","1mo"))
    directions={r["direction"] for r in alignment if r.get("direction") and r["direction"]!="SIDEWAYS"}
    result.update(timeframe_alignment=alignment,timeframe_conflict=len(directions)>1)
    decisions = [d for d in worker.get("outcomes", []) if d.get("venue")==venue and (d.get("instrument") or d.get("instrument_id"))==instrument and d.get("timeframe","15m")==timeframe]
    result.update(venue=venue,instrument_id=instrument,last_automatic_decision=decisions[-1] if decisions else None,decision_at=worker.get("ts"),
                  last_paper_order={k:orders[0].get(k) for k in ("mode","side","status","quantity","limit_price","stop_price","target_price","planned_risk","strategy_version","model_version")} if orders else None)
    return result


def install(app, store, owner):
    from fastapi import Depends

    @app.get("/analysis")
    def analysis(venue: str, instrument_id: str, timeframe: str="15m", user=Depends(owner)):
        if venue not in {"COINDCX","UPSTOX"} or timeframe not in TIMEFRAMES:
            raise TradingError("INVALID_ANALYSIS_INSTRUMENT_OR_TIMEFRAME")
        return report(store, venue, instrument_id, timeframe)
