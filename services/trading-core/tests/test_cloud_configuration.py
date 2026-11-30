from pathlib import Path
import sys
import tempfile
import unittest
from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.platform.configuration import configuration_errors


class CloudConfigurationTests(unittest.TestCase):
    def production(self):
        return {"APP_ENV": "production", "TRADING_MODE": "PAPER", "DATABASE_URL": "postgresql://owner:private@aws-fixture.pooler.supabase.com:5432/postgres", "PGSSLMODE": "require", "ALLOWED_ORIGINS": "https://dashboard.example.test", "APP_ENCRYPTION_KEY": Fernet.generate_key().decode()}

    def test_production_does_not_fall_back_to_local_database(self):
        environment = self.production()
        environment["DATABASE_URL"] = ""
        self.assertIn("Production/live operation requires PostgreSQL DATABASE_URL", configuration_errors(environment))

    def test_missing_or_wrong_certificate_is_rejected(self):
        environment = self.production()
        environment["PGSSLMODE"] = "verify-full"
        self.assertTrue(any("CA file" in problem for problem in configuration_errors(environment)))
        with tempfile.NamedTemporaryFile(suffix=".crt") as certificate:
            environment["PGSSLROOTCERT"] = certificate.name
            self.assertEqual(configuration_errors(environment), [])

    def test_password_or_dsn_is_never_in_validation_messages(self):
        environment = self.production()
        environment["DATABASE_URL"] = "https://owner:do-not-publish@bad.example.test"
        errors = " ".join(configuration_errors(environment))
        self.assertIn("valid PostgreSQL", errors)
        self.assertNotIn("do-not-publish", errors)
        self.assertNotIn("bad.example.test", errors)

    def test_https_origin_has_no_path_or_embedded_credentials(self):
        for origin in ("http://localhost:3000", "https://site.example.test/path", "https://site.example.test/", "https://owner:secret@site.example.test"):
            environment = self.production()
            environment["ALLOWED_ORIGINS"] = origin
            self.assertTrue(any("ALLOWED_ORIGINS" in problem for problem in configuration_errors(environment)))

    def test_effective_ssl_setting_and_valid_key_are_required(self):
        environment = self.production()
        environment["PGSSLMODE"] = "disable"
        environment["APP_ENCRYPTION_KEY"] = "invalid-key"
        errors = configuration_errors(environment)
        self.assertTrue(any("encrypted PostgreSQL" in problem for problem in errors))
        self.assertTrue(any("Fernet" in problem for problem in errors))

    def test_unescaped_password_delimiter_is_detected_before_connecting(self):
        environment = self.production()
        environment["DATABASE_URL"] = "postgresql://owner:private@password@aws-fixture.pooler.supabase.com:5432/postgres"
        errors = configuration_errors(environment)
        self.assertTrue(any("encode it as %40" in problem for problem in errors))
        environment["DATABASE_URL"] = environment["DATABASE_URL"].replace("private@password", "private%40password")
        self.assertEqual(configuration_errors(environment), [])

    def test_live_mode_requires_server_certificate_verification(self):
        environment = self.production()
        environment["TRADING_MODE"] = "LIVE_CANARY"
        self.assertTrue(any("verified database TLS" in problem for problem in configuration_errors(environment)))
