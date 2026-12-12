"""Synthetic fixtures test contracts only; their returns are not trading evidence."""
import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import math
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch
import httpx

import numpy as np

from app.platform.contextual_research import _execution_inputs, _outcome, assess, backtest_contextual, examples, promotion_evidence, replay, statistics, train_contextual
from app.platform.context_study import ContextStudy
from app.platform.contracts import DEFAULT_COSTS, DEFAULT_POLICY, Mode, TradingError
from app.platform.engine import TradingPlatform
from app.platform.research import dataset, import_candles, model_predict, promote_paper
from app.platform.research_history import collect
from app.platform.store import Store, canonical
from app.platform.strategy_context import VERSION, aggregate_closed, context, exit_plan, parameter_hash, parameters
from app.platform.venues import VenueService


def history(count=260):
    start=datetime(2025,1,1,tzinfo=timezone.utc);rows=[]
    for i in range(count):
        opening=100+3*math.sin(i/14)+i*.002;close=100+3*math.sin((i+1)/14)+i*.002
        stamp=start+timedelta(minutes=15*i)
        rows.append({"venue":"COINDCX","instrument_id":"TESTINR","timeframe":"15m","ts":stamp.isoformat(),"available_at":(stamp+timedelta(minutes=15)).isoformat(),
                     "open":str(opening),"high":str(max(opening,close)+.15),"low":str(min(opening,close)-.15),"close":str(close),"volume":str(100+i%9),"source":"SYNTHETIC_TEST_FIXTURE"})
    return rows


INFO={"venue":"COINDCX","instrument_id":"TESTINR","symbol":"TESTINR","tick_size":".01","qty_step":".001","min_qty":".001","min_notional":"1","source":"VENUE_METADATA","active":True,"metadata":{"pair":"I-TEST_INR"}}


class ContextTests(unittest.TestCase):
    def test_full_feature_pipeline_is_causal_and_filters_incomplete_data(self):
        rows=history(280);cutoff=rows[249]["available_at"]
        before=context(rows[:250],"15m",as_of=cutoff)
        rows[-1].update(close="100000",high="100001")
        self.assertEqual(context(rows,"15m",as_of=cutoff),before)
        self.assertGreater(len(before["features"]),100)
        self.assertTrue(before["summary"]["higher_timeframe"]["available"])
        self.assertIn("VERIFIED_AGGRESSOR_VOLUME_DELTA",before["summary"]["unavailable_inputs"])
        self.assertEqual(before["summary"]["parameter_hash"],parameter_hash(parameters()))

    def test_parameter_limits_and_unknown_settings_are_rejected(self):
        for overrides in ({"minimum_history":100},{"lookback":220,"minimum_history":240},{"stop_atr":float("nan")},{"higher_period":14.5},{"reward_risk":True},{"unknown":1}):
            with self.assertRaises(TradingError):parameters(overrides)

    def test_crypto_gap_duplicate_and_missing_higher_bars_fail_closed(self):
        rows=history();rows.pop(240)
        self.assertIn("CONTEXT_HISTORY_GAPS",context(rows,"15m")["summary"]["blockers"])
        rows=history();rows[-2]=dict(rows[-1])
        with self.assertRaisesRegex(TradingError,"DUPLICATE_CONTEXT_CANDLES"):context(rows,"15m")
        rows=history();rows=[r for i,r in enumerate(rows) if i%4!=0]
        with self.assertRaisesRegex(TradingError,"INSUFFICIENT_CONTEXT_HISTORY"):context(rows,"15m")

    def test_nse_aggregation_uses_session_anchor_and_rejects_short_or_gapped_hours(self):
        rows=history(25);start=datetime.fromisoformat("2025-01-06T09:15:00+05:30")
        for i,row in enumerate(rows):
            row.update(venue="UPSTOX",ts=(start+timedelta(minutes=15*i)).isoformat(),available_at=(start+timedelta(minutes=15*(i+1))).isoformat())
        result=aggregate_closed(rows,900,3600,"1h")
        self.assertEqual(len(result),6)
        self.assertEqual(datetime.fromisoformat(result[0]["ts"]),start)
        self.assertEqual(len(aggregate_closed(rows[:2]+rows[3:],900,3600,"1h")),5)
        self.assertEqual(result[0]["close"],rows[3]["close"])

    def test_atr_exit_plan_and_resistance_constraints(self):
        summary={"atr":1,"reference_price":100,"resistance":110,"strategy":"TREND_PULLBACK"}
        plan=exit_plan(summary,"100",".01",DEFAULT_POLICY)
        self.assertEqual(Decimal(plan["stop_price"]),Decimal("98.50"))
        self.assertGreaterEqual(Decimal(plan["reward_risk"]),2)
        with self.assertRaisesRegex(TradingError,"INSUFFICIENT_ROOM_TO_RESISTANCE"):
            exit_plan({**summary,"resistance":102},"100",".01",DEFAULT_POLICY)
        with self.assertRaisesRegex(TradingError,"STOP_DISTANCE_EXCEEDS_STRATEGY_LIMIT"):
            exit_plan({**summary,"atr":10},"100",".01",DEFAULT_POLICY)
        with self.assertRaisesRegex(TradingError,"CONTEXT_PRICE_MOVED"):
            exit_plan(summary,"104",".01",DEFAULT_POLICY)

    def test_replay_resolves_bar_ambiguity_to_stop_and_gaps_to_open(self):
        rows=history(4);inputs=_execution_inputs(INFO,DEFAULT_POLICY,DEFAULT_COSTS["COINDCX"])
        rows[0].update(open="100",high="105",low="95")
        plan={"stop_price":"99","target_price":"102"}
        price,_,reason=_outcome(rows,0,plan,inputs,2)
        self.assertEqual(reason,"STOP_OR_AMBIGUOUS_BAR");self.assertLess(price,Decimal("99"))
        rows[0]["open"]="97"
        price,_,reason=_outcome(rows,0,plan,inputs,2)
        self.assertEqual(reason,"GAPPED_STOP");self.assertLess(price,Decimal("97"))
        rows[0].update(open="100",high="100.5",low="99.5")
        rows[1]["ts"]=(datetime.fromisoformat(rows[1]["ts"])+timedelta(minutes=15)).isoformat()
        self.assertIsNone(_outcome(rows,0,plan,inputs,2))

    def test_no_small_or_losing_sample_is_promoted_as_profitable(self):
        zero={**statistics([]),"stopped_by_risk":False}
        result=assess(zero,zero,[])
        self.assertFalse(result["passed"]);self.assertFalse(result["live_eligible"])
        wins={**statistics([{"net_pnl":"2"}]*10),"stopped_by_risk":False}
        self.assertIsNone(wins["expectancy_95_interval"])
        self.assertFalse(assess(wins,wins,[wins]*3)["passed"])
        losses={**statistics([{"net_pnl":"-1"}]*40),"stopped_by_risk":False}
        self.assertIn("positive_holdout_net_pnl",assess(losses,losses,[losses]*3)["blockers"])

    def test_cost_stress_increases_both_fee_and_slippage_assumptions(self):
        base=_execution_inputs(INFO,DEFAULT_POLICY,DEFAULT_COSTS["COINDCX"])
        stress=_execution_inputs(INFO,DEFAULT_POLICY,DEFAULT_COSTS["COINDCX"],True)
        self.assertGreater(stress["rate"],base["rate"]);self.assertGreater(stress["slip"],base["slip"])

    def test_pending_automatic_entry_is_blocked_after_context_or_cost_changes(self):
        with TemporaryDirectory() as root:
            store=Store(str(Path(root)/"fill-guard.db"));TradingPlatform(store)
            order={"venue":"COINDCX","instrument_id":"TESTINR","model_version":"model"}
            model={"id":"model","venue":"COINDCX","instrument_id":"TESTINR","timeframe":"15m","status":"PAPER_CHAMPION","live_eligible":False,"artifact":{}}
            with store.transaction() as tx:
                tx.put("configuration","automation",{"enabled":True,"watchlist":[{"venue":"COINDCX","instrument_id":"TESTINR","timeframe":"15m"}]})
                tx.put("models","model",model)
                self.assertTrue(TradingPlatform._paper_model_current(tx,order))
                tx.put("configuration","contextual",{"enabled":True})
                self.assertFalse(TradingPlatform._paper_model_current(tx,order))
                model.update(artifact={"feature_pipeline":VERSION,"context_parameter_hash":"hash"},validation_report_id="report",metrics={"validation":{"passed":True}})
                report={"id":"report","model_id":"model","context_parameter_hash":"hash","cost_schedule":DEFAULT_COSTS["COINDCX"],"policy_version":DEFAULT_POLICY["version"],"validation":{"passed":True}}
                tx.put("models","model",model);tx.put("backtests","report",report)
                self.assertTrue(TradingPlatform._paper_model_current(tx,order))
                tx.put("costs","COINDCX",{**DEFAULT_COSTS["COINDCX"],"fee_bps":"99"})
                self.assertFalse(TradingPlatform._paper_model_current(tx,order))

    def test_replay_never_overlaps_positions_and_stops_after_consecutive_losses(self):
        rows=history(80)
        for row in rows:row.update(open="100",high="100.5",low="97",close="99")
        summary={"entry_confirmed":True,"strategy":"BREAKOUT_RETEST","atr":1,"reference_price":100,"resistance":105}
        indices=list(range(50));summaries=[summary]*len(indices)
        run=replay(rows,INFO,DEFAULT_POLICY,DEFAULT_COSTS["COINDCX"],parameters(),indices,summaries,np.ones(50),np.ones(50),0)
        self.assertEqual(run["trade_count"],3)
        self.assertTrue(run["stopped_by_risk"])
        self.assertLess(run["net_pnl"],0)

    def test_real_pipeline_training_backtest_and_runtime_use_same_schema(self):
        with TemporaryDirectory() as root:
            store=Store(str(Path(root)/"context.db"));platform=TradingPlatform(store);platform.add_instrument(INFO)
            import_candles(store,history(850),"SYNTHETIC_TEST_FIXTURE","test")
            model=train_contextual(store,"COINDCX","TESTINR","15m",12,"test")
            rows=dataset(store,"COINDCX","TESTINR","15m")
            prediction=model_predict(model,rows)
            self.assertEqual(prediction["context"]["version"],VERSION)
            self.assertEqual(model["artifact"]["features"],sorted(context(rows,"15m")["features"]))
            result=backtest_contextual(store,model,rows,INFO,DEFAULT_POLICY,DEFAULT_COSTS["COINDCX"],"test")
            self.assertEqual(result["kind"],"CONTEXTUAL_BACKTEST")
            self.assertFalse(result["validation"]["live_eligible"])
            if not result["validation"]["passed"]:
                with self.assertRaisesRegex(TradingError,"CONTEXT_STRATEGY_NOT_VALIDATED"):promote_paper(store,model["id"],"test")
            changed=[dict(r) for r in rows];changed[0]["volume"]="9000"
            with self.assertRaisesRegex(TradingError,"CONTEXT_EVIDENCE_DATA_CHANGED"):
                backtest_contextual(store,model,changed,INFO,DEFAULT_POLICY,DEFAULT_COSTS["COINDCX"],"test")
            with self.assertRaisesRegex(TradingError,"CONTEXT_RESEARCH_ASSUMPTIONS_CHANGED"):
                backtest_contextual(store,model,rows,INFO,{**DEFAULT_POLICY,"version":999},DEFAULT_COSTS["COINDCX"],"test")


class StudyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp=TemporaryDirectory();self.store=Store(str(Path(self.tmp.name)/"study.db"));self.platform=TradingPlatform(self.store)
        self.platform.add_instrument(INFO);self.venues=VenueService(self.platform);self.study=ContextStudy(self.platform,self.venues)
        with self.store.transaction() as tx:tx.put("configuration","automation",{"enabled":True,"watchlist":[{"venue":"COINDCX","instrument_id":"TESTINR","timeframe":"15m"}]})

    async def asyncTearDown(self):
        await self.study.stop();self.tmp.cleanup()

    async def test_study_reports_missing_provider_data_without_fabrication(self):
        with patch("app.platform.context_study.collect",new=AsyncMock(side_effect=TradingError("NO_CLOSED_CANDLES_RETURNED"))):
            await self.study.start(60,True,"owner");await self.study.task
        status=self.study.status()
        self.assertEqual(status["state"],"COMPLETE")
        self.assertEqual(status["results"][0]["reason"],"NO_CLOSED_CANDLES_RETURNED")
        self.assertEqual(self.store.list("models"),[]);self.assertEqual(self.store.list("live_orders"),[])
        self.assertTrue(self.store.read("configuration","contextual")["enabled"])

    async def test_study_mode_and_configuration_fences_prevent_stale_publication(self):
        job=self.study._begin(60,False,"owner")
        with self.store.transaction() as tx:tx.put("configuration","automation",{"enabled":True,"watchlist":[]})
        with self.assertRaisesRegex(TradingError,"CONTEXT_STUDY_CONFIGURATION_CHANGED"):self.study._checkpoint(job)
        self.study.lease.release()
        self.platform.mode=Mode.LIVE
        with self.assertRaisesRegex(TradingError,"PAPER_MODE_REQUIRED"):self.study._begin(60,True,"owner")

    async def test_interrupted_status_and_successor_fence_are_explicit(self):
        job=self.study._begin(60,False,"owner");self.study.lease.release()
        self.assertEqual(self.study.status()["state"],"INTERRUPTED")
        successor=ContextStudy(self.platform,self.venues);second=successor._begin(60,False,"owner")
        with self.assertRaisesRegex(TradingError,"CONTEXT_STUDY_FENCE_LOST"):self.study._record(job,{"state":"WRONG"})
        self.assertEqual(successor.status()["id"],second["id"])
        successor.lease.release()

    async def test_history_rejects_ignored_pagination_and_does_not_publish_partial_pages(self):
        from app.domain.market import Candle
        from app.domain.types import Venue
        future=Candle(Venue.COINDCX,"TESTINR","15m",datetime.now(timezone.utc)+timedelta(days=1),*[Decimal("100")]*4,Decimal("100"))
        adapter=AsyncMock();adapter.historical_candles.return_value=[future]
        with patch.object(self.venues,"adapter",return_value=adapter):
            with self.assertRaisesRegex(TradingError,"HISTORY_PAGINATION_NOT_HONOURED"):
                await collect(self.venues,"COINDCX","TESTINR","15m",60,"test")
        self.assertEqual(self.store.list("candles"),[])
        adapter.close.assert_awaited_once()

    async def test_history_fetches_older_pages_and_imports_only_closed_unique_bars(self):
        from app.domain.market import Candle
        from app.domain.types import Venue
        stamp=datetime.now(timezone.utc).replace(minute=0,second=0,microsecond=0)-timedelta(minutes=15*1400)
        bars=[Candle(Venue.COINDCX,"TESTINR","15m",stamp+timedelta(minutes=15*i),*[Decimal("100")]*4,Decimal("100")) for i in range(1400)]
        adapter=AsyncMock();adapter.historical_candles.side_effect=[bars[400:],bars[:400]]
        with patch.object(self.venues,"adapter",return_value=adapter):
            result=await collect(self.venues,"COINDCX","TESTINR","15m",60,"test")
        self.assertEqual(result["pages"],2);self.assertEqual(result["bars"],1400)
        self.assertEqual(len(self.store.list("candles")),1400)
        calls=adapter.historical_candles.await_args_list
        self.assertLess(calls[1].kwargs["end_time"],int(bars[400].ts.timestamp()*1000))
        self.assertEqual({r["source"] for r in self.store.list("candles")},{"VENUE_BACKFILL"})

    async def test_training_failure_and_study_restart_never_promote_a_candidate(self):
        with patch("app.platform.context_study.collect",new=AsyncMock(return_value={"bars":600})),patch.object(self.study,"_train",new=AsyncMock(side_effect=TradingError("INSUFFICIENT_CONTEXT_TRAINING_DATA"))):
            await self.study.start(60,True,"owner");await self.study.task
        result=self.study.status()
        self.assertEqual(result["results"][0]["reason"],"INSUFFICIENT_CONTEXT_TRAINING_DATA")
        self.assertFalse(result["live_eligible"])
        self.assertEqual(self.store.list("models"),[])

    async def test_waiting_for_training_registration_does_not_block_the_event_loop(self):
        started=threading.Event();release=threading.Event();observed=[]
        def database_wait(*args):
            started.set();observed.append(release.wait(3));raise TradingError("TEST_DATABASE_WAIT_FINISHED")
        with patch.object(self.study,"_begin_training",side_effect=database_wait):
            task=asyncio.create_task(self.study._train({},{}))
            await asyncio.to_thread(started.wait,3)
            release.set()
            with self.assertRaisesRegex(TradingError,"TEST_DATABASE_WAIT_FINISHED"):await task
        self.assertEqual(observed,[True])

    async def test_mode_database_wait_does_not_block_http_event_loop(self):
        from app.main import create_app
        app=create_app(self.store,start_worker=False)
        started=threading.Event();release=threading.Event();observed=[]
        def mode_database_wait():started.set();observed.append(release.wait(3))
        with patch.object(app.state.platform.execution_mode,"sync",side_effect=mode_database_wait):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://test") as client:
                task=asyncio.create_task(client.get("/health"))
                await asyncio.to_thread(started.wait,3);release.set()
                self.assertEqual((await task).status_code,200)
        self.assertEqual(observed,[True])


if __name__=="__main__":unittest.main()
