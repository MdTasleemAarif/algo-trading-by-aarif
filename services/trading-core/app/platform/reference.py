"""Versioned corporate actions and point-in-time FX; raw prices stay immutable."""
from datetime import datetime,timezone
from decimal import Decimal
import hashlib
import re
from app.platform.contracts import TradingError,aware,money
from app.platform.store import canonical,now


def source_url(value):
    from urllib.parse import urlparse
    parsed=urlparse(value)
    if parsed.scheme!="https" or not parsed.hostname or parsed.username or parsed.password:
        raise TradingError("HTTPS_REFERENCE_SOURCE_REQUIRED")
    return value


def immutable(tx,collection,key,row):
    previous=tx.get(collection,key)
    if previous:
        if previous["content_hash"]!=row["content_hash"]:
            raise TradingError("REFERENCE_ID_CONFLICT")
        return previous
    tx.put(collection,key,row)
    return row


def register_action(store,item,actor):
    if item["venue"]!="UPSTOX" or item["kind"] not in {"SPLIT","BONUS","DIVIDEND"}:
        raise TradingError("UNSUPPORTED_CORPORATE_ACTION")
    if aware(item["announced_at"])>datetime.now(timezone.utc) or aware(item["effective_at"])<aware(item["announced_at"]):
        raise TradingError("INVALID_ACTION_AVAILABILITY")
    if not store.read("instruments",f'{item["venue"]}:{item["instrument_id"]}'):
        raise TradingError("UNKNOWN_ACTION_INSTRUMENT")
    source_url(item["source_url"])
    ratio=money(item.get("ratio","1"),True)
    cash=money(item.get("cash_per_unit","0"))
    if ratio>10000 or cash<0 or (item["kind"]=="DIVIDEND" and cash<=0):
        raise TradingError("INVALID_ACTION_AMOUNT")
    body={**item,"ratio":str(ratio),"cash_per_unit":str(cash)}
    row={**body,"known_at":now(),"reviewed_by":actor,"content_hash":hashlib.sha256(canonical(body).encode()).hexdigest()}
    with store.transaction() as tx:
        row=immutable(tx,"corporate_actions",item["id"],row)
        tx.event(actor,"CORPORATE_ACTION_REGISTERED",{"id":item["id"],"kind":item["kind"]})
    return row


def adjusted_rows(store,rows,as_of,total_return=False):
    cutoff=aware(as_of)
    if not rows:
        return []
    first=rows[0]
    actions=[a for a in store.list("corporate_actions") if a["venue"]==first["venue"] and a["instrument_id"]==first["instrument_id"] and aware(a["known_at"])<=cutoff and aware(a["announced_at"])<=cutoff and aware(a["effective_at"])<=cutoff]
    result=[]
    for original in rows:
        row=dict(original);price_factor=Decimal("1");volume_factor=Decimal("1")
        for action in sorted(actions,key=lambda a:a["effective_at"]):
            if aware(row["ts"])>=aware(action["effective_at"]):
                continue
            if action["kind"] in {"SPLIT","BONUS"}:
                ratio=money(action["ratio"],True)
                price_factor/=ratio;volume_factor*=ratio
            elif total_return:
                previous=[r for r in rows if aware(r["ts"])<aware(action["effective_at"])]
                if previous:
                    close=money(previous[-1]["close"])
                    dividend=money(action["cash_per_unit"])
                    if dividend>=close:
                        raise TradingError("INVALID_DIVIDEND_ADJUSTMENT")
                    price_factor*=(close-dividend)/close
        for name in ("open","high","low","close"):
            row[name]=str(money(row[name])*price_factor)
        row["volume"]=str(money(row["volume"])*volume_factor)
        row.update(adjustment_factor=str(price_factor),adjusted_as_of=cutoff.isoformat(),raw_close=original["close"],execution_prices="RAW_QUOTES_ONLY")
        result.append(row)
    return result


def register_fx(store,item,actor):
    asset=item["asset"].upper()
    if not re.fullmatch(r"[A-Z0-9]{2,20}",asset) or asset=="INR":
        raise TradingError("INVALID_FX_ASSET")
    if item.get("quote_asset","INR")!="INR":
        raise TradingError("INR_FX_PAIR_REQUIRED")
    bid,ask=money(item["bid"],True),money(item["ask"],True)
    if ask<bid or aware(item["ts"])>datetime.now(timezone.utc):
        raise TradingError("INVALID_FX_QUOTE")
    source_url(item["source_url"])
    body={**item,"asset":asset,"bid":str(bid),"ask":str(ask),"ts":aware(item["ts"]).isoformat(),"quote_asset":"INR"}
    key=item.get("id") or hashlib.sha256(canonical(body).encode()).hexdigest()
    row={**body,"id":key,"known_at":now(),"actor":actor,"content_hash":hashlib.sha256(canonical(body).encode()).hexdigest()}
    with store.transaction() as tx:
        row=immutable(tx,"fx_quotes",key,row)
        tx.event(actor,"FX_QUOTE_RECORDED",{"id":key,"asset":asset})
    return row


def fx_rate(store,asset,at,max_age_seconds=86400,known_as_of=None):
    if asset=="INR":
        return {"id":"INR_PAR","rate":"1","ts":aware(at).isoformat(),"asset":"INR"}
    instant=aware(at);knowledge=aware(known_as_of or now())
    rows=[r for r in store.list("fx_quotes") if r["asset"]==asset and aware(r["ts"])<=instant and aware(r["known_at"])<=knowledge]
    if not rows:
        raise TradingError("POINT_IN_TIME_FX_UNAVAILABLE")
    row=max(rows,key=lambda r:r["ts"])
    if (instant-aware(row["ts"])).total_seconds()>max_age_seconds:
        raise TradingError("FX_QUOTE_TOO_OLD")
    # Fee/disposal valuation uses the documented conservative mid reference.
    return {**row,"rate":str((money(row["bid"])+money(row["ask"]))/2),"valuation":"REFERENCE_MID_NOT_A_CASH_CONVERSION"}


def apply_due_actions(platform):
    store=platform.store;applied=[]
    live=platform.mode.value in {"LIVE","LIVE_CANARY"}
    for action in sorted(store.list("corporate_actions"),key=lambda a:a["effective_at"]):
        if aware(action["effective_at"])>datetime.now(timezone.utc):
            continue
        mode="LIVE" if live else "PAPER";key=mode+":"+action["id"]
        if store.read("action_applications",key,{}).get("status") in {"APPLIED","NO_OWNED_POSITION"}:
            continue
        collection="live_positions" if live else "positions"
        with store.transaction() as tx:
            for model in tx.all("models"):
                if model["venue"]==action["venue"] and model["instrument_id"]==action["instrument_id"]:
                    model.update(status="REVALIDATION_REQUIRED",live_eligible=False,corporate_action_id=action["id"])
                    tx.put("models",model["id"],model)
            if action["kind"]=="DIVIDEND":
                record_at=aware(action.get("record_at",action["effective_at"]))
                quantity=Decimal("0")
                for fill in tx.all("live_fills" if live else "fills"):
                    if fill["venue"]!=action["venue"] or fill["instrument_id"]!=action["instrument_id"] or aware(fill["ts"])>record_at:
                        continue
                    units=money(fill["quantity"])
                    for split in tx.all("corporate_actions"):
                        if split["venue"]==action["venue"] and split["instrument_id"]==action["instrument_id"] and split["kind"] in {"SPLIT","BONUS"} and aware(fill["ts"])<aware(split["effective_at"])<=record_at:
                            units*=money(split["ratio"])
                    quantity+=units if fill["side"]=="BUY" else -units
                gross=max(Decimal("0"),quantity)*money(action["cash_per_unit"])
                jid=key+":income"
                if live:
                    statement=tx.get("cash_statements",action["id"],{})
                    if not statement or money(statement["gross_inr"])!=gross:
                        tx.put("action_applications",key,{"id":key,"status":"WAITING_CASH_STATEMENT","expected_owned_income":str(gross)})
                        continue
                    tax=money(statement["tds_inr"])
                    tx.put("live_ledger",jid,{"id":jid,"venue":action["venue"],"ts":now(),"lines":[{"asset":"INR","account":"cash","amount":str(gross-tax)},{"asset":"INR","account":"tds_credit","amount":str(tax)},{"asset":"INR","account":"corporate_action_income","amount":str(-gross)}]})
                elif gross:
                    account=tx.get("accounts",action["venue"])
                    account["cash"]=str(money(account["cash"])+gross)
                    tx.put("accounts",action["venue"],account)
                    platform._journal(tx,action["venue"],jid,[("CASH",str(gross)),("CORPORATE_ACTION_INCOME",str(-gross))])
                tx.put("action_applications",key,{"id":key,"status":"APPLIED","gross_income":str(gross),"eligible_units":str(quantity),"ts":now()})
                tx.event("corporate-action-worker","DIVIDEND_INCOME_APPLIED",{"id":key,"gross_income":str(gross)})
                applied.append(key)
                continue
            positions=[p for p in tx.all(collection) if p["venue"]==action["venue"] and p["instrument_id"]==action["instrument_id"] and money(p["quantity"])>0 and aware(p["opened_at"])<aware(action["effective_at"])]
            if not positions:
                tx.put("action_applications",key,{"id":key,"status":"NO_OWNED_POSITION","ts":now()})
                continue
            orders=tx.all("live_orders" if live else "orders")
            active=[o for o in orders if o["venue"]==action["venue"] and o["instrument_id"]==action["instrument_id"] and o.get("state",o.get("status")) not in {"FILLED","CANCELLED","REJECTED","EXPIRED"}]
            if live and (active or action["kind"]=="DIVIDEND"):
                tx.put("live_locks",action["venue"],{"latched":True,"reason":"CORPORATE_ACTION_RECONCILIATION_REQUIRED","action_id":action["id"],"ts":now()})
                for job in tx.all("live_jobs"):
                    if job["venue"]==action["venue"] and job["instrument_id"]==action["instrument_id"] and job["state"] not in {"CLOSED","ABORTED"}:
                        job.update(exit_requested=True,exit_reason="CORPORATE_ACTION_RECONCILIATION")
                        tx.put("live_jobs",job["id"],job)
                continue
            ratio=money(action["ratio"])
            if live:
                account=tx.get("live_accounts",action["venue"],{})
                expected=sum((money(p["quantity"])*ratio for p in positions),Decimal("0"))
                if not account.get("checked_at") or (datetime.now(timezone.utc)-aware(account["checked_at"])).total_seconds()>10 or money(account.get("holdings",{}).get(action["instrument_id"],"0"))!=expected:
                    tx.put("live_locks",action["venue"],{"latched":True,"reason":"CORPORATE_ACTION_BROKER_QUANTITY_UNCONFIRMED","ts":now()})
                    continue
            info=tx.get("instruments",f'{action["venue"]}:{action["instrument_id"]}')
            if action["kind"] in {"SPLIT","BONUS"} and any((money(p["quantity"])*ratio)%money(info["qty_step"]) for p in positions):
                raise TradingError("ACTION_FRACTIONAL_ENTITLEMENT_REQUIRES_CASH_STATEMENT")
            for order in active:
                order.update(status="CANCELLED",reserved_cash="0")
                tx.put("orders",order["id"],order)
            for position in positions:
                old_qty=money(position["quantity"])
                if action["kind"] in {"SPLIT","BONUS"}:
                    position["quantity"]=str(old_qty*ratio)
                    if not live:
                        for name in ("average_entry","stop_price","target_price"):
                            position[name]=str(money(position[name])/ratio)
                    else:
                        job=tx.get("live_jobs",position["id"])
                        for name in ("price","stop_price","stop_limit","target_price"):
                            job[name]=str(money(job[name])/ratio)
                        job["metadata_version"]=info["version"]
                        tx.put("live_jobs",job["id"],job)
                        base=info.get("base_asset") or action["instrument_id"]
                        delta=old_qty*(ratio-1)
                        jid=key+":"+position["id"]
                        tx.put("live_ledger",jid,{"id":jid,"venue":action["venue"],"ts":now(),"lines":[{"asset":base,"account":"owned_quantity","amount":str(delta)},{"asset":base,"account":"corporate_action","amount":str(-delta)}]})
                else:
                    if aware(position["opened_at"])>aware(action.get("record_at",action["effective_at"])):
                        continue
                    cash=old_qty*money(action["cash_per_unit"])
                    account=tx.get("accounts",action["venue"])
                    account["cash"]=str(money(account["cash"])+cash)
                    tx.put("accounts",action["venue"],account)
                    platform._journal(tx,action["venue"],key+":"+position["id"],[("CASH",str(cash)),("CORPORATE_ACTION_INCOME",str(-cash))])
                position["updated_at"]=now()
                tx.put(collection,position["id"],position)
            tx.delete("quotes",f'{action["venue"]}:{action["instrument_id"]}')
            tx.put("action_applications",key,{"id":key,"status":"APPLIED","action_id":action["id"],"positions":len(positions),"ts":now()})
            tx.event("corporate-action-worker","CORPORATE_ACTION_APPLIED",{"id":key,"positions":len(positions)})
            applied.append(key)
    return {"applied":applied}
