"""Migration contracts run only against the explicitly disposable CI database."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse
from uuid import uuid4

import psycopg
from psycopg import sql

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.platform.contracts import TradingError
from app.platform.migrations import apply_migrations, migration_status


class MigrationContracts(unittest.TestCase):
    def setUp(self):
        self.dsn = os.environ.get("POSTGRES_TEST_URL")
        if not self.dsn:
            raise RuntimeError("A dedicated POSTGRES_TEST_URL is mandatory")
        self.schema = "arixa_migration_" + uuid4().hex
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(self.schema)))
        parsed = urlparse(self.dsn)
        query = dict(parse_qsl(parsed.query))
        query["options"] = "-c search_path=" + self.schema
        self.url = urlunparse(parsed._replace(query=urlencode(query, quote_via=quote)))
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.path = self.directory / "0001_fixture.sql"
        self.path.write_text("CREATE TABLE IF NOT EXISTS preserved_records(id TEXT PRIMARY KEY, amount NUMERIC NOT NULL);")

    def tearDown(self):
        self.temp.cleanup()
        with psycopg.connect(self.dsn, autocommit=True) as conn:
            conn.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(self.schema)))

    def test_existing_rows_survive_upgrade_and_backup_precedes_ddl(self):
        with psycopg.connect(self.url) as conn:
            conn.execute("CREATE TABLE preserved_records(id TEXT PRIMARY KEY, amount NUMERIC NOT NULL)")
            conn.execute("INSERT INTO preserved_records VALUES('trade',123.45)")
        seen = []
        def backup():
            with psycopg.connect(self.url) as conn:
                seen.append(str(conn.execute("SELECT amount FROM preserved_records").fetchone()[0]))
        result = apply_migrations(self.url, backup, self.directory)
        self.assertEqual(seen, ["123.45"])
        self.assertEqual(result["applied"], [self.path.name])
        with psycopg.connect(self.url) as conn:
            self.assertEqual(str(conn.execute("SELECT amount FROM preserved_records").fetchone()[0]), "123.45")
        self.assertEqual(migration_status(self.url, self.directory)["pending"], [])
        self.assertEqual(apply_migrations(self.url, None, self.directory)["applied"], [])

    def test_changed_applied_file_is_rejected(self):
        apply_migrations(self.url, lambda: None, self.directory)
        self.path.write_text(self.path.read_text() + "\n-- changed history\n")
        with self.assertRaises(TradingError):
            migration_status(self.url, self.directory)

    def test_failed_migration_rolls_back_schema_and_ledger(self):
        self.path.write_text("CREATE TABLE IF NOT EXISTS preserved_records(id TEXT); CREATE INDEX IF NOT EXISTS impossible ON missing_table(id);")
        with self.assertRaises(psycopg.Error):
            apply_migrations(self.url, lambda: None, self.directory)
        with psycopg.connect(self.url) as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('preserved_records')").fetchone()[0])
            self.assertIsNone(conn.execute("SELECT to_regclass('arixa_schema_migrations')").fetchone()[0])

    def test_missing_backup_prevents_any_schema_upgrade(self):
        with self.assertRaises(TradingError):
            apply_migrations(self.url, None, self.directory)
        with psycopg.connect(self.url) as conn:
            self.assertIsNone(conn.execute("SELECT to_regclass('preserved_records')").fetchone()[0])
