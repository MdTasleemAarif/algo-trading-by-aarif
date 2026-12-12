"""Durable records and audit chain shared by all application processes."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import sqlite3
import threading
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import unquote, urlparse


def database_binding(database_url: str) -> str:
    parsed = urlparse(database_url)
    hostname = (parsed.hostname or "").lower()
    project = None
    if hostname.startswith("db.") and hostname.endswith(".supabase.co"):
        project = hostname.split(".")[1]
    elif hostname.endswith(".pooler.supabase.com") and "." in unquote(parsed.username or ""):
        project = unquote(parsed.username).rsplit(".", 1)[1]
    if project:
        identity = f"supabase:{project.lower()}/{unquote(parsed.path.lstrip('/'))}"
        return hashlib.sha256(identity.encode()).hexdigest()
    identity = f"{parsed.hostname}:{parsed.port or 5432}/{unquote(parsed.path.lstrip('/'))}"
    return hashlib.sha256(identity.encode()).hexdigest()


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str)


class Transaction:
    def __init__(self, connection: Any, postgres: bool) -> None:
        self.connection = connection
        self.postgres = postgres
        self._prefetched: dict[str, dict[str, Any]] = {}

    def prefetch(self, collections) -> None:
        """Read selected collections in one DB round trip within this transaction."""
        names = tuple(dict.fromkeys(collections))
        if not names:
            return
        rows = self.sql("SELECT collection,record_key,body FROM platform_records WHERE collection IN (" + ",".join("?" for _ in names) + ")",names).fetchall()
        for name in names:
            self._prefetched[name] = {}
        for collection,key,body in rows:
            self._prefetched[collection][key] = json.loads(body)

    def sql(self, query: str, args: tuple = ()):
        return self.connection.execute(query.replace("?", "%s") if self.postgres else query, args)

    def get(self, collection: str, key: str, default: Any = None) -> Any:
        if collection in self._prefetched:
            return copy.deepcopy(self._prefetched[collection].get(key,default))
        row = self.sql("SELECT body FROM platform_records WHERE collection=? AND record_key=?", (collection, key)).fetchone()
        return json.loads(row[0]) if row else copy.deepcopy(default)

    def put(self, collection: str, key: str, value: Any) -> None:
        body = canonical(value)
        self.sql("INSERT INTO platform_records(collection,record_key,body) VALUES(?,?,?) ON CONFLICT(collection,record_key) DO UPDATE SET body=excluded.body", (collection, key, body))
        if collection in self._prefetched:
            self._prefetched[collection][key] = json.loads(body)

    def put_many(self, collection: str, records) -> None:
        """Pipeline research upserts; the outer transaction retains atomicity."""
        values = [(collection,key,canonical(value)) for key,value in records]
        if not values:
            return
        query = "INSERT INTO platform_records(collection,record_key,body) VALUES(?,?,?) ON CONFLICT(collection,record_key) DO UPDATE SET body=excluded.body"
        cursor = self.connection.cursor()
        try:
            cursor.executemany(query.replace("?","%s") if self.postgres else query,values)
        finally:
            cursor.close()
        if collection in self._prefetched:
            for _,key,body in values:
                self._prefetched[collection][key] = json.loads(body)

    def delete(self, collection: str, key: str) -> None:
        self.sql("DELETE FROM platform_records WHERE collection=? AND record_key=?", (collection, key))
        if collection in self._prefetched:
            self._prefetched[collection].pop(key,None)

    def all(self, collection: str) -> list[dict]:
        if collection in self._prefetched:
            return [copy.deepcopy(value) for _,value in sorted(self._prefetched[collection].items())]
        return [json.loads(row[0]) for row in self.sql("SELECT body FROM platform_records WHERE collection=? ORDER BY record_key", (collection,)).fetchall()]

    def keys(self, collection: str) -> list[str]:
        if collection in self._prefetched:return sorted(self._prefetched[collection])
        return [row[0] for row in self.sql("SELECT record_key FROM platform_records WHERE collection=? ORDER BY record_key",(collection,)).fetchall()]

    def model_headers(self, status="PAPER_CHAMPION"):
        fields=("venue","instrument_id","timeframe","status","approved_at","ts")
        expression=lambda field: f"body::jsonb->>'{field}'" if self.postgres else f"json_extract(body,'$.{field}')"
        columns=",".join(expression(field) for field in fields)
        rows=self.sql(f"SELECT record_key,{columns} FROM platform_records WHERE collection=? AND {expression('status')}=?",("models",status)).fetchall()
        return [{"id":row[0],**dict(zip(fields,row[1:]))} for row in rows]

    def recent_candles(self, items, limit=60):
        queries=[];args=[]
        # Timestamp keys require byte ordering. Locale collations can sort '~'
        # before digits, making an otherwise valid prefix interval empty.
        key='record_key COLLATE "C"' if self.postgres else 'record_key'
        for index,item in enumerate(items):
            prefix=f'{item["venue"]}:{item["instrument_id"]}:{item.get("timeframe","15m")}:'
            queries.append(f"SELECT body FROM (SELECT body FROM platform_records WHERE collection=? AND {key}>=? AND {key}<? ORDER BY {key} DESC LIMIT ?) AS bars_{index}")
            args.extend(("candles",prefix,prefix+"~",limit))
        return [json.loads(row[0]) for row in self.sql(" UNION ALL ".join(queries),tuple(args)).fetchall()] if queries else []

    def event(self, actor: str, action: str, payload: dict) -> dict:
        head = self.get("meta", "audit", {"seq": 0, "hash": "0" * 64})
        record = {"seq": head["seq"] + 1, "ts": now(), "actor": actor, "action": action, "payload": payload, "previous_hash": head["hash"]}
        record["hash"] = hashlib.sha256(canonical(record).encode()).hexdigest()
        self.put("audit", f"{record['seq']:016d}", record)
        self.put("meta", "audit", {"seq": record["seq"], "hash": record["hash"]})
        return record

    def events(self, actor: str, entries) -> list[dict]:
        """Append a contiguous audit chain in one pipelined transaction."""
        entries=list(entries)
        if not entries:return []
        head=self.get("meta","audit",{"seq":0,"hash":"0"*64})
        records=[]
        for action,payload in entries:
            record={"seq":head["seq"]+1,"ts":now(),"actor":actor,"action":action,"payload":payload,"previous_hash":head["hash"]}
            record["hash"]=hashlib.sha256(canonical(record).encode()).hexdigest()
            records.append(record)
            head={"seq":record["seq"],"hash":record["hash"]}
        self.put_many("audit",[(f'{r["seq"]:016d}',r) for r in records])
        self.put("meta","audit",head)
        return records


class Store:
    """Serialize money mutations with SQLite or a shared PostgreSQL lock.

    Financial state is durable, never dependent on a process-local dictionary.
    PostgreSQL advisory transaction locks fence concurrent application writers.
    """

    def __init__(self, path: str = "data/platform.db", database_url: str = "", *, initialize: bool = True) -> None:
        self.path = path
        self.database_url = database_url
        self.lock = threading.RLock()
        self.postgres = bool(database_url)
        self._pool = None
        self.binding = database_binding(database_url) if self.postgres else hashlib.sha256(str(Path(path).resolve()).encode()).hexdigest()
        if not initialize:
            if not self.postgres:
                raise ValueError("Uninitialized stores require PostgreSQL")
            return
        if not self.postgres:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as connection:
            if self.postgres:
                connection.execute("SELECT pg_advisory_xact_lock(74012639)")
            connection.execute("CREATE TABLE IF NOT EXISTS platform_records(collection TEXT NOT NULL,record_key TEXT NOT NULL,body TEXT NOT NULL,PRIMARY KEY(collection,record_key))")
            if self.postgres:
                # Supabase may expose public-schema tables through its Data API.
                # The backend connects as the table owner; anonymous API roles
                # must not be able to read sessions, password hashes or funds.
                connection.execute("ALTER TABLE platform_records ENABLE ROW LEVEL SECURITY")
            connection.commit()
        if not self.postgres:
            os.chmod(path, 0o600)

    @contextmanager
    def _connection(self):
        if self.postgres and self._pool is not None:
            with self._pool.connection() as connection:
                yield connection
            return
        if self.postgres:
            import psycopg
            settings = {key: os.environ[variable] for key, variable in (("sslmode", "PGSSLMODE"), ("sslrootcert", "PGSSLROOTCERT")) if os.getenv(variable)}
            connection = psycopg.connect(self.database_url, connect_timeout=10, **settings)
        else:
            connection = sqlite3.connect(self.path, timeout=30)
            connection.execute("PRAGMA journal_mode=WAL")
            connection.execute("PRAGMA synchronous=FULL")
        try:
            yield connection
        finally:
            connection.close()

    def enable_pool(self, size: int = 2) -> None:
        """Reuse a bounded number of TLS connections in long-running API processes."""
        if not self.postgres or self._pool is not None:
            return
        from psycopg_pool import ConnectionPool
        settings = {key: os.environ[variable] for key, variable in (("sslmode", "PGSSLMODE"), ("sslrootcert", "PGSSLROOTCERT")) if os.getenv(variable)}
        self._pool = ConnectionPool(self.database_url, kwargs={**settings,"connect_timeout":10},
            min_size=1, max_size=max(1,min(4,size)), timeout=10, max_idle=60, max_lifetime=300,
            reconnect_timeout=10, check=ConnectionPool.check_connection, open=True)

    def close(self) -> None:
        if self._pool is not None:
            self._pool.close()
            self._pool = None

    @contextmanager
    def transaction(self, write: bool = True) -> Iterator[Transaction]:
        # PostgreSQL MVCC readers must not queue behind a long writer in this
        # process. Financial writers still share both locks; SQLite is unchanged.
        guard=self.lock if write or not self.postgres else nullcontext()
        with guard, self._connection() as connection:
            try:
                if self.postgres:
                    connection.execute("BEGIN" if write else "BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                    if write:
                        connection.execute("SELECT pg_advisory_xact_lock(74012639)")
                else:
                    connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield Transaction(connection, self.postgres)
                connection.commit()
            except BaseException:
                connection.rollback()
                raise

    def read(self, collection: str, key: str, default: Any = None) -> Any:
        with self.transaction(False) as tx:
            return tx.get(collection, key, default)

    def list(self, collection: str) -> list[dict]:
        with self.transaction(False) as tx:
            return tx.all(collection)

    def integrity(self) -> dict:
        previous = "0" * 64
        sequence = 0
        with self.transaction(False) as tx:
            if self.postgres and tx.sql("SELECT to_regclass('platform_records')").fetchone()[0] is None:
                return {"healthy": True, "events": 0, "hash": previous}
            records = tx.all("audit")
            head = tx.get("meta", "audit", {"seq": 0, "hash": previous})
            for item in records:
                original = dict(item)
                digest = original.pop("hash")
                sequence += 1
                if item["seq"] != sequence or item["previous_hash"] != previous or hashlib.sha256(canonical(original).encode()).hexdigest() != digest:
                    return {"healthy": False, "reason": "AUDIT_CHAIN_BROKEN", "seq": sequence}
                previous = digest
            valid = head == {"seq": sequence, "hash": previous}
        return {"healthy": valid, "events": sequence, "hash": previous}

    def backup(self, destination: str) -> None:
        if self.postgres:
            raise ValueError("Use pg_dump for a consistent PostgreSQL backup")
        with self.lock, self._connection() as source:
            target = sqlite3.connect(destination)
            try:
                source.backup(target)
            finally:
                target.close()
        os.chmod(destination, 0o600)
