from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.platform.broker_protocol import VenueBrokerPort
from app.platform.contracts import LIVE_EVIDENCE, Mode, TradingError, aware, floor_step, money
from app.platform.live_ledger import reconcile_snapshot
from app.platform.protection import ProtectionSupervisor
from app.platform.research import TIMEFRAMES, dataset, model_predict
from app.platform.signal_validation import validate_signal
from app.platform.store import now


class LiveDeployment:
    """The API plans; only the separately running supervisor executes."""
    def __init__(self, platform, venues):
        self.platform, self.store, self.venues = platform, platform.store, venues

    def add_review(self, venue, kind, source_url, notes, actor):
        if kind not in LIVE_EVIDENCE or not source_url.startswith("https://") or len(notes) < 20:
            raise TradingError("REVIEW_EVIDENCE_REQUIRED")
        record = {"id":f"{venue}:{kind}","venue":venue,"kind":kind,"verified":True,"evidence_type":"OWNER_ATTESTATION","source_url":source_url,"notes":notes[:4000],"reviewed_by":actor,"ts":now(),"expires_at":(datetime.now(timezone.utc)+timedelta(days=7)).isoformat()}
        with self.store.transaction() as tx:
            tx.put("evidence",record["id"],record)
            tx.event(actor,"LIVE_EVIDENCE_REVIEWED",record)
        return record

    def verify_capability(self, venue, source_url, notes, actor, spot_stop_order_type=None, spot_trigger_field=None):
        if not source_url.startswith("https://") or len(notes) < 40:
            raise TradingError("ACCOUNT_SPECIFIC_CONTRACT_EVIDENCE_REQUIRED")
        if venue == "COINDCX" and (spot_stop_order_type != "stop_limit" or spot_trigger_field != "stop_price"):
            raise TradingError("UNSUPPORTED_SPOT_NATIVE_STOP_CONTRACT")
        record = {"venue":venue,"native_stop_verified":True,"spot_stop_order_type":spot_stop_order_type,"spot_trigger_field":spot_trigger_field,"source_url":source_url,"notes":notes,"evidence_type":"OWNER_ACCOUNT_CONTRACT_ATTESTATION","verified_by":actor,"ts":now(),"expires_at":(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()}
        with self.store.transaction() as tx:
            tx.put("broker_capabilities",venue,record)
            tx.event(actor,"BROKER_NATIVE_STOP_CONTRACT_ATTESTED",record)
        return record

    async def refresh_broker_account(self, venue):
        if venue == "UPSTOX":
            health = await self.venues.status(venue)
            if not health.get("healthy") or health.get("auth_state") != "AUTH_VALID":
                raise TradingError("UPSTOX_AUTHENTICATION_NOT_READY")
            if not health.get("algo_name_configured"):
                raise TradingError("UPSTOX_ALGO_NAME_REQUIRED")
            if health.get("static_ip_registration_state") != "MATCHED":
                raise TradingError("UPSTOX_STATIC_IP_ACCOUNT_MISMATCH")
        port = VenueBrokerPort(self.venues.adapter(venue),self.store)
        try:
            instruments = [i for i in self.store.list("instruments") if i["venue"] == venue]
            if venue == "COINDCX" and len(instruments) > 100:
                raise TradingError("ACCOUNT_RECONCILIATION_UNIVERSE_LIMIT")
            return reconcile_snapshot(self.store,await port.snapshot(instruments))
        finally:
            await port.close()

    def approve_champion(self, model_id, actor):
        with self.store.transaction() as tx:
            model = tx.get("models",model_id)
            if not model or not model["sources"] or not set(model["sources"]) <= {"VENUE_BACKFILL","VENUE_STREAM"}:
                raise TradingError("VERIFIED_MARKET_HISTORY_REQUIRED")
            metrics = model["metrics"]
            reports = [b for b in tx.all("backtests") if b.get("model_id") == model_id and b.get("sources") == ["VENUE_BACKFILL"]]
            order_ids = {o["id"] for o in tx.all("orders") if o.get("model_version") == model_id}
            fills = [f for f in tx.all("fills") if f["venue"] == model["venue"] and f["source"] in {"VENUE_SNAPSHOT","VENUE_STREAM"} and f["order_id"] in order_ids]
            if not reports or len(fills) < 200 or (datetime.now(timezone.utc)-aware(min((f["ts"] for f in fills),default=now()))).days < 60:
                raise TradingError("PAPER_OBSERVATION_REQUIREMENTS_NOT_MET")
            report = sorted(reports,key=lambda r:r["ts"])[-1]
            if model.get("artifact",{}).get("feature_pipeline")=="technical-context-2":
                from app.platform.contextual_research import promotion_evidence
                promotion_evidence(tx,model)
            interval=report.get("expectancy_95_interval")
            if metrics["holdout_samples"] < 200 or metrics["brier"] >= 0.25 or report["trade_count"] < 100 or not interval or interval[0] <= 0 or money(report["max_drawdown_pct"]) > 5:
                raise TradingError("ECONOMIC_ACCEPTANCE_GATES_FAILED")
            model.update(status="APPROVED_CHAMPION",live_eligible=True,approved_by=actor,approved_at=now(),live_report_id=report["id"])
            tx.put("models",model_id,model)
            tx.event(actor,"LIVE_CHAMPION_APPROVED",{"model_id":model_id,"report_id":report["id"]})
            return model

    def activate(self, venue, allocation, actor):
        if self.platform.mode not in {Mode.LIVE,Mode.LIVE_CANARY} or not self.store.postgres:
            raise TradingError("LIVE_ENVIRONMENT_AND_POSTGRES_REQUIRED")
        value = money(allocation,True)
        blockers = [k for k in self.platform.readiness(venue)["blockers"] if k != "owner_live_activation"]
        if blockers:
            raise TradingError("LIVE_READINESS_NOT_ESTABLISHED",", ".join(blockers))
        with self.store.transaction() as tx:
            others = [a for a in tx.all("live_activations") if a["venue"] != venue and a["enabled"] and aware(a["expires_at"]) > datetime.now(timezone.utc)]
            if value + sum((money(a["allocation"]) for a in others),Decimal("0")) > 2000:
                raise TradingError("TOTAL_ALLOCATION_EXCEEDS_2000")
            record = {"venue":venue,"enabled":True,"allocation":str(value),"approved_by":actor,"approved_at":now(),"expires_at":(datetime.now(timezone.utc)+timedelta(hours=8)).isoformat()}
            record["database_binding"]=self.store.binding
            tx.put("live_activations",venue,record)
            tx.event(actor,"LIVE_VENUE_ACTIVATED",record)
        return record

    async def evaluate(self, venue, instrument, timeframe, actor):
        if self.platform.mode not in {Mode.LIVE,Mode.LIVE_CANARY} or not self.platform.readiness(venue)["ready"]:
            raise TradingError("LIVE_READINESS_NOT_ESTABLISHED")
        if self.store.read("live_locks",venue,{}).get("latched"):
            raise TradingError("LIVE_RISK_LOCKED")
        from app.platform.news_pipeline import news_guard
        news=news_guard(self.store,instrument)
        if news["blocked"]:
            return {"decision":"NO_TRADE",**news}
        await self.venues.quote(venue,instrument)
        models = [m for m in self.store.list("models") if m["venue"] == venue and m["instrument_id"] == instrument and m["timeframe"] == timeframe and m["status"] == "APPROVED_CHAMPION"]
        if not models:
            raise TradingError("NO_VALIDATED_EDGE")
        model = sorted(models,key=lambda m:m["ts"])[-1]
        rows = dataset(self.store,venue,instrument,timeframe)
        if not rows or (datetime.now(timezone.utc)-aware(rows[-1]["available_at"])).total_seconds() > TIMEFRAMES[timeframe]*2:
            raise TradingError("STALE_FEATURES")
        prediction = model_predict(model,rows)
        contextual=model.get("artifact",{}).get("feature_pipeline")=="technical-context-2"
        if contextual and not prediction["context"]["entry_confirmed"]:
            return {"decision":"NO_TRADE","reason":prediction["context"]["blockers"][0],"prediction":prediction}
        policy = self.store.read("configuration","risk")
        signal = validate_signal(prediction,policy)
        if "INVALID_MODEL_OUTPUT" in signal["blockers"]:
            raise TradingError("INVALID_MODEL_OUTPUT")
        if not signal["eligible"]:
            return {"decision":"NO_TRADE","reason":"MODEL_FILTER","prediction":prediction,"signal_validation":signal}
        policy = self.store.read("configuration","risk")
        quote = self.store.read("quotes",f"{venue}:{instrument}")
        info = self.store.read("instruments",f"{venue}:{instrument}")
        activation = self.store.read("live_activations",venue)
        account = self.store.read("live_accounts",venue)
        costs = self.store.read("costs",venue)
        if not costs.get("verified"):
            raise TradingError("VERIFIED_ACTUAL_COST_SCHEDULE_REQUIRED")
        tick = money(info["tick_size"])
        price = floor_step(money(quote["ask"])*Decimal("1.001"),tick)+tick
        stop = floor_step(price*Decimal("0.995"),tick)
        target=floor_step(price*Decimal("1.01"),tick)
        if contextual:
            from app.platform.strategy_context import exit_plan
            from app.platform.contextual_research import promotion_evidence
            with self.store.transaction(False) as tx:promotion_evidence(tx,model)
            context_plan=exit_plan(prediction["context"],price,tick,policy,model["artifact"]["context_parameters"])
            stop,target=money(context_plan["stop_price"]),money(context_plan["target_price"])
        stop_limit = floor_step(stop*Decimal("0.995"),tick)
        budget = min(money(activation["allocation"]),money(account["available_cash"]))
        rate = money(costs["fee_bps"])/10000
        fixed = money(costs["fixed_fee"])*2
        unit_risk = price-stop_limit+price*(rate*2+money(policy["slippage_bps"])/5000)
        risk_cash = budget*money(policy["risk_per_trade_pct"])/100-fixed
        qty = floor_step(min(max(Decimal("0"),risk_cash)/unit_risk,budget*Decimal("0.49")/(price*(1+rate))),money(info["qty_step"]))
        if qty < money(info["min_qty"]) or qty*price < money(info["min_notional"]):
            raise TradingError("CAPITAL_TOO_SMALL_FOR_POLICY")
        from app.platform.execution_learning import advise
        execution=advise(self.store,venue,instrument,quote,qty,price,live=True)
        if execution["reject"]:
            return {"decision":"NO_TRADE","reason":execution["reason"],"execution":execution}
        qty=money(execution["quantity"]);price=money(execution["limit_price"])
        port = VenueBrokerPort(self.venues.adapter(venue),self.store)
        try:
            if contextual:
                context_plan=exit_plan(prediction["context"],price,tick,policy,model["artifact"]["context_parameters"])
                stop,target=money(context_plan["stop_price"]),money(context_plan["target_price"])
                stop_limit=floor_step(stop*Decimal(".995"),tick)
            else:
                target=floor_step(price*Decimal("1.01"),tick)
            plan = {"venue":venue,"instrument_id":instrument,"request_id":f'{model["id"]}:{rows[-1]["ts"]}',"quantity":str(qty),"price":str(price),"stop_price":str(stop),"stop_limit":str(stop_limit),"target_price":str(target),"model_id":model["id"],"model_hash":model["artifact_sha256"],"metadata_version":info["version"],"policy_version":policy["version"],"expires_at":(datetime.now(timezone.utc)+timedelta(seconds=10)).isoformat()}
            if contextual:plan["maximum_holding_seconds"]=min(model["artifact"]["context_parameters"]["maximum_holding_bars"]*TIMEFRAMES[timeframe],float(policy["max_holding_hours"])*3600)
            plan.update(execution_model_id=execution["model_id"],entry_wait_seconds=execution["entry_wait_seconds"])
            result = ProtectionSupervisor(self.platform,port).enqueue(plan,actor)
            with self.store.transaction() as tx:
                tx.event(actor,"LIVE_MODEL_DECISION",{"job_id":result["id"],"prediction":prediction})
            return {"decision":"QUEUED_FOR_SUPERVISOR","job":result}
        finally:
            await port.close()
