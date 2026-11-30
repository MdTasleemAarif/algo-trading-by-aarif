"""Versioned, transactional additive PostgreSQL schema upgrades."""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
from typing import Callable

from app.platform.contracts import TradingError

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
MIGRATION_LOCK = 74012640


def migration_files(directory: Path = MIGRATIONS) -> list[dict]:
    result = []
    versions = set()
    for path in sorted(directory.glob("*.sql")):
        match = re.fullmatch(r"(\d{4})_[a-z0-9_]+\.sql", path.name)
        if not match or path.is_symlink() or match[1] in versions:
            raise TradingError("INVALID_MIGRATION_FILENAME")
        versions.add(match[1])
        raw = path.read_bytes()
        source = raw.decode("utf-8-sig")
        clean = re.sub(r"/\*.*?\*/", "", source, flags=re.S)
        clean = re.sub(r"--[^\n]*", "", clean)
        statements = [statement.strip() for statement in clean.split(";") if statement.strip()]
        identifier = r'[a-zA-Z_][a-zA-Z0-9_.]*'
        allowed = (
            rf"CREATE\s+TABLE\s+IF\s+NOT\s+EXISTS\s+{identifier}\s*\(",
            rf"CREATE\s+(?:UNIQUE\s+)?INDEX\s+IF\s+NOT\s+EXISTS\s+{identifier}\s+ON\s+",
            rf"ALTER\s+TABLE\s+{identifier}\s+ENABLE\s+ROW\s+LEVEL\s+SECURITY\s*$",
            rf"ALTER\s+TABLE\s+{identifier}\s+ADD\s+COLUMN\s+IF\s+NOT\s+EXISTS\s+",
        )
        if not statements or any(not any(re.match(pattern, statement, re.I) for pattern in allowed) for statement in statements):
            raise TradingError("AUTOMATIC_MIGRATIONS_REQUIRE_ADDITIVE_DDL")
        result.append({"name": path.name, "checksum": hashlib.sha256(raw).hexdigest(), "statements": statements})
    if not result:
        raise TradingError("MIGRATION_FILES_REQUIRED")
    return result


def connection(database_url: str):
    import psycopg
    if not database_url:
        raise TradingError("POSTGRES_URL_REQUIRED")
    settings = {key: os.environ[name] for key, name in (("sslmode", "PGSSLMODE"), ("sslrootcert", "PGSSLROOTCERT")) if os.getenv(name)}
    return psycopg.connect(database_url, connect_timeout=10, **settings)


def pending_on_connection(conn, files: list[dict]) -> list[dict]:
    from psycopg import sql
    schema = conn.execute("SELECT current_schema()").fetchone()[0]
    exists = conn.execute("SELECT EXISTS(SELECT 1 FROM information_schema.tables WHERE table_schema=%s AND table_name='arixa_schema_migrations')", (schema,)).fetchone()[0]
    applied = {}
    if exists:
        applied = dict(conn.execute(sql.SQL("SELECT name,checksum FROM {} ORDER BY name").format(sql.Identifier(schema, "arixa_schema_migrations"))).fetchall())
    available = {entry["name"]: entry["checksum"] for entry in files}
    if any(name not in available or available[name] != checksum for name, checksum in applied.items()):
        raise TradingError("APPLIED_MIGRATION_CHANGED_OR_REMOVED")
    return [entry for entry in files if entry["name"] not in applied]


def migration_status(database_url: str, directory: Path = MIGRATIONS) -> dict:
    files = migration_files(directory)
    with connection(database_url) as conn:
        pending = pending_on_connection(conn, files)
    return {"pending": [entry["name"] for entry in pending], "total": len(files)}


def apply_migrations(database_url: str, before_apply: Callable[[], object] | None, directory: Path = MIGRATIONS) -> dict:
    from psycopg import sql
    if os.getenv("TRADING_MODE", "PAPER").upper() != "PAPER":
        raise TradingError("AUTOMATIC_SCHEMA_UPGRADES_REQUIRE_PAPER_MODE")
    files = migration_files(directory)
    with connection(database_url) as conn:
        with conn.transaction():
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (MIGRATION_LOCK,))
            pending = pending_on_connection(conn, files)
            if not pending:
                return {"applied": [], "backup_created": False}
            if before_apply is None:
                raise TradingError("ENCRYPTED_BACKUP_REQUIRED_BEFORE_MIGRATION")
            before_apply()
            schema = conn.execute("SELECT current_schema()").fetchone()[0]
            table = sql.Identifier(schema, "arixa_schema_migrations")
            conn.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {} (name TEXT PRIMARY KEY,checksum TEXT NOT NULL,applied_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp())").format(table))
            conn.execute(sql.SQL("ALTER TABLE {} ENABLE ROW LEVEL SECURITY").format(table))
            for entry in pending:
                for statement in entry["statements"]:
                    conn.execute(statement)
                conn.execute(sql.SQL("INSERT INTO {}(name,checksum) VALUES(%s,%s)").format(table), (entry["name"], entry["checksum"]))
    return {"applied": [entry["name"] for entry in pending], "backup_created": True}
