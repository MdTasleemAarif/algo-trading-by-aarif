#!/usr/bin/env python3
"""Safe local acceptance runner. Never inherits live broker/provider credentials."""
import argparse,json,os
from pathlib import Path
import subprocess,sys,tempfile,unittest
from datetime import datetime,timezone
from source_integrity import check_sources

ROOT=Path(__file__).resolve().parents[1]


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--browser",action="store_true")
    parser.add_argument("--build",action="store_true")
    parser.add_argument("--postgres",action="store_true")
    parser.add_argument("--output",default="evidence/local-acceptance.json")
    args=parser.parse_args()
    local=ROOT/".venv"/("Scripts/python.exe" if os.name=="nt" else "bin/python")
    if local.exists() and Path(sys.executable).absolute()!=local.absolute():
        raise SystemExit(subprocess.call([str(local),str(Path(__file__).resolve()),*sys.argv[1:]]))
    sys.path.insert(0,str(ROOT/"services/trading-core"))
    for key in list(os.environ):
        if key.startswith(("UPSTOX_","COINDCX_","NEWS_","LLM_","ALERT_","REFERENCE_")) or key in {"DATABASE_URL","BACKUP_DATABASE_URL","RESTORE_DATABASE_URL","PGSSLMODE","PGSSLROOTCERT","ADMIN_PASSWORD","ENCRYPTED_BACKUP_DIRECTORY","APP_ENCRYPTION_KEY","BACKUP_ENCRYPTION_KEY"}:
            os.environ.pop(key,None)
    os.environ.update(APP_ENV="development",TRADING_MODE="PAPER",AUTO_RETRAIN_ENABLED="false",NEWS_ENABLED="false",REFERENCE_FEED_ENABLED="false",PYTHONPATH=str(ROOT/"services/trading-core"))
    source_check=check_sources(ROOT)
    if not source_check["passed"]:
        print(json.dumps({"passed":False,"source_integrity":source_check},indent=2))
        return 1
    record={"ts":datetime.now(timezone.utc).isoformat(),"broker_credentials_used":False,"source_integrity":source_check}
    with tempfile.TemporaryDirectory(prefix="arixa-acceptance-") as temp:
        os.environ["PLATFORM_DB_PATH"]=temp+"/paper.db"
        suite=unittest.defaultTestLoader.discover(str(ROOT/"services/trading-core/tests"))
        result=unittest.TextTestRunner(verbosity=2).run(suite)
        record.update(tests_run=result.testsRun,failures=len(result.failures),errors=len(result.errors),skipped=len(result.skipped),passed=result.wasSuccessful())
        if args.postgres:
            if not os.getenv("POSTGRES_TEST_URL"):parser.error("--postgres requires a dedicated POSTGRES_TEST_URL; never use a live database")
            code=subprocess.call([sys.executable,"-m","unittest","discover","-s",str(ROOT/"services/trading-core/integration"),"-v"],cwd=ROOT)
            record["postgres_passed"]=code==0;record["passed"]=record["passed"] and code==0
        if args.build:
            for application in ("api","web"):
                subprocess.run(["npm.cmd" if os.name=="nt" else "npm","ci","--no-fund"],cwd=ROOT/"apps"/application,check=True)
                subprocess.run(["npm.cmd" if os.name=="nt" else "npm","run","build"],cwd=ROOT/"apps"/application,check=True)
            record["builds_passed"]=True
        if args.browser:
            path=Path(temp)/"browser.json"
            code=subprocess.call([sys.executable,str(ROOT/"scripts/e2e_smoke.py"),"--browser","--output",str(path)],cwd=ROOT)
            record["browser"]=json.loads(path.read_text()) if path.exists() else {"passed":False}
            record["passed"]=record["passed"] and code==0
    output=Path(args.output);output=output if output.is_absolute() else ROOT/output
    output.parent.mkdir(parents=True,exist_ok=True);output.write_text(json.dumps(record,indent=2)+"\n")
    print(json.dumps(record,indent=2))
    return 0 if record["passed"] else 1


if __name__=="__main__":raise SystemExit(main())
