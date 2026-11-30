import argparse
import os
from app.platform.research import train
from app.platform.store import Store, now


def main(job_id):
    store=Store(os.getenv("PLATFORM_DB_PATH","data/platform.db"),os.getenv("DATABASE_URL",""))
    job=store.read("training_jobs",job_id)
    if not job or job["state"] != "RUNNING":
        raise SystemExit(2)
    model=train(store,job["venue"],job["instrument_id"],job.get("timeframe","15m"),5,"scheduled-trainer",job.get("family","linear"))
    with store.transaction() as tx:
        job=tx.get("training_jobs",job_id)
        job.update(state="COMPLETE",model_id=model["id"],finished_at=now())
        tx.put("training_jobs",job_id,job)
        tx.event("scheduled-trainer","CHALLENGER_TRAINING_COMPLETE",{"job_id":job_id,"model_id":model["id"],"live_eligible":False})


if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--job-id",required=True)
    main(parser.parse_args().job_id)
