"""Scheduled reports, encrypted offline snapshots and explicit alert delivery."""
import asyncio
from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
from uuid import uuid4
import httpx
from app.platform.contracts import TradingError
from app.platform.news_pipeline import endpoint
from app.platform.reports import report
from app.platform.store import now
from app.platform.vault import encrypt


def encrypted_backup(store,destination):
    target=Path(destination)
    if target.exists():
        raise TradingError("BACKUP_TARGET_EXISTS")
    if store.postgres:
        raise TradingError("POSTGRES_BACKUP_REQUIRES_PG_DUMP")
    # Authenticate encryption key before creating any plaintext snapshot.
    from app.platform.vault import cipher
    cipher("BACKUP_ENCRYPTION_KEY")
    with tempfile.TemporaryDirectory(prefix="arixa-backup-") as temp:
        source=Path(temp)/"snapshot.db"
        store.backup(str(source))
        payload=encrypt(source.read_bytes(),"BACKUP_ENCRYPTION_KEY").encode()
        target.parent.mkdir(parents=True,exist_ok=True)
        fd=os.open(target,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,"wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
    return {"destination":str(target),"encrypted":True,"ts":now()}


async def operations_once(platform, client=None):
    store=platform.store
    from app.platform.execution_learning import collect
    await asyncio.to_thread(collect,store)
    from app.platform.reference import apply_due_actions
    from app.platform.asset_accounting import resolve_charges
    await asyncio.to_thread(apply_due_actions,platform)
    await asyncio.to_thread(resolve_charges,store)
    from app.platform.reference_feed import poll_reference
    await poll_reference(platform)
    current=datetime.now(timezone.utc)
    day=current.date().isoformat()
    report_key=current.strftime("%Y-%m-%dT%H")+":daily"
    with store.transaction() as tx:
        due=not tx.get("reports",report_key)
    if due:
        row=await asyncio.to_thread(report,platform,"daily")
        with store.transaction() as tx:
            tx.put("reports",report_key,row)
    backup_dir=os.getenv("ENCRYPTED_BACKUP_DIRECTORY","")
    if backup_dir and not store.postgres and not store.read("backup_runs",day):
        result=encrypted_backup(store,Path(backup_dir)/(day+"-"+uuid4().hex+".db.fernet"))
        with store.transaction() as tx:
            tx.put("backup_runs",day,result)
            tx.event("operations","ENCRYPTED_BACKUP_CREATED",{"day":day})
    url=os.getenv("ALERT_WEBHOOK_URL","")
    if not url:
        return {"alerts_delivery":"DASHBOARD_ONLY"}
    url=endpoint(url,set(os.getenv("ALERT_ALLOWED_HOSTS","").split(",")))
    own=client is None
    client=client or httpx.AsyncClient(timeout=8,follow_redirects=False,trust_env=False)
    try:
        for alert in store.list("alerts")[-20:]:
            if alert.get("active") is False or alert.get("delivery") in {"DELIVERED","SEND_UNCERTAIN"}:
                continue
            key=alert.get("id") or uuid4().hex
            with store.transaction() as tx:
                current=tx.get("alerts",key,{})
                if current.get("delivery") in {"DELIVERED","SEND_UNCERTAIN"} or current.get("active") is False:
                    continue
                alert.update(id=key,delivery="SEND_UNCERTAIN",attempted_at=now())
                tx.put("alerts",key,alert)
            # No credentials, balances or article text are sent in alerts.
            response=await client.post(url,json={k:alert.get(k) for k in ("id","venue","severity","reason","ts")},headers={"Idempotency-Key":key})
            response.raise_for_status()
            with store.transaction() as tx:
                alert.update(delivery="DELIVERED",delivered_at=now())
                tx.put("alerts",key,alert)
    finally:
        if own:
            await client.aclose()
    return {"alerts_delivery":"CONFIGURED_WEBHOOK"}
