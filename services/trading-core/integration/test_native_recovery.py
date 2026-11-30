"""Exercise actual pg_dump/pg_restore against newly created disposable databases."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

from cryptography.fernet import Fernet
import psycopg
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.platform.migrations import apply_migrations, migration_status
from app.platform.pg_recovery import backup_postgres, restore_postgres
from app.platform.store import Store


@unittest.skipUnless(os.getenv("NATIVE_RECOVERY_TESTS") == "1", "Runs in the dedicated native-client container")
class NativeRecoveryContracts(unittest.TestCase):
    def test_backup_before_ddl_and_restore_preserve_records_and_lock_live(self):
        source_url = os.environ["POSTGRES_TEST_URL"]
        names = ["arixa_native_" + uuid4().hex for _ in range(2)]
        parsed = urlsplit(source_url)
        urls = [urlunsplit(parsed._replace(path="/" + name, query="")) for name in names]
        created = []
        try:
            with psycopg.connect(source_url, autocommit=True) as conn:
                for name in names:
                    conn.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0 ENCODING 'UTF8'").format(sql.Identifier(name)))
                    created.append(name)
            with patch.dict(os.environ, {"TRADING_MODE": "PAPER", "PGSSLMODE": "disable", "PGSSLROOTCERT": "", "BACKUP_DATABASE_URL": "", "BACKUP_ENCRYPTION_KEY": Fernet.generate_key().decode(), "PG_BACKUP_SCHEMAS": "public"}), tempfile.TemporaryDirectory() as directory:
                before = Path(directory) / "before.pg.enc"
                def backup_before_ddl():
                    with psycopg.connect(urls[0]) as conn:
                        self.assertIsNone(conn.execute("SELECT to_regclass('platform_records')").fetchone()[0])
                    backup_postgres(Store(database_url=urls[0], initialize=False), before)
                result = apply_migrations(urls[0], backup_before_ddl)
                self.assertTrue(result["backup_created"] and before.is_file())
                self.assertEqual(migration_status(urls[0])["pending"], [])
                store = Store(database_url=urls[0])
                with store.transaction() as tx:
                    tx.put("fixture", "cash", {"amount": "123.45"})
                    tx.put("live_activations", "UPSTOX", {"venue": "UPSTOX", "enabled": True})
                    tx.event("test", "FIXTURE_CREATED", {})
                after = Path(directory) / "after.pg.enc"
                backup_postgres(store, after)
                self.assertNotIn(b"PGDMP", after.read_bytes())
                result = restore_postgres(after, urls[1])
                restored = Store(database_url=urls[1])
                self.assertEqual(restored.read("fixture", "cash")["amount"], "123.45")
                self.assertFalse(restored.read("live_activations", "UPSTOX")["enabled"])
                self.assertTrue(result["sessions_revoked"] and result["reconciliation_required"])
                self.assertTrue(restored.integrity()["healthy"])
        finally:
            with psycopg.connect(source_url, autocommit=True) as conn:
                for name in created:
                    conn.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))
