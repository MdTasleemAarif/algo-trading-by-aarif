"""Bounded challenger training in a separate process; never auto-promote live."""
import asyncio
from datetime import datetime, timedelta, timezone
import os
import sys
from uuid import uuid4
from app.platform.contracts import aware
from app.platform.store import now


def training_environment(store):
    # Child research processes do not receive broker, news or AI credentials.
    allowed={"PATH","PYTHONPATH","VIRTUAL_ENV","SYSTEMROOT","TMPDIR","PLATFORM_DB_PATH","DATABASE_URL","PGSSLMODE","PGSSLROOTCERT","OPENBLAS_NUM_THREADS","OMP_NUM_THREADS"}
    env={k:v for k,v in os.environ.items() if k in allowed}
    env.update(OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1",PLATFORM_DB_PATH=store.path)
    if store.database_url:
        env["DATABASE_URL"]=store.database_url
    else:
        env.pop("DATABASE_URL",None)
    return env


async def schedule_training(store):
    if os.getenv("AUTO_RETRAIN_ENABLED","false").lower() != "true":
        return {"enabled":False}
    config=store.read("configuration","automation",{"watchlist":[]})
    for item in config["watchlist"][:20]:
        key=f'{item["venue"]}:{item["instrument_id"]}:{item.get("timeframe","15m")}'
        current=datetime.now(timezone.utc)
        with store.transaction() as tx:
            study=tx.get("context_studies","latest",{})
            lease=tx.get("service_leases","CONTEXT_STUDY",{})
            if study.get("state")=="RUNNING" and lease.get("expires_at") and aware(lease["expires_at"])>current:
                return {"enabled":True,"reason":"CONTEXT_STUDY_IN_PROGRESS"}
            schedule=tx.get("training_schedule",key,{})
            if schedule.get("next_at") and aware(schedule["next_at"]) > current:
                continue
            if any(j["state"] == "RUNNING" and aware(j["deadline"]) > current for j in tx.all("training_jobs")):
                return {"enabled":True,"reason":"TRAINER_BUSY"}
            # A crashed job is an explicit failure, never inferred successful.
            for stale in tx.all("training_jobs"):
                if stale["state"] == "RUNNING" and aware(stale["deadline"]) <= current:
                    stale.update(state="FAILED",reason="TRAINER_DEADLINE_EXCEEDED")
                    tx.put("training_jobs",stale["id"],stale)
            jid=uuid4().hex
            job={"id":jid,**item,"state":"RUNNING","ts":now(),"deadline":(current+timedelta(seconds=90)).isoformat(),"auto_promotion":False}
            job["family"]="ensemble" if os.getenv("AUTO_RETRAIN_FAMILY","linear")=="ensemble" else "linear"
            tx.put("training_jobs",jid,job)
            tx.put("training_schedule",key,{"next_at":(current+timedelta(hours=6)).isoformat(),"job_id":jid})
        # No broker/news/LLM credentials are inherited by the training subprocess.
        env=training_environment(store)
        process=None
        try:
            process=await asyncio.create_subprocess_exec(sys.executable,"-m","app.retrain","--job-id",jid,env=env,stdout=asyncio.subprocess.DEVNULL,stderr=asyncio.subprocess.DEVNULL)
            code=await asyncio.wait_for(process.wait(),timeout=60)
            if code:
                raise RuntimeError("Training process failed")
        except Exception:
            if process and process.returncode is None:
                process.kill()
                await process.wait()
            with store.transaction() as tx:
                job=tx.get("training_jobs",jid)
                job.update(state="FAILED",reason="TRAINING_FAILED_OR_TIMED_OUT",finished_at=now())
                tx.put("training_jobs",jid,job)
        return store.read("training_jobs",jid)
    return {"enabled":True,"reason":"NO_TRAINING_DUE"}
