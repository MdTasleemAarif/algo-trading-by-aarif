from pathlib import Path
import io
import os
import stat
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
from auto_deploy import DeploymentError, atomic_json, read_mode, source_archive_member, validate_config
from app.platform.contracts import TradingError
from app.platform.migrations import migration_files
from app.platform.store import database_binding


class DeploymentTests(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "POSIX modes are checked on the Linux deployment host")
    def test_public_source_remains_readable_under_the_private_service_umask(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            archive_path = root / "source.tar"
            with tarfile.open(archive_path, "w") as archive:
                for name in ("app", "app/platform"):
                    member = tarfile.TarInfo(name)
                    member.type = tarfile.DIRTYPE
                    member.mode = 0o755
                    archive.addfile(member)
                member = tarfile.TarInfo("app/platform/engine.py")
                member.mode = 0o644
                body = b"value = 1\n"
                member.size = len(body)
                archive.addfile(member, io.BytesIO(body))
            release = root / "release"
            release.mkdir(mode=0o700)
            previous = os.umask(0o077)
            try:
                private = root / "private.env"
                private.write_text("private fixture")
                with tarfile.open(archive_path) as archive:
                    archive.extractall(release, filter=source_archive_member)
            finally:
                os.umask(previous)
            self.assertEqual(stat.S_IMODE((release / "app/platform").stat().st_mode), 0o755)
            self.assertEqual(stat.S_IMODE((release / "app/platform/engine.py").stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE(private.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(release.stat().st_mode), 0o700)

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
