"""Rank a bounded multi-market watchlist; supervise PAPER ownership separately."""
import asyncio
import hashlib
import time
from datetime import datetime,timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.platform.contracts import ACTIVE_ORDERS,TradingError,aware,floor_step,money
from app.platform.leadership import ServiceLease,database_time
from app.platform.news_pipeline import news_guard
from app.platform.paper_recovery import PaperModelRecovery
from app.platform.portfolio import paper_limits,validate_watchlist
from app.platform.research import TIMEFRAMES,model_predict
from app.platform.signal_validation import validate_signal
from app.platform.store import canonical,now


def identity(item):
    return item["venue"],item["instrument_id"],item.get("timeframe","15m")


def entry_window_open(session):
    current=datetime.now(timezone.utc)
    return bool(session and aware(session["entry_start"])<=current<aware(session["entry_end"]))


class AutomationWorker:
    lease_heartbeat_seconds=20

    def __init__(self,platform,venues,deployment=None):
        self.platform,self.store,self.venues=platform,platform.store,venues
        self.deployment=deployment
        self.leadership=ServiceLease(self.store,"AUTOMATION",ttl_seconds=90)
        self.protection_leadership=ServiceLease(self.store,"PAPER_PROTECTION",ttl_seconds=60)
        self.paper_recovery=PaperModelRecovery(platform)
        self.async_loop=None;self.run_lock=None;self.monitor_lock=None;self.stop_event=None
        self.task=None;self.monitor_task=None
        self._history_cache={};self._model_cache={}
        self._history_limits={}
        self._cycle_epoch=None
        self._cycle_lease_failed=False

    def _cycle_fence(self,tx):
        lease=tx.get("service_leases",self.leadership.name,{})
        if self._cycle_lease_failed or self._cycle_epoch is None or (lease.get("owner"),lease.get("epoch"))!=(self.leadership.owner,self._cycle_epoch) or not lease.get("expires_at") or aware(lease["expires_at"])<=database_time(tx):
            raise TradingError("AUTOMATION_FENCE_LOST")

    def _renew_cycle(self,epoch):
        if self._cycle_lease_failed:
            raise TradingError("AUTOMATION_FENCE_LOST")
        try:
            return self.leadership.renew(epoch)
        except Exception:
            self._cycle_lease_failed=True
            raise TradingError("AUTOMATION_FENCE_LOST") from None

    async def _keep_cycle_lease(self,finished,epoch):
        while not finished.is_set():
            try:
                await asyncio.wait_for(finished.wait(),self.lease_heartbeat_seconds)
                return
            except asyncio.TimeoutError:
                pass
            try:
                await asyncio.to_thread(self._renew_cycle,epoch)
            except TradingError:
                return  # Submission and publication now fail their fence checks.

    def _ensure_async_primitives(self):
        loop=asyncio.get_running_loop()
        if self.async_loop is loop:return
        if self.task and not self.task.done():raise TradingError("AUTOMATION_EVENT_LOOP_CHANGED")
        self.async_loop=loop;self.run_lock=asyncio.Lock();self.monitor_lock=asyncio.Lock();self.stop_event=asyncio.Event()

    def _configuration_and_exposure(self):
        with self.store.transaction(False) as tx:
            tx.prefetch(("configuration","positions","orders"))
            return tx.get("configuration","automation",{"enabled":False,"watchlist":[]}),tx.all("positions"),tx.all("orders")

    async def monitor_once(self):
        self._ensure_async_primitives()
        if self.platform.mode.value!="PAPER" or self.monitor_lock.locked():return
        async with self.monitor_lock:
            try:await asyncio.to_thread(self.protection_leadership.acquire)
            except TradingError:return
            _,positions,orders=await asyncio.to_thread(self._configuration_and_exposure)
            exposed=[p for p in positions if money(p["quantity"])>0]+[o for o in orders if o["status"] in ACTIVE_ORDERS]
            pairs=list(dict.fromkeys((r["venue"],r["instrument_id"]) for r in exposed))
            outcomes=[]
            for venue,instrument in pairs:  # Never truncate protection to a scan limit.
                await asyncio.to_thread(self.protection_leadership.acquire)
                try:
                    if venue=="UPSTOX":await self.venues.calendar()
                    await self.venues.quote(venue,instrument)
                    outcomes.append({"venue":venue,"instrument":instrument,"healthy":True})
                except Exception as error:
                    outcomes.append({"venue":venue,"instrument":instrument,"healthy":False,"reason":getattr(error,"code",type(error).__name__)})
            with self.store.transaction() as tx:
                tx.put("worker_status","paper_protection",{"ts":now(),"healthy":all(r["healthy"] for r in outcomes),"outcomes":outcomes,"monitored":len(pairs)})
            return outcomes

    def _snapshot(self,watchlist):
        with self.store.transaction(False) as tx:
            tx.prefetch(("configuration","news","news_extractions","market_sessions","candle_generations","costs"))
            wanted={identity(item) for item in watchlist}
            headers=[m for m in tx.model_headers() if identity(m) in wanted]
            for header in headers:
                if header["id"] not in self._model_cache:self._model_cache[header["id"]]=tx.get("models",header["id"])
            self._model_cache={h["id"]:{**self._model_cache[h["id"]],**h} for h in headers}
            advanced=tx.get("configuration","contextual",{"enabled":False})
            limits={identity(item):240 if advanced.get("enabled") else 60 for item in watchlist}
            for model in self._model_cache.values():
                if model.get("artifact",{}).get("feature_pipeline")=="technical-context-2":
                    limits[identity(model)]=int(model["artifact"]["context_parameters"]["lookback"])
            generations={identity(item):tx.get("candle_generations",":".join(identity(item)),{}).get("version",0) for item in watchlist}
            changed=[item for item in watchlist if self._history_cache.get(identity(item),(None,None))[0]!=generations[identity(item)] or self._history_limits.get(identity(item),0)<limits[identity(item)]]
            if changed:
                rows=[]
                for limit in sorted({limits[identity(item)] for item in changed}):
                    rows.extend(tx.recent_candles([item for item in changed if limits[identity(item)]==limit],limit))
                tx.prefetch(("candle_resolutions","candle_revisions"))
                # Use the same verified resolution rules as research datasets.
                resolutions={r["key"]:r["revision_key"] for r in tx.all("candle_resolutions")}
                revisions={f'{r["venue"]}:{r["instrument_id"]}:{r["timeframe"]}:{r["ts"]}:{r["ingested_at"]}':r for r in tx.all("candle_revisions")}
                histories={identity(item):[] for item in changed}
                for row in rows:
                    key=f'{row["venue"]}:{row["instrument_id"]}:{row["timeframe"]}:{row["ts"]}'
                    histories[identity(row)].append(revisions.get(resolutions.get(key),row))
                for key,history in histories.items():
                    self._history_cache[key]=(generations[key],sorted(history,key=lambda r:r["ts"]))
                    self._history_limits[key]=limits[key]
            self._history_cache={key:value for key,value in self._history_cache.items() if key in wanted}
            self._history_limits={key:value for key,value in self._history_limits.items() if key in wanted}
            return {"histories":{key:value[1] for key,value in self._history_cache.items()},"models":list(self._model_cache.values()),"policy":tx.get("configuration","risk"),
                "generations":generations,"contextual":advanced,"costs":{venue:tx.get("costs",venue) for venue in {item["venue"] for item in watchlist}},
                "news":tx.all("news"),"news_extractions":tx.all("news_extractions"),
                "session":tx.get("market_sessions",datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat(),{})}

    def _analyse(self,item,snapshot):
        venue,instrument,timeframe=identity(item)
        result={"venue":venue,"instrument":instrument,"timeframe":timeframe,"decision":"NO_TRADE"}
        rows=snapshot["histories"].get(identity(item),[])
        if venue=="UPSTOX":
            if not entry_window_open(snapshot["session"]):
                return {**result,"reason":"MARKET_CLOSED_OR_ENTRY_WINDOW_CLOSED"}
        models=[m for m in snapshot["models"] if identity(m)==identity(item) and m["status"]=="PAPER_CHAMPION"]
        if not models:return {**result,"reason":"NO_PAPER_CHAMPION"}
        model=max(models,key=lambda m:m.get("approved_at",m.get("ts","")))
        if not rows or (datetime.now(timezone.utc)-aware(rows[-1]["available_at"])).total_seconds()>TIMEFRAMES[timeframe]*2:
            return {**result,"reason":"STALE_FEATURES"}
        window=rows[-40:]
        if venue=="COINDCX" and any((aware(b["ts"])-aware(a["ts"])).total_seconds()!=TIMEFRAMES[timeframe] for a,b in zip(window,window[1:])):
            return {**result,"reason":"MISSING_OR_DUPLICATE_CANDLES"}
        request_id=f'{model["id"]}:{rows[-1]["ts"]}'
        contextual=model.get("artifact",{}).get("feature_pipeline")=="technical-context-2"
        if snapshot.get("contextual",{}).get("enabled") and not contextual:
            from app.platform.strategy_context import context
            try:details=context(rows,timeframe)["summary"]
            except TradingError as error:return {**result,"reason":error.code}
            return {**result,"reason":"CONTEXTUAL_MODEL_REQUIRED","context":details}
        prediction=model_predict(model,rows)
        signal=validate_signal(prediction,snapshot["policy"])
        if "INVALID_MODEL_OUTPUT" in signal["blockers"]:raise TradingError("INVALID_MODEL_OUTPUT")
        news=news_guard(self.store,instrument,snapshot)
        result.update(prediction=prediction,signal_validation=signal,model_probability_pct=round(prediction["probability_net_positive"]*100,2),
                      estimated_net_return_pct=prediction["expected_net_return_pct"],model_id=model["id"],request_id=request_id,
                      candle_generation=snapshot["generations"][identity(item)])
        if contextual:
            result.update(context=prediction["context"],context_parameters=model["artifact"]["context_parameters"],historical_validation=model["metrics"].get("validation"))
            if not prediction["context"]["entry_confirmed"]:
                return {**result,"reason":prediction["context"]["blockers"][0]}
            if not model.get("validation_report_id") or not model.get("metrics",{}).get("validation",{}).get("passed"):
                return {**result,"reason":"CONTEXT_STRATEGY_NOT_VALIDATED"}
            if model.get("research_policy")!=snapshot["policy"] or model.get("research_costs")!=snapshot.get("costs",{}).get(venue):
                return {**result,"reason":"CONTEXT_RESEARCH_ASSUMPTIONS_CHANGED"}
        if news["blocked"]:return {**result,**news}
        return {**result,"decision":"SIGNAL_ELIGIBLE" if signal["eligible"] else "NO_TRADE","reason":"SIGNAL_CHECKS_PASSED" if signal["eligible"] else "NO_VALIDATED_EDGE"}

    def _slots(self):
        with self.store.transaction(False) as tx:
            tx.prefetch(("configuration","positions","orders"))
            policy=tx.get("configuration","risk");limits=paper_limits(tx,policy)
            keys={(p["venue"],p["instrument_id"]) for p in tx.all("positions") if money(p["quantity"])>0}
            keys|={(o["venue"],o["instrument_id"]) for o in tx.all("orders") if o["side"]=="BUY" and o["status"] in ACTIVE_ORDERS}
            return keys,limits

    async def _submit(self,item,outcome):
        venue,instrument,_=identity(item)
        if self.platform.mode.value!="PAPER":return {**outcome,"decision":"NO_TRADE","reason":"PAPER_MODE_REQUIRED"}
        if await asyncio.to_thread(self.store.read,"requests",outcome["request_id"]):
            return {**outcome,"decision":"NO_TRADE","reason":"BAR_ALREADY_EVALUATED"}
        # Mark existing ownership and obtain a new executable book after analysis.
        await self.monitor_once()
        await self.venues.quote(venue,instrument)
        with self.store.transaction(False) as tx:
            tx.prefetch(("quotes","instruments","configuration"))
            quote=tx.get("quotes",f"{venue}:{instrument}");info=tx.get("instruments",f"{venue}:{instrument}")
            signal=validate_signal(outcome["prediction"],tx.get("configuration","risk"))
        if not signal["eligible"]:return {**outcome,"decision":"NO_TRADE","reason":"SIGNAL_POLICY_CHANGED","signal_validation":signal}
        tick=money(info["tick_size"])
        price=floor_step(money(quote["ask"])*Decimal("1.001"),tick)+tick
        from app.platform.execution_learning import advise
        execution=await asyncio.to_thread(advise,self.store,venue,instrument,quote,Decimal("1000")/price,price)
        if execution["reject"]:return {**outcome,"decision":"NO_TRADE","reason":execution["reason"]}
        price=money(execution["limit_price"])
        if outcome.get("context"):
            from app.platform.strategy_context import exit_plan
            plan=exit_plan(outcome["context"],price,tick,self.store.read("configuration","risk"),outcome["context_parameters"])
            stop,target=money(plan["stop_price"]),money(plan["target_price"])
        else:stop=floor_step(price*Decimal("0.995"),tick);target=floor_step(price*Decimal("1.01"),tick)
        if not 0<stop<price<target:return {**outcome,"decision":"NO_TRADE","reason":"TICK_SIZE_TOO_LARGE_FOR_STOP"}
        def guard(tx):
            self._cycle_fence(tx)
            generation=tx.get("candle_generations",":".join(identity(item)),{}).get("version",0)
            if generation!=outcome["candle_generation"]:
                raise TradingError("MARKET_HISTORY_CHANGED_AFTER_ANALYSIS")
            current_policy=tx.get("configuration","risk")
            if current_policy["version"]!=signal["policy_version"] or not validate_signal(outcome["prediction"],current_policy)["eligible"]:
                raise TradingError("SIGNAL_POLICY_CHANGED")
            if news_guard(self.store,instrument,{"news":tx.all("news"),"news_extractions":tx.all("news_extractions")})["blocked"]:
                raise TradingError("NEWS_BLACKOUT_AFTER_ANALYSIS")
            cutoff=aware(outcome["prediction"]["data_cutoff"])
            if (datetime.now(timezone.utc)-cutoff).total_seconds()>TIMEFRAMES[item.get("timeframe","15m")]*2:
                raise TradingError("STALE_FEATURES")
            if outcome.get("context"):
                from app.platform.contextual_research import promotion_evidence
                model=tx.get("models",outcome["model_id"])
                if not model or model.get("artifact",{}).get("context_parameter_hash")!=outcome["context"]["parameter_hash"]:
                    raise TradingError("CONTEXT_PARAMETERS_CHANGED")
                report=promotion_evidence(tx,model)
                if report["id"]!=model.get("validation_report_id"):raise TradingError("CONTEXT_STRATEGY_NOT_VALIDATED")
        order=await asyncio.to_thread(self.platform.request_entry,{"venue":venue,"instrument_id":instrument,"request_id":outcome["request_id"],
            "limit_price":str(price),"quantity":execution["quantity"],"stop_price":str(stop),"target_price":str(target),
            "strategy_version":outcome["context"]["strategy"] if outcome.get("context") else "ranked-paper-model-thresholds-2","model_version":outcome["model_id"]},"automation",guard)
        return {**outcome,**order,"decision":order.get("decision",order.get("status","NO_TRADE")),"reason":order.get("reason","RISK_APPROVED")}

    def _save(self,report):
        records=[];drift=[]
        for outcome in report["outcomes"]:
            prediction=outcome.get("prediction",{})
            cutoff=prediction.get("data_cutoff") or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
            keydata={"mode":self.platform.mode.value,"venue":outcome.get("venue"),"instrument":outcome.get("instrument"),"cutoff":cutoff,
                "model":prediction.get("model_id"),"decision":outcome.get("decision"),"reason":outcome.get("reason")}
            key="automatic:"+hashlib.sha256(canonical(keydata).encode()).hexdigest()
            records.append((key,{**outcome,"id":key,"source_record_id":outcome.get("id"),"ts":now(),"mode":self.platform.mode.value,
                                 "instrument_id":outcome.get("instrument"),"analysis_cutoff":cutoff}))
            if prediction.get("model_id"):
                drift.append((f'{outcome["venue"]}:{outcome["instrument"]}:{prediction["model_id"]}',{"venue":outcome["venue"],"instrument_id":outcome["instrument"],
                    "model_id":prediction["model_id"],"ts":now(),"ood":prediction["ood"],"max_standard_deviations":prediction["drift_max_standard_deviations"]}))
        with self.store.transaction() as tx:
            self._cycle_fence(tx)
            report={**report,"last_successful_at":report["ts"]}
            tx.put("worker_status","automation",report)
            tx.put_many("drift",drift)
            keys=[key for key,_ in records]
            existing={r[0] for r in tx.sql("SELECT record_key FROM platform_records WHERE collection=? AND record_key IN ("+",".join("?" for _ in keys)+")",("decisions",*keys)).fetchall()} if keys else set()
            new=[(key,row) for key,row in records if key not in existing]
            tx.put_many("decisions",new)
            tx.events("automation",[("AUTOMATIC_DECISION_RECORDED",{"id":key,"venue":row["venue"],"instrument_id":row["instrument_id"],"decision":row["decision"],"reason":row.get("reason")}) for key,row in new])

    async def run_once(self):
        self._ensure_async_primitives()
        if self.run_lock.locked():return {"enabled":False,"reason":"WORKER_ALREADY_RUNNING","outcomes":[]}
        async with self.run_lock:return await self._run_once()

    async def _run_once(self):
        started=time.monotonic()
        if hasattr(self.platform,"execution_mode"):await asyncio.to_thread(self.platform.execution_mode.sync)
        try:
            leadership=await asyncio.to_thread(self.leadership.acquire)
            self._cycle_epoch=leadership["epoch"]
        except TradingError:return {"enabled":False,"reason":"STANDBY_WORKER","outcomes":[]}
        self._cycle_lease_failed=False
        finished=asyncio.Event()
        heartbeat=asyncio.create_task(self._keep_cycle_lease(finished,self._cycle_epoch),name="automation-lease-heartbeat")
        try:
            return await self._run_cycle(started)
        finally:
            finished.set()
            await heartbeat

    async def _run_cycle(self,started):
        await self.monitor_once()
        from app.platform.reports import maintenance
        await asyncio.to_thread(maintenance,self.platform)
        from app.platform.operations import operations_once
        from app.platform.news_pipeline import poll_news
        from app.platform.training_jobs import schedule_training
        for operation in (operations_once(self.platform),poll_news(self.store),schedule_training(self.store)):
            try:await operation
            except Exception as error:
                with self.store.transaction() as tx:tx.put("worker_status","auxiliary",{"healthy":False,"ts":now(),"error":getattr(error,"code",type(error).__name__)})
        config,positions,orders=await asyncio.to_thread(self._configuration_and_exposure)
        watchlist=config.get("watchlist",[]) if config.get("enabled") else []
        validate_watchlist(watchlist)
        outcomes=[]
        if not config.get("enabled"):
            pairs=list(dict.fromkeys((r["venue"],r["instrument_id"]) for r in positions+orders if money(r.get("quantity","0"))>0 and ("status" not in r or r["status"] in ACTIVE_ORDERS)))
            outcomes=[{"venue":v,"instrument":i,"decision":"MONITOR_ONLY","reason":"NEW_AUTOMATIC_ENTRIES_PAUSED"} for v,i in pairs]
        else:
            venue_errors={}
            if any(i["venue"]=="UPSTOX" for i in watchlist):
                try:await self.venues.calendar()
                except Exception as error:venue_errors["UPSTOX"]=getattr(error,"code",type(error).__name__)
            snapshot=await asyncio.to_thread(self._snapshot,watchlist)
            semaphore=asyncio.Semaphore(2)
            async def backfill(item):
                venue,instrument,timeframe=identity(item)
                rows=snapshot["histories"].get(identity(item),[])
                if venue in venue_errors:return False
                # Entry analysis is closed; protective quotes run independently.
                if venue=="UPSTOX" and not entry_window_open(snapshot["session"]):return False
                age=(datetime.now(timezone.utc)-aware(rows[-1]["available_at"])).total_seconds() if rows else float("inf")
                if age<=TIMEFRAMES[timeframe]:return False
                try:
                    async with semaphore:
                        day=datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
                        await self.venues.backfill(venue,instrument,timeframe,"automation",day,day,100 if age<TIMEFRAMES[timeframe]*90 else 1000)
                    return True
                except Exception as error:
                    return getattr(error,"code",type(error).__name__)
            refreshed=await asyncio.gather(*(backfill(i) for i in watchlist))
            if any(r is True for r in refreshed):snapshot=await asyncio.to_thread(self._snapshot,watchlist)
            for item,refresh in zip(watchlist,refreshed):
                if self.platform.mode.value in {"LIVE","LIVE_CANARY"}:
                    await asyncio.to_thread(self._renew_cycle,self._cycle_epoch)
                elif self._cycle_lease_failed:
                    raise TradingError("AUTOMATION_FENCE_LOST")
                venue,instrument,timeframe=identity(item)
                try:
                    if venue in venue_errors:raise TradingError(venue_errors[venue])
                    if isinstance(refresh,str):raise TradingError(refresh)
                    if self.platform.mode.value in {"LIVE","LIVE_CANARY"}:
                        if self.deployment is None:raise TradingError("LIVE_PLANNER_UNAVAILABLE")
                        result=await self.deployment.evaluate(venue,instrument,timeframe,"automation")
                    else:
                        result=await asyncio.to_thread(self._analyse,item,snapshot)
                        if result.get("reason")=="NO_PAPER_CHAMPION" and self.platform.mode.value=="PAPER":
                            recovery=await self.paper_recovery.ensure(item)
                            result.update(reason="PAPER_MODEL_RECOVERY_"+recovery["state"],recovery=recovery)
                        if result.get("decision")=="SIGNAL_ELIGIBLE" and self.platform.mode.value=="SHADOW":result.update(decision="SHADOW_ONLY")
                    outcomes.append({**result,"venue":venue,"instrument":instrument,"timeframe":timeframe})
                except Exception as error:outcomes.append({"venue":venue,"instrument":instrument,"timeframe":timeframe,"decision":"NO_TRADE","reason":getattr(error,"code",type(error).__name__)})
            ranked=sorted([r for r in outcomes if r.get("decision")=="SIGNAL_ELIGIBLE"],key=lambda r:(-r["prediction"]["expected_net_return_pct"],-r["prediction"]["probability_net_positive"],r["venue"],r["instrument"]))
            for rank,outcome in enumerate(ranked,1):
                outcome["selection_rank"]=rank
                keys,limits=await asyncio.to_thread(self._slots)
                if (outcome["venue"],outcome["instrument"]) in keys:
                    outcome.update(decision="NO_TRADE",reason="NO_AVERAGING_OR_DUPLICATE_ENTRY");continue
                if len(keys)>=limits["max_positions_total"] or sum(v==outcome["venue"] for v,_ in keys)>=limits["max_positions_venue"]:
                    outcome.update(decision="NO_TRADE",reason="PORTFOLIO_CAPACITY_REACHED");continue
                item={"venue":outcome["venue"],"instrument_id":outcome["instrument"],"timeframe":outcome["timeframe"]}
                try:outcome.update(await self._submit(item,outcome))
                except Exception as error:outcome.update(decision="NO_TRADE",reason=getattr(error,"code",type(error).__name__))
        report={"enabled":config.get("enabled",False),"ts":now(),"outcomes":outcomes,"scanned_count":len(watchlist),
                "eligible_count":sum(bool(r.get("signal_validation",{}).get("eligible")) for r in outcomes),"scan_seconds":round(time.monotonic()-started,3)}
        await asyncio.to_thread(self._save,report)
        return report

    def _record_failure(self,protection,error):
        key="paper_protection" if protection else "automation"
        with self.store.transaction() as tx:
            if not protection:
                lease=tx.get("service_leases",self.leadership.name,{})
                if (lease.get("owner"),lease.get("epoch"))!=(self.leadership.owner,self._cycle_epoch):
                    return  # A predecessor cannot overwrite its successor's status.
            previous=tx.get("worker_status",key,{})
            last_successful=previous.get("last_successful_at") or (previous.get("ts") if not previous.get("error") else None)
            tx.put("worker_status",key,{"ts":now(),"healthy":False,"error":getattr(error,"code",type(error).__name__),"last_successful_at":last_successful})

    async def start(self):
        self._ensure_async_primitives()
        async def loop(protection=False):
            while not self.stop_event.is_set():
                try:await (self.monitor_once() if protection else self.run_once())
                except Exception as error:
                    try:await asyncio.to_thread(self._record_failure,protection,error)
                    except Exception:pass  # A database outage must not kill retries.
                try:await asyncio.wait_for(self.stop_event.wait(),5 if protection else 10)
                except asyncio.TimeoutError:pass
        self.task=asyncio.create_task(loop());self.monitor_task=asyncio.create_task(loop(True))

    async def stop(self):
        if self.stop_event is None:return
        self.stop_event.set()
        await asyncio.gather(*(t for t in (self.task,self.monitor_task) if t is not None))
        await self.paper_recovery.stop()
        await asyncio.to_thread(self.leadership.release)
        await asyncio.to_thread(self.protection_leadership.release)
