"""Cost-aware, purged research for the same contextual entry/exit contract.

All outputs are historical simulations, never actual trades or promised income.
No holdout result is used to tune the frozen strategy parameters.
"""
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
from uuid import uuid4

import numpy as np

from app.platform.contracts import TradingError, aware, floor_step, money
from app.platform.store import canonical, now
from app.platform.strategy_context import VERSION, context, exit_plan, parameters, parameter_hash


def is_contextual(model):
    return model.get("artifact",{}).get("feature_pipeline")==VERSION


def _entry_allowed(row):
    if row["venue"]!="UPSTOX":return True
    from zoneinfo import ZoneInfo
    stamp=aware(row["ts"]).astimezone(ZoneInfo("Asia/Kolkata"))
    return (9,25)<=(stamp.hour,stamp.minute)<(15,0)


def _execution_inputs(info,policy,costs,stress=False):
    return {"tick":money(info["tick_size"],True),"step":money(info["qty_step"],True),"minimum_qty":money(info["min_qty"],True),
            "minimum_notional":money(info["min_notional"],True),"rate":money(costs["fee_bps"])/10000*(Decimal("1.5") if stress else 1),
            "fixed":money(costs["fixed_fee"])*(Decimal("1.5") if stress else 1),
            "slip":money(policy["slippage_bps"])/10000*(2 if stress else 1),
            "spread":Decimal(".0025") if info["venue"]=="COINDCX" else Decimal(".0005")}


def _quantity(entry,stop,inputs,policy,cash,equity):
    risk=min(equity,Decimal("1000"))*money(policy["risk_per_trade_pct"])/100-inputs["fixed"]*2
    reserve=Decimal("1000")*money(policy["minimum_cash_reserve_pct"])/100
    spendable=min(max(Decimal(0),cash-reserve),Decimal("1000")*money(policy["max_allocation_pct"])/100)
    unit_risk=entry-stop+(entry+stop)*inputs["rate"]+stop*inputs["slip"]
    if risk<=0 or spendable<=inputs["fixed"] or unit_risk<=0:return Decimal(0)
    qty=floor_step(min(risk/unit_risk,(spendable-inputs["fixed"])/(entry*(1+inputs["rate"]))),inputs["step"])
    return qty if qty>=inputs["minimum_qty"] and qty*entry>=inputs["minimum_notional"] else Decimal(0)


def _outcome(rows,index,plan,inputs,horizon):
    from app.platform.research import TIMEFRAMES
    from zoneinfo import ZoneInfo
    stop,target=money(plan["stop_price"]),money(plan["target_price"])
    session=aware(rows[index]["ts"]).astimezone(ZoneInfo("Asia/Kolkata")).date()
    for end in range(index,min(len(rows),index+horizon)):
        bar=rows[end];opening,low,high,close=(money(bar[k]) for k in ("open","low","high","close"))
        if end>index:
            previous=rows[end-1]
            gap=(aware(bar["ts"])-aware(previous["ts"])).total_seconds()
            if bar["venue"]=="UPSTOX":
                stamp=aware(bar["ts"]).astimezone(ZoneInfo("Asia/Kolkata"))
                if stamp.date()!=session:
                    last_stamp=aware(previous["ts"]).astimezone(ZoneInfo("Asia/Kolkata"))
                    if (last_stamp.hour,last_stamp.minute)<(15,0):return None
                    return money(previous["close"])*(1-inputs["slip"]-inputs["spread"]/2),end-1,"SESSION_EXIT"
            if gap!=TIMEFRAMES[bar["timeframe"]]:return None
        if bar["venue"]=="UPSTOX" and (aware(bar["ts"]).astimezone(ZoneInfo("Asia/Kolkata")).hour,aware(bar["ts"]).astimezone(ZoneInfo("Asia/Kolkata")).minute)>=(15,10):price,reason=opening,"SESSION_EXIT"
        elif opening<=stop:price,reason=opening,"GAPPED_STOP"
        elif low<=stop:price,reason=stop,"STOP_OR_AMBIGUOUS_BAR"  # Stop first if both barriers occur.
        elif high>=target:price,reason=target,"TARGET"
        elif end==index+horizon-1:price,reason=close,"TIME_EXIT"
        else:continue
        return floor_step(price*(1-inputs["slip"]-inputs["spread"]/2),inputs["tick"]),end,reason
    return None


def examples(rows,info,policy,costs,cfg):
    from app.platform.research import TIMEFRAMES
    inputs=_execution_inputs(info,policy,costs);horizon=cfg["maximum_holding_bars"]
    values=[];labels=[];indices=[];summaries=[];names=None
    for index in range(cfg["minimum_history"],len(rows)-horizon):
        past=rows[max(0,index-cfg["lookback"]):index]
        if any(aware(r["available_at"])>aware(rows[index]["ts"]) for r in past):continue
        facts=context(past,rows[index]["timeframe"],cfg,aware(rows[index]["ts"]))
        summary=facts["summary"]
        if "CONTEXT_HISTORY_GAPS" in summary["blockers"]:continue
        entry=floor_step(money(rows[index]["open"])*(1+inputs["slip"]+inputs["spread"]/2),inputs["tick"])+inputs["tick"]
        try:plan=exit_plan(summary,entry,inputs["tick"],policy,cfg,require_room=False)
        except TradingError:continue
        qty=_quantity(entry,money(plan["stop_price"]),inputs,policy,Decimal("1000"),Decimal("1000"))
        outcome=_outcome(rows,index,plan,inputs,horizon)
        if not qty or outcome is None:continue
        price,end,reason=outcome
        fees=(entry+price)*qty*inputs["rate"]+inputs["fixed"]*2
        net=(price-entry)*qty-fees
        names=sorted(facts["features"])
        values.append([facts["features"][name] for name in names]);labels.append(float(net/(entry*qty)*100));indices.append(index)
        summaries.append(summary)
    if not values:raise TradingError("NO_USABLE_CONTEXT_EXAMPLES")
    return np.asarray(values),np.asarray(labels),names,indices,summaries


def statistics(trades):
    from app.platform.research import block_interval
    values=np.asarray([float(t["net_pnl"]) for t in trades])
    wins=float(values[values>0].sum()) if len(values) else 0
    losses=-float(values[values<0].sum()) if len(values) else 0
    return {"trade_count":len(values),"net_pnl":float(values.sum()),"win_rate":float(np.mean(values>0)) if len(values) else None,
            "profit_factor":wins/losses if losses>0 else None,"average_win":float(values[values>0].mean()) if np.any(values>0) else None,
            "average_loss":float(values[values<0].mean()) if np.any(values<0) else None,
            "expectancy":float(values.mean()) if len(values) else None,"expectancy_95_interval":block_interval(values) if len(values)>=30 else None,
            "winning_trades":int(np.sum(values>0)),"losing_trades":int(np.sum(values<0))}


def eligible_probabilities(artifact,x,probabilities):
    scaled=np.abs((x-np.asarray(artifact["mean"]))/np.asarray(artifact["scale"]))
    return np.where(np.any(scaled>8,axis=1),0,probabilities)


def replay(rows,info,policy,costs,cfg,indices,summaries,probabilities,expected,start,end=None,stress=False):
    inputs=_execution_inputs(info,policy,costs,stress);cash=Decimal("1000");credit=Decimal(0);peak=cash;max_dd=Decimal(0)
    trades=[];curve=[];next_free=-1;daily={};monthly={};consecutive=0;stopped=False
    for position,index in enumerate(indices):
        if index<start or (end is not None and index>=end) or index<=next_free or stopped:continue
        summary=summaries[position]
        if not summary["entry_confirmed"] or not _entry_allowed(rows[index]):continue
        if probabilities[position]<float(policy.get("signal_probability_threshold",".60")) or expected[position]<float(policy["min_edge_pct"]):continue
        from zoneinfo import ZoneInfo
        day=aware(rows[index]["ts"]).astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat();record=daily.setdefault(day,{"entries":0,"net":Decimal(0)})
        month=monthly.setdefault(day[:7],{"equity":cash+credit,"net":Decimal(0)})
        if month["net"]<=-month["equity"]*money(policy["monthly_loss_pct"])/100:continue
        if record["entries"]>=policy.get("max_trades_per_day",10) or record["net"]<=-Decimal("1000")*money(policy["daily_loss_pct"])/100:continue
        instant=aware(rows[index]["ts"])
        rolling=sum((money(t["net_pnl"]) for t in trades if 0<=(instant-aware(t["exit_ts"])).total_seconds()<=86400),Decimal(0))
        weekly=sum((money(t["net_pnl"]) for t in trades if 0<=(instant-aware(t["exit_ts"])).total_seconds()<=604800),Decimal(0))
        if rolling<=-Decimal("1000")*money(policy["rolling_24h_loss_pct"])/100 or weekly<=-Decimal("1000")*money(policy["weekly_loss_pct"])/100:continue
        entry=floor_step(money(rows[index]["open"])*(1+inputs["slip"]+inputs["spread"]/2),inputs["tick"])+inputs["tick"]
        try:plan=exit_plan(summary,entry,inputs["tick"],policy,cfg)
        except TradingError:continue
        qty=_quantity(entry,money(plan["stop_price"]),inputs,policy,cash,cash+credit)
        if not qty:continue
        result=_outcome(rows,index,plan,inputs,cfg["maximum_holding_bars"])
        if result is None:continue
        exit_price,last,reason=result
        if end is not None and last>=end:continue  # Purged fold boundaries are never crossed.
        fees=(entry+exit_price)*qty*inputs["rate"]+inputs["fixed"]*2
        tds=exit_price*qty*money(costs.get("tds_pct",0))/100
        net=(exit_price-entry)*qty-fees;cash+=net-tds;credit+=tds;equity=cash+credit
        record["entries"]+=1;record["net"]+=net;month["net"]+=net;next_free=last;consecutive=consecutive+1 if net<0 else 0
        peak=max(peak,equity);max_dd=max(max_dd,(peak-equity)/peak*100)
        if consecutive>=policy["max_consecutive_losses"] or max_dd>=money(policy["drawdown_pct"]):stopped=True
        trades.append({"entry_ts":rows[index]["ts"],"exit_ts":rows[last]["ts"],"entry":str(entry),"exit":str(exit_price),"quantity":str(qty),"net_pnl":str(net),"fees":str(fees),"tds":str(tds),"strategy":summary["strategy"],"reason":reason,"stop":plan["stop_price"],"target":plan["target_price"]})
        curve.append({"ts":rows[last]["ts"],"equity":str(equity),"cash":str(cash),"tds_credit":str(credit)})
    stats=statistics(trades)
    return {**stats,"trades":trades,"equity_curve":curve,"starting_equity":"1000","ending_equity":str(cash+credit),"max_drawdown_pct":float(max_dd),"stopped_by_risk":stopped,"cost_stress":stress}


def assess(base,stress,folds):
    checks={"minimum_30_closed_holdout_trades":base["trade_count"]>=30,"positive_holdout_net_pnl":base["net_pnl"]>0,
            "profit_factor_at_least_1_2":base["profit_factor"] is not None and base["profit_factor"]>=1.2,
            "minimum_5_observed_losses":base["losing_trades"]>=5,
            "positive_bootstrap_lower_bound":bool(base.get("expectancy_95_interval") and base["expectancy_95_interval"][0]>0),
            "positive_stressed_cost_result":stress["net_pnl"]>0 and stress["trade_count"]>=20,
            "three_walk_forward_folds":len(folds)>=3,"two_positive_walk_forward_folds":sum(f.get("net_pnl",0)>0 and f.get("trade_count",0)>=5 for f in folds)>=2,
            "no_risk_suspension":not base["stopped_by_risk"] and not stress["stopped_by_risk"]}
    return {"passed":all(checks.values()),"checks":checks,"blockers":[k for k,v in checks.items() if not v],"state":"HISTORICAL_PASS_UNDER_ASSUMPTIONS" if all(checks.values()) else "INSUFFICIENT_OR_NEGATIVE_EVIDENCE",
            "scope":"Isolated INR 1000 venue allocation; not a combined multi-asset portfolio or actual profit","live_eligible":False}


def train_contextual(store,venue,instrument,timeframe,horizon,actor):
    from app.platform.research import dataset,fit,infer,sigmoid
    rows=dataset(store,venue,instrument,timeframe)
    if len(rows)>10000:raise TradingError("TRAINING_RESOURCE_BUDGET_EXCEEDED")
    info=store.read("instruments",f"{venue}:{instrument}");policy=store.read("configuration","risk");costs=store.read("costs",venue)
    if not info:raise TradingError("INSTRUMENT_NOT_ELIGIBLE")
    cfg=parameters({"maximum_holding_bars":horizon})
    from app.platform.research import TIMEFRAMES
    if horizon*TIMEFRAMES[timeframe]>float(policy["max_holding_hours"])*3600:raise TradingError("CONTEXT_HOLDING_LIMIT")
    x,y,names,indices,summaries=examples(rows,info,policy,costs,cfg)
    if len(x)<400:raise TradingError("INSUFFICIENT_CONTEXT_TRAINING_DATA","At least 400 usable execution-aligned examples are required")
    cut=int(len(x)*.55);cal_end=int(len(x)*.75);purge=horizon+1
    artifact=fit(x[:cut-purge],y[:cut-purge])
    cal_x=x[cut:cal_end];cal_y=y[cut:cal_end]>0
    raw,_=infer(artifact,cal_x);logits=np.log(np.clip(raw,1e-8,1-1e-8)/np.clip(1-raw,1e-8,1))
    a,b=1.,0.
    for _ in range(200):
        error=sigmoid(a*logits+b)-cal_y;a-=.03*float(np.mean(error*logits));b-=.03*float(np.mean(error))
    artifact.update(calibration=[a,b],features=names,horizon=horizon,feature_version=VERSION,feature_pipeline=VERSION,family="CONTEXTUAL_LINEAR_V2",context_parameters=cfg,context_parameter_hash=parameter_hash(cfg),
                    output="Probability of positive net result under the recorded ATR stop, target and time-exit simulation")
    prob,pred=infer(artifact,x);holdout=cal_end+purge
    eligible=eligible_probabilities(artifact,x,prob)
    folds=[]
    for fraction in (.5,.7,.85):
        end=int(cut*fraction);start=end+purge;finish=min(start+max(60,int(cut*.12)),cut)
        if end<100 or finish<=start:continue
        try:
            candidate=fit(x[:end],y[:end]);fp,fe=infer(candidate,x)
            run=replay(rows,info,policy,costs,cfg,indices,summaries,eligible_probabilities(candidate,x,fp),fe,indices[start],indices[finish-1])
            folds.append({k:run[k] for k in ("trade_count","net_pnl","profit_factor","max_drawdown_pct")})
        except TradingError:continue
    base=replay(rows,info,policy,costs,cfg,indices,summaries,eligible,pred,indices[holdout])
    stress=replay(rows,info,policy,costs,cfg,indices,summaries,eligible,pred,indices[holdout],stress=True)
    evidence=assess(base,stress,folds)
    metrics={"samples":len(x),"holdout_samples":len(x)-holdout,"holdout_start_ts":rows[indices[holdout]]["ts"],"purge_bars":purge,
             "brier":float(np.mean((prob[holdout:]-(y[holdout:]>0))**2)),"return_mae_pct":float(np.mean(abs(pred[holdout:]-y[holdout:]))),
             "cost_assumption_pct":float(money(costs["fee_bps"])/50+money(policy["slippage_bps"])/50)+( .25 if venue=="COINDCX" else .05),
             "walk_forward":folds,"validation":evidence,"holdout_execution":{k:v for k,v in base.items() if k not in {"trades","equity_curve"}},
             "stressed_execution":{k:v for k,v in stress.items() if k not in {"trades","equity_curve"}},"label_contract":"Stop/target/time path; ambiguous bars resolve to stop first",
             "selection_rule":"Frozen context/regime gate plus configured probability and expected-net-return thresholds"}
    model={"id":str(uuid4()),"venue":venue,"instrument_id":instrument,"timeframe":timeframe,"status":"CANDIDATE","artifact":artifact,"artifact_sha256":hashlib.sha256(canonical(artifact).encode()).hexdigest(),
           "dataset_sha256":hashlib.sha256(canonical(rows).encode()).hexdigest(),"data_scope":{"first_ts":rows[0]["ts"],"last_ts":rows[-1]["ts"],"last_available_at":rows[-1]["available_at"],"candle_count":len(rows)},
           "metrics":metrics,"ts":now(),"sources":sorted({r["source"] for r in rows}),"live_eligible":False,"research_policy":policy,"research_costs":costs}
    with store.transaction() as tx:
        tx.put("models",model["id"],model)
        tx.event(actor,"CONTEXTUAL_CANDIDATE_TRAINED",{"id":model["id"],"validation":evidence,"dataset_sha256":model["dataset_sha256"]})
    return model


def backtest_contextual(store,model,rows,info,policy,costs,actor):
    from app.platform.research import infer
    if model.get("research_policy")!=policy or model.get("research_costs")!=costs:raise TradingError("CONTEXT_RESEARCH_ASSUMPTIONS_CHANGED")
    if hashlib.sha256(canonical(model["artifact"]).encode()).hexdigest()!=model["artifact_sha256"]:raise TradingError("MODEL_CHECKSUM_MISMATCH")
    scope=model["data_scope"]
    captured=[r for r in rows if aware(scope["first_ts"])<=aware(r["ts"])<=aware(scope["last_ts"])]
    if hashlib.sha256(canonical(captured).encode()).hexdigest()!=model["dataset_sha256"]:raise TradingError("CONTEXT_EVIDENCE_DATA_CHANGED")
    cfg=parameters(model["artifact"]["context_parameters"])
    x,_,names,indices,summaries=examples(rows,info,policy,costs,cfg)
    if names!=model["artifact"]["features"]:raise TradingError("CONTEXT_FEATURE_SCHEMA_CHANGED")
    prob,expected=infer(model["artifact"],x)
    prob=eligible_probabilities(model["artifact"],x,prob)
    start=next((i for i in indices if aware(rows[i]["ts"])>=aware(model["metrics"]["holdout_start_ts"])),None)
    if start is None:raise TradingError("NO_UNSEEN_CONTEXT_HOLDOUT")
    base=replay(rows,info,policy,costs,cfg,indices,summaries,prob,expected,start)
    stress=replay(rows,info,policy,costs,cfg,indices,summaries,prob,expected,start,stress=True)
    evidence=assess(base,stress,model["metrics"]["walk_forward"])
    result={**base,"id":str(uuid4()),"ts":now(),"venue":model["venue"],"instrument_id":model["instrument_id"],"timeframe":model["timeframe"],"model_id":model["id"],"kind":"CONTEXTUAL_BACKTEST",
            "dataset_sha256":hashlib.sha256(canonical(rows).encode()).hexdigest(),"sources":sorted({r["source"] for r in rows}),"context_parameter_hash":parameter_hash(cfg),
            "cost_schedule":costs,"policy_version":policy["version"],"stressed_result":{k:v for k,v in stress.items() if k not in {"trades","equity_curve"}},"validation":evidence,
            "tested_scope":{"first_ts":rows[0]["ts"],"last_ts":rows[-1]["ts"]},
            "limitations":["Historical OHLC simulation, not actual profit","Historical bid/ask spread is assumed, not observed","Current tradable universe has survivorship bias","Historical data vintages and corporate-action adjustments are not independently verified","Income tax and provider/server costs are not deducted","Forward PAPER evidence and existing live acceptance gates remain mandatory"]}
    with store.transaction() as tx:
        tx.put("backtests",result["id"],result)
        tx.event(actor,"CONTEXTUAL_BACKTEST_COMPLETED",{"id":result["id"],"model_id":model["id"],"validation":evidence})
    return result


def promotion_evidence(tx,model,rows=None):
    """A negative/insufficient or stale report can never approve this family."""
    cfg=model["artifact"]["context_parameters"]
    report=tx.get("backtests",model["validation_report_id"]) if model.get("validation_report_id") else None
    if report is None:
        reports=[r for r in tx.all("backtests") if r.get("model_id")==model["id"] and r.get("kind")=="CONTEXTUAL_BACKTEST"]
        report=max(reports,key=lambda r:r.get("ts",""),default=None)
    if not report or report.get("model_id")!=model["id"] or report.get("kind")!="CONTEXTUAL_BACKTEST" or not report.get("validation",{}).get("passed") or not model.get("metrics",{}).get("validation",{}).get("passed"):
        raise TradingError("CONTEXT_STRATEGY_NOT_VALIDATED")
    if report.get("context_parameter_hash")!=parameter_hash(cfg) or report.get("cost_schedule")!=tx.get("costs",model["venue"]) or report.get("policy_version")!=tx.get("configuration","risk")["version"]:
        raise TradingError("CONTEXT_RESEARCH_ASSUMPTIONS_CHANGED")
    if rows is not None:
        scope=report["tested_scope"];captured=[r for r in rows if aware(scope["first_ts"])<=aware(r["ts"])<=aware(scope["last_ts"])]
        if hashlib.sha256(canonical(captured).encode()).hexdigest()!=report["dataset_sha256"]:raise TradingError("CONTEXT_EVIDENCE_DATA_CHANGED")
    return report
