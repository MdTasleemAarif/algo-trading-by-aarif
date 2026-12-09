from datetime import datetime, timedelta, timezone
import hashlib
import asyncio
from decimal import Decimal
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import httpx

from app.domain.market import Instrument
from app.domain.types import Venue
from app.platform.contracts import Mode, TradingError
from app.platform.engine import TradingPlatform
from app.platform.paper_setup import PaperSetup
from app.platform.store import Store, canonical, now
from app.platform.venues import AutomationWorker, VenueService


class FakeAdapter:
    async def list_instruments(self):
        return [Instrument(venue=Venue.COINDCX, instrument_id=name, symbol=name, base_asset=asset, quote_asset="INR", qty_step=Decimal("1"), min_qty=Decimal("1"), metadata={"pair":name,"min_notional":"1","base_currency_precision":2}) for name,asset in (("TESTINR","BTC"),("OTHERINR","ETH"))]

    async def market_tickers(self):
        return [{"market":name,"last_price":"100","volume":"1000"} for name in ("TESTINR", "OTHERINR")]

    async def public_orderbook(self,pair):
        return {"bids":{"100":"1000"},"asks":{"100.01":"1000"},"timestamp":int(datetime.now(timezone.utc).timestamp()*1000)}

    async def close(self):
        pass


class FakeVenues:
    def __init__(self, platform):
        self.platform = platform
        self.calls = []

    def adapter(self, venue):
        self.calls.append(venue)
        if venue != "COINDCX":
            raise AssertionError("Coin-only setup must not contact Upstox")
        return FakeAdapter()

    async def backfill(self, *args):
        return {"source":"VENUE_BACKFILL"}

    async def quote(self, venue, instrument):
        return self.platform.ingest_quote({"venue":venue,"instrument_id":instrument,"bid":"102.10","ask":"102.12","available_quantity":"1000","event_id":uuid4().hex,"ts":now()})


class PaperSetupTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(str(Path(self.tmp.name) / "paper.db"))
        self.platform = TradingPlatform(self.store)
        self.venues = FakeVenues(self.platform)
        self.setup = PaperSetup(self.platform, self.venues)
        self.env = patch.dict(os.environ, {"APP_ENV":"development","PAPER_MARKET_DATA_ENABLED":"true"})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def train(self, store, venue, instrument, timeframe, horizon, actor):
        from app.platform.research import dataset, import_candles
        ts = datetime.now(timezone.utc)-timedelta(minutes=30)
        import_candles(store,[{"venue":venue,"instrument_id":instrument,"timeframe":timeframe,"ts":ts.isoformat(),"open":"100","high":"101","low":"99","close":"100","volume":"1000"}],"VENUE_BACKFILL","test-fixture")
        rows=dataset(store,venue,instrument,timeframe)
        # Explicit test fixture: forecasting is mocked in execution tests below.
        model = {"id":uuid4().hex,"venue":venue,"instrument_id":instrument,"timeframe":timeframe,"status":"CANDIDATE","live_eligible":False,"metrics":{"holdout_samples":100},"sources":["VENUE_BACKFILL"],"ts":now(),"data_scope":{"first_ts":rows[0]["ts"],"last_ts":rows[-1]["ts"]},"dataset_sha256":hashlib.sha256(canonical(rows).encode()).hexdigest()}
        with store.transaction() as tx:
            tx.put("models", model["id"], model)
        return model

    async def test_coin_only_preparation_enables_paper_and_retains_both_champions(self):
        with patch("app.platform.paper_setup.train", side_effect=self.train), patch("app.platform.paper_setup.backtest", return_value={"id":"test-backtest","trade_count":3}):
            self.setup.start(["COINDCX"], 2, "owner")
            await self.setup.task
        self.assertEqual(self.setup.status()["state"], "READY")
        config = self.store.read("configuration", "automation")
        self.assertTrue(config["enabled"])
        self.assertEqual(len(config["watchlist"]), 2)
        self.assertEqual(set(self.venues.calls), {"COINDCX"})
        self.assertEqual(len([m for m in self.store.list("models") if m["status"] == "PAPER_CHAMPION"]), 2)
        self.assertTrue(all(not m["live_eligible"] for m in self.store.list("models")))
        self.assertEqual(self.store.list("live_jobs"), [])

    async def test_failed_history_does_not_enable_automation(self):
        self.venues.backfill = AsyncMock(side_effect=TradingError("NO_CLOSED_CANDLES_RETURNED"))
        self.setup.start(["COINDCX"], 1, "owner")
        await self.setup.task
        self.assertEqual(self.setup.status()["state"], "BLOCKED")
        self.assertFalse(self.store.read("configuration", "automation", {}).get("enabled", False))

    async def test_preparing_one_market_preserves_the_other_and_capital(self):
        retained = {"venue":"UPSTOX","instrument_id":"NSE_EQ|RETAINED","timeframe":"15m"}
        with self.store.transaction() as tx:
            tx.put("configuration","automation",{"enabled":False,"watchlist":[retained]})
        accounts = self.store.list("accounts")
        with patch("app.platform.paper_setup.train",side_effect=self.train),patch("app.platform.paper_setup.backtest",return_value={"id":"test-backtest","trade_count":3}):
            self.setup.start(["COINDCX"],2,"owner")
            await self.setup.task
        config=self.store.read("configuration","automation")
        self.assertEqual(self.setup.status()["state"],"READY")
        self.assertEqual(len(config["watchlist"]),3)
        self.assertIn(retained,config["watchlist"])
        self.assertEqual(self.store.list("accounts"),accounts)

    async def test_concurrent_owner_change_is_not_overwritten_by_setup(self):
        async def changed(*args):
            with self.store.transaction() as tx:tx.put("configuration","automation",{"enabled":False,"watchlist":[{"venue":"UPSTOX","instrument_id":"NSE_EQ|NEW","timeframe":"15m"}]})
            return {"source":"VENUE_BACKFILL"}
        self.venues.backfill=changed
        with patch("app.platform.paper_setup.train",side_effect=self.train),patch("app.platform.paper_setup.backtest",return_value={"id":"test-backtest","trade_count":3}):
            self.setup.start(["COINDCX"],1,"owner")
            await self.setup.task
        self.assertEqual(self.setup.status()["reason"],"AUTOMATION_CHANGED_DURING_SETUP")
        config=self.store.read("configuration","automation")
        self.assertFalse(config["enabled"])
        self.assertEqual(config["watchlist"][0]["instrument_id"],"NSE_EQ|NEW")

    async def test_local_restart_clears_a_stuck_setup_without_enabling_trades(self):
        with self.store.transaction() as tx:
            tx.put("paper_setup", "latest", {"id":"interrupted-fixture","state":"RUNNING"})
        replacement = PaperSetup(self.platform, self.venues)
        self.assertEqual(replacement.status()["state"], "INTERRUPTED")
        self.assertFalse(self.store.read("configuration", "automation", {}).get("enabled", False))

    async def test_live_mode_is_rejected_before_market_requests(self):
        self.platform.mode = Mode.LIVE
        with self.assertRaisesRegex(TradingError, "PAPER_MODE_REQUIRED"):
            self.setup.start(["COINDCX"], 1, "owner")
        self.assertEqual(self.venues.calls, [])

    async def test_local_market_data_requires_opt_in(self):
        with patch.dict(os.environ, {"PAPER_MARKET_DATA_ENABLED":"false"}):
            with self.assertRaises(TradingError):
                self.setup.start(["COINDCX"], 1, "owner")

    async def test_decimal_order_book_keys_are_preserved(self):
        self.platform.add_instrument({"venue":"COINDCX","instrument_id":"TESTINR","symbol":"TEST","tick_size":"0.01","qty_step":"1","min_qty":"1","min_notional":"1","metadata":{"pair":"TEST_INR"}})
        payload = {"timestamp":int(datetime.now(timezone.utc).timestamp()*1000),"bids":{"100.0000":"10"},"asks":{"100.0100":"20"}}
        adapter = FakeAdapter()
        adapter.BASE_URL = "https://example.test"
        adapter.client = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200,json=payload)))
        venue = VenueService(self.platform)
        with patch.object(venue, "adapter", return_value=adapter):
            await venue.quote("COINDCX", "TESTINR")
        await adapter.client.aclose()
        self.assertEqual(self.store.read("quotes", "COINDCX:TESTINR")["available_quantity"], "10")

    async def test_paused_automation_keeps_protective_quotes_running(self):
        self.platform.add_instrument({"venue":"COINDCX","instrument_id":"TESTINR","symbol":"TEST","tick_size":"0.01","qty_step":"1","min_qty":"1","min_notional":"1"})
        self.platform.ingest_quote({"venue":"COINDCX","instrument_id":"TESTINR","bid":"99.98","ask":"100","available_quantity":"1000","event_id":uuid4().hex,"ts":now()})
        order = self.platform.request_entry({"venue":"COINDCX","instrument_id":"TESTINR","request_id":uuid4().hex,"limit_price":"100.10","quantity":"1","stop_price":"99","target_price":"102"})
        self.assertEqual(order["status"], "ACKNOWLEDGED")
        self.platform.ingest_quote({"venue":"COINDCX","instrument_id":"TESTINR","bid":"99.98","ask":"100","available_quantity":"1000","event_id":uuid4().hex,"ts":now()})
        with self.store.transaction() as tx:
            tx.put("configuration", "automation", {"enabled":False,"watchlist":[]})
        worker = AutomationWorker(self.platform, self.venues)
        with patch("app.platform.operations.operations_once", new=AsyncMock()), patch("app.platform.news_pipeline.poll_news", new=AsyncMock()), patch("app.platform.training_jobs.schedule_training", new=AsyncMock()):
            await worker.run_once()
            await worker.run_once()
        self.assertEqual(len(self.store.list("trades")), 1)
        self.assertTrue(all(Decimal(p["quantity"]) == 0 for p in self.store.list("positions")))
        self.assertEqual(self.store.list("live_orders"), [])

    async def test_worker_automatically_buys_and_exits_virtual_position(self):
        self.platform.add_instrument({"venue":"COINDCX","instrument_id":"TESTINR","symbol":"TEST","tick_size":"0.01","qty_step":"1","min_qty":"1","min_notional":"1"})
        model = self.train(self.store, "COINDCX", "TESTINR", "15m", 5, "owner")
        from app.platform.research import promote_paper
        promote_paper(self.store, model["id"], "owner")
        with self.store.transaction() as tx:
            tx.put("configuration", "automation", {"enabled":True,"watchlist":[{"venue":"COINDCX","instrument_id":"TESTINR","timeframe":"15m"}]})
        worker = AutomationWorker(self.platform, self.venues)
        # A fixed eligible signal tests execution only, not strategy profitability.
        with patch("app.platform.operations.operations_once", new=AsyncMock()), patch("app.platform.news_pipeline.poll_news", new=AsyncMock()), patch("app.platform.training_jobs.schedule_training", new=AsyncMock()), patch("app.platform.automation.model_predict",return_value={"ood":False,"probability_net_positive":0.9,"expected_net_return_pct":0.5,"drift_max_standard_deviations":1,"data_cutoff":now(),"model_id":model["id"]}):
            await worker.run_once()
            self.assertEqual(self.store.list("orders")[0]["status"], "ACKNOWLEDGED")
            await worker.run_once()
            self.assertTrue(any(Decimal(p["quantity"]) > 0 for p in self.store.list("positions")))
            async def target_quote(venue, instrument):
                return self.platform.ingest_quote({"venue":venue,"instrument_id":instrument,"bid":"104","ask":"104.02","available_quantity":"1000","event_id":uuid4().hex,"ts":now()})
            self.venues.quote = target_quote
            await worker.run_once()
            await worker.run_once()
        self.assertEqual(len(self.store.list("trades")), 1)
        self.assertEqual(len([o for o in self.store.list("orders") if o["side"] == "BUY"]), 1)
        self.assertTrue(self.platform.reconcile()["healthy"])
        self.assertEqual(self.store.list("live_orders"), [])

    async def test_no_trade_reason_is_retained_without_duplicate_rows_each_poll(self):
        self.platform.add_instrument({"venue":"COINDCX","instrument_id":"TESTINR","symbol":"TEST","tick_size":"0.01","qty_step":"1","min_qty":"1","min_notional":"1"})
        model=self.train(self.store,"COINDCX","TESTINR","15m",5,"owner")
        from app.platform.research import promote_paper
        promote_paper(self.store,model["id"],"owner")
        with self.store.transaction() as tx:tx.put("configuration","automation",{"enabled":True,"watchlist":[{"venue":"COINDCX","instrument_id":"TESTINR","timeframe":"15m"}]})
        worker=AutomationWorker(self.platform,self.venues)
        cutoff=now()
        with patch("app.platform.operations.operations_once",new=AsyncMock()),patch("app.platform.news_pipeline.poll_news",new=AsyncMock()),patch("app.platform.training_jobs.schedule_training",new=AsyncMock()),patch("app.platform.venues.dataset",return_value=[{"ts":cutoff,"available_at":cutoff}]),patch("app.platform.automation.model_predict",return_value={"ood":False,"probability_net_positive":.1,"expected_net_return_pct":-.5,"drift_max_standard_deviations":1,"data_cutoff":cutoff,"model_id":model["id"]}):
            await worker.run_once()
            await worker.run_once()
        decisions=self.store.list("decisions")
        self.assertEqual(len(decisions),1)
        self.assertEqual(decisions[0]["reason"],"NO_VALIDATED_EDGE")
        self.assertEqual(decisions[0]["analysis_cutoff"],cutoff)
        self.assertEqual(decisions[0]["signal_validation"]["blockers"],["PROBABILITY_BELOW_MINIMUM","EXPECTED_NET_RETURN_BELOW_MINIMUM"])
        self.assertFalse(self.store.read("worker_status","automation")["outcomes"][0]["signal_validation"]["eligible"])

    async def test_nonfinite_forecast_never_reaches_order_submission(self):
        self.platform.add_instrument({"venue":"COINDCX","instrument_id":"TESTINR","symbol":"TEST","tick_size":"0.01","qty_step":"1","min_qty":"1","min_notional":"1"})
        model=self.train(self.store,"COINDCX","TESTINR","15m",5,"owner")
        from app.platform.research import promote_paper
        promote_paper(self.store,model["id"],"owner")
        with self.store.transaction() as tx:tx.put("configuration","automation",{"enabled":True,"watchlist":[{"venue":"COINDCX","instrument_id":"TESTINR","timeframe":"15m"}]})
        worker=AutomationWorker(self.platform,self.venues)
        cutoff=now()
        with patch("app.platform.operations.operations_once",new=AsyncMock()),patch("app.platform.news_pipeline.poll_news",new=AsyncMock()),patch("app.platform.training_jobs.schedule_training",new=AsyncMock()),patch("app.platform.venues.dataset",return_value=[{"ts":cutoff,"available_at":cutoff}]),patch("app.platform.automation.model_predict",return_value={"ood":False,"probability_net_positive":float('nan'),"expected_net_return_pct":float('nan'),"drift_max_standard_deviations":1}):
            result=await worker.run_once()
        self.assertEqual(result["outcomes"][0]["reason"],"INVALID_MODEL_OUTPUT")
        self.assertEqual(self.store.list("orders"),[])
        self.assertEqual(self.store.list("live_orders"),[])

    async def test_slow_database_maintenance_does_not_block_async_request_processing(self):
        started=threading.Event();release=threading.Event()
        def delayed_maintenance(platform):
            started.set()
            if not release.wait(2):raise RuntimeError("Async request handling was blocked")
        worker=AutomationWorker(self.platform,self.venues)
        with patch("app.platform.reports.maintenance",side_effect=delayed_maintenance),patch("app.platform.operations.operations_once",new=AsyncMock()),patch("app.platform.news_pipeline.poll_news",new=AsyncMock()),patch("app.platform.training_jobs.schedule_training",new=AsyncMock()):
            cycle=asyncio.create_task(worker.run_once())
            try:
                self.assertTrue(await asyncio.wait_for(asyncio.to_thread(started.wait,2),3))
                # This coroutine must run before slow maintenance finishes.
                release.set()
                self.assertFalse((await cycle)["enabled"])
            finally:
                release.set()
                if not cycle.done():await cycle


if __name__ == "__main__":
    unittest.main()
