import argparse
import os
from app.platform.research import backtest, train
from app.platform.store import Store, now
from app.platform.contracts import TradingError, aware
from datetime import datetime, timezone


def main(job_id):
    store=Store(os.getenv("PLATFORM_DB_PATH","data/platform.db"),os.getenv("DATABASE_URL",""))
    job=store.read("training_jobs",job_id)
    if not job or job["state"] != "RUNNING":
        raise SystemExit(2)
    try:
        model=train(store,job["venue"],job["instrument_id"],job.get("timeframe","15m"),job.get("horizon",5),"scheduled-trainer",job.get("family","linear"))
        validation = None
        if job.get("purpose") in {"PAPER_RECOVERY","CONTEXT_STUDY"}:
            validation = backtest(store,job["venue"],job["instrument_id"],job.get("timeframe","15m"),"paper-recovery",model["id"])
    except TradingError as error:
        with store.transaction() as tx:
            record=tx.get("training_jobs",job_id,{})
            if record.get("state")=="RUNNING":
                record.update(state="FAILED",reason=error.code,finished_at=now());tx.put("training_jobs",job_id,record)
        raise SystemExit(4) from None
    with store.transaction() as tx:
        job=tx.get("training_jobs",job_id)
        if not job or job["state"] != "RUNNING" or aware(job["deadline"])<=datetime.now(timezone.utc):
            raise SystemExit(3)
        job.update(state="COMPLETE",model_id=model["id"],finished_at=now())
        if validation:
            job["backtest_id"]=validation["id"]
        tx.put("training_jobs",job_id,job)
        tx.event("scheduled-trainer","CHALLENGER_TRAINING_COMPLETE",{"job_id":job_id,"model_id":model["id"],"live_eligible":False})


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--job-id",required=True)
    main(parser.parse_args().job_id)
