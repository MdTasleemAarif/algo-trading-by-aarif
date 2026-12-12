"""Bounded recovery of opted-in PAPER strategies; no live approval authority."""
import asyncio
from datetime import timedelta
import sys
from uuid import uuid4

from app.platform.contracts import Mode, TradingError, aware
from app.platform.execution_mode import mode_allowed
from app.platform.leadership import ServiceLease, database_time
from app.platform.research import promote_paper
from app.platform.training_jobs import training_environment


class PaperModelRecovery:
    timeout_seconds = 180
    retry_seconds = 300

    def __init__(self, platform):
        self.platform, self.store = platform, platform.store
        self.lease = ServiceLease(self.store, "PAPER_MODEL_RECOVERY", ttl_seconds=120)
        self.task = None

    @staticmethod
    def key(item):
        return f'{item["venue"]}:{item["instrument_id"]}:{item.get("timeframe","15m")}'

    def _authorized(self, tx, item):
        config = tx.get("configuration", "automation", {})
        selected = any(self.key(i) == self.key(item) for i in config.get("watchlist", []))
        if self.platform.mode != Mode.PAPER or not mode_allowed(tx, live=False) or not config.get("enabled") or not selected:
            raise TradingError("PAPER_RECOVERY_NOT_AUTHORIZED")

    def _fence(self, tx, job):
        row = tx.get("service_leases", self.lease.name, {})
        current = database_time(tx)
        if (row.get("owner"), row.get("epoch")) != (job["owner"], job["epoch"]) or not row.get("expires_at") or aware(row["expires_at"]) <= current:
            raise TradingError("PAPER_RECOVERY_LEASE_LOST")
        state = tx.get("paper_recovery", job["key"], {})
        if state.get("job_id") != job["id"] or state.get("state") != "RUNNING":
            raise TradingError("PAPER_RECOVERY_JOB_REPLACED")

    def _begin(self, item):
        # A shared lease and training-job transaction also fence other replicas.
        self.lease.acquire()
        with self.store.transaction() as tx:
            tx.prefetch(("configuration", "models", "training_jobs", "paper_recovery"))
            self._authorized(tx, item)
            current = database_time(tx)
            study=tx.get("context_studies","latest",{})
            lease=tx.get("service_leases","CONTEXT_STUDY",{})
            if study.get("state")=="RUNNING" and lease.get("expires_at") and aware(lease["expires_at"])>current:
                return {"state":"WAITING","reason":"CONTEXT_STUDY_IN_PROGRESS"}
            key = self.key(item)
            previous = tx.get("paper_recovery", key, {})
            if previous.get("retry_at") and aware(previous["retry_at"]) > current:
                return previous
            models = [m for m in tx.all("models") if self.key(m) == key]
            if any(m.get("status") == "PAPER_CHAMPION" for m in models):
                return {"state":"READY", "reason":"PAPER_CHAMPION_AVAILABLE"}
            for pending in tx.all("training_jobs"):
                if pending["state"] == "RUNNING":
                    if aware(pending["deadline"]) > current:
                        return {"state":"WAITING", "reason":"TRAINER_BUSY"}
                    pending.update(state="FAILED", reason="TRAINER_DEADLINE_EXCEEDED", finished_at=current.isoformat())
                    tx.put("training_jobs", pending["id"], pending)
            latest = max(models, key=lambda m:m.get("ts", ""), default={})
            family = "contextual" if tx.get("configuration","contextual",{}).get("enabled") or latest.get("artifact",{}).get("feature_pipeline")=="technical-context-2" else "ensemble" if latest.get("artifact", {}).get("family") == "DEEP_ENSEMBLE_V1" else "linear"
            job = {**item, "timeframe":item.get("timeframe", "15m"), "id":uuid4().hex, "key":key,
                   "purpose":"PAPER_RECOVERY", "state":"RUNNING", "family":family,
                   "ts":current.isoformat(), "deadline":(current+timedelta(seconds=self.timeout_seconds+60)).isoformat(),
                   "owner":self.lease.owner, "epoch":self.lease.epoch, "auto_promotion":"PAPER_ONLY"}
            if family=="contextual":job["horizon"]=latest["artifact"]["horizon"] if latest.get("artifact",{}).get("feature_pipeline")=="technical-context-2" else 12
            tx.put("training_jobs", job["id"], job)
            state = {**item, "timeframe":job["timeframe"], "key":key, "job_id":job["id"], "state":"RUNNING",
                     "stage":"Training and backtesting a PAPER candidate", "started_at":job["ts"], "live_eligible":False}
            tx.put("paper_recovery", key, state)
            tx.event("paper-recovery", "PAPER_RECOVERY_STARTED", state)
            return job

    async def ensure(self, item):
        if self.task and not self.task.done():
            return {"state":"RUNNING", "reason":"PAPER_MODEL_RECOVERY_IN_PROGRESS"}
        if self.task:
            previous_task = self.task
            self.task = None
            previous_task.result()  # Surface an unexpected persistence failure; never infer success.
        try:
            job = await asyncio.to_thread(self._begin, item)
        except TradingError as error:
            await asyncio.to_thread(self.lease.release)
            return {"state":"WAITING", "reason":error.code}
        if job.get("purpose") == "PAPER_RECOVERY":
            self.task = asyncio.create_task(self._run(job))
            return {"state":"RUNNING", "job_id":job["id"], "reason":"PAPER_MODEL_RECOVERY_IN_PROGRESS"}
        await asyncio.to_thread(self.lease.release)
        return job

    def _renew(self, job):
        with self.store.transaction(False) as tx:
            self._fence(tx, job)
            self._authorized(tx, job)
        self.lease.acquire()

    def _promote(self, job):
        trained = self.store.read("training_jobs", job["id"], {})
        if trained.get("state") != "COMPLETE" or not trained.get("model_id") or not trained.get("backtest_id"):
            raise TradingError("PAPER_RECOVERY_VALIDATION_INCOMPLETE")

        def guard(tx, model):
            self._fence(tx, job)
            self._authorized(tx, job)
            if self.key(model) != job["key"]:
                raise TradingError("PAPER_RECOVERY_MODEL_MISMATCH")
            report = tx.get("backtests", trained["backtest_id"], {})
            expected_kind="CONTEXTUAL_BACKTEST" if model.get("artifact",{}).get("feature_pipeline")=="technical-context-2" else "BACKTEST"
            if report.get("model_id") != model["id"] or report.get("kind") != expected_kind:
                raise TradingError("PAPER_RECOVERY_VALIDATION_INCOMPLETE")
            # Another owner-approved champion must not be silently replaced.
            if any(m.get("status") == "PAPER_CHAMPION" and self.key(m) == job["key"] for m in tx.all("models")):
                raise TradingError("PAPER_CHAMPION_ALREADY_AVAILABLE")
            state = tx.get("paper_recovery", job["key"])
            state.update(state="READY", stage="PAPER model recovered; signal and risk checks remain required",
                         finished_at=database_time(tx).isoformat(), model_id=model["id"], backtest_id=report["id"])
            tx.put("paper_recovery", job["key"], state)
            tx.event("paper-recovery", "PAPER_RECOVERY_VALIDATED", {"job_id":job["id"], "model_id":model["id"], "backtest_id":report["id"]})

        promote_paper(self.store, trained["model_id"], "paper-recovery", guard)

    def _failed(self, job, reason):
        with self.store.transaction() as tx:
            try:
                self._fence(tx, job)
            except TradingError:
                return  # An old process cannot overwrite its successor's state.
            current = database_time(tx)
            state = tx.get("paper_recovery", job["key"])
            delay=86400 if reason=="CONTEXT_STRATEGY_NOT_VALIDATED" else self.retry_seconds
            state.update(state="BLOCKED", stage="No new entries; PAPER model recovery will retry",
                         reason=reason, finished_at=current.isoformat(), retry_at=(current+timedelta(seconds=delay)).isoformat())
            tx.put("paper_recovery", job["key"], state)
            record = tx.get("training_jobs", job["id"], job)
            record.update(state="FAILED", reason=reason, finished_at=current.isoformat())
            tx.put("training_jobs", job["id"], record)
            tx.event("paper-recovery", "PAPER_RECOVERY_BLOCKED", {"job_id":job["id"], "reason":reason})

    async def _run(self, job):
        process = None
        try:
            process = await asyncio.create_subprocess_exec(sys.executable, "-m", "app.retrain", "--job-id", job["id"],
                env=training_environment(self.store), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
            deadline = asyncio.get_running_loop().time() + self.timeout_seconds
            while True:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TradingError("PAPER_RECOVERY_TIMED_OUT")
                try:
                    code = await asyncio.wait_for(process.wait(), min(20, remaining))
                    if code:
                        raise TradingError("PAPER_RECOVERY_TRAINING_FAILED")
                    break
                except asyncio.TimeoutError:
                    await asyncio.to_thread(self._renew, job)
            await asyncio.to_thread(self._renew, job)
            await asyncio.to_thread(self._promote, job)
        except asyncio.CancelledError:
            await asyncio.to_thread(self._failed, job, "PAPER_RECOVERY_INTERRUPTED")
            raise
        except Exception as error:
            await asyncio.to_thread(self._failed, job, getattr(error, "code", type(error).__name__))
        finally:
            if process and process.returncode is None:
                process.kill()
                await process.wait()
            await asyncio.to_thread(self.lease.release)

    async def stop(self):
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
