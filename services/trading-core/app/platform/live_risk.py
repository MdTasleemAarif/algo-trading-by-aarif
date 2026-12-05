"""Independent live portfolio loss, sizing and concentration checks."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo
from app.platform.contracts import aware, money
from app.platform.store import now

ZERO=Decimal("0")


def risk_state(store, venue=None):
    current=datetime.now(timezone.utc)
    positions=[p for p in store.list("live_positions") if venue is None or p["venue"]==venue]
    adjustments=[a for a in store.list("live_adjustments") if venue is None or a["venue"]==venue]
    asset_charges=[a for a in store.list("charge_resolutions") if venue is None or a["venue"]==venue]
    income=-sum((money(line["amount"]) for journal in store.list("live_ledger") if venue is None or journal["venue"]==venue for line in journal["lines"] if line["asset"]=="INR" and line["account"]=="corporate_action_income"),ZERO)
    allocations=[a for a in store.list("live_activations") if venue is None or a["venue"]==venue]
    capital=sum((money(a["allocation"]) for a in allocations),ZERO)
    pnl=sum((money(p["realised_pnl"]) for p in positions),ZERO)+income-sum((money(a["fee_delta_inr"]) for a in adjustments),ZERO)-sum((money(a["additional_expense_inr"]) for a in asset_charges),ZERO)
    unreal=ZERO
    stale=False
    for p in positions:
        if money(p["quantity"]):
            quote=store.read("quotes",f'{p["venue"]}:{p["instrument_id"]}',{})
            if not quote or not 0 <= (current-aware(quote["ts"])).total_seconds() <= 30:
                stale=True
            if quote:
                unreal+=money(p["quantity"])*money(quote["bid"])-money(p["cost_basis"])
    # Provisional or third-asset charges block new exposure until reconciled.
    fills=[f for f in store.list("live_fills") if venue is None or f["venue"]==venue]
    settled={a["fill_id"] for a in adjustments}
    settled.update(a["fill_id"] for a in asset_charges)
    unresolved=any(not f["charges_complete"] and f["id"] not in settled for f in fills)
    net=pnl+unreal
    scope=venue or "GLOBAL"
    with store.transaction() as tx:
        old=tx.get("live_risk_state",scope,{"peak":str(capital)})
        peak=max(money(old["peak"]),capital+net)
        starts={"daily_loss_pct":current.astimezone(ZoneInfo("Asia/Kolkata")).replace(hour=0,minute=0,second=0,microsecond=0),"rolling_24h_loss_pct":current-timedelta(hours=24),"weekly_loss_pct":current-timedelta(days=7),"monthly_loss_pct":current.astimezone(ZoneInfo("Asia/Kolkata")).replace(day=1,hour=0,minute=0,second=0,microsecond=0)}
        policy=tx.get("configuration","risk")
        breaches=[]
        windows={}
        for key,start in starts.items():
            journals=[j for j in tx.all("live_ledger") if (venue is None or j["venue"]==venue) and aware(j["ts"])>=start]
            closed=-sum((money(line["amount"]) for j in journals for line in j["lines"] if line["asset"]=="INR" and line["account"] in {"realised_pnl","corporate_action_income"}),ZERO)
            fees=sum((money(a["fee_delta_inr"]) for a in adjustments if aware(a["ts"])>=start),ZERO)
            fees+=sum((money(a["additional_expense_inr"]) for a in asset_charges if aware(a["execution_ts"])>=start),ZERO)
            value=closed+unreal-fees
            windows[key]=str(value)
            if capital>0 and value <= -capital*money(policy[key])/100:
                breaches.append(key)
        drawdown=(peak-(capital+net))/peak*100 if peak>0 else ZERO
        if drawdown >= money(policy["drawdown_pct"]):
            breaches.append("drawdown_pct")
        closed=sorted([p for p in positions if not money(p["quantity"])],key=lambda p:p["updated_at"],reverse=True)
        losses=0
        for p in closed:
            total=money(p["realised_pnl"])-sum((money(a["fee_delta_inr"]) for a in adjustments if a["job_id"]==p["id"]),ZERO)
            total-=sum((money(a["additional_expense_inr"]) for a in asset_charges if a["job_id"]==p["id"]),ZERO)
            if total >= 0:
                break
            losses+=1
        if losses >= policy["max_consecutive_losses"]:
            breaches.append("consecutive_losses")
        record={"scope":scope,"capital":str(capital),"net_pnl_provisional":str(net),"unrealised":str(unreal),"peak":str(peak),"drawdown_pct":str(drawdown),"windows":windows,"unresolved_charges":unresolved,"stale_inventory":stale,"breaches":breaches,"ts":now(),"correlation_assumption":"FULLY_CORRELATED_FOR_AGGREGATE_RISK"}
        tx.put("live_risk_state",scope,record)
        if breaches:
            targets=("UPSTOX","COINDCX") if venue is None else (venue,)
            for target in targets:
                tx.put("live_locks",target,{"latched":True,"reason":"LIVE_PORTFOLIO_LOSS_LIMIT","breaches":breaches,"ts":now()})
        return record


def validate_size(store, job):
    policy=store.read("configuration","risk")
    if job.get("policy_version") != policy["version"]:
        return False
    info=store.read("instruments",f'{job["venue"]}:{job["instrument_id"]}',{})
    qty,price=money(job["quantity"]),money(job["price"])
    if not 0 < money(job["stop_limit"]) < money(job["stop_price"]) < price < money(job["target_price"]):
        return False
    if (money(job["target_price"])-price)/(price-money(job["stop_price"])) < money(policy.get("minimum_price_reward_risk","1.5")):
        return False
    today=datetime.now(timezone.utc).astimezone(ZoneInfo("Asia/Kolkata")).date()
    todays_entries=[j for j in store.list("live_jobs") if j["id"] != job["id"] and j["state"] != "ABORTED" and aware(j["ts"]).astimezone(ZoneInfo("Asia/Kolkata")).date()==today]
    if len(todays_entries) >= policy.get("max_trades_per_day",10):
        return False
    if qty < money(info["min_qty"]) or qty*price < money(info["min_notional"]) or qty % money(info["qty_step"]) or any(money(job[k]) % money(info["tick_size"]) for k in ("price","stop_price","stop_limit","target_price")):
        return False
    jobs=[j for j in store.list("live_jobs") if j["state"] not in {"CLOSED","ABORTED"} and j["id"] != job["id"]]
    if len(jobs)>=policy["max_positions_total"] or sum(j["venue"]==job["venue"] for j in jobs)>=policy["max_positions_venue"]:
        return False
    activation=store.read("live_activations",job["venue"],{})
    allocation=money(activation.get("allocation","0"))
    costs=store.read("costs",job["venue"])
    if not costs.get("verified") or not costs.get("expires_at") or aware(costs["expires_at"]) <= datetime.now(timezone.utc):
        return False
    unit=price-money(job["stop_limit"])+price*(money(costs["fee_bps"])/5000+money(policy["slippage_bps"])/5000)
    loss=qty*unit+money(costs["fixed_fee"])*2
    allocation_pct=min(money(policy["max_allocation_pct"]),100-money(policy.get("minimum_cash_reserve_pct","50")))
    if loss>allocation*money(policy["risk_per_trade_pct"])/100 or qty*price>allocation*allocation_pct/100:
        return False
    model=store.read("models",job.get("model_id",""),{})
    if model.get("status")!="APPROVED_CHAMPION" or model.get("artifact_sha256")!=job.get("model_hash"):
        return False
    for scope in (None,job["venue"]):
        risk=risk_state(store,scope)
        if risk["breaches"] or risk["unresolved_charges"] or risk["stale_inventory"]:
            return False
    return True
