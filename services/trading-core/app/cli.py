from __future__ import annotations

import argparse
import getpass
import json
import os

from app.platform.engine import TradingPlatform
from app.platform.security import Authentication, password_hash
from app.platform.store import Store


def main() -> None:
    parser = argparse.ArgumentParser(description="Local owner administration. Does not place broker orders.")
    parser.add_argument("command", choices=["init-admin", "reset-password", "create-viewer", "reset-mfa", "reconcile", "status", "backup", "backup-encrypted", "pg-backup", "pg-restore", "integrity", "generate-key", "check-database", "migrate-db"])
    parser.add_argument("--username", default="admin")
    parser.add_argument("--destination")
    parser.add_argument("--source")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    if args.command == "migrate-db":
        from app.platform.configuration import require_runtime_configuration
        from app.platform.migrations import apply_migrations, migration_status
        require_runtime_configuration()
        database_url = os.environ.get("DATABASE_URL", "")
        if args.check:
            print(json.dumps(migration_status(database_url)))
            return
        if not args.destination:
            parser.error("--destination is required for encrypted migration backups")
        from datetime import datetime, timezone
        from pathlib import Path
        from uuid import uuid4
        from app.platform.pg_recovery import backup_postgres
        def backup_before_upgrade():
            target = Path(args.destination) / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex + ".pg.enc")
            os.environ["PG_BACKUP_SCHEMAS"] = "public"
            backup_postgres(Store(database_url=database_url, initialize=False), target)
        print(json.dumps(apply_migrations(database_url, backup_before_upgrade)))
        return
    if args.command == "check-database":
        from app.platform.database_probe import check_database
        raise SystemExit(check_database(os.environ))
    if args.command == "generate-key":
        from cryptography.fernet import Fernet
        print(Fernet.generate_key().decode())
        return
    if args.command=="pg-restore":
        if not args.source or not os.getenv("RESTORE_DATABASE_URL"):
            parser.error("--source and a dedicated empty RESTORE_DATABASE_URL are required")
        from app.platform.pg_recovery import restore_postgres
        print(json.dumps(restore_postgres(args.source,os.environ["RESTORE_DATABASE_URL"]),indent=2));return
    store = Store(os.getenv("PLATFORM_DB_PATH", "data/platform.db"), os.getenv("DATABASE_URL", ""))
    platform = TradingPlatform(store)
    if args.command == "reset-mfa":
        with store.transaction() as tx:
            user=tx.get("users",args.username)
            if not user:
                parser.error("User does not exist")
            for key in ("mfa_secret","recovery_hashes","last_totp_counter"):
                user.pop(key,None)
            user["mfa_enabled"]=False
            tx.put("users",args.username,user)
            tx.sql("DELETE FROM platform_records WHERE collection='sessions'")
            for venue in ("UPSTOX","COINDCX"):
                activation=tx.get("live_activations",venue,{"venue":venue})
                activation["enabled"]=False
                tx.put("live_activations",venue,activation)
                tx.put("live_locks",venue,{"latched":True,"reason":"LOCAL_MFA_RECOVERY"})
            tx.event("local-operator","MFA_RESET_LIVE_DISABLED",{"username":args.username})
        print("MFA reset; sessions revoked and live entries locked. Set up MFA before live review.")
    elif args.command in {"init-admin", "reset-password", "create-viewer"}:
        pwd = getpass.getpass("Owner password (12+ characters): ")
        if pwd != getpass.getpass("Confirm password: "):
            parser.error("Passwords do not match")
        if args.command == "init-admin":
            Authentication(store).create_owner(args.username, pwd)
        elif args.command == "create-viewer":
            with store.transaction() as tx:
                if tx.get("users",args.username) or not tx.all("users"):
                    parser.error("Create the owner first and choose a new viewer username")
                tx.put("users",args.username,{"username":args.username,"password":password_hash(pwd),"role":"viewer"})
                tx.event("local-operator","VIEWER_CREATED",{"username":args.username})
        else:
            with store.transaction() as tx:
                user = tx.get("users", args.username)
                if not user:
                    parser.error("Owner does not exist")
                user["password"] = password_hash(pwd)
                tx.put("users", args.username, user)
                for session in tx.all("sessions"):
                    # Session record IDs are hashes, enumerate through SQL to revoke all.
                    tx.sql("DELETE FROM platform_records WHERE collection='sessions'")
                    break
                tx.event("local-operator", "OWNER_PASSWORD_RESET", {"username": args.username})
        print("Owner account updated. The password was not printed or stored in plaintext.")
    elif args.command in {"backup", "backup-encrypted", "pg-backup"}:
        if not args.destination:
            parser.error("--destination is required")
        if args.command=="pg-backup":
            from app.platform.pg_recovery import backup_postgres
            print(json.dumps(backup_postgres(store,args.destination),indent=2))
        elif args.command == "backup-encrypted":
            from app.platform.operations import encrypted_backup
            encrypted_backup(store,args.destination)
            print("Encrypted local snapshot created. Keep the backup key separately.")
        else:
            if os.path.exists(args.destination):
                parser.error("Choose a new backup path")
            store.backup(args.destination)
            print("Consistent local backup created. Encrypt before storing off host.")
    elif args.command == "reconcile":
        print(json.dumps(platform.reconcile(), indent=2))
    elif args.command == "integrity":
        print(json.dumps(store.integrity(), indent=2))
    else:
        print(json.dumps(platform.snapshot(), indent=2))


if __name__ == "__main__":
    main()
