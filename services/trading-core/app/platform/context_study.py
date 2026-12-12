"""Owner-requested, bounded PAPER research with durable progress and fences."""
import asyncio
from datetime import timedelta
import sys
from uuid import uuid4

from app.platform.contracts import Mode, TradingError, aware
from app.platform.execution_mode import mode_allowed
from app.platform.leadership import ServiceLease, database_time
from app.platform.research import promote_paper
from app.platform.research_history import collect
from app.platform.training_jobs import training_environment


class ContextStudy:
    training_timeout=420

    def __init__(self,platform,venues):
        self.platform,self.store,self.venues=platform,platform.store,venues
        self.lease=ServiceLease(self.store,"CONTEXT_STUDY",ttl_seconds=120)
        self.task=None
        self.start_lock=None

    def _fence(self,tx,study):
        tx.prefetch(("service_leases","context_studies","configuration","costs"))
        current=database_time(tx);row=tx.get("service_leases",self.lease.name,{})
        active=tx.get("context_studies","latest",{})
        if (row.get("owner"),row.get("epoch"))!=(study["owner"],study["epoch"]) or not row.get("expires_at") or aware(row["expires_at"])<=current or active.get("id")!=study["id"] or active.get("state")!="RUNNING":
            raise TradingError("CONTEXT_STUDY_FENCE_LOST")
        if self.platform.mode!=Mode.PAPER or not mode_allowed(tx,live=False):raise TradingError("PAPER_MODE_REQUIRED")
        if tx.get("configuration","automation",{}).get("watchlist",[])!=study["watchlist"] or tx.get("configuration","risk")!=study["risk"]:
            raise TradingError("CONTEXT_STUDY_CONFIGURATION_CHANGED")
        if any(tx.get("costs",venue)!=cost for venue,cost in study["costs"].items()):raise TradingError("CONTEXT_RESEARCH_ASSUMPTIONS_CHANGED")

    def _checkpoint(self,study):
        self.lease.renew(study["epoch"])
        with self.store.transaction(False) as tx:self._fence(tx,study)

    def _begin(self,days,require_context,actor):
        if not 7<=days<=60:raise TradingError("INVALID_RESEARCH_HISTORY_RANGE")
        lease=self.lease.acquire()
        try:
            with self.store.transaction() as tx:
                if self.platform.mode!=Mode.PAPER or not mode_allowed(tx,live=False):raise TradingError("PAPER_MODE_REQUIRED")
                watch=tx.get("configuration","automation",{}).get("watchlist",[])
                if not watch or len(watch)>20:raise TradingError("PREPARED_WATCHLIST_REQUIRED")
                if tx.get("paper_setup","latest",{}).get("state")=="RUNNING":raise TradingError("PAPER_SETUP_IN_PROGRESS")
                if any(j.get("state")=="RUNNING" and aware(j["deadline"])>database_time(tx) for j in tx.all("training_jobs")):raise TradingError("TRAINER_BUSY")
                study={"id":uuid4().hex,"state":"RUNNING","stage":"Collecting verified broker history","days":days,"watchlist":watch,
                       "owner":self.lease.owner,"epoch":lease["epoch"],"risk":tx.get("configuration","risk"),"costs":{v:tx.get("costs",v) for v in {i["venue"] for i in watch}},
                       "actor":actor,"started_at":database_time(tx).isoformat(),"require_context":require_context,"results":[],"live_eligible":False}
                tx.put("context_studies","latest",study)
                if require_context:
                    tx.put("configuration","contextual",{"enabled":True,"requested_by":actor,"study_id":study["id"],"version":"technical-context-2"})
                tx.event(actor,"CONTEXT_STUDY_REQUESTED",{"id":study["id"],"days":days,"instruments":len(watch),"require_context":require_context})
                return study
        except Exception:
            self.lease.release();raise

    async def start(self,days,require_context,actor):
        if self.start_lock is None:self.start_lock=asyncio.Lock()
        async with self.start_lock:
            if self.task and not self.task.done():raise TradingError("CONTEXT_STUDY_IN_PROGRESS")
            study=await asyncio.to_thread(self._begin,days,require_context,actor)
            self.task=asyncio.create_task(self._run(study))
            return {k:v for k,v in study.items() if k not in {"risk","costs","owner","epoch"}}

    def _record(self,study,result=None,stage=None,final=None):
        with self.store.transaction() as tx:
            self._fence(tx,study)
            row=tx.get("context_studies","latest")
            if result:row["results"].append(result)
            if stage:row["stage"]=stage
            if final:row.update(state=final,finished_at=database_time(tx).isoformat())
            tx.put("context_studies","latest",row)

    def _begin_training(self,study,item,job_id):
        with self.store.transaction() as tx:
            self._fence(tx,study)
            current=database_time(tx)
            if any(j.get("state")=="RUNNING" and aware(j["deadline"])>current for j in tx.all("training_jobs")):raise TradingError("TRAINER_BUSY")
            job={**item,"id":job_id,"state":"RUNNING","purpose":"CONTEXT_STUDY","family":"contextual","horizon":12,"ts":current.isoformat(),
                 "deadline":(current+timedelta(seconds=self.training_timeout+60)).isoformat(),"auto_promotion":False}
            tx.put("training_jobs",job_id,job)

    def _trained_records(self,job_id):
        with self.store.transaction(False) as tx:
            job=tx.get("training_jobs",job_id,{})
            return job,tx.get("models",job.get("model_id","")),tx.get("backtests",job.get("backtest_id",""))

    def _finish_training(self,job_id):
        with self.store.transaction() as tx:
            record=tx.get("training_jobs",job_id,{})
            if record.get("state")=="RUNNING":
                record.update(state="FAILED",reason="CONTEXT_TRAINING_FAILED_OR_INTERRUPTED",finished_at=database_time(tx).isoformat());tx.put("training_jobs",job_id,record)

    async def _train(self,study,item):
        process=None;job_id=uuid4().hex
        try:
            await asyncio.to_thread(self._begin_training,study,item,job_id)
            process=await asyncio.create_subprocess_exec(sys.executable,"-m","app.retrain","--job-id",job_id,
                env=training_environment(self.store),stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
            code=await asyncio.wait_for(process.wait(),self.training_timeout)
            await asyncio.to_thread(self._checkpoint,study)
            job,model,report=await asyncio.to_thread(self._trained_records,job_id)
            if code or job.get("state")!="COMPLETE":raise TradingError(job.get("reason","CONTEXT_TRAINING_FAILED"))
            validation=report["validation"];promoted=False
            if validation["passed"] and study["require_context"]:
                def guard(tx,candidate):
                    self._fence(tx,study)
                    if candidate["id"]!=model["id"]:raise TradingError("CONTEXT_MODEL_CHANGED")
                await asyncio.to_thread(promote_paper,self.store,model["id"],study["actor"],guard);promoted=True
            return {**item,"state":"PAPER_VALIDATED" if promoted else validation["state"],"model_id":model["id"],"backtest_id":report["id"],
                    "validation":validation,"trade_count":report["trade_count"],"net_pnl":report["net_pnl"],"profit_factor":report["profit_factor"],
                    "expectancy_95_interval":report["expectancy_95_interval"],"promoted":promoted,"scope":validation["scope"]}
        finally:
            if process and process.returncode is None:process.kill();await process.wait()
            await asyncio.to_thread(self._finish_training,job_id)

    async def _heartbeat(self,study):
        while True:
            await asyncio.sleep(20)
            await asyncio.to_thread(self._checkpoint,study)

    async def _work(self,study):
        for item in study["watchlist"]:
            await asyncio.to_thread(self._checkpoint,study)
            try:
                await asyncio.to_thread(self._record,study,None,f'Collecting {item["venue"]} {item["instrument_id"]}')
                history=await collect(self.venues,item["venue"],item["instrument_id"],item.get("timeframe","15m"),study["days"],study["actor"],lambda:self._checkpoint(study))
                await asyncio.to_thread(self._record,study,None,f'Training and testing {item["instrument_id"]}')
                result=await self._train(study,item)
                result["history"]=history
            except Exception as error:
                result={**item,"state":"BLOCKED","reason":getattr(error,"code",type(error).__name__)}
            await asyncio.to_thread(self._record,study,result)
        await asyncio.to_thread(self._record,study,None,"Research complete; inspect results and validation blockers","COMPLETE")

    async def _run(self,study):
        heartbeat=asyncio.create_task(self._heartbeat(study));work=asyncio.create_task(self._work(study))
        try:
            done,_=await asyncio.wait({heartbeat,work},return_when=asyncio.FIRST_COMPLETED)
            for task in done:task.result()
        except (Exception,asyncio.CancelledError):
            # Preserve completed results; expired owners cannot overwrite a successor.
            try:await asyncio.to_thread(self._record,study,None,"Research interrupted; request a new study","INTERRUPTED")
            except TradingError:pass
        finally:
            for task in (heartbeat,work):
                if not task.done():task.cancel()
            await asyncio.gather(heartbeat,work,return_exceptions=True)
            await asyncio.to_thread(self.lease.release)

    def status(self):
        with self.store.transaction(False) as tx:
            row=tx.get("context_studies","latest",{})
            if row.get("state")=="RUNNING":
                lease=tx.get("service_leases",self.lease.name,{})
                if not lease.get("expires_at") or aware(lease["expires_at"])<=database_time(tx):row.update(state="INTERRUPTED",stage="Research process stopped; start a new study")
            return {k:v for k,v in row.items() if k not in {"risk","costs","owner","epoch"}}

    async def stop(self):
        if self.task and not self.task.done():
            self.task.cancel();await self.task
