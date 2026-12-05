"""Learn fill likelihood and adverse execution cost; advice cannot expand risk."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
from uuid import uuid4
import numpy as np
from app.platform.contracts import TradingError, aware, money, floor_step
from app.platform.store import canonical, now

FEATURES=["spread_bps","participation","log_notional","quote_age_seconds"]


def context(quote,quantity,side="BUY"):
    if not quote:
        return None
    bid,ask=money(quote["bid"],True),money(quote["ask"],True)
    depth=money(quote.get("available_quantity","0"))
    age=(datetime.now(timezone.utc)-aware(quote["ts"])).total_seconds()
    if depth<=0 or ask<bid or not 0<=age<=30:
        return None
    mid=(bid+ask)/2
    return {"features":[float((ask-bid)/mid*10000),float(money(quantity)/depth),float(np.log1p(float(money(quantity)*mid))),age],"mid":str(mid),"side":side,"quote_ts":quote["ts"],"source":quote.get("source","UNKNOWN"),"captured_at":now()}


def collect(store):
    count=0
    with store.transaction(False) as tx:
        tx.prefetch(("live_orders","live_fills","orders","fills"))
        observed={name:tx.all(name) for name in ("live_orders","live_fills","orders","fills")}
    for orders_name,fills_name,source in (("live_orders","live_fills","ACTUAL_BROKER"),("orders","fills","PAPER")):
        fills=observed[fills_name]
        for order in observed[orders_name]:
            ctx=order.get("execution_context")
            if not ctx or order.get("side")!="BUY" or (datetime.now(timezone.utc)-aware(order["ts"])).total_seconds()<10:
                continue
            deadline=aware(order["ts"])+timedelta(seconds=10)
            rows=[f for f in fills if f["order_id"]==order["id"] and aware(order["ts"])<=aware(f["ts"])<=deadline]
            qty=sum((money(f["quantity"]) for f in rows),Decimal("0"))
            requested=money(order["quantity"],True)
            if qty>requested:
                raise TradingError("EXECUTION_OBSERVATION_QUANTITY_CONFLICT")
            price=sum((money(f["quantity"])*money(f["price"]) for f in rows),Decimal("0"))/qty if qty else None
            slippage=float((price/money(ctx["mid"])-1)*10000) if price else None
            key=source+":"+order["id"]
            row={"id":key,"venue":order["venue"],"order_id":order["id"],"decision_ts":order["ts"],"known_at":now(),"source":source,"features":ctx["features"],"filled_fraction":float(qty/requested),"adverse_cost_bps":slippage,"horizon_seconds":10}
            digest=hashlib.sha256(canonical({k:v for k,v in row.items() if k!="known_at"}).encode()).hexdigest()
            with store.transaction() as tx:
                old=tx.get("execution_observations",key)
                if old and old["content_hash"]==digest:
                    continue
                if old:
                    tx.put("execution_observation_revisions",key+":"+row["known_at"],old)
                tx.put("execution_observations",key,{**row,"content_hash":digest})
            count+=1
    return {"observations_added_or_revised":count}


def train_execution(store,venue,actor):
    collect(store)
    rows=sorted([r for r in store.list("execution_observations") if r["venue"]==venue],key=lambda r:r["decision_ts"])
    if not 80<=len(rows)<=20000:
        raise TradingError("EXECUTION_TRAINING_REQUIRES_80_TO_20000_OBSERVATIONS")
    x=np.asarray([r["features"] for r in rows],dtype=float)
    target=np.asarray([r["filled_fraction"]>=0.999 for r in rows],dtype=float)
    cut=int(len(rows)*0.7);cal_end=int(len(rows)*0.85)
    if len(set(target[:cut-1]))<2:
        raise TradingError("EXECUTION_FILL_CLASS_DIVERSITY_REQUIRED")
    mean=x[:cut-1].mean(axis=0);scale=np.maximum(x[:cut-1].std(axis=0),1e-6)
    z=np.column_stack((np.ones(len(x)),np.clip((x-mean)/scale,-10,10)))
    w=np.zeros(z.shape[1])
    for _ in range(350):
        probability=1/(1+np.exp(-np.clip(z[:cut-1]@w,-30,30)))
        w-=0.05*(z[:cut-1].T@(probability-target[:cut-1])/len(probability)+0.01*w)
    mask=np.asarray([r["adverse_cost_bps"] is not None for r in rows])
    indices=np.where(mask & (np.arange(len(rows))<cut-1))[0]
    if len(indices)<30:
        raise TradingError("ACTUAL_FILLED_EXECUTION_SAMPLES_REQUIRED")
    costs=np.asarray([r["adverse_cost_bps"] or 0 for r in rows],dtype=float)
    cost_w=np.linalg.solve(z[indices].T@z[indices]+np.eye(z.shape[1])*5,z[indices].T@costs[indices])
    calibration=np.where(mask & (np.arange(len(rows))>=cut) & (np.arange(len(rows))<cal_end))[0]
    holdout=np.where(mask & (np.arange(len(rows))>cal_end))[0]
    if len(calibration)<5 or len(holdout)<5:
        raise TradingError("EXECUTION_CALIBRATION_AND_HOLDOUT_REQUIRED")
    upper=max(0,float(np.quantile(costs[calibration]-z[calibration]@cost_w,0.95,method="higher")))
    probability=1/(1+np.exp(-np.clip(z[cal_end+1:]@w,-30,30)))
    artifact={"features":FEATURES,"mean":mean.tolist(),"scale":scale.tolist(),"fill_weights":w.tolist(),"cost_weights":cost_w.tolist(),"cost_upper_residual_bps":upper,"horizon_seconds":10}
    record={"id":uuid4().hex,"venue":venue,"status":"CANDIDATE","artifact":artifact,"artifact_sha256":hashlib.sha256(canonical(artifact).encode()).hexdigest(),"dataset_sha256":hashlib.sha256(canonical(rows).encode()).hexdigest(),"sources":sorted({r["source"] for r in rows}),"samples":len(rows),"holdout_samples":len(probability),"metrics":{"fill_brier":float(np.mean((probability-target[cal_end+1:])**2)),"cost_mae_bps":float(np.mean(abs(z[holdout]@cost_w-costs[holdout]))),"cost_upper_coverage":float(np.mean(costs[holdout]<=z[holdout]@cost_w+upper))},"ts":now(),"actor":actor,"authority":"CAN_ONLY_REDUCE_OR_REJECT_EXISTING_RISK_PLAN"}
    with store.transaction() as tx:
        tx.put("execution_models",record["id"],record)
        tx.event(actor,"EXECUTION_MODEL_TRAINED",{"id":record["id"],"metrics":record["metrics"]})
    return record


def approve(store,model_id,mode,actor):
    if mode not in {"PAPER","LIVE"}:
        raise TradingError("INVALID_EXECUTION_APPROVAL_MODE")
    with store.transaction() as tx:
        model=tx.get("execution_models",model_id)
        if not model:
            raise TradingError("EXECUTION_MODEL_NOT_FOUND")
        if mode=="LIVE" and (model["sources"]!=["ACTUAL_BROKER"] or model["samples"]<200 or model["holdout_samples"]<25 or model["metrics"]["fill_brier"]>=0.25 or model["metrics"]["cost_upper_coverage"]<0.90):
            raise TradingError("LIVE_EXECUTION_MODEL_EVIDENCE_INSUFFICIENT")
        model.update(status=mode+"_APPROVED",approved_by=actor,approved_at=now())
        tx.put("execution_models",model_id,model)
        tx.event(actor,"EXECUTION_MODEL_APPROVED",{"id":model_id,"mode":mode})
        return model


def advise(store,venue,instrument,quote,quantity,limit_price,live=False):
    models=sorted([m for m in store.list("execution_models") if m["venue"]==venue and m["status"]==("LIVE_APPROVED" if live else "PAPER_APPROVED")],key=lambda m:m["ts"])
    original={"quantity":str(quantity),"limit_price":str(limit_price),"entry_wait_seconds":10,"model_id":None,"reject":False,"reason":"STATIC_EXECUTION_POLICY"}
    if not models:
        return original
    model=models[-1];artifact=model["artifact"]
    if hashlib.sha256(canonical(artifact).encode()).hexdigest()!=model["artifact_sha256"]:
        raise TradingError("EXECUTION_MODEL_CHECKSUM_MISMATCH")
    ctx=context(quote,quantity)
    if not ctx:
        return {**original,"reject":True,"reason":"EXECUTION_BOOK_UNAVAILABLE"}
    scaled=(np.asarray(ctx["features"])-np.asarray(artifact["mean"]))/np.asarray(artifact["scale"])
    z=np.r_[1,np.clip(scaled,-10,10)]
    probability=float(1/(1+np.exp(-np.clip(z@artifact["fill_weights"],-30,30))))
    upper=max(0,float(z@artifact["cost_weights"])+artifact["cost_upper_residual_bps"])
    policy=store.read("configuration","risk")
    reject=bool(np.any(abs(scaled)>8) or upper>float(policy["slippage_bps"]) or probability<0.35)
    info=store.read("instruments",f"{venue}:{instrument}")
    cap=money(quote["available_quantity"])*money(policy["participation_pct"])/100
    qty=floor_step(min(money(quantity),cap),money(info["qty_step"]))
    price=min(money(limit_price),floor_step(money(quote["ask"])*(1+money(policy["slippage_bps"])/20000),money(info["tick_size"])))
    reject=reject or qty<money(info["min_qty"]) or qty*price<money(info["min_notional"])
    return {**original,"quantity":str(qty),"limit_price":str(price),"model_id":model["id"],"reject":reject,"reason":"LEARNED_COST_OR_FILL_REJECTION" if reject else "LEARNED_CONSERVATIVE_EXECUTION","predicted_full_fill_probability":probability,"upper_adverse_cost_bps":upper}
