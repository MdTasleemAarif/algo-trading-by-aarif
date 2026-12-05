"""Deterministic, closed-candle research facts. Scores are not probabilities.

All geometric patterns are candidates requiring subsequent confirmation. No
indicator from this module authorizes an order or promotes a trading model.
"""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import numpy as np

from app.platform.contracts import TradingError, aware
from app.platform.research import TIMEFRAMES

VERSION = "closed-candle-analysis-1"


def ema(values, length):
    values = np.asarray(values, dtype=float)
    result = np.empty(len(values))
    result[0] = values[0]
    alpha = 2 / (length + 1)
    for index in range(1, len(values)):
        result[index] = alpha * values[index] + (1-alpha) * result[index-1]
    return result


def rma(values, length):
    values = np.asarray(values, dtype=float)
    result = np.empty(len(values)); result[0] = values[0]
    for index in range(1, len(values)):
        result[index] = (values[index] + (length-1)*result[index-1]) / length
    return result


def candle_patterns(rows):
    if len(rows) < 3:
        return []
    a,b,c = rows[-3:]
    def shape(row):
        o,h,l,x = (float(row[k]) for k in ("open","high","low","close"))
        width = max(h-l, 1e-12); body=abs(x-o)
        return {"o":o,"h":h,"l":l,"c":x,"body":body,"range":width,"upper":h-max(o,x),"lower":min(o,x)-l,"bull":x>o,"bear":x<o}
    x,y,z = map(shape,(a,b,c))
    previous = [float(r["close"]) for r in rows[-12:-1]]
    trend = "down" if previous[-1]<previous[0] else "up" if previous[-1]>previous[0] else "flat"
    tolerance = max(z["range"]*.10, z["c"]*.0005)
    small = z["body"] <= z["range"]*.1
    body = max(z["body"],z["range"]*.03)
    lower_hammer = z["lower"] >= 2*body and z["upper"] <= body and z["body"]<=.4*z["range"]
    upper_hammer = z["upper"] >= 2*body and z["lower"] <= body and z["body"]<=.4*z["range"]
    tests = {
        "doji":small, "dragonfly_doji":small and z["lower"]>.6*z["range"] and z["upper"]<.1*z["range"],
        "gravestone_doji":small and z["upper"]>.6*z["range"] and z["lower"]<.1*z["range"],
        "long_legged_doji":small and min(z["upper"],z["lower"])>.3*z["range"],
        "spinning_top":.1*z["range"]<z["body"]<=.3*z["range"] and min(z["upper"],z["lower"])>z["body"],
        "hammer":lower_hammer and trend=="down", "hanging_man":lower_hammer and trend=="up",
        "inverted_hammer":upper_hammer and trend=="down", "shooting_star":upper_hammer and trend=="up",
        "bullish_engulfing":trend=="down" and y["bear"] and z["bull"] and z["o"]<=y["c"] and z["c"]>=y["o"],
        "bearish_engulfing":trend=="up" and y["bull"] and z["bear"] and z["o"]>=y["c"] and z["c"]<=y["o"],
        "bullish_harami":trend=="down" and y["bear"] and z["bull"] and z["o"]>y["c"] and z["c"]<y["o"],
        "bearish_harami":trend=="up" and y["bull"] and z["bear"] and z["o"]<y["c"] and z["c"]>y["o"],
        "bullish_marubozu":z["bull"] and z["body"]>=.9*z["range"],
        "bearish_marubozu":z["bear"] and z["body"]>=.9*z["range"],
        "tweezer_bottom":trend=="down" and y["bear"] and z["bull"] and abs(y["l"]-z["l"])<=tolerance,
        "tweezer_top":trend=="up" and y["bull"] and z["bear"] and abs(y["h"]-z["h"])<=tolerance,
        "piercing_line":trend=="down" and y["bear"] and z["bull"] and z["o"]<=y["c"] and (y["o"]+y["c"])/2<z["c"]<y["o"],
        "dark_cloud_cover":trend=="up" and y["bull"] and z["bear"] and z["o"]>=y["c"] and y["o"]<z["c"]<(y["o"]+y["c"])/2,
        "morning_star":x["bear"] and y["body"]<x["body"]*.35 and max(y["o"],y["c"])<x["o"] and z["bull"] and z["c"]>(x["o"]+x["c"])/2,
        "evening_star":x["bull"] and y["body"]<x["body"]*.35 and min(y["o"],y["c"])>x["o"] and z["bear"] and z["c"]<(x["o"]+x["c"])/2,
        "three_white_soldiers":all(v["bull"] and v["body"]>.5*v["range"] for v in (x,y,z)) and x["c"]<y["c"]<z["c"] and x["o"]<=y["o"]<=x["c"] and y["o"]<=z["o"]<=y["c"],
        "three_black_crows":all(v["bear"] and v["body"]>.5*v["range"] for v in (x,y,z)) and x["c"]>y["c"]>z["c"] and x["c"]<=y["o"]<=x["o"] and y["c"]<=z["o"]<=y["o"],
        "inside_bar":z["h"]<y["h"] and z["l"]>y["l"],
        "outside_bar":z["h"]>y["h"] and z["l"]<y["l"],
    }
    volume = float(c["volume"])
    average = float(np.mean([float(r["volume"]) for r in rows[-21:-1]])) if len(rows)>3 else 0
    return [{"name":name,"status":"CANDIDATE","prior_trend":trend,"relative_volume":volume/average if average>0 else None,
             "confirmation":"A subsequent closed candle must confirm direction; geometry alone is not an entry"} for name,found in tests.items() if found]


def analyse(rows, timeframe="15m", as_of=None):
    if timeframe not in TIMEFRAMES:
        raise TradingError("UNSUPPORTED_TIMEFRAME")
    current = as_of or datetime.now(timezone.utc)
    rows = sorted([r for r in rows if aware(r["available_at"])<=current and aware(r["ts"]).timestamp()+TIMEFRAMES[timeframe]<=current.timestamp()],key=lambda r:aware(r["ts"]))[-2000:]
    if len(rows)<52:
        raise TradingError("INSUFFICIENT_ANALYSIS_HISTORY", "At least 52 closed candles are required")
    timestamps=[aware(r["ts"]).timestamp() for r in rows]
    if len(timestamps)!=len(set(timestamps)):
        raise TradingError("DUPLICATE_ANALYSIS_CANDLES")
    o,h,l,c,v = (np.asarray([float(r[k]) for r in rows]) for k in ("open","high","low","close","volume"))
    if not all(np.isfinite(a).all() for a in (o,h,l,c,v)) or np.any(l<=0) or np.any(v<0) or np.any(h<np.maximum(o,c)) or np.any(l>np.minimum(o,c)):
        raise TradingError("INVALID_OHLCV")
    delta=np.diff(c,prepend=c[0]); gain=rma(np.maximum(delta,0),14);loss=rma(np.maximum(-delta,0),14)
    rsi=np.asarray([100 if b==0 and a>0 else 50 if a==b==0 else 100-100/(1+a/max(b,1e-15)) for a,b in zip(gain,loss)])
    tr=np.maximum(h-l,np.maximum(abs(h-np.r_[c[0],c[:-1]]),abs(l-np.r_[c[0],c[:-1]])));atr=rma(tr,14)
    up=np.diff(h,prepend=h[0]);down=-np.diff(l,prepend=l[0])
    plus=100*rma(np.where((up>down)&(up>0),up,0),14)/np.maximum(atr,1e-15)
    minus=100*rma(np.where((down>up)&(down>0),down,0),14)/np.maximum(atr,1e-15)
    adx=rma(100*abs(plus-minus)/np.maximum(plus+minus,1e-15),14)
    macd=ema(c,12)-ema(c,26);signal=ema(macd,9)
    typical=(h+l+c)/3;volsum=float(v.sum())
    stoch_rsi=100*(rsi[-1]-min(rsi[-14:]))/max(max(rsi[-14:])-min(rsi[-14:]),1e-15)
    flows=typical*v;movement=np.diff(typical,prepend=typical[0])
    positive=float(flows[-14:][movement[-14:]>0].sum());negative=float(flows[-14:][movement[-14:]<0].sum())
    mfi=100 if negative==0 and positive>0 else 50 if positive==negative==0 else 100-100/(1+positive/max(negative,1e-15))
    tp20=typical[-20:];deviation=float(np.mean(abs(tp20-np.mean(tp20))))
    sma20=float(c[-20:].mean());sd20=float(c[-20:].std(ddof=0))
    e20,e50=ema(c,20),ema(c,50)
    direction="UPTREND" if c[-1]>e20[-1]>e50[-1] and e20[-1]>e20[-4] else "DOWNTREND" if c[-1]<e20[-1]<e50[-1] and e20[-1]<e20[-4] else "SIDEWAYS"
    regime="STRONG_TREND" if adx[-1]>=25 and direction!="SIDEWAYS" else "RANGE_OR_WEAK_TREND"
    prior_high=float(h[-21:-1].max());prior_low=float(l[-21:-1].min())
    relative_volume=float(v[-1]/v[-21:-1].mean()) if v[-21:-1].mean()>0 else None
    candle_range=max(float(h[-1]-l[-1]),1e-15)
    pressure=float((c[-1]-l[-1])/candle_range) if h[-1]>l[-1] else None
    obv=np.cumsum(np.sign(delta)*v)
    upper_band=(h+l)/2+3*atr;lower_band=(h+l)/2-3*atr
    supertrend=np.zeros(len(c));trend_up=True
    for i in range(1,len(c)):
        upper_band[i]=min(upper_band[i],upper_band[i-1]) if c[i-1]<=upper_band[i-1] else upper_band[i]
        lower_band[i]=max(lower_band[i],lower_band[i-1]) if c[i-1]>=lower_band[i-1] else lower_band[i]
        if c[i]>upper_band[i-1]:trend_up=True
        elif c[i]<lower_band[i-1]:trend_up=False
        supertrend[i]=lower_band[i] if trend_up else upper_band[i]
    sar=float(l[0]);extreme=float(h[0]);accel=.02;bull=True
    for i in range(1,len(c)):
        sar=sar+accel*(extreme-sar)
        if bull:
            sar=min(sar,float(l[i-1]),float(l[max(0,i-2)]))
            if l[i]<sar:bull=False;sar=extreme;extreme=float(l[i]);accel=.02
            elif h[i]>extreme:extreme=float(h[i]);accel=min(.2,accel+.02)
        else:
            sar=max(sar,float(h[i-1]),float(h[max(0,i-2)]))
            if h[i]>sar:bull=True;sar=extreme;extreme=float(h[i]);accel=.02
            elif l[i]<extreme:extreme=float(l[i]);accel=min(.2,accel+.02)
    tenkan=float((h[-9:].max()+l[-9:].min())/2);kijun=float((h[-26:].max()+l[-26:].min())/2)
    swing_highs=[i for i in range(2,len(c)-2) if h[i]>h[i-2:i].max() and h[i]>=h[i+1:i+3].max()]
    swing_lows=[i for i in range(2,len(c)-2) if l[i]<l[i-2:i].min() and l[i]<=l[i+1:i+3].min()]
    levels={"horizontal_support":prior_low,"horizontal_resistance":prior_high,"dynamic_ema20":float(e20[-1]),"range_midpoint":(prior_high+prior_low)/2,
            "fibonacci_retracement":{str(q):prior_high-(prior_high-prior_low)*q for q in (.236,.382,.5,.618,.786)},
            "fibonacci_extensions":{str(q):prior_low+(prior_high-prior_low)*q for q in (1.272,1.618)},
            "confirmed_swing_highs":[{"ts":rows[i]["ts"],"price":float(h[i])} for i in swing_highs[-5:]],
            "confirmed_swing_lows":[{"ts":rows[i]["ts"],"price":float(l[i])} for i in swing_lows[-5:]]}
    price_step=10**(len(str(int(c[-1])))-2) if c[-1]>=10 else 10**(-2)
    levels["psychological_grid"]={"step":price_step,"below":float(np.floor(c[-1]/price_step)*price_step),"above":float(np.ceil(c[-1]/price_step)*price_step)}
    levels["support_touches"]=sum(abs(float(value)-prior_low)<=float(atr[-1])*.25 for value in l[-60:])
    levels["resistance_touches"]=sum(abs(float(value)-prior_high)<=float(atr[-1])*.25 for value in h[-60:])
    zone=ZoneInfo("Asia/Kolkata") if rows[-1].get("venue")=="UPSTOX" else timezone.utc
    dates=[aware(r["ts"]).astimezone(zone).date() for r in rows]
    today=dates[-1];previous_dates=sorted(set(dates)-{today})
    session_indices=[i for i,date in enumerate(dates) if date==today]
    session_volume=float(v[session_indices].sum())
    if previous_dates:
        indices=[i for i,date in enumerate(dates) if date==previous_dates[-1]]
        ph,pl,pc=float(h[indices].max()),float(l[indices].min()),float(c[indices[-1]])
        pivot=(ph+pl+pc)/3
        levels["previous_observed_day"]={"date":str(previous_dates[-1]),"high":ph,"low":pl,"close":pc,"observed_bars":len(indices),"full_session_coverage_verified":False}
        levels["previous_day_floor_pivots"]={"pivot":pivot,"r1":2*pivot-pl,"s1":2*pivot-ph,"r2":pivot+ph-pl,"s2":pivot-ph+pl}
    week=today.isocalendar()[:2]
    previous_weeks=sorted({d.isocalendar()[:2] for d in dates}-{week})
    if previous_weeks:
        indices=[i for i,date in enumerate(dates) if date.isocalendar()[:2]==previous_weeks[-1]]
        levels["previous_observed_week"]={"high":float(h[indices].max()),"low":float(l[indices].min()),"observed_bars":len(indices),"full_week_coverage_verified":False}
    chart_patterns=[]
    tolerance=max(float(atr[-1])*.5,float(c[-1])*.003)
    def pattern(name,confirmed=False):
        chart_patterns.append({"name":name,"status":"NECKLINE_OR_BOUNDARY_CONFIRMED" if confirmed else "GEOMETRIC_CANDIDATE","tolerance":tolerance,"not_a_trade_signal":True})
    if len(swing_highs)>=2:
        a,b=swing_highs[-2:];neck=float(l[a:b+1].min())
        if abs(float(h[a]-h[b]))<=tolerance and min(h[a],h[b])-neck>=atr[-1]:pattern("double_top",c[-1]<neck)
    if len(swing_lows)>=2:
        a,b=swing_lows[-2:];neck=float(h[a:b+1].max())
        if abs(float(l[a]-l[b]))<=tolerance and neck-max(l[a],l[b])>=atr[-1]:pattern("double_bottom",c[-1]>neck)
    if len(swing_highs)>=3:
        a,b,d=swing_highs[-3:]
        if max(h[[a,b,d]])-min(h[[a,b,d]])<=tolerance:pattern("triple_top",c[-1]<l[a:d+1].min())
        if abs(h[a]-h[d])<=tolerance and h[b]>max(h[a],h[d])+atr[-1]*.5:pattern("head_and_shoulders",c[-1]<min(l[a:b+1].min(),l[b:d+1].min()))
    if len(swing_lows)>=3:
        a,b,d=swing_lows[-3:]
        if max(l[[a,b,d]])-min(l[[a,b,d]])<=tolerance:pattern("triple_bottom",c[-1]>h[a:d+1].max())
        if abs(l[a]-l[d])<=tolerance and l[b]<min(l[a],l[d])-atr[-1]*.5:pattern("inverse_head_and_shoulders",c[-1]>max(h[a:b+1].max(),h[b:d+1].max()))
    if len(swing_highs)>=3 and len(swing_lows)>=3:
        hi=swing_highs[-3:];lo=swing_lows[-3:]
        hs,hi0=np.polyfit(hi,h[hi],1);ls,li0=np.polyfit(lo,l[lo],1)
        flat=float(atr[-1])*.03
        levels["swing_trendlines"]={"resistance_now":float(hs*(len(c)-1)+hi0),"support_now":float(ls*(len(c)-1)+li0),"resistance_slope_per_bar":float(hs),"support_slope_per_bar":float(ls)}
        if abs(hs)<=flat and ls>flat:pattern("ascending_triangle")
        if abs(ls)<=flat and hs<-flat:pattern("descending_triangle")
        if hs<-flat and ls>flat:pattern("symmetrical_triangle")
        if 0<hs<ls:pattern("rising_wedge")
        if hs<ls<0:pattern("falling_wedge")
        if abs(hs-ls)<=flat:
            pattern("ascending_channel" if hs>flat else "descending_channel" if hs<-flat else "rectangle")
    impulse=float(c[-7]-c[-17]);consolidation=float(h[-6:].max()-l[-6:].min())
    retracement=float((c[-7]-c[-1])/impulse) if impulse else 0
    if abs(impulse)>3*atr[-1] and consolidation<abs(impulse)*.5 and 0<=retracement<.5:
        pattern("bullish_flag_or_pennant" if impulse>0 else "bearish_flag_or_pennant")
    cup=c[-35:-5];bottom=int(np.argmin(cup));depth=float(min(cup[0],cup[-1])-cup.min())
    if 7<=bottom<=22 and abs(cup[0]-cup[-1])<=tolerance and depth>2*atr[-1] and c[-6:].min()>cup[-1]-.5*depth:
        pattern("cup_and_handle")
    structure={"higher_high":len(swing_highs)>1 and bool(h[swing_highs[-1]]>h[swing_highs[-2]]),"lower_high":len(swing_highs)>1 and bool(h[swing_highs[-1]]<h[swing_highs[-2]]),
               "higher_low":len(swing_lows)>1 and bool(l[swing_lows[-1]]>l[swing_lows[-2]]),"lower_low":len(swing_lows)>1 and bool(l[swing_lows[-1]]<l[swing_lows[-2]]),
               "breakout_up":bool(c[-1]>prior_high),"breakout_down":bool(c[-1]<prior_low),
               "bullish_fvg_candidate":bool(l[-1]>h[-3]),"bearish_fvg_candidate":bool(h[-1]<l[-3]),
               "gap_up":bool(o[-1]>h[-2]),"gap_down":bool(o[-1]<l[-2])}
    traps=[]
    if h[-1]>prior_high and c[-1]<prior_high:traps.append("POTENTIAL_BULL_TRAP_OR_HIGH_SWEEP")
    if l[-1]<prior_low and c[-1]>prior_low:traps.append("POTENTIAL_BEAR_TRAP_OR_LOW_SWEEP")
    if tr[-1]>3*atr[-1]:traps.append("ABNORMAL_PRICE_RANGE")
    if (structure["breakout_up"] or structure["breakout_down"]) and relative_volume is not None and relative_volume<1:traps.append("LOW_VOLUME_BREAKOUT")
    crossovers=[]
    if e20[-2]<=e50[-2] and e20[-1]>e50[-1]:crossovers.append("EMA20_ABOVE_EMA50")
    if e20[-2]>=e50[-2] and e20[-1]<e50[-1]:crossovers.append("EMA20_BELOW_EMA50")
    if macd[-2]<=signal[-2] and macd[-1]>signal[-1]:crossovers.append("MACD_ABOVE_SIGNAL")
    if macd[-2]>=signal[-2] and macd[-1]<signal[-1]:crossovers.append("MACD_BELOW_SIGNAL")
    return {"version":VERSION,"timeframe":timeframe,"closed_candles":len(rows),"data_cutoff":rows[-1]["available_at"],"sources":sorted({r["source"] for r in rows}),
        "data_quality":{"closed_only":True,"stale":current.timestamp()-aware(rows[-1]["available_at"]).timestamp()>2*TIMEFRAMES[timeframe],"gaps":sum(b-a!=TIMEFRAMES[timeframe] for a,b in zip(timestamps,timestamps[1:])),"gap_note":"Session breaks or missing observations are counted, never filled with invented bars"},
        "trend":{"direction":direction,"regime":regime,"adx14":float(adx[-1]),"plus_di14":float(plus[-1]),"minus_di14":float(minus[-1])},
        "indicators":{"rsi14":float(rsi[-1]),"macd":float(macd[-1]),"macd_signal":float(signal[-1]),"macd_histogram":float(macd[-1]-signal[-1]),
            **{f"ema{n}":float(ema(c,n)[-1]) if len(c)>=n else None for n in (9,20,50,100,200)},"sma20":sma20,
            "atr14":float(atr[-1]),"bollinger20":{"lower":sma20-2*sd20,"middle":sma20,"upper":sma20+2*sd20},
            "stochastic_rsi14":float(stoch_rsi),"mfi14":mfi,"cci20":float((typical[-1]-tp20.mean())/(.015*deviation)) if deviation>0 else 0,
            "supertrend_atr14_multiplier3":float(supertrend[-1]),"parabolic_sar":sar,
            "ichimoku":{"tenkan9":tenkan,"kijun26":kijun,"leading_span_a_unshifted":(tenkan+kijun)/2,"leading_span_b_unshifted":float((h[-52:].max()+l[-52:].min())/2),"note":"Unshifted current components; no future data"},"crossovers":crossovers},
        "levels":levels,"structure":structure,"candlestick_patterns":candle_patterns(rows),"chart_pattern_candidates":chart_patterns,"trap_signals":traps,
        "volume":{"obv":float(obv[-1]),"relative_volume20":relative_volume,"abnormal_spike":bool(relative_volume is not None and relative_volume>3),
            "session_vwap":float(np.dot(typical[session_indices],v[session_indices])/session_volume) if session_volume>0 else None,
            "anchored_vwap":float(np.dot(typical,v)/volsum) if volsum>0 else None,"anchor":rows[0]["ts"],"anchor_note":"First supplied candle, not an inferred event anchor",
            "estimated_buy_pressure":pressure,"pressure_provenance":"Close location within candle; estimated, not verified aggressor volume",
            "volume_delta":None,"cvd":None,"unavailable_reason":"Verified trade-side tape is required"},
        "execution_authority":False,"definitions":{"ema_alpha":"2/(length+1)","rma_alpha":"1/length","smoothing_seed":"First observation; warmup/history length is explicit","supertrend":"ATR14 bands, multiplier 3, prior-band continuation","parabolic_sar":"Initial uptrend, acceleration 0.02 to 0.20, increment 0.02","chart_pattern_tolerance":"max(0.5*ATR14,0.003*close)","swing_confirmation":"2 closed bars on each side"},
        "limitations":["Indicators and geometric candidates are research facts, not a profitable strategy or a calibrated confidence score","Confirmed pivots use two subsequent CLOSED bars; developing patterns require later confirmation","All execution still requires a separately validated model and deterministic risk approval"]}
