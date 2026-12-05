"""Asset-denominated charges, FIFO fee disposals and reviewed tax scenarios.

No jurisdictional rates are guessed. A configured scenario is an estimate,
separate from broker withholding/credit and spendable cash.
"""
from datetime import datetime,timezone
from decimal import Decimal
import hashlib
import re
from app.platform.contracts import TradingError,aware,money
from app.platform.reference import fx_rate,immutable,source_url
from app.platform.store import canonical,now

ZERO=Decimal("0")


def register_lot(store,item,actor):
    if not re.fullmatch(r"[A-Z0-9]{2,20}",item["asset"]):
        raise TradingError("INVALID_LOT_ASSET")
    qty,cost=money(item["quantity"],True),money(item["cost_inr"])
    if cost<0 or aware(item["acquired_at"])>datetime.now(timezone.utc):
        raise TradingError("INVALID_COST_BASIS_LOT")
    source_url(item["source_url"])
    body={**item,"quantity":str(qty),"cost_inr":str(cost)}
    row={**body,"actor":actor,"ts":now(),"content_hash":hashlib.sha256(canonical(body).encode()).hexdigest()}
    with store.transaction() as tx:
        row=immutable(tx,"asset_tax_lots",item["id"],row)
        tx.event(actor,"ASSET_COST_BASIS_IMPORTED",{"id":item["id"],"asset":item["asset"]})
    return row


def register_asset_charge(store,item,actor):
    """A broker statement supplies actual TOTAL charges, with immutable identity.

    Base-asset quantity corrections must be supplied in the broker execution
    itself; do not rewrite known held lots behind still-active native orders.
    """
    fill=store.read("live_fills",item["fill_id"])
    if not fill:
        raise TradingError("ACTUAL_FILL_REQUIRED")
    if any(a["fill_id"]==fill["id"] for a in store.list("live_adjustments")):
        raise TradingError("FILL_ALREADY_HAS_INR_STATEMENT_ADJUSTMENTS")
    source_url(item["source_url"])
    fee,tax=money(item["fee_amount"]),money(item["tds_inr"])
    if fee<0 or tax<0:
        raise TradingError("INVALID_ACTUAL_ASSET_CHARGE")
    info=store.read("instruments",f'{fill["venue"]}:{fill["instrument_id"]}',{})
    base=info.get("base_asset") or fill["instrument_id"]
    if item["fee_asset"]==base and (fill.get("fee_asset")!=base or money(fill.get("fee_amount") or "0")!=fee):
        raise TradingError("BASE_FEE_MUST_MATCH_AUTHENTICATED_EXECUTION_QUANTITY")
    if fill.get("fee_asset") and fill["fee_asset"]!=item["fee_asset"]:
        raise TradingError("CHARGE_CURRENCY_CONFLICT")
    if fill.get("fee_amount") is not None and money(fill["fee_amount"])!=fee:
        raise TradingError("ACTUAL_FEE_TOTAL_CONFLICT_REQUIRES_CORRECTION_STATEMENT")
    key=hashlib.sha256((item["fill_id"]+":"+item["statement_id"]).encode()).hexdigest()
    body={**item,"fee_amount":str(fee),"tds_inr":str(tax)}
    row={**body,"id":key,"venue":fill["venue"],"job_id":fill["job_id"],"ts":now(),"actor":actor,"content_hash":hashlib.sha256(canonical(body).encode()).hexdigest()}
    with store.transaction() as tx:
        existing=[r for r in tx.all("asset_charge_statements") if r["fill_id"]==fill["id"]]
        if existing and any(r["fee_asset"]!=row["fee_asset"] or money(r["fee_amount"])!=fee or money(r["tds_inr"])!=tax for r in existing):
            raise TradingError("ASSET_STATEMENT_TOTAL_CONFLICT")
        row=immutable(tx,"asset_charge_statements",key,row)
        if not tx.get("asset_statement_postings",fill["id"]):
            # Charges already present in post_fill are not booked twice.
            unknown_fee=fee if fill.get("fee_amount") is None else ZERO
            delta_tax=tax-money(fill.get("tds_amount") or "0")
            lines=[{"asset":"INR","account":"cash","amount":str(-delta_tax)},{"asset":"INR","account":"tds_credit","amount":str(delta_tax)}]
            if unknown_fee:
                lines.extend([{"asset":item["fee_asset"],"account":"cash","amount":str(-unknown_fee)},{"asset":item["fee_asset"],"account":"statement_fee_expense","amount":str(unknown_fee)}])
            tx.put("live_ledger","asset-statement:"+fill["id"],{"id":"asset-statement:"+fill["id"],"venue":fill["venue"],"ts":now(),"lines":lines})
            tx.put("asset_statement_postings",fill["id"],{"statement_id":key})
            tx.event(actor,"ACTUAL_ASSET_CHARGES_POSTED",{"id":key,"fill_id":fill["id"]})
    return row


def resolve_charges(store):
    with store.transaction(False) as tx:
        tx.prefetch(("asset_charge_statements","live_fills"))
        statements={r["fill_id"]:r for r in tx.all("asset_charge_statements")}
        fills=tx.all("live_fills")
    valued=[];pending=[]
    for fill in fills:
        if store.read("charge_resolutions",fill["id"]):
            continue
        info=store.read("instruments",f'{fill["venue"]}:{fill["instrument_id"]}',{})
        base=info.get("base_asset") or fill["instrument_id"]
        actual=statements.get(fill["id"],{})
        fee=actual.get("fee_amount",fill.get("fee_amount"))
        asset=actual.get("fee_asset",fill.get("fee_asset"))
        tds=actual.get("tds_inr",fill.get("tds_amount"))
        if fee is None or not asset or (fill["venue"]=="COINDCX" and tds is None):
            pending.append({"fill_id":fill["id"],"reason":"ACTUAL_CHARGE_FIELDS_UNKNOWN"});continue
        foreign=asset not in {"INR",base}
        try:
            rate=fx_rate(store,asset,fill["ts"]) if foreign else {"id":"NATIVE_ASSET","rate":"0"}
        except TradingError as exc:
            pending.append({"fill_id":fill["id"],"reason":exc.code});continue
        value=money(fee)*money(rate["rate"]) if foreign else ZERO
        # An unknown INR statement fee is expensed separately. Already-known
        # INR/base fees are part of the original inventory/P&L journal.
        if asset=="INR" and fill.get("fee_amount") is None:
            value=money(fee)
        row={"id":fill["id"],"fill_id":fill["id"],"job_id":fill["job_id"],"venue":fill["venue"],"fee_asset":asset,"fee_amount":str(fee),"additional_expense_inr":str(value),"foreign_fee_valuation_inr":str(value if foreign else ZERO),"tds_inr":str(tds or "0"),"fx_quote_id":rate["id"],"execution_ts":fill["ts"],"ts":now(),"source":"ACTUAL_CHARGES_WITH_REFERENCE_FX"}
        with store.transaction() as tx:
            if tx.get("charge_resolutions",fill["id"]):
                continue
            tx.put("charge_resolutions",fill["id"],row)
            position=tx.get("live_positions",fill["job_id"])
            if position:
                job_fills=[f for f in tx.all("live_fills") if f["job_id"]==fill["job_id"]]
                settled={a["fill_id"] for a in tx.all("live_adjustments")}
                position["charges_complete"]=all(f.get("charges_complete") or f["id"] in settled or tx.get("charge_resolutions",f["id"]) for f in job_fills)
                tx.put("live_positions",position["id"],position)
            if value and foreign:
                tx.put("live_ledger","fee-valuation:"+fill["id"],{"id":"fee-valuation:"+fill["id"],"venue":fill["venue"],"ts":fill["ts"],"lines":[{"asset":"INR","account":"additional_fee_expense","amount":str(value)},{"asset":"INR","account":"noncash_fee_valuation","amount":str(-value)}]})
            tx.event("charge-reconciler","ACTUAL_CHARGES_RESOLVED",{"fill_id":fill["id"],"fx_quote_id":rate["id"],"additional_expense_inr":str(value)})
        valued.append(row)
    return {"resolved":len(valued),"pending":pending}


def fee_disposals(store):
    """Reproducible FIFO tax cost basis for payments made in a third asset."""
    lots={}
    for item in sorted(store.list("asset_tax_lots"),key=lambda r:(r["acquired_at"],r["id"])):
        lots.setdefault(item["asset"],[]).append({**item,"remaining":money(item["quantity"]),"unit_cost":money(item["cost_inr"])/money(item["quantity"])})
    result=[]
    for charge in sorted(store.list("charge_resolutions"),key=lambda r:(r["execution_ts"],r["id"])):
        if not money(charge["foreign_fee_valuation_inr"]):
            continue
        needed=money(charge["fee_amount"]);cost=ZERO;used=[]
        for lot in lots.get(charge["fee_asset"],[]):
            if aware(lot["acquired_at"])>aware(charge["execution_ts"]) or not lot["remaining"]:
                continue
            take=min(needed,lot["remaining"]);lot["remaining"]-=take;needed-=take;cost+=take*lot["unit_cost"]
            used.append({"lot_id":lot["id"],"quantity":str(take)})
            if not needed:break
        result.append({"id":"fee-disposal:"+charge["id"],"venue":charge["venue"],"asset":charge["fee_asset"],"ts":charge["execution_ts"],"quantity":charge["fee_amount"],"proceeds_reference_inr":charge["foreign_fee_valuation_inr"],"cost_basis_inr":str(cost) if not needed else None,"gain_inr":str(money(charge["foreign_fee_valuation_inr"])-cost) if not needed else None,"unmatched_quantity":str(needed),"lots":used,"status":"MATCHED" if not needed else "COST_BASIS_MISSING"})
    return result


def configure_tax(store,item,actor):
    source_url(item["source_url"])
    if aware(item["effective_from"])>=aware(item["effective_to"]):
        raise TradingError("INVALID_TAX_REVIEW_PERIOD")
    rate=money(item["rate_pct"]);surcharge=money(item.get("surcharge_pct","0"))
    if not 0<=rate<=100 or not 0<=surcharge<=100 or item["venue"] not in {"UPSTOX","COINDCX"}:
        raise TradingError("INVALID_REVIEWED_TAX_RATE")
    body={**item,"rate_pct":str(rate),"surcharge_pct":str(surcharge)}
    row={**body,"reviewed_by":actor,"reviewed_at":now(),"content_hash":hashlib.sha256(canonical(body).encode()).hexdigest()}
    with store.transaction() as tx:
        row=immutable(tx,"tax_rules",item["id"],row)
        tx.event(actor,"TAX_SCENARIO_REVIEWED",{"id":item["id"],"venue":item["venue"]})
    return row


def tax_report(store,venue,start,end):
    start,end=aware(start),aware(end)
    if end<=start:raise TradingError("INVALID_TAX_REPORT_PERIOD")
    rules=[r for r in store.list("tax_rules") if r["venue"]==venue and aware(r["effective_from"])<=start and aware(r["effective_to"])>=end]
    journal=store.list("live_ledger")
    gains=[]
    for row in journal:
        if row["venue"]==venue and start<=aware(row["ts"])<end:
            gain=-sum((money(x["amount"]) for x in row["lines"] if x["asset"]=="INR" and x["account"] in {"realised_pnl","corporate_action_income"}),ZERO)
            if gain:gains.append(gain)
    fees=sum((money(r["additional_expense_inr"]) for r in store.list("charge_resolutions") if r["venue"]==venue and start<=aware(r["execution_ts"])<end),ZERO)
    disposals=[r for r in fee_disposals(store) if r["venue"]==venue and start<=aware(r["ts"])<end]
    tds=sum((money(x["amount"]) for r in journal if r["venue"]==venue and start<=aware(r["ts"])<end for x in r["lines"] if x["asset"]=="INR" and x["account"]=="tds_credit"),ZERO)
    pending=[f["id"] for f in store.list("live_fills") if f["venue"]==venue and start<=aware(f["ts"])<end and not f.get("charges_complete") and not store.read("charge_resolutions",f["id"]) and not any(a["fill_id"]==f["id"] for a in store.list("live_adjustments"))]
    result={"venue":venue,"from":start.isoformat(),"to":end.isoformat(),"realised_gains_before_additional_asset_fees":str(sum(gains,ZERO)),"additional_asset_fee_expense":str(fees),"tds_credit_recorded":str(tds),"fee_asset_disposals":disposals,"unresolved_charge_ids":pending,"estimate_inr":None,"status":"REVIEWED_RULE_REQUIRED","cash_available_is_not_taxable_profit":True}
    if len(rules)!=1:
        result["status"]="REVIEWED_RULE_REQUIRED" if not rules else "OVERLAPPING_RULES_REQUIRE_REVIEW"
        return result
    rule=rules[0]
    if pending or any(r["status"]!="MATCHED" for r in disposals):
        result["status"]="ACTUAL_CHARGES_OR_COST_BASIS_MISSING";return result
    values=gains+[money(r["gain_inr"]) for r in disposals]
    taxable=max(ZERO,sum(values,ZERO)) if rule.get("allow_loss_offset",False) else sum((max(ZERO,v) for v in values),ZERO)
    if rule.get("deduct_additional_fees",False):taxable=max(ZERO,taxable-fees)
    estimate=taxable*money(rule["rate_pct"])/100*(1+money(rule.get("surcharge_pct","0"))/100)
    result.update(status="ESTIMATE_UNDER_REVIEWED_RULE",rule_id=rule["id"],taxable_scenario_inr=str(taxable),estimate_inr=str(estimate),balance_after_recorded_credit_inr=str(max(ZERO,estimate-tds)),not_a_filed_tax_return=True)
    return result
