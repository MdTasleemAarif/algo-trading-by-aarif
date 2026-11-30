"""Official response-shape fixtures; these are not live broker certifications."""
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import httpx
from app.adapters.coindcx import CoinDCXAdapter
from app.adapters.upstox import UpstoxAdapter
from app.platform.broker_protocol import VenueBrokerPort
from app.platform.contracts import TradingError
from app.platform.engine import TradingPlatform
from app.platform.store import Store, now
from app.platform.venues import VenueService


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store(self.tmp.name+"/test.db")
        self.spec={"id":"local-order","client_order_id":"ar-test-stable-id","job_id":"job","venue":"UPSTOX","instrument_id":"NSE_EQ|TEST","side":"BUY","purpose":"ENTRY","kind":"LIMIT","quantity":"2","price":"100.01","ts":now()}

    def tearDown(self):
        self.tmp.cleanup()

    async def port(self,venue,handler,allow=True):
        adapter=UpstoxAdapter("fixture-not-a-real-token","fixture-algo") if venue=="UPSTOX" else CoinDCXAdapter("fixture-key","fixture-secret")
        await adapter.client.aclose()
        adapter.client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return VenueBrokerPort(adapter,self.store,lambda operation,identifier:allow)

    def test_upstox_native_sl_payload_and_exact_numbers(self):
        def handler(request):
            self.assertEqual(request.url.path,"/v3/order/place")
            self.assertEqual(request.headers["X-Algo-Name"],"fixture-algo")
            body=json.loads(request.content,parse_float=Decimal)
            self.assertEqual(body["order_type"],"SL")
            self.assertEqual(body["trigger_price"],Decimal("99.99"))
            self.assertEqual(body["price"],Decimal("99.95"))
            self.assertEqual(body["quantity"],2)
            self.assertEqual(body["product"],"I")
            self.assertFalse(body["slice"])
            return httpx.Response(200,json={"status":"success","data":{"order_ids":["broker-1"]}})
        async def run():
            port=await self.port("UPSTOX",handler)
            try:
                return await port.submit({**self.spec,"side":"SELL","kind":"STOP_LIMIT","price":"99.95","trigger_price":"99.99"})
            finally:
                await port.close()
        self.assertEqual(asyncio.run(run())["id"],"broker-1")

    def test_upstox_mutation_requires_algo_name_before_network(self):
        calls=[]
        async def run():
            adapter=UpstoxAdapter("fixture-not-a-real-token")
            await adapter.client.aclose()
            adapter.client=httpx.AsyncClient(transport=httpx.MockTransport(lambda request:calls.append(request)))
            port=VenueBrokerPort(adapter,self.store,lambda operation,identifier:True)
            try:
                await port.submit(self.spec)
            finally:
                await port.close()
        with self.assertRaises(TradingError):
            asyncio.run(run())
        self.assertEqual(calls,[])

    def test_upstox_reads_registered_static_ips_without_mutation(self):
        def handler(request):
            self.assertEqual(request.url.path,"/v2/user/ip")
            return httpx.Response(200,json={"status":"success","data":{"primary_ip":"203.0.113.10","secondary_ip":None,"primary_ip_updated_at":"2026-04-03 17:17:50"}})
        async def run():
            adapter=UpstoxAdapter("fixture-not-a-real-token","fixture-algo")
            await adapter.client.aclose()
            adapter.client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
            try:
                return await adapter.static_ips()
            finally:
                await adapter.close()
        result=asyncio.run(run())
        self.assertEqual(result["primary_ip"],"203.0.113.10")
        self.assertIsNone(result["secondary_ip"])

    def test_upstox_status_persists_account_ip_match_for_readiness(self):
        def handler(request):
            if request.url.path == "/v2/user/profile":
                return httpx.Response(200,json={"status":"success","data":{"user_id":"fixture"}})
            if request.url.path == "/v2/user/ip":
                return httpx.Response(200,json={"status":"success","data":{"primary_ip":"203.0.113.10","secondary_ip":"203.0.113.11"}})
            self.fail("Unexpected endpoint: "+request.url.path)
        async def run():
            platform=TradingPlatform(self.store)
            service=VenueService(platform)
            adapter=UpstoxAdapter("fixture-not-a-real-token","fixture-algo")
            await adapter.client.aclose()
            adapter.client=httpx.AsyncClient(transport=httpx.MockTransport(handler))
            service.adapter=lambda venue:adapter
            with patch.dict(os.environ,{"UPSTOX_ACCESS_TOKEN":"fixture-not-a-real-token","UPSTOX_TOKEN_EXPIRES_AT":"2099-01-01T00:00:00+00:00","UPSTOX_STATIC_IP":"203.0.113.10","UPSTOX_ALGO_NAME":"fixture-algo"}):
                health=await service.status("UPSTOX")
            return health,platform.readiness("UPSTOX")
        health,readiness=asyncio.run(run())
        self.assertEqual(health["static_ip_registration_state"],"MATCHED")
        self.assertTrue(readiness["checks"]["upstox_static_ip_account_match"])
        self.assertTrue(readiness["checks"]["upstox_algo_name_configured"])

    def test_no_mutation_authority_never_reaches_http(self):
        calls=[]
        async def run():
            port=await self.port("UPSTOX",lambda request:calls.append(request),False)
            try:
                await port.submit(self.spec)
            finally:
                await port.close()
        with self.assertRaises(TradingError):
            asyncio.run(run())
        self.assertEqual(calls,[])

    def test_upstox_actual_execution_missing_fees_remains_unknown(self):
        def handler(request):
            self.assertEqual(request.url.path,"/v2/order/trades")
            return httpx.Response(200,json={"data":[{"trade_id":"execution-1","order_id":"broker-1","quantity":1,"average_price":100.1,"exchange_timestamp":"03-Aug-2017 15:03:42"}]})
        async def run():
            port=await self.port("UPSTOX",handler)
            try:
                return await port.fills({**self.spec,"venue_order_id":"broker-1"})
            finally:
                await port.close()
        fills=asyncio.run(run())
        self.assertEqual(fills[0]["quantity"],"1")
        self.assertEqual(fills[0]["price"],"100.1")
        self.assertIsNone(fills[0]["fee_amount"])

    def test_upstox_v3_cash_excludes_pledged_margin(self):
        def handler(request):
            if request.url.path=="/v3/user/get-funds-and-margin":
                return httpx.Response(200,json={"data":{"available_to_trade":{"total":9000,"cash_available_to_trade":{"total":1000},"pledge_available_to_trade":{"total":8000}}}})
            return httpx.Response(200,json={"data":[]})
        async def run():
            port=await self.port("UPSTOX",handler)
            try:
                return await port.snapshot([])
            finally:
                await port.close()
        self.assertEqual(asyncio.run(run())["balances"]["INR"]["free"],"1000")

    def test_coin_signature_and_precision_do_not_use_float(self):
        def handler(request):
            self.assertEqual(request.url.path,"/exchange/v1/orders/create")
            expected=hmac.new(b"fixture-secret",request.content,hashlib.sha256).hexdigest()
            self.assertEqual(request.headers["X-AUTH-SIGNATURE"],expected)
            self.assertIn(b'0.123456789123456789',request.content)
            return httpx.Response(200,json={"orders":[{"id":"1234","client_order_id":self.spec["client_order_id"],"status":"open","total_quantity":"0.123456789123456789","remaining_quantity":"0.123456789123456789"}]})
        async def run():
            port=await self.port("COINDCX",handler)
            try:
                return await port.submit({**self.spec,"venue":"COINDCX","instrument_id":"BTCINR","quantity":"0.123456789123456789"})
            finally:
                await port.close()
        self.assertEqual(asyncio.run(run())["id"],"1234")

    def test_coin_spot_stop_unverified_is_rejected(self):
        async def run():
            port=await self.port("COINDCX",lambda request:self.fail("Unexpected network call"))
            try:
                await port.submit({**self.spec,"kind":"STOP_LIMIT","trigger_price":"99"})
            finally:
                await port.close()
        with self.assertRaises(TradingError):
            asyncio.run(run())

    def test_coin_trade_history_filters_owned_order_not_all_trades(self):
        def handler(request):
            body=json.loads(request.content)
            self.assertEqual(body["symbol"],"BTCINR")
            self.assertNotIn("page",body)
            self.assertNotIn("order_id",body)
            return httpx.Response(200,json=[{"id":10,"order_id":"ours","quantity":"0.1","price":"100.123456789123456789","fee_amount":"0.01","timestamp":1700000000000},{"id":11,"order_id":"manual","quantity":"5","price":"100","timestamp":1700000000000}])
        async def run():
            port=await self.port("COINDCX",handler)
            try:
                return await port.fills({**self.spec,"venue":"COINDCX","instrument_id":"BTCINR","venue_order_id":"ours"})
            finally:
                await port.close()
        fills=asyncio.run(run())
        self.assertEqual(len(fills),1)
        self.assertEqual(fills[0]["price"],"100.123456789123456789")
        self.assertIsNone(fills[0]["fee_amount"]) # Undocumented fee asset is not guessed.

    def test_coin_usable_and_locked_balances_are_distinct(self):
        def handler(request):
            if request.url.path.endswith("balances"):
                return httpx.Response(200,json=[{"currency":"INR","balance":"700","locked_balance":"300"},{"currency":"BTC","balance":"0.4","locked_balance":"0.6"}])
            return httpx.Response(200,json={"orders":[]})
        async def run():
            port=await self.port("COINDCX",handler)
            try:
                return await port.snapshot([{"instrument_id":"BTCINR","base_asset":"BTC"}])
            finally:
                await port.close()
        result=asyncio.run(run())
        self.assertEqual(result["balances"]["INR"]["free"],"700")
        self.assertEqual(result["balances"]["INR"]["total"],"1000")
        self.assertEqual(result["holdings"]["BTCINR"],"1.0")
