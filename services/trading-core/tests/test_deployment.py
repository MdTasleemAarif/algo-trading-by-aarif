from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from auto_deploy import DeploymentError, atomic_json, read_mode, validate_config
from app.platform.contracts import TradingError
from app.platform.migrations import migration_files
from app.platform.store import database_binding


class DeploymentTests(unittest.TestCase):
    def test_live_mode_cannot_be_hidden_by_env_spacing_or_quotes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ".env"
            for source in ("TRADING_MODE=LIVE", " TRADING_MODE = 'LIVE' # value", "export TRADING_MODE=LIVE", 'TRADING_MODE="${MODE}"'):
                path.write_text(source)
                with self.assertRaises(DeploymentError):
                    read_mode(path)
            path.write_text('TRADING_MODE="PAPER" # accepted')
            self.assertEqual(read_mode(path), "PAPER")

    def test_config_rejects_embedded_credentials_and_unapproved_branch(self):
        config = {"repository": "https://github.com/owner/repository.git", "branch": "deploy/backend", "health_url": "https://backend.example.test/health"}
        validate_config(config)
        for field, value in (("repository", "https://secret@github.com/owner/repository.git"), ("branch", "main"), ("health_url", "http://backend.example.test/health")):
            with self.assertRaises(DeploymentError):
                validate_config({**config, field: value})

    def test_atomic_state_can_be_read_after_replacement(self):
        import json
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            atomic_json(path, {"revision": "old"})
            atomic_json(path, {"revision": "new"})
            self.assertEqual(json.loads(path.read_text()), {"revision": "new"})
            self.assertEqual(list(Path(directory).iterdir()), [path])

    def test_distinct_supabase_projects_have_distinct_database_bindings(self):
        first = "postgresql://postgres.firstproject:secret@aws-0-example.pooler.supabase.com:5432/postgres"
        second = "postgresql://postgres.secondproject:secret@aws-0-example.pooler.supabase.com:5432/postgres"
        direct = "postgresql://postgres:secret@db.firstproject.supabase.co:5432/postgres"
        self.assertNotEqual(database_binding(first), database_binding(second))
        self.assertEqual(database_binding(first), database_binding(direct))

    def test_destructive_and_data_migrations_require_separate_maintenance(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "0001_example.sql"
            for source in ("DROP TABLE platform_records;", "TRUNCATE platform_records;", "DELETE FROM platform_records;", "ALTER TABLE platform_records DROP COLUMN body;"):
                path.write_text(source)
                with self.assertRaises(TradingError):
                    migration_files(Path(directory))
            path.write_text("ALTER TABLE platform_records ADD COLUMN IF NOT EXISTS note TEXT;")
            self.assertEqual(len(migration_files(Path(directory))), 1)

    def test_duplicate_migration_numbers_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            for name in ("0001_one.sql", "0001_two.sql"):
                (Path(directory) / name).write_text("CREATE TABLE IF NOT EXISTS fixture(id TEXT);")
            with self.assertRaises(TradingError):
                migration_files(Path(directory))
