from __future__ import annotations

from datetime import datetime,timezone
from decimal import Decimal
import hashlib
from typing import Annotated,Literal
from fastapi import Depends,HTTPException
from pydantic import BaseModel,ConfigDict,Field
from app.platform.contracts import TradingError
from app.platform.store import canonical,now


class Strict(BaseModel):
    model_config=ConfigDict(extra="forbid",allow_inf_nan=False)


class Review(Strict):
    password:str=Field(max_length=1024)
    otp:str=Field(default="",max_length=6)


class Action(Strict):
    id:str=Field(min_length=4,max_length=200)
    venue:Literal["UPSTOX"]="UPSTOX"
    instrument_id:str=Field(max_length=150)
    kind:Literal["SPLIT","BONUS","DIVIDEND"]
    announced_at:str
    effective_at:str
    record_at:str|None=None
    ratio:Decimal=Field(default=Decimal("1"),gt=0,le=10000)
    cash_per_unit:Decimal=Field(default=Decimal("0"),ge=0)
    source_url:str=Field(max_length=2000)


class Fx(Strict):
    id:str=Field(min_length=4,max_length=200)
    asset:str=Field(pattern=r"^[A-Z0-9]{2,20}$")
    quote_asset:Literal["INR"]="INR"
    bid:Decimal=Field(gt=0,max_digits=30,decimal_places=18)
    ask:Decimal=Field(gt=0,max_digits=30,decimal_places=18)
    ts:str
    source_url:str=Field(max_length=2000)


class Lot(Strict):
    id:str=Field(min_length=4,max_length=200)
    asset:str=Field(pattern=r"^[A-Z0-9]{2,20}$")
    quantity:Decimal=Field(gt=0,max_digits=30,decimal_places=18)
    cost_inr:Decimal=Field(ge=0,max_digits=30,decimal_places=18)
    acquired_at:str
    source_url:str=Field(max_length=2000)


class Charge(Strict):
    fill_id:str=Field(max_length=200)
    statement_id:str=Field(min_length=8,max_length=200)
    fee_asset:str=Field(pattern=r"^[A-Z0-9]{2,20}$")
    fee_amount:Decimal=Field(ge=0,max_digits=30,decimal_places=18)
    tds_inr:Decimal=Field(ge=0,max_digits=30,decimal_places=18)
    source_url:str=Field(max_length=2000)


class TaxRule(Strict):
    id:str=Field(min_length=4,max_length=200)
    venue:Literal["UPSTOX","COINDCX"]
    effective_from:str
    effective_to:str
    rate_pct:Decimal=Field(ge=0,le=100)
    surcharge_pct:Decimal=Field(default=Decimal("0"),ge=0,le=100)
    allow_loss_offset:bool=False
    deduct_additional_fees:bool=False
    source_url:str=Field(max_length=2000)


class CashStatement(Strict):
    action_id:str=Field(max_length=200)
    statement_id:str=Field(min_length=8,max_length=200)
    gross_inr:Decimal=Field(ge=0)
    tds_inr:Decimal=Field(ge=0)
    source_url:str=Field(max_length=2000)


class ReferenceBatch(Review):
    actions:list[Action]=Field(default_factory=list,max_length=200)
    fx_quotes:list[Fx]=Field(default_factory=list,max_length=500)
    asset_lots:list[Lot]=Field(default_factory=list,max_length=500)
    charges:list[Charge]=Field(default_factory=list,max_length=500)
    tax_rules:list[TaxRule]=Field(default_factory=list,max_length=50)
    cash_statements:list[CashStatement]=Field(default_factory=list,max_length=200)


class VenueRequest(Strict):
    venue:Literal["UPSTOX","COINDCX"]


class Approval(Review):
    mode:Literal["PAPER","LIVE"]="PAPER"


class StreamConfig(Strict):
    enabled:bool
    required_for_live:bool=True


class ReplayBase(Strict):
    id:str|None=Field(default=None,max_length=240)
    venue:Literal["UPSTOX","COINDCX"]
    instrument_id:str=Field(min_length=1,max_length=150)
    ts:str
    sequence:int|None=Field(default=None,ge=0)
    contiguous_sequence:bool=False


class ReplayTrade(ReplayBase):
    kind:Literal["TRADE"]
    price:Decimal=Field(gt=0)
    quantity:Decimal=Field(default=Decimal("0"),ge=0)


class ReplayBook(ReplayBase):
    kind:Literal["BOOK"]
    bid:Decimal=Field(gt=0)
    ask:Decimal=Field(gt=0)
    available_quantity:Decimal=Field(default=Decimal("0"),ge=0)


class ReplayCandle(ReplayBase):
    kind:Literal["CANDLE"]
    timeframe:str
    open:Decimal=Field(gt=0)
    high:Decimal=Field(gt=0)
    low:Decimal=Field(gt=0)
    close:Decimal=Field(gt=0)
    volume:Decimal=Field(ge=0)


class Replay(Strict):
    events:list[Annotated[ReplayTrade|ReplayBook|ReplayCandle,Field(discriminator="kind")]]=Field(min_length=1,max_length=1000)


def apply_reference_batch(store,body,actor):
    from app.platform.reference import register_action,register_fx,source_url,immutable
    from app.platform.asset_accounting import register_lot,register_asset_charge,configure_tax
    handlers={"actions":register_action,"fx_quotes":register_fx,"asset_lots":register_lot,"charges":register_asset_charge,"tax_rules":configure_tax}
    results=[]
    for group,handler in handlers.items():
        for row in body.get(group,[]):
            row={k:v for k,v in row.items() if v is not None}
            try:
                saved=handler(store,row,actor)
                results.append({"group":group,"id":saved["id"],"ok":True})
            except (TradingError,ValueError,KeyError) as exc:
                results.append({"group":group,"id":row.get("id",row.get("statement_id")),"ok":False,"reason":getattr(exc,"code","INVALID_REFERENCE_ROW")})
    for row in body.get("cash_statements",[]):
        source_url(row["source_url"])
        if Decimal(row["tds_inr"])>Decimal(row["gross_inr"]):raise TradingError("WITHHOLDING_EXCEEDS_CASH_STATEMENT")
        action=store.read("corporate_actions",row["action_id"])
        if not action or action["kind"]!="DIVIDEND":raise TradingError("DIVIDEND_ACTION_REQUIRED")
        record={**row,"id":row["action_id"],"actor":actor,"ts":now(),"content_hash":hashlib.sha256(canonical(row).encode()).hexdigest()}
        with store.transaction() as tx:
            immutable(tx,"cash_statements",row["action_id"],record)
            tx.event(actor,"CORPORATE_CASH_STATEMENT_IMPORTED",{"action_id":row["action_id"],"statement_id":row["statement_id"]})
        results.append({"group":"cash_statements","id":row["action_id"],"ok":True})
    return {"items":results,"all_succeeded":all(r["ok"] for r in results)}


def install(app,store,platform,auth,owner,venues,feeds):
    def review(body,user):
        if not auth.reauthenticate(user["username"],body.password,body.otp):
            raise HTTPException(403,"Owner password and configured MFA required")

    @app.get("/advanced/status")
    def status(user=Depends(owner)):
        from app.platform.leadership import health
        from app.platform.asset_accounting import fee_disposals
        with store.transaction(False) as tx:
            pending=tx.sql("SELECT COUNT(*) FROM market_events WHERE processed=0").fetchone()[0]
        return {"models":[{"id":m["id"],"venue":m["venue"],"family":m["artifact"].get("family","LINEAR_V1"),"status":m["status"],"metrics":m["metrics"]} for m in store.list("models")[-50:]],"execution_models":store.list("execution_models")[-20:],"corporate_actions":store.list("corporate_actions"),"action_applications":store.list("action_applications"),"fx_quotes":store.list("fx_quotes")[-100:],"charge_resolutions":store.list("charge_resolutions")[-100:],"fee_asset_disposals":fee_disposals(store),"tax_rules":store.list("tax_rules"),"stream_configuration":store.read("configuration","streaming",{"enabled":False,"required_for_live":True}),"feed_health":store.list("feed_health"),"feed_workers":store.list("feed_workers"),"pending_stream_events":pending,"leadership":health(store)}

    @app.post("/advanced/reference")
    def reference(body:ReferenceBatch,user=Depends(owner)):
        review(body,user)
        result=apply_reference_batch(store,body.model_dump(mode="json"),user["username"])
        from app.platform.asset_accounting import resolve_charges
        from app.platform.reference import apply_due_actions
        result.update(charges=resolve_charges(store),actions=apply_due_actions(platform))
        return result

    @app.post("/advanced/reconcile")
    def reconcile(user=Depends(owner)):
        from app.platform.asset_accounting import resolve_charges
        from app.platform.reference import apply_due_actions
        return {"charges":resolve_charges(store),"actions":apply_due_actions(platform)}

    @app.get("/advanced/adjusted-candles")
    def adjusted(venue:Literal["UPSTOX","COINDCX"],instrument_id:str,timeframe:str="15m",as_of:str|None=None,total_return:bool=False,user=Depends(owner)):
        from app.platform.research import dataset
        from app.platform.reference import adjusted_rows
        return {"items":adjusted_rows(store,dataset(store,venue,instrument_id,timeframe),as_of or now(),total_return)[-2000:],"raw_prices_unchanged":True}

    @app.get("/advanced/tax-report")
    def tax(venue:Literal["UPSTOX","COINDCX"],start:str,end:str,user=Depends(owner)):
        from app.platform.asset_accounting import tax_report
        return tax_report(store,venue,start,end)

    @app.post("/advanced/execution/train")
    def execution_train(body:VenueRequest,user=Depends(owner)):
        from app.platform.execution_learning import train_execution
        return train_execution(store,body.venue,user["username"])

    @app.post("/advanced/execution/{model_id}/approve")
    def execution_approve(model_id:str,body:Approval,user=Depends(owner)):
        review(body,user)
        if body.mode=="LIVE" and not store.read("users",user["username"]).get("mfa_enabled"):
            raise HTTPException(403,"MFA must be enabled for live model approval")
        from app.platform.execution_learning import approve
        return approve(store,model_id,body.mode,user["username"])

    @app.post("/streaming/config")
    async def streaming(body:StreamConfig,user=Depends(owner)):
        with store.transaction() as tx:
            tx.put("configuration","streaming",body.model_dump())
            tx.event(user["username"],"STREAM_CONFIGURATION_CHANGED",body.model_dump())
        await feeds.refresh()
        return body.model_dump()

    @app.post("/streaming/replay")
    def replay(body:Replay,user=Depends(owner)):
        if platform.mode.value not in {"PAPER","REPLAY"}:raise TradingError("PAPER_REPLAY_REQUIRED")
        from app.platform.streaming import TickPipeline
        pipeline=TickPipeline(platform,source="SYNTHETIC_REPLAY")
        results=[pipeline.append(event.model_dump(mode="json",exclude_none=True)) for event in body.events]
        return {"source":"SYNTHETIC_REPLAY","events":results,"processing":pipeline.drain(1000)}
