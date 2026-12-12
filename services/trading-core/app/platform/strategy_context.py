"""Causal technical context, regime routing and a shared volatility exit plan.

Pattern geometry is evidence, not a probability. Only closed observations feed
this module; model calibration and financial permission are separate controls.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import math
from zoneinfo import ZoneInfo

import numpy as np

from app.platform.contracts import TradingError, aware, floor_step, money
from app.platform.store import canonical
from app.platform.technical_analysis import analyse, candle_patterns, ema

VERSION = "technical-context-2"
DEFAULT_PARAMETERS = {
    "lookback": 240, "minimum_history": 220, "trend_adx": 25.0,
    "range_adx": 20.0, "trend_volume": 1.0, "breakout_volume": 1.25,
    "stop_atr": 1.5, "reward_risk": 2.0, "minimum_stop_pct": .3,
    "maximum_stop_pct": 5.0, "maximum_atr_pct": 4.0,
    "maximum_holding_bars": 12, "higher_period": 20,
}
BULLISH = {"hammer","inverted_hammer","bullish_engulfing","morning_star","piercing_line","three_white_soldiers","bullish_harami","bullish_marubozu","tweezer_bottom","dragonfly_doji"}
BEARISH = {"shooting_star","hanging_man","bearish_engulfing","evening_star","dark_cloud_cover","three_black_crows","bearish_harami","bearish_marubozu","tweezer_top","gravestone_doji"}
NEUTRAL = {"doji","long_legged_doji","spinning_top","inside_bar","outside_bar"}
CHARTS = {"double_top","double_bottom","triple_top","triple_bottom","head_and_shoulders","inverse_head_and_shoulders","ascending_triangle","descending_triangle","symmetrical_triangle","bullish_flag_or_pennant","bearish_flag_or_pennant","rising_wedge","falling_wedge","cup_and_handle","rectangle","ascending_channel","descending_channel"}
TRAPS = {"POTENTIAL_BULL_TRAP_OR_HIGH_SWEEP","POTENTIAL_BEAR_TRAP_OR_LOW_SWEEP","ABNORMAL_PRICE_RANGE","LOW_VOLUME_BREAKOUT"}


def parameters(overrides=None):
    if overrides is not None and (not isinstance(overrides,dict) or set(overrides)-set(DEFAULT_PARAMETERS)):
        raise TradingError("INVALID_CONTEXT_PARAMETERS")
    result={**DEFAULT_PARAMETERS,**(overrides or {})}
    bounds={"lookback":(220,1000),"minimum_history":(220,1000),"trend_adx":(20,40),"range_adx":(10,25),
            "trend_volume":(1,3),"breakout_volume":(1,4),"stop_atr":(1,4),"reward_risk":(1.5,4),
            "minimum_stop_pct":(.1,2),"maximum_stop_pct":(1,8),"maximum_atr_pct":(.5,8),
            "maximum_holding_bars":(2,48),"higher_period":(14,50)}
    for key,(low,high) in bounds.items():
        value=result[key]
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or not low<=value<=high:
            raise TradingError("INVALID_CONTEXT_PARAMETERS",key)
    for key in ("lookback","minimum_history","maximum_holding_bars","higher_period"):
        if int(result[key])!=result[key]:raise TradingError("INVALID_CONTEXT_PARAMETERS",key)
        result[key]=int(result[key])
    if result["lookback"]<result["minimum_history"] or result["range_adx"]>=result["trend_adx"] or result["minimum_stop_pct"]>=result["maximum_stop_pct"]:
        raise TradingError("INVALID_CONTEXT_PARAMETERS")
    return result


def parameter_hash(settings):
    return hashlib.sha256(canonical({"version":VERSION,"parameters":parameters(settings)}).encode()).hexdigest()


def aggregate_closed(rows, source_seconds, target_seconds, timeframe):
    """Full UTC crypto buckets or NSE buckets anchored at 09:15 IST.

    A shortened final NSE hourly bucket is not presented as a full hour.
    """
    if target_seconds<source_seconds or target_seconds%source_seconds:return []
    groups={};stock=bool(rows and rows[-1].get("venue")=="UPSTOX")
    for row in rows:
        stamp=aware(row["ts"])
        if stock:
            local=stamp.astimezone(ZoneInfo("Asia/Kolkata"))
            anchor=local.replace(hour=9,minute=15,second=0,microsecond=0)
            offset=(local-anchor).total_seconds()
            if offset<0 or offset>=22500:continue
            bucket=int(anchor.timestamp())+int(offset//target_seconds)*target_seconds
            if bucket+target_seconds>anchor.timestamp()+22500:continue
        else:bucket=int(stamp.timestamp())//target_seconds*target_seconds
        groups.setdefault(bucket,[]).append(row)
    result=[];expected=target_seconds//source_seconds
    for bucket,items in sorted(groups.items()):
        items=sorted(items,key=lambda r:r["ts"])
        timestamps=[int(aware(r["ts"]).timestamp()) for r in items]
        if len(items)!=expected or timestamps!=list(range(bucket,bucket+target_seconds,source_seconds)):continue
        result.append({**items[0],"timeframe":timeframe,"ts":datetime.fromtimestamp(bucket,timezone.utc).isoformat(),
                       "available_at":max(items,key=lambda r:aware(r["available_at"]))["available_at"],
                       "open":items[0]["open"],"close":items[-1]["close"],"high":str(max(money(r["high"]) for r in items)),
                       "low":str(min(money(r["low"]) for r in items)),"volume":str(sum((money(r["volume"]) for r in items),Decimal(0))),
                       "source":"DERIVED_CLOSED_CANDLES","lineage_sources":sorted({r["source"] for r in items})})
    return result


def _gaps(rows,seconds):
    count=0
    for previous,current in zip(rows,rows[1:]):
        a,b=aware(previous["ts"]),aware(current["ts"])
        if (b-a).total_seconds()==seconds:continue
        if current.get("venue")=="UPSTOX":
            left,right=(d.astimezone(ZoneInfo("Asia/Kolkata")) for d in (a,b))
            if left.date()<right.date() and (left.hour,left.minute)>=(15,0) and (right.hour,right.minute)==(9,15):continue
        count+=1
    return count


def context(rows,timeframe,settings=None,as_of=None):
    from app.platform.research import TIMEFRAMES
    cfg=parameters(settings)
    if timeframe not in TIMEFRAMES:raise TradingError("UNSUPPORTED_TIMEFRAME")
    if not rows:raise TradingError("INSUFFICIENT_CONTEXT_HISTORY")
    cutoff=aware(as_of) if as_of is not None else aware(rows[-1]["available_at"])
    history=sorted([r for r in rows if aware(r["available_at"])<=cutoff and aware(r["ts"])+timedelta(seconds=TIMEFRAMES[timeframe])<=cutoff],key=lambda r:aware(r["ts"]))[-cfg["lookback"]:]
    if len(history)<cfg["minimum_history"]:raise TradingError("INSUFFICIENT_CONTEXT_HISTORY")
    if len({r["ts"] for r in history})!=len(history):raise TradingError("DUPLICATE_CONTEXT_CANDLES")
    facts=analyse(history,timeframe,cutoff)
    last,previous=history[-1],history[-2]
    price=float(last["close"]);atr=facts["indicators"]["atr14"]
    if atr<=0:raise TradingError("CONTEXT_VOLATILITY_UNAVAILABLE")
    patterns={r["name"] for r in facts["candlestick_patterns"]}
    prior_patterns={r["name"] for r in candle_patterns(history[:-1])}
    bullish_confirmation=bool(prior_patterns&(BULLISH|NEUTRAL)) and price>float(previous["high"])
    bearish_confirmation=bool(prior_patterns&(BEARISH|NEUTRAL)) and price<float(previous["low"])
    higher={"available":False,"direction":"UNAVAILABLE","reason":"INSUFFICIENT_FULL_HIGHER_TIMEFRAME_BARS"}
    target={"1m":("5m",300),"3m":("15m",900),"5m":("30m",1800),"15m":("1h",3600),"30m":("4h",14400),"1h":("4h",14400)}.get(timeframe)
    if target:
        bars=aggregate_closed(history,TIMEFRAMES[timeframe],target[1],target[0])
        if len(bars)>=cfg["higher_period"]:
            closes=[float(r["close"]) for r in bars];average=ema(closes,cfg["higher_period"])
            direction="UPTREND" if closes[-1]>average[-1]>average[-3] else "DOWNTREND" if closes[-1]<average[-1]<average[-3] else "SIDEWAYS"
            higher={"available":True,"direction":direction,"timeframe":target[0],"closed_bars":len(bars),"data_cutoff":bars[-1]["available_at"]}
    levels=facts["levels"];trend=facts["trend"];indicators=facts["indicators"];volume=facts["volume"]
    adx=trend["adx14"];rv=volume["relative_volume20"]
    high=float(max(money(r["high"]) for r in history[-26:-6]))
    breakout=any(float(r["close"])>high for r in history[-6:-1])
    retest=breakout and float(last["low"])<=high+.25*atr and price>high and price>float(last["open"])
    pullback=float(last["low"])<=indicators["ema20"]+.25*atr and price>indicators["ema20"] and price>float(previous["close"])
    range_entry=price<=levels["horizontal_support"]+atr and indicators["rsi14"]<45 and price>float(previous["close"])
    regime="HIGH_VOLATILITY" if atr/price*100>cfg["maximum_atr_pct"] else "STRONG_UPTREND" if trend["direction"]=="UPTREND" and adx>=cfg["trend_adx"] else "DOWNTREND" if trend["direction"]=="DOWNTREND" else "RANGE" if adx<=cfg["range_adx"] else "TRANSITION"
    strategy=None;confirmations=[]
    if regime=="STRONG_UPTREND":
        if retest and rv is not None and rv>=cfg["breakout_volume"]:strategy="BREAKOUT_RETEST";confirmations=["UPTREND_AND_ADX","CLOSED_BREAKOUT_AND_RETEST","RELATIVE_VOLUME"]
        elif pullback and rv is not None and rv>=cfg["trend_volume"] and (bullish_confirmation or indicators["macd_histogram"]>0):strategy="TREND_PULLBACK";confirmations=["UPTREND_AND_ADX","EMA_PULLBACK_RECLAIM","VOLUME_AND_MOMENTUM"]
    elif regime=="RANGE" and range_entry and bullish_confirmation and rv is not None and rv>=1:
        strategy="RANGE_REVERSION";confirmations=["RANGE_REGIME","SUPPORT_LOCATION","CONFIRMED_CANDLE_AND_VOLUME"]
    blockers=[]
    if _gaps(history,TIMEFRAMES[timeframe]):blockers.append("CONTEXT_HISTORY_GAPS")
    if not higher["available"]:blockers.append("HIGHER_TIMEFRAME_UNAVAILABLE")
    elif higher["direction"]=="DOWNTREND":blockers.append("HIGHER_TIMEFRAME_CONFLICT")
    if regime in {"HIGH_VOLATILITY","DOWNTREND","TRANSITION"}:blockers.append("UNSUITABLE_MARKET_REGIME")
    if set(facts["trap_signals"])&{"POTENTIAL_BULL_TRAP_OR_HIGH_SWEEP","ABNORMAL_PRICE_RANGE","LOW_VOLUME_BREAKOUT"}:blockers.append("MARKET_TRAP_WARNING")
    if bearish_confirmation:blockers.append("CONFIRMED_BEARISH_CANDLE")
    if strategy is None:blockers.append("NO_CONFIRMED_CONTEXT_SETUP")
    summary={"version":VERSION,"parameter_hash":parameter_hash(cfg),"data_cutoff":history[-1]["available_at"],"regime":regime,"strategy":strategy,
             "higher_timeframe":higher,"candlestick_candidates":sorted(patterns),"bullish_candle_confirmed":bullish_confirmation,"bearish_candle_confirmed":bearish_confirmation,
             "chart_patterns":facts["chart_pattern_candidates"],"trap_signals":facts["trap_signals"],"independent_confirmations":confirmations,"blockers":blockers,"entry_confirmed":not blockers,
             "atr":atr,"reference_price":price,"support":levels["horizontal_support"],"resistance":levels["horizontal_resistance"],"estimated_volume_pressure":volume["estimated_buy_pressure"],
             "volume_pressure_provenance":volume["pressure_provenance"],"unavailable_inputs":["VERIFIED_AGGRESSOR_VOLUME_DELTA","LICENSED_NEWS_AND_EVENT_FEED","DERIVATIVES_NOT_TRADED"]}
    values={"atr_pct":atr/price,"adx":adx/100,"plus_di":trend["plus_di14"]/100,"minus_di":trend["minus_di14"]/100,
            "relative_volume":math.log1p(max(0,rv or 0)),"rsi":indicators["rsi14"]/100,"stochastic_rsi":indicators["stochastic_rsi14"]/100,
            "mfi":indicators["mfi14"]/100,"cci":float(np.clip(indicators["cci20"]/200,-10,10)),"macd":indicators["macd"]/price,
            "macd_histogram":indicators["macd_histogram"]/price,"support_atr_distance":(price-levels["horizontal_support"])/atr,
            "resistance_atr_distance":(levels["horizontal_resistance"]-price)/atr,"support_touches":levels["support_touches"]/60,
            "resistance_touches":levels["resistance_touches"]/60,"higher_up":float(higher["direction"]=="UPTREND"),"higher_down":float(higher["direction"]=="DOWNTREND"),
            "bullish_confirmation":float(bullish_confirmation),"bearish_confirmation":float(bearish_confirmation),"volume_pressure_estimate":volume["estimated_buy_pressure"] or 0}
    values["normalized_obv"]=volume["obv"]/max(1,sum(float(r["volume"]) for r in history))
    for name in ("ema9","ema20","ema50","ema100","ema200","sma20","supertrend_atr14_multiplier3","parabolic_sar"):
        value=indicators.get(name);values[name+"_distance"]=(price/value-1) if value and value>0 else 0;values[name+"_available"]=float(value is not None)
    for name in ("session_vwap","anchored_vwap"):
        value=volume.get(name);values[name+"_distance"]=(price/value-1) if value and value>0 else 0;values[name+"_available"]=float(value is not None)
    bands=indicators["bollinger20"];width=bands["upper"]-bands["lower"]
    values.update(bollinger_position=(price-bands["lower"])/width if width>0 else .5,bollinger_width=width/price)
    cloud=indicators["ichimoku"]
    for name,value in cloud.items():
        if isinstance(value,(int,float)):values["ichimoku_"+name]=(price-value)/price
    for name,value in facts["structure"].items():values["structure_"+name]=float(value)
    for name in sorted(BULLISH|BEARISH|NEUTRAL):values["candle_"+name]=float(name in patterns)
    chart_by_name={r["name"]:r for r in facts["chart_pattern_candidates"]}
    for name in sorted(CHARTS):
        item=chart_by_name.get(name);values["chart_"+name]=float(item is not None);values["confirmed_chart_"+name]=float(bool(item and item["status"]=="NECKLINE_OR_BOUNDARY_CONFIRMED"))
    for name in sorted(TRAPS):values["trap_"+name.lower()]=float(name in facts["trap_signals"])
    for name in ("TREND_PULLBACK","BREAKOUT_RETEST","RANGE_REVERSION"):values["strategy_"+name.lower()]=float(strategy==name)
    if not all(math.isfinite(v) for v in values.values()):raise TradingError("INVALID_CONTEXT_FEATURES")
    return {"summary":summary,"features":values,"parameters":cfg,"facts":facts}


def exit_plan(evidence,entry,tick,policy,settings=None,require_room=True):
    cfg=parameters(settings);price=money(entry,True);step=money(tick,True)
    atr=money(evidence["atr"],True)
    distance=max(atr*money(cfg["stop_atr"]),price*money(cfg["minimum_stop_pct"])/100,step*2)
    if distance/price*100>money(cfg["maximum_stop_pct"]):raise TradingError("STOP_DISTANCE_EXCEEDS_STRATEGY_LIMIT")
    if abs(price/money(evidence["reference_price"],True)-1)>Decimal(".03"):raise TradingError("CONTEXT_PRICE_MOVED")
    stop=floor_step(price-distance,step)
    rr=max(money(cfg["reward_risk"]),money(policy.get("minimum_price_reward_risk","1.5")))
    target=floor_step(price+(price-stop)*rr,step)+step
    if not 0<stop<price<target:raise TradingError("INVALID_CONTEXT_EXIT_PLAN")
    if require_room and evidence.get("strategy")!="BREAKOUT_RETEST":
        resistance=money(evidence["resistance"],True)
        if price<resistance<target:raise TradingError("INSUFFICIENT_ROOM_TO_RESISTANCE")
    return {"stop_price":str(stop),"target_price":str(target),"risk_distance":str(price-stop),"reward_risk":str((target-price)/(price-stop)),
            "maximum_holding_bars":cfg["maximum_holding_bars"],"version":VERSION}
