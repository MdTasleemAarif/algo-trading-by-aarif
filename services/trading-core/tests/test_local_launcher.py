"""Local development must not inherit production data or trading authority."""
import importlib.util
from pathlib import Path
import shutil
import socket
import tempfile
import unittest

from cryptography.fernet import Fernet

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("local_launcher", ROOT / "scripts/run_local.py")
launcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launcher)


class LocalLauncherTests(unittest.TestCase):
    def test_paper_data_opt_in_does_not_load_private_trading_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            data = {"PAPER_MARKET_DATA_ENABLED":"true","UPSTOX_ACCESS_TOKEN":"data-token","UPSTOX_ANALYTICS_TOKEN":"annual-data-token","UPSTOX_ANALYTICS_TOKEN_EXPIRES_AT":"2027-01-01T00:00:00+05:30","COINDCX_API_SECRET":"private-secret"}
            env = launcher.local_environment(Path(directory), {}, inherited={}, market_data=data)
            self.assertEqual(env["TRADING_MODE"], "PAPER")
            self.assertEqual(env["UPSTOX_ACCESS_TOKEN"], "data-token")
            self.assertEqual(env["UPSTOX_ANALYTICS_TOKEN"], "annual-data-token")
            self.assertEqual(env["UPSTOX_ANALYTICS_TOKEN_EXPIRES_AT"],data["UPSTOX_ANALYTICS_TOKEN_EXPIRES_AT"])
            self.assertNotIn("COINDCX_API_SECRET", env)
            self.assertEqual(env["DATABASE_URL"], "")

    def test_existing_local_server_is_not_replaced(self):
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            listener.listen()
            with self.assertRaisesRegex(RuntimeError, "already in use"):
                launcher.require_free_port(listener.getsockname()[1])

    def test_cloud_settings_and_broker_secrets_are_excluded(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = b'APP_ENV=production\nDATABASE_URL=cloud-fixture\n'
            (root / ".env").write_bytes(original)
            inherited = {
                "PATH": "test-path", "APP_ENV": "production", "TRADING_MODE": "LIVE",
                "DATABASE_URL": "cloud-db", "BACKUP_DATABASE_URL": "cloud-backups",
                "CORE_URL": "https://cloud.test", "CORE_API_URL": "https://cloud.test",
                "UPSTOX_ACCESS_TOKEN": "must-not-inherit", "COINDCX_API_SECRET": "must-not-inherit",
                "NEWS_API_KEY": "must-not-inherit", "AUTO_RETRAIN_ENABLED": "true",
                "ALLOW_UNVALIDATED_MODEL_LIVE": "true", "SMTP_PASSWORD": "must-not-inherit",
            }
            env = launcher.local_environment(root, {"ADMIN_USERNAME": "owner", "ADMIN_PASSWORD": "local-fixture-password"}, inherited=inherited)
            self.assertEqual(env["APP_ENV"], "development")
            self.assertEqual(env["TRADING_MODE"], "PAPER")
            self.assertEqual(env["DATABASE_URL"], "")
            self.assertEqual(env["BACKUP_DATABASE_URL"], "")
            self.assertEqual(env["CORE_API_URL"], "http://127.0.0.1:3001")
            self.assertEqual(env["PLATFORM_DB_PATH"], str(root / "data/local-paper/platform.db"))
            self.assertEqual(env["PATH"], "test-path")
            self.assertFalse(any(key in env for key in ("UPSTOX_ACCESS_TOKEN", "COINDCX_API_SECRET", "NEWS_API_KEY", "SMTP_PASSWORD", "ALLOW_UNVALIDATED_MODEL_LIVE")))
            self.assertEqual((root / ".env").read_bytes(), original)
            self.assertEqual(inherited["TRADING_MODE"], "LIVE")

    def test_local_encryption_key_survives_restarts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = launcher.local_environment(root, {}, inherited={})
            token = Fernet(first["APP_ENCRYPTION_KEY"].encode()).encrypt(b'local-secret')
            second = launcher.local_environment(root, {}, inherited={})
            self.assertEqual(Fernet(second["APP_ENCRYPTION_KEY"].encode()).decrypt(token), b'local-secret')

    def test_missing_key_for_existing_database_is_not_replaced(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            state = root / "data/local-paper"
            state.mkdir(parents=True)
            (state / "platform.db").write_bytes(b'existing-local-database')
            with self.assertRaisesRegex(RuntimeError, "encryption.key is missing"):
                launcher.local_environment(root, {}, inherited={})
            self.assertFalse((state / "encryption.key").exists())

    @unittest.skipUnless(shutil.which("node"), "Node is required for dotenv parsing")
    def test_only_admin_fields_are_read_and_quotes_are_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            original = b'ADMIN_USERNAME="owner"\nADMIN_PASSWORD="test#quoted=password"\nCOINDCX_API_SECRET="excluded-fixture"\n'
            (root / ".env").write_bytes(original)
            settings = launcher.owner_settings(root, shutil.which("node"))
            self.assertEqual(settings, {"ADMIN_USERNAME": "owner", "ADMIN_PASSWORD": "test#quoted=password"})
            self.assertEqual((root / ".env").read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
