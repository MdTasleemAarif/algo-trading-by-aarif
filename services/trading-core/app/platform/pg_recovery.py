"""Encrypted native PostgreSQL backups and non-destructive empty-target restore."""
from datetime import datetime, timezone
import hashlib, json, os, re, shutil, subprocess, tempfile
from pathlib import Path
from urllib.parse import urlparse, unquote, parse_qsl
import zipfile
from app.platform.contracts import TradingError
from app.platform.vault import cipher
from app.platform.store import Store, now, database_binding


def connection_environment(url):
    parsed = urlparse(url)
    if parsed.scheme not in {"postgres", "postgresql"} or not parsed.hostname or not parsed.path.strip("/"):
        raise TradingError("POSTGRES_URL_REQUIRED")
    allowed = {"PATH", "SYSTEMROOT", "WINDIR", "LD_LIBRARY_PATH", "TMPDIR", "PGSSLMODE", "PGSSLROOTCERT", "PGSSLCERT", "PGSSLKEY"}
    env = {k: v for k, v in os.environ.items() if k in allowed}
    env.update(
        PGHOST=parsed.hostname,
        PGPORT=str(parsed.port or 5432),
        PGDATABASE=unquote(parsed.path[1:]),
        PGUSER=unquote(parsed.username or ""),
        PGPASSWORD=unquote(parsed.password or ""),
        PGCONNECT_TIMEOUT="10",
    )
    names = {"sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT", "sslcert": "PGSSLCERT", "sslkey": "PGSSLKEY", "options": "PGOPTIONS"}
    for key, value in parse_qsl(parsed.query):
        if key in names:
            env[names[key]] = value
    return env


def native(command, env):
    result = subprocess.run(command, env=env, capture_output=True, timeout=300)
    if result.returncode:
        # Native stderr can echo DSNs or other sensitive values. Publish only a stable code.
        raise TradingError("POSTGRES_NATIVE_COMMAND_FAILED")
    return result


def native_client(kind, major):
    try:
        major = int(major)
    except (TypeError, ValueError):
        raise TradingError("INVALID_POSTGRES_BACKUP_VERSION") from None
    if not 10 <= major <= 99:
        raise TradingError("INVALID_POSTGRES_BACKUP_VERSION")
    override = os.getenv("PG_DUMP_BINARY" if kind == "pg_dump" else "PG_RESTORE_BINARY")
    executable = shutil.which(override) if override else (shutil.which(f"/usr/lib/postgresql/{major}/bin/{kind}") or shutil.which(kind))
    if not executable:
        raise TradingError("PG_DUMP_CLIENT_REQUIRED" if kind == "pg_dump" else "PG_RESTORE_CLIENT_REQUIRED")
    return executable


def backup_postgres(store, destination):
    if not store.postgres:
        raise TradingError("POSTGRES_STORE_REQUIRED")
    # Native commands need a session-affine endpoint: a direct connection or
    # Supabase's IPv4 session pooler on 5432, never its transaction pooler.
    backup_url = os.getenv("BACKUP_DATABASE_URL", "").strip() or store.database_url
    backup_env = connection_environment(backup_url)
    if backup_env["PGHOST"].endswith(".pooler.supabase.com") and backup_env["PGPORT"] != "5432":
        raise TradingError("BACKUP_REQUIRES_DIRECT_OR_SESSION_CONNECTION")
    if database_binding(backup_url) != database_binding(store.database_url):
        raise TradingError("BACKUP_DATABASE_MUST_MATCH_APPLICATION")
    schemas = [name.strip() for name in os.getenv("PG_BACKUP_SCHEMAS", "").split(",") if name.strip()]
    if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name) for name in schemas):
        raise TradingError("INVALID_BACKUP_SCHEMA")
    target = Path(destination)
    if target.exists():
        raise TradingError("BACKUP_TARGET_EXISTS")
    encryption = cipher("BACKUP_ENCRYPTION_KEY")
    with store.transaction(False) as tx:
        server = int(tx.sql("SHOW server_version_num").fetchone()[0]) // 10000
    executable = native_client("pg_dump", server)
    version = native([executable, "--version"], backup_env).stdout.decode()
    match = re.search(r"(\d+)\.?(\d+)?", version)
    if not match or int(match[1]) < server:
        raise TradingError("PG_DUMP_CLIENT_TOO_OLD")
    if not store.integrity()["healthy"]:
        raise TradingError("BACKUP_AUDIT_INTEGRITY_FAILED")
    with tempfile.TemporaryDirectory(prefix="arixa-pg-backup-") as temp:
        dump = Path(temp) / "database.dump"
        schema_options = [value for schema in schemas for value in ("--schema", schema)]
        native([executable, "--format=custom", "--no-owner", "--no-acl", *schema_options, "--file", str(dump)], backup_env)
        os.chmod(dump, 0o600)
        if dump.stat().st_size > 268435456:
            raise TradingError("LOCAL_BACKUP_SIZE_LIMIT_USE_NATIVE_OBJECT_STORAGE")
        metadata = {
            "format": "ARIXA_PG_BACKUP_V1",
            "server_major": server,
            "client_major": int(match[1]),
            "database_binding": database_binding(backup_url),
            "ts": now(),
            "sha256": hashlib.sha256(dump.read_bytes()).hexdigest(),
            "schemas": schemas or None,
        }
        bundle = Path(temp) / "backup.zip"
        with zipfile.ZipFile(bundle, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.write(dump, "database.dump")
            archive.writestr("metadata.json", json.dumps(metadata))
        encoded = encryption.encrypt(bundle.read_bytes())
        target.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(encoded)
            output.flush()
            os.fsync(output.fileno())
    return {"encrypted": True, "destination": str(target), "metadata": metadata}


def restore_postgres(source, target_url):
    import psycopg
    source = Path(source)
    if not source.is_file():
        raise TradingError("BACKUP_SOURCE_REQUIRED")
    if source.stat().st_size > 419430400:
        raise TradingError("LOCAL_RESTORE_SIZE_LIMIT")
    env = connection_environment(target_url)
    executable = shutil.which(os.getenv("PG_RESTORE_BINARY", "pg_restore"))
    if not executable:
        raise TradingError("PG_RESTORE_CLIENT_REQUIRED")
    settings = {k: os.environ[v] for k, v in (("sslmode", "PGSSLMODE"), ("sslrootcert", "PGSSLROOTCERT")) if os.getenv(v)}
    with psycopg.connect(target_url, connect_timeout=10, **settings) as connection:
        rows = connection.execute("SELECT table_schema,table_name FROM information_schema.tables WHERE table_type='BASE TABLE' AND table_schema NOT IN ('pg_catalog','information_schema')").fetchall()
        if rows:
            raise TradingError("RESTORE_REQUIRES_EMPTY_DEDICATED_DATABASE")
        public_exists = bool(connection.execute("SELECT nspname FROM pg_namespace WHERE nspname='public'").fetchall())
    decoded = cipher("BACKUP_ENCRYPTION_KEY").decrypt(source.read_bytes())
    with tempfile.TemporaryDirectory(prefix="arixa-pg-restore-") as temp:
        bundle = Path(temp) / "backup.zip"
        bundle.write_bytes(decoded)
        os.chmod(bundle, 0o600)
        with zipfile.ZipFile(bundle) as archive:
            if set(archive.namelist()) != {"metadata.json", "database.dump"}:
                raise TradingError("INVALID_PG_BACKUP_BUNDLE")
            if archive.getinfo("database.dump").file_size > 268435456:
                raise TradingError("LOCAL_RESTORE_SIZE_LIMIT")
            metadata = json.loads(archive.read("metadata.json"))
            payload = archive.read("database.dump")
            if metadata.get("database_binding") == database_binding(target_url):
                raise TradingError("RESTORE_TARGET_MUST_DIFFER_FROM_SOURCE_DATABASE")
            if metadata.get("format") != "ARIXA_PG_BACKUP_V1" or hashlib.sha256(payload).hexdigest() != metadata["sha256"]:
                raise TradingError("PG_BACKUP_CHECKSUM_FAILED")
            executable = native_client("pg_restore", metadata.get("client_major", metadata["server_major"]))
            dump = Path(temp) / "database.dump"
            dump.write_bytes(payload)
            os.chmod(dump, 0o600)
        selection = []
        if public_exists:
            # A fresh PostgreSQL database already has an empty public schema.
            # Reuse it instead of dropping it or failing CREATE SCHEMA public.
            listing = native([executable, "--list", str(dump)], env).stdout.decode("utf-8")
            lines = ["; " + line if re.match(r"^\d+;\s+\d+\s+\d+\s+SCHEMA\s+-\s+public(?:\s|$)", line) else line for line in listing.splitlines()]
            toc = Path(temp) / "restore.list"
            toc.write_text("\n".join(lines) + "\n", encoding="utf-8")
            os.chmod(toc, 0o600)
            selection = ["--use-list", str(toc)]
        native([executable, "--exit-on-error", "--single-transaction", "--no-owner", "--no-acl", *selection, "--dbname", env["PGDATABASE"], str(dump)], env)
    restored = Store(database_url=target_url)
    with restored.transaction() as tx:
        for activation in tx.all("live_activations"):
            activation["enabled"] = False
            tx.put("live_activations", activation["venue"], activation)
        tx.put("configuration","execution_mode",{"mode":"PAPER","reason":"RESTORE_REQUIRES_NEW_AUTHORIZATION","ts":now()})
        automation=tx.get("configuration","automation",{"watchlist":[]})
        automation["enabled"]=False
        tx.put("configuration","automation",automation)
        for venue in ("UPSTOX", "COINDCX"):
            tx.put("live_locks", venue, {"latched": True, "reason": "POSTGRES_BACKUP_RESTORE", "ts": now()})
        tx.put("controls", "GLOBAL", {"scope": "GLOBAL", "state": "RISK_LOCKED", "latched": True, "reason": "POSTGRES_RESTORE_REQUIRES_RECONCILIATION", "ts": now()})
        tx.sql("DELETE FROM platform_records WHERE collection='sessions'")
        for lease in tx.all("service_leases"):
            lease["expires_at"] = now()
            tx.put("service_leases", lease["name"], lease)
        tx.event("local-operator", "POSTGRES_RESTORE_LIVE_LOCKED", {})
    if not restored.integrity()["healthy"]:
        raise TradingError("RESTORED_AUDIT_CHAIN_INVALID")
    return {"restored": True, "live_activations_disabled": True, "sessions_revoked": True, "reconciliation_required": True}
