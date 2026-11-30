"""Entrypoint for the dedicated native PostgreSQL backup container/job."""
from datetime import datetime,timezone
import json,os
from pathlib import Path
from uuid import uuid4
from app.platform.pg_recovery import backup_postgres
from app.platform.store import Store
from app.platform.contracts import TradingError
from urllib.parse import urlparse

if __name__=="__main__":
    if not os.getenv("BACKUP_ENCRYPTION_KEY"):
        raise TradingError("BACKUP_ENCRYPTION_KEY_REQUIRED")
    host=(urlparse(os.environ["DATABASE_URL"]).hostname or "").lower()
    if (host.endswith(".supabase.co") or host.endswith(".pooler.supabase.com")) and not os.getenv("BACKUP_DATABASE_URL","").strip():
        raise TradingError("SUPABASE_BACKUP_DATABASE_URL_REQUIRED")
    directory=Path(os.getenv("PG_BACKUP_DIRECTORY","/backups"))
    name=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")+"-"+uuid4().hex+".pg.enc"
    store=Store(database_url=os.environ["DATABASE_URL"], initialize=False)
    result=backup_postgres(store,directory/name)
    print(json.dumps({"encrypted_backup_created":True,"filename":name,"server_major":result["metadata"]["server_major"]}),flush=True)
