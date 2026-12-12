import json
import hashlib
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx

from app.adapters.upstox import UpstoxAdapter
from app.main import create_app
from app.platform.contracts import Mode, TradingError
from app.platform.engine import TradingPlatform
from app.platform.paper_credentials import save_upstox_token, upstox_credential
from app.platform.store import Store
from app.platform.venues import VenueService, token_expiry


TOKEN = "test-only-upstox-paper-token-never-a-real-key"
PASSWORD = "test-only-owner-password-2026"


class PaperCredentialTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.env = patch.dict(os.environ, {"APP_ENCRYPTION_KEY": Fernet.generate_key().decode(), "TRADING_MODE":"PAPER", "RUNTIME_MODE_SWITCH_ENABLED":"false"})
        self.env.start()
        self.store = Store(str(Path(self.tmp.name)/"api.db"))
        self.app = create_app(self.store, start_worker=False)
        self.app.state.auth.create_owner("owner", PASSWORD)
        self.client = TestClient(self.app)
        login = self.client.post("/auth/login", json={"username":"owner", "password":PASSWORD})
        self.headers = {"x-csrf-token": login.json()["csrf"]}
        self.payload = {"access_token":TOKEN, "expires_at":token_expiry().isoformat(), "password":PASSWORD}
        self.path = "/venues/UPSTOX/paper-token"

    def tearDown(self):
        self.client.close()
        self.env.stop()
        self.tmp.cleanup()

    def post(self, **changes):
        with patch.object(UpstoxAdapter, "health", new=AsyncMock(return_value={"healthy":True})):
            return self.client.post(self.path, headers=self.headers, json={**self.payload, **changes})

    def test_verified_token_is_encrypted_and_not_returned_or_audited(self):
        response = self.post()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn(TOKEN, response.text)
        self.assertEqual(response.json()["scope"], "PAPER_MARKET_DATA_ONLY")
        encrypted = self.store.read("paper_credentials", "UPSTOX")
        self.assertNotIn(TOKEN, json.dumps(encrypted))
        self.assertEqual(upstox_credential(self.app.state.platform)["token"], TOKEN)
        audit=self.store.list("audit")
        self.assertTrue(any(r["action"]=="PAPER_MARKET_DATA_TOKEN_UPDATED" for r in audit))
        self.assertNotIn(TOKEN, json.dumps(audit))
        self.assertEqual(self.client.get("/records/paper_credentials").status_code, 404)
        self.assertEqual(self.client.get("/export/paper_credentials.csv").status_code, 404)
        self.assertEqual(self.store.list("live_orders"), [])

    def test_credentials_require_session_csrf_owner_and_reauthentication(self):
        self.assertEqual(self.client.post(self.path, json=self.payload).status_code, 403)
        self.assertEqual(self.post(password="incorrect").status_code, 403)
        with patch.object(self.app.state.auth, "reauthenticate", return_value=False):
            self.assertEqual(self.post(otp="123456").status_code, 403)
        with self.store.transaction() as tx:
            user = tx.get("users", "owner");user["role"]="viewer";tx.put("users", "owner", user)
            key=hashlib.sha256(self.client.cookies.get("trading_session").encode()).hexdigest()
            session=tx.get("sessions",key);session["role"]="viewer";tx.put("sessions",key,session)
        self.assertEqual(self.post().status_code, 403)
        self.client.cookies.clear()
        self.assertEqual(self.post().status_code, 401)
        self.assertEqual(self.store.list("paper_credentials"), [])

    def test_invalid_rejected_or_expired_token_never_replaces_working_one(self):
        self.assertEqual(self.post().status_code, 200)
        old = self.store.read("paper_credentials", "UPSTOX")
        with patch.object(UpstoxAdapter, "health", new=AsyncMock(return_value={"healthy":False})):
            response = self.client.post(self.path, headers=self.headers, json=self.payload)
            self.assertEqual(response.status_code, 409)
        for expiry in ((datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat(), (token_expiry()+timedelta(days=1)).isoformat(), "2026-01-01T03:30:00"):
            self.assertIn(self.post(expires_at=expiry).status_code, (409,422))
        self.assertEqual(self.post(access_token="contains spaces in a purported token").status_code, 409)
        self.assertEqual(self.store.read("paper_credentials", "UPSTOX"), old)

    def test_validation_never_reflects_secrets(self):
        for change in ({"access_token":"sensitive"}, {"expires_at":TOKEN}, {"unexpected":TOKEN}):
            response = self.post(**change)
            self.assertEqual(response.status_code, 422)
            self.assertNotIn(TOKEN, response.text)
            self.assertNotIn(PASSWORD, response.text)

    def test_live_runtime_uses_environment_and_rejects_paper_update(self):
        self.assertEqual(self.post().status_code, 200)
        self.app.state.platform.mode = Mode.LIVE
        with patch.dict(os.environ, {"UPSTOX_ACCESS_TOKEN":"test-live-environment"}):
            self.assertIsNone(upstox_credential(self.app.state.platform))
            self.assertEqual(VenueService(self.app.state.platform).upstox_credential()["token"], "test-live-environment")
            self.assertEqual(self.post().status_code,409)

    def test_expired_saved_token_fails_closed_and_does_not_fallback(self):
        self.assertEqual(self.post().status_code, 200)
        with self.store.transaction() as tx:
            row=tx.get("paper_credentials", "UPSTOX");row["expires_at"]=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat();tx.put("paper_credentials", "UPSTOX", row)
        with patch.dict(os.environ, {"UPSTOX_ACCESS_TOKEN":"old-env-token"}):
            self.assertEqual(VenueService(self.app.state.platform).upstox_credential()["token"], "")

    def test_annual_analytics_is_encrypted_preferred_and_never_a_live_token(self):
        expiry=(datetime.now(timezone.utc)+timedelta(days=360)).isoformat()
        self.assertEqual(self.post().status_code,200)
        response=self.post(credential_kind="ANALYTICS",expires_at=expiry)
        self.assertEqual(response.status_code,200,response.text)
        self.assertEqual(response.json()["renewal_policy"],"ANNUAL")
        saved=self.store.read("paper_credentials","UPSTOX_ANALYTICS")
        self.assertNotIn(TOKEN,json.dumps(saved))
        self.assertNotIn(TOKEN,json.dumps(self.store.list("audit")))
        with patch.dict(os.environ,{"UPSTOX_ANALYTICS_TOKEN":"environment-analytics-token"}):
            self.assertEqual(upstox_credential(self.app.state.platform)["token"],TOKEN)
            self.assertEqual(VenueService(self.app.state.platform).upstox_credential()["credential_kind"],"ANALYTICS")
        self.app.state.platform.mode=Mode.LIVE
        with patch.dict(os.environ,{"UPSTOX_ACCESS_TOKEN":"daily-trading-token"}):
            credential=VenueService(self.app.state.platform).upstox_credential()
            self.assertEqual(credential["credential_kind"],"DAILY")
            self.assertEqual(credential["token"],"daily-trading-token")
        self.assertEqual(self.post(credential_kind="ANALYTICS",expires_at=expiry).status_code,409)

    def test_analytics_expiry_invalid_or_rejected_credentials_never_replace(self):
        expiry=(datetime.now(timezone.utc)+timedelta(days=360)).isoformat()
        self.assertEqual(self.post(credential_kind="ANALYTICS",expires_at=expiry).status_code,200)
        saved=self.store.read("paper_credentials","UPSTOX_ANALYTICS")
        too_late=(datetime.now(timezone.utc)+timedelta(days=367)).isoformat()
        self.assertEqual(self.post(credential_kind="ANALYTICS",expires_at=too_late).status_code,409)
        with patch.object(UpstoxAdapter,"health",new=AsyncMock(return_value={"healthy":False})):
            response=self.client.post(self.path,headers=self.headers,json={**self.payload,"credential_kind":"ANALYTICS","expires_at":expiry})
            self.assertEqual(response.status_code,409)
        self.assertEqual(self.store.read("paper_credentials","UPSTOX_ANALYTICS"),saved)
        self.assertEqual(self.client.get("/records/paper_credentials").status_code,404)

    def test_analytics_environment_requires_future_expiry_and_is_paper_only(self):
        expiry=(datetime.now(timezone.utc)+timedelta(days=300)).isoformat()
        with patch.dict(os.environ,{"UPSTOX_ANALYTICS_TOKEN":TOKEN,"UPSTOX_ANALYTICS_TOKEN_EXPIRES_AT":expiry}):
            credential=upstox_credential(self.app.state.platform)
            self.assertEqual(credential["token"],TOKEN)
            self.assertEqual(credential["credential_kind"],"ANALYTICS")
        with patch.dict(os.environ,{"UPSTOX_ANALYTICS_TOKEN":TOKEN,"UPSTOX_ANALYTICS_TOKEN_EXPIRES_AT":""}):
            self.assertEqual(upstox_credential(self.app.state.platform)["token"],"")

    def test_context_study_requires_owner_csrf_and_reauthentication(self):
        path="/research/context-study";body={"password":PASSWORD,"days":60,"require_context":True}
        self.assertEqual(self.client.post(path,json=body).status_code,403)
        self.assertEqual(self.client.post(path,headers=self.headers,json={**body,"password":"incorrect"}).status_code,403)
        self.assertEqual(self.client.post(path,headers=self.headers,json=body).status_code,409)
        self.assertEqual(self.client.get(path).json(),{})
        self.assertEqual(self.client.post(path,headers=self.headers,json={**body,"days":61}).status_code,422)
        self.client.cookies.clear()
        self.assertEqual(self.client.get(path).status_code,401)

    def test_expired_health_is_not_presented_as_current_authentication(self):
        with self.store.transaction() as tx:
            tx.put("venue_health","UPSTOX",{"venue":"UPSTOX","healthy":True,"auth_state":"AUTH_VALID","expires_at":(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()})
        health=self.client.get("/venues/status").json()["items"][0]
        self.assertFalse(health["healthy"])
        self.assertEqual(health["auth_state"],"AUTH_EXPIRED")


class PaperMarketDataTests(unittest.IsolatedAsyncioTestCase):
    async def test_analytics_health_uses_quotes_and_never_profile_or_static_ip(self):
        calls=[]
        def handle(request):
            calls.append((request.method,request.url.path))
            return httpx.Response(200,json={"data":{"NSE_EQ:TEST":{"last_price":100}}})
        adapter=UpstoxAdapter(TOKEN,market_data_only=True)
        await adapter.close()
        adapter.client=httpx.AsyncClient(transport=httpx.MockTransport(handle))
        try:
            health=await adapter.health()
            self.assertTrue(health["healthy"])
            self.assertFalse(health["account_auth_verified"])
            self.assertEqual(calls,[("GET","/v3/market-quote/quotes")])
            with self.assertRaisesRegex(PermissionError,"MARKET_DATA_CREDENTIAL_CANNOT_TRADE"):
                await adapter.place_order(None)
            with self.assertRaisesRegex(PermissionError,"MARKET_DATA_CREDENTIAL_CANNOT_TRADE"):
                await adapter.cancel_order("test")
            self.assertEqual(len(calls),1)
        finally:await adapter.close()

    async def test_streaming_subscribes_ten_per_market_instead_of_first_ten_total(self):
        import asyncio
        from app.platform.feed_manager import FeedManager
        with TemporaryDirectory() as root:
            platform=TradingPlatform(Store(str(Path(root)/"feeds.db")))
            watch=[]
            for venue in ("COINDCX","UPSTOX"):
                for n in range(10):
                    instrument=f"TEST{n}"
                    platform.add_instrument({"venue":venue,"instrument_id":instrument,"symbol":instrument,"tick_size":"0.01","qty_step":"1","min_qty":"1","min_notional":"1"})
                    watch.append({"venue":venue,"instrument_id":instrument,"timeframe":"15m"})
            with platform.store.transaction() as tx:
                tx.put("configuration","automation",{"watchlist":watch,"enabled":True})
                tx.put("configuration","streaming",{"enabled":True})
            manager=FeedManager(platform,VenueService(platform))
            called={}
            async def loop(venue,items):
                called[venue]=len(items)
                await asyncio.Event().wait()
            with patch.object(manager,"venue_loop",side_effect=loop):
                await manager.refresh()
                await asyncio.sleep(0)
                self.assertEqual(called,{"UPSTOX":10,"COINDCX":10})
                await manager.stop()

    async def test_mode_change_during_broker_check_prevents_persistence(self):
        with TemporaryDirectory() as root, patch.dict(os.environ, {"APP_ENCRYPTION_KEY":Fernet.generate_key().decode(), "RUNTIME_MODE_SWITCH_ENABLED":"true"}):
            platform=TradingPlatform(Store(str(Path(root)/"mode.db")))
            async def changed():
                with platform.store.transaction() as tx:tx.put("configuration", "execution_mode", {"mode":"LIVE"})
                return {"healthy":True}
            async def health(adapter):return await changed()
            with patch.object(UpstoxAdapter,"health",new=health):
                with self.assertRaisesRegex(TradingError,"PAPER_MODE_REQUIRED"):
                    await save_upstox_token(platform,TOKEN,token_expiry().isoformat(),"owner")
            self.assertEqual(platform.store.list("paper_credentials"),[])

    async def test_bod_ticks_are_rupees_and_intraday_endpoint_is_used(self):
        seen=[]
        today=datetime.now(ZoneInfo("Asia/Kolkata")).date()
        def request(req):
            seen.append(req.url.path)
            if req.url.path.endswith("NSE.json.gz"):
                return httpx.Response(200,json=[{"segment":"NSE_EQ","instrument_type":"EQ","instrument_key":"NSE_EQ|TEST","trading_symbol":"TEST","tick_size":1}])
            return httpx.Response(200,json={"data":{"candles":[[f"{today}T09:15:00+05:30",100,101,99,100,1000,0]]}})
        adapter=UpstoxAdapter(TOKEN)
        await adapter.close()
        adapter.client=httpx.AsyncClient(transport=httpx.MockTransport(request))
        try:
            self.assertEqual((await adapter.list_instruments())[0].tick_size,Decimal("0.01"))
            bars=await adapter.intraday_candles("NSE_EQ|TEST","15m")
            self.assertEqual(bars[0].close,Decimal("100"))
            self.assertIn("/v3/historical-candle/intraday/NSE_EQ|TEST/minutes/15",seen)
        finally:await adapter.close()

    async def test_today_backfill_filters_open_candles_without_historical_call(self):
        from app.domain.market import Candle
        from app.domain.types import Venue
        with TemporaryDirectory() as root:
            platform=TradingPlatform(Store(str(Path(root)/"history.db")))
            platform.add_instrument({"venue":"UPSTOX","instrument_id":"NSE_EQ|TEST","symbol":"TEST","tick_size":"0.01","qty_step":"1","min_qty":"1","min_notional":"1"})
            current=datetime.now(timezone.utc)
            def bar(ts):return Candle(Venue.UPSTOX,"NSE_EQ|TEST","15m",ts,*[Decimal("100")]*4,Decimal("1000"))
            adapter=AsyncMock()
            adapter.intraday_candles.return_value=[bar(current-timedelta(minutes=30)),bar(current)]
            venue=VenueService(platform)
            with patch.object(venue,"adapter",return_value=adapter):
                day=current.astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat()
                result=await venue.backfill("UPSTOX","NSE_EQ|TEST","15m","owner",day,day)
            adapter.historical_candles.assert_not_awaited()
            adapter.intraday_candles.assert_awaited_once()
            self.assertEqual(len(platform.store.list("candles")),1)
