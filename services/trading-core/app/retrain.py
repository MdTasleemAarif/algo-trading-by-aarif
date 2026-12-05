import argparse
import os
from app.platform.research import backtest, train
from app.platform.store import Store, now


def main(job_id):
    store=Store(os.getenv("PLATFORM_DB_PATH","data/platform.db"),os.getenv("DATABASE_URL",""))
    job=store.read("training_jobs",job_id)
    if not job or job["state"] != "RUNNING":
        raise SystemExit(2)
    model=train(store,job["venue"],job["instrument_id"],job.get("timeframe","15m"),5,"scheduled-trainer",job.get("family","linear"))
    validation = None
    if job.get("purpose") == "PAPER_RECOVERY":
        validation = backtest(store,job["venue"],job["instrument_id"],job.get("timeframe","15m"),"paper-recovery",model["id"])
    with store.transaction() as tx:
        job=tx.get("training_jobs",job_id)
        if not job or job["state"] != "RUNNING":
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
