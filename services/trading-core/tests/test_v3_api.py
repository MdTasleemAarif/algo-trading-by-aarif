import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fastapi.testclient import TestClient
from app.main import create_app
from app.platform.store import Store


class APITests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(Store(self.tmp.name + "/api.db"), start_worker=False)
        self.app.state.auth.create_owner("owner", "test-only-password-2026")
        self.client = TestClient(self.app)
        self.headers = {}

    def tearDown(self):
        self.client.close()
        self.tmp.cleanup()

    def login(self):
        result = self.client.post("/auth/login", json={"username":"owner", "password":"test-only-password-2026"})
        self.assertEqual(result.status_code, 200)
        self.headers = {"x-csrf-token": result.json()["csrf"]}
        return result

    def test_health_is_public_without_financial_data(self):
        response = self.client.get("/health")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("equity", response.json())

    def test_read_endpoints_require_authentication(self):
        for path in ("/status", "/readiness", "/records/ledger", "/export/trades.csv", "/metrics"):
            self.assertEqual(self.client.get(path).status_code, 401)

    def test_write_endpoints_require_authentication(self):
        self.assertEqual(self.client.post("/paper/demo").status_code, 401)

    def test_cookie_is_http_only_and_strict(self):
        response = self.login()
        self.assertIn("HttpOnly", response.headers["set-cookie"])
        self.assertIn("SameSite=strict", response.headers["set-cookie"])

    def test_csrf_required_even_with_valid_session(self):
        self.login()
        self.assertEqual(self.client.post("/paper/demo").status_code, 403)

    def test_unapproved_origin_is_rejected(self):
        self.login()
        response = self.client.post("/paper/demo", headers={**self.headers, "origin":"https://evil.example"})
        self.assertEqual(response.status_code, 403)

    def test_demo_and_status_flow(self):
        self.login()
        response = self.client.post("/paper/demo", headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        status = self.client.get("/status").json()
        self.assertEqual(len(status["instruments"]), 2)
        self.assertEqual(status["equity"], "2000")

    def test_untrusted_account_fields_are_not_accepted(self):
        self.login()
        response = self.client.post("/paper/orders", headers=self.headers, json={"venue":"UPSTOX","instrument_id":"PAPER_EQ","request_id":"fixed-request-123","limit_price":"100","quantity":"1","stop_price":"99","target_price":"102","available_cash":"10000000"})
        self.assertEqual(response.status_code, 422)

    def test_live_endpoint_cannot_be_unlocked_by_request(self):
        self.login()
        response = self.client.post("/live/execute", headers=self.headers)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["detail"]["reason"], "LIVE_READINESS_NOT_ESTABLISHED")

    def test_legacy_unvalidated_execute_route_is_removed(self):
        self.login()
        self.assertEqual(self.client.post("/mock/execute", headers=self.headers).status_code, 404)

    def test_private_records_cannot_be_exported(self):
        self.login()
        self.assertEqual(self.client.get("/records/users").status_code, 404)
        self.assertEqual(self.client.get("/export/sessions.csv").status_code, 404)

    def test_rearm_requires_password(self):
        self.login()
        self.client.post("/control/GLOBAL/kill", headers=self.headers, json={"reason":"test incident"})
        denied = self.client.post("/control/GLOBAL/rearm", headers=self.headers, json={"reason":"reviewed incident"})
        self.assertEqual(denied.status_code, 403)
        allowed = self.client.post("/control/GLOBAL/rearm", headers=self.headers, json={"reason":"reviewed incident", "password":"test-only-password-2026"})
        self.assertEqual(allowed.status_code, 200)

    def test_logout_revokes_server_session(self):
        self.login()
        self.client.post("/auth/logout", headers=self.headers)
        self.assertEqual(self.client.get("/status").status_code, 401)

    def test_login_rate_limit_persists(self):
        for _ in range(8):
            self.client.post("/auth/login", json={"username":"owner","password":"incorrect"})
        result = self.client.post("/auth/login", json={"username":"owner","password":"test-only-password-2026"})
        self.assertEqual(result.status_code, 429)


if __name__ == "__main__":
    unittest.main()
