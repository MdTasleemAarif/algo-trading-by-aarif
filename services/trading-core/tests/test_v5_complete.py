import asyncio
from datetime import datetime,timedelta,timezone
from decimal import Decimal
import json
from pathlib import Path
import sys,tempfile,unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import numpy as np
from fastapi.testclient import TestClient
from app.main import create_app,seed_demonstration
from app.platform.contracts import TradingError
from app.platform.engine import TradingPlatform
from app.platform.ensemble import fit_ensemble,predict,calibrate_members
from app.platform.research import train,model_predict,dataset,import_candles
from app.platform.execution_learning import context,collect,train_execution,approve,advise
from app.platform.reference import register_action,adjusted_rows,register_fx,fx_rate,apply_due_actions
from app.platform.asset_accounting import register_lot,register_asset_charge,resolve_charges,fee_disposals,configure_tax,tax_report
from app.platform.live_ledger import post_fill
from app.platform.live_risk import risk_state
from app.platform.leadership import ServiceLease
from app.platform.streaming import TickPipeline
from app.platform.feed_sources import CoinDecoder,upstox_events
from app.platform.store import Store,now


class CompleteTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(self.tmp.name+"/platform.db");self.platform=TradingPlatform(self.store)
        self.platform.add_instrument({"venue":"UPSTOX","instrument_id":"EQ","symbol":"EQ","tick_size":"0.01","qty_step":"1","min_qty":"1","min_notional":"1","active":True},"test")
        self.platform.ingest_quote({"venue":"UPSTOX","instrument_id":"EQ","bid":"99.98","ask":"100","available_quantity":"10000","event_id":"book","ts":now()})

    def tearDown(self):self.tmp.cleanup()

    def test_ensemble_is_deterministic_json_and_bounded(self):
        rng=np.random.default_rng(7);x=rng.normal(size=(120,4));y=x[:,0]*x[:,1]+rng.normal(size=120)*0.2
        first=fit_ensemble(x[:80],y[:80],epochs=8)
        second=fit_ensemble(x[:80],y[:80],epochs=8)
        self.assertEqual(first,second)
        calibrate_members(first,x[80:100],y[80:100]);p,r=predict(first,x[100:])
        self.assertTrue(((0<=p)&(p<=1)).all());self.assertTrue(np.isfinite(r).all())
        self.assertEqual(len(json.loads(json.dumps(first))["members"]),3)
        self.assertTrue(np.allclose(first["mean"],x[:80].mean(axis=0)))

    def test_full_ensemble_training_prediction_backwards_compatible(self):
        seed_demonstration(self.platform,"test")
        model=train(self.store,"UPSTOX","PAPER_EQ","15m",5,"test",family="ensemble")
        prediction=model_predict(model,dataset(self.store,"UPSTOX","PAPER_EQ","15m"))
        self.assertEqual(prediction["family"],"DEEP_ENSEMBLE_V1")
        self.assertEqual(len(prediction["uncertainty"]["member_probabilities"]),3)
        self.assertFalse(model["live_eligible"])
        self.assertIsNotNone(prediction["specialists"]["downside_return_pct"])
        model["artifact"]["members"][0]["b1"][0]+=1
        with self.assertRaises(TradingError):model_predict(model,dataset(self.store,"UPSTOX","PAPER_EQ","15m"))

    def observations(self,source="PAPER",n=240):
        rng=np.random.default_rng(44)
        with self.store.transaction() as tx:
            for i in range(n):
                features=[float(rng.uniform(0.5,3)),float(rng.uniform(0.001,0.1)),float(rng.uniform(3,7)),float(rng.uniform(0,2))]
                fill=1.0 if features[1]<0.07 else 0.5
                row={"id":f"obs-{i:04}","venue":"UPSTOX","order_id":f"order-{i}","decision_ts":(datetime.now(timezone.utc)-timedelta(minutes=n-i)).isoformat(),"known_at":now(),"source":source,"features":features,"filled_fraction":fill,"adverse_cost_bps":features[0]*0.3+features[1]*2,"horizon_seconds":10,"content_hash":str(i)}
                tx.put("execution_observations",row["id"],row)

    def test_execution_learning_cannot_promote_paper_data_live(self):
        self.observations();model=train_execution(self.store,"UPSTOX","test")
        with self.assertRaises(TradingError):approve(self.store,model["id"],"LIVE","test")
        approve(self.store,model["id"],"PAPER","test")
        quote=self.store.read("quotes","UPSTOX:EQ")
        result=advise(self.store,"UPSTOX","EQ",quote,Decimal("2"),Decimal("100.10"))
        self.assertLessEqual(Decimal(result["quantity"]),2)
        self.assertLessEqual(Decimal(result["limit_price"]),Decimal("100.10"))
        self.assertEqual(result["model_id"],model["id"])

    def test_execution_costs_out_of_domain_cause_abstention(self):
        self.observations();model=train_execution(self.store,"UPSTOX","test");approve(self.store,model["id"],"PAPER","test")
        quote={**self.store.read("quotes","UPSTOX:EQ"),"bid":"90","ask":"100"}
        result=advise(self.store,"UPSTOX","EQ",quote,Decimal("1"),Decimal("100"))
        self.assertTrue(result["reject"])

    def test_clock_lease_fences_other_owner_and_expired_writer(self):
        a=ServiceLease(self.store,"test","a");first=a.acquire()
        b=ServiceLease(Store(self.store.path),"test","b")
        with self.assertRaises(TradingError):b.acquire()
        with self.store.transaction() as tx:
            row=tx.get("service_leases","test");row["expires_at"]=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat();tx.put("service_leases","test",row)
        second=b.acquire()
        self.assertGreater(second["epoch"],first["epoch"]);self.assertFalse(a.valid());self.assertTrue(b.valid())
        a.release();self.assertTrue(b.valid())

    def test_action_adjustments_are_asof_and_do_not_modify_raw(self):
        current=datetime.now(timezone.utc)
        action={"id":"split-001","venue":"UPSTOX","instrument_id":"EQ","kind":"SPLIT","announced_at":(current-timedelta(days=2)).isoformat(),"effective_at":(current-timedelta(days=1)).isoformat(),"ratio":"2","source_url":"https://exchange.example/notice"}
        register_action(self.store,action,"test")
        rows=[{"venue":"UPSTOX","instrument_id":"EQ","ts":(current-timedelta(days=3)).isoformat(),"open":"100","high":"102","low":"99","close":"101","volume":"10"}]
        past=adjusted_rows(self.store,rows,(current-timedelta(seconds=1)).isoformat())
        future=adjusted_rows(self.store,rows,(current+timedelta(seconds=1)).isoformat())
        self.assertEqual(past[0]["close"],"101")
        self.assertEqual(Decimal(future[0]["close"]),Decimal("50.5"))
        self.assertEqual(future[0]["volume"],"20")
        self.assertEqual(rows[0]["close"],"101")
        with self.assertRaises(TradingError):register_action(self.store,{**action,"ratio":"3"},"test")

    def test_split_updates_paper_quantity_cost_and_exit_levels_once(self):
        order=self.platform.request_entry({"venue":"UPSTOX","instrument_id":"EQ","request_id":"split-entry-test","quantity":"1","limit_price":"100.1","stop_price":"99","target_price":"102"})
        self.platform.ingest_quote({"venue":"UPSTOX","instrument_id":"EQ","bid":"99.98","ask":"100","available_quantity":"10000","event_id":"fill","ts":now()})
        current=datetime.now(timezone.utc)
        register_action(self.store,{"id":"split-future","venue":"UPSTOX","instrument_id":"EQ","kind":"SPLIT","announced_at":(current-timedelta(minutes=1)).isoformat(),"effective_at":(current+timedelta(seconds=1)).isoformat(),"ratio":"2","source_url":"https://exchange.example/split"},"test")
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):return current+timedelta(seconds=2)
        with patch("app.platform.reference.datetime",Clock):
            apply_due_actions(self.platform);apply_due_actions(self.platform)
        position=self.store.read("positions",order["id"])
        self.assertEqual(position["quantity"],"2")
        self.assertEqual(Decimal(position["stop_price"]),Decimal("49.5"))
        self.assertTrue(self.platform.reconcile()["healthy"])
        self.assertIsNone(self.store.read("quotes","UPSTOX:EQ"))

    def test_fx_requires_historical_rate_and_respects_known_time(self):
        current=datetime.now(timezone.utc)
        row={"id":"fx-bnb-001","asset":"BNB","bid":"19999","ask":"20001","ts":(current-timedelta(seconds=10)).isoformat(),"source_url":"https://licensed.example/fx"}
        register_fx(self.store,row,"test")
        self.assertEqual(fx_rate(self.store,"BNB",now())["rate"],"20000")
        with self.assertRaises(TradingError):fx_rate(self.store,"BNB",now(),known_as_of=(current-timedelta(seconds=1)).isoformat())
        with self.assertRaises(TradingError):fx_rate(self.store,"BNB",(current+timedelta(days=2)).isoformat())

    def foreign_fill(self):
        self.platform.add_instrument({"venue":"COINDCX","instrument_id":"BTCINR","base_asset":"BTC","symbol":"BTC","tick_size":"0.01","qty_step":"0.001","min_qty":"0.001","min_notional":"1","active":True},"test")
        order={"id":"actual-order","job_id":"owned-job","venue":"COINDCX","instrument_id":"BTCINR","venue_order_id":"broker-1","side":"BUY"}
        fill={"id":"actual-fill","order_id":order["id"],"venue_order_id":"broker-1","venue":"COINDCX","instrument_id":"BTCINR","side":"BUY","quantity":"1","price":"100","fee_amount":"0.001","fee_asset":"BNB","tds_amount":"0","ts":now(),"source":"AUTHENTICATED_BROKER_TRADE"}
        post_fill(self.store,order,fill)
        return fill

    def test_third_asset_fee_valuation_and_fifo_tax_are_separate_from_cash(self):
        current=datetime.now(timezone.utc)
        register_fx(self.store,{"id":"bnb-fx","asset":"BNB","bid":"20000","ask":"20000","ts":(current-timedelta(seconds=1)).isoformat(),"source_url":"https://licensed.example/fx"},"test")
        fill=self.foreign_fill()
        register_lot(self.store,{"id":"bnb-cost-lot","asset":"BNB","quantity":"1","cost_inr":"10000","acquired_at":(current-timedelta(days=2)).isoformat(),"source_url":"https://broker.example/statement"},"test")
        result=resolve_charges(self.store);self.assertEqual(result["resolved"],1)
        self.assertEqual(resolve_charges(self.store)["resolved"],0)
        charge=self.store.read("charge_resolutions",fill["id"])
        self.assertEqual(Decimal(charge["additional_expense_inr"]),20)
        disposal=fee_disposals(self.store)[0]
        self.assertEqual(Decimal(disposal["gain_inr"]),10)
        start=(current-timedelta(days=1)).isoformat();end=(current+timedelta(days=1)).isoformat()
        self.assertIsNone(tax_report(self.store,"COINDCX",start,end)["estimate_inr"])
        configure_tax(self.store,{"id":"fixture-rule","venue":"COINDCX","effective_from":start,"effective_to":end,"rate_pct":"10","surcharge_pct":"0","allow_loss_offset":False,"deduct_additional_fees":False,"source_url":"https://review.example/test-rule"},"test")
        report=tax_report(self.store,"COINDCX",start,end)
        self.assertEqual(Decimal(report["estimate_inr"]),1)
        self.assertEqual(report["tds_credit_recorded"],"0")
        self.assertEqual(self.store.read("live_positions","owned-job")["cost_basis"],"100")

    def test_missing_fx_and_missing_lot_are_visible_not_zero(self):
        self.foreign_fill();result=resolve_charges(self.store)
        self.assertEqual(result["pending"][0]["reason"],"POINT_IN_TIME_FX_UNAVAILABLE")
        register_fx(self.store,{"id":"bnb-fx","asset":"BNB","bid":"20","ask":"20","ts":(datetime.now(timezone.utc)-timedelta(seconds=10)).isoformat(),"source_url":"https://licensed.example/fx"},"test")
        resolve_charges(self.store)
        self.assertEqual(fee_disposals(self.store)[0]["status"],"COST_BASIS_MISSING")

    def test_tick_pipeline_dedup_restart_and_partial_bucket(self):
        pipeline=TickPipeline(self.platform,timeframes=("1m",),source="SYNTHETIC_REPLAY")
        pipeline.recovered("UPSTOX","EQ",{"source":"VENUE_BACKFILL","received":1})
        base=datetime.now(timezone.utc).replace(second=0,microsecond=0)-timedelta(minutes=4)
        events=[]
        for i,seconds in enumerate((1,20,61,81,121)):
            event={"id":f"tick-{i}","venue":"UPSTOX","instrument_id":"EQ","kind":"TRADE","ts":(base+timedelta(seconds=seconds)).isoformat(),"price":str(100+i),"quantity":"1"}
            events.append(event);pipeline.append(event)
        self.assertTrue(pipeline.append(events[0])["duplicate"])
        pipeline.drain();TickPipeline(self.platform,timeframes=("1m",),source="SYNTHETIC_REPLAY").drain()
        rows=dataset(self.store,"UPSTOX","EQ","1m")
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]["volume"],"2")
        self.assertEqual(rows[0]["source"],"SYNTHETIC_REPLAY")
        with self.assertRaises(TradingError):pipeline.append({**events[0],"price":"999"})

    def test_tick_gap_requires_recovery(self):
        pipeline=TickPipeline(self.platform)
        for sequence in (1,3):
            pipeline.append({"id":str(sequence),"venue":"UPSTOX","instrument_id":"EQ","kind":"BOOK","sequence":sequence,"contiguous_sequence":True,"ts":now(),"bid":"99.98","ask":"100","available_quantity":"10"})
        pipeline.drain()
        self.assertEqual(self.store.read("feed_health","UPSTOX:EQ")["state"],"RECOVERY_REQUIRED")

    def test_verified_backfill_repairs_stream_bar_without_overwriting_evidence(self):
        start=(datetime.now(timezone.utc)-timedelta(minutes=2)).replace(second=0,microsecond=0).isoformat()
        row={"venue":"UPSTOX","instrument_id":"EQ","timeframe":"1m","ts":start,"open":"100","high":"102","low":"99","close":"101","volume":"3"}
        import_candles(self.store,[row],"VENUE_STREAM","test")
        import_candles(self.store,[{**row,"volume":"8"}],"VENUE_BACKFILL","test")
        self.assertEqual(dataset(self.store,"UPSTOX","EQ","1m")[0]["volume"],"8")
        self.assertEqual(self.store.list("candles")[0]["volume"],"3")

    def test_foreign_fee_expense_reaches_risk_without_becoming_inr_cash(self):
        current=datetime.now(timezone.utc)
        register_fx(self.store,{"id":"fx-risk","asset":"BNB","bid":"20000","ask":"20000","ts":(current-timedelta(seconds=2)).isoformat(),"source_url":"https://licensed.example/fx"},"test")
        fill=self.foreign_fill();resolve_charges(self.store)
        with self.store.transaction() as tx:
            tx.put("quotes","COINDCX:BTCINR",{"bid":"100","ask":"100.01","ts":now()})
            tx.put("live_activations","COINDCX",{"venue":"COINDCX","allocation":"1000"})
        state=risk_state(self.store,"COINDCX")
        self.assertEqual(Decimal(state["net_pnl_provisional"]),-20)
        self.assertFalse(state["unresolved_charges"])
        self.assertTrue(self.store.read("live_positions","owned-job")["charges_complete"])
        valuation=self.store.read("live_ledger","fee-valuation:"+fill["id"])
        self.assertFalse(any(l["account"]=="cash" for l in valuation["lines"]))

    def test_old_execution_leader_cannot_publish_late_ack_after_takeover(self):
        from test_v4_live import FakeBroker,IsolatedSupervisor
        self.platform.add_instrument({"venue":"COINDCX","instrument_id":"BTCINR","symbol":"BTC","tick_size":"0.01","qty_step":"0.001","min_qty":"0.001","min_notional":"1","active":True},"test")
        self.platform.ingest_quote({"venue":"COINDCX","instrument_id":"BTCINR","bid":"99.9","ask":"100","available_quantity":"1000","event_id":"fake-book","ts":now()})
        broker=FakeBroker();first=IsolatedSupervisor(self.platform,broker,"old");second=IsolatedSupervisor(self.platform,broker,"new")
        first.enqueue({"venue":"COINDCX","instrument_id":"BTCINR","request_id":"late-ack-test","quantity":"1","price":"100","stop_price":"99","stop_limit":"98.5","target_price":"102","expires_at":(datetime.now(timezone.utc)+timedelta(seconds=10)).isoformat()},"test")
        original=broker.submit
        async def delayed(spec):
            ack=await original(spec)
            with self.store.transaction() as tx:
                lease=tx.get("service_leases","EXECUTION:COINDCX");lease["expires_at"]=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat();tx.put("service_leases","EXECUTION:COINDCX",lease)
            second.lease()
            return ack
        broker.submit=delayed
        result=asyncio.run(first.run_once())
        self.assertEqual(result["state"],"FENCE_LOST")
        self.assertEqual(self.store.list("live_orders")[0]["state"],"SUBMITTING")
        broker.submit=original
        asyncio.run(second.run_once())
        self.assertEqual(broker.calls.count(("place","ENTRY")),1)

    def test_coin_book_version_gap_rejects_stale_depth(self):
        decoder=CoinDecoder({"B-BTC_INR":"BTCINR"});ts=int(datetime.now(timezone.utc).timestamp()*1000)
        first=decoder.decode("depth-snapshot",{"data":{"s":"B-BTC_INR","ts":ts,"vs":10,"bids":{"99":"2"},"asks":{"100":"3"}}})
        self.assertEqual(first[0]["bid"],"99")
        with self.assertRaises(TradingError):decoder.decode("depth-update",{"data":{"s":"B-BTC_INR","ts":ts,"vs":12,"bids":{"99":"1"}}})
        with self.assertRaises(TradingError):decoder.decode("depth-update",{"data":{"s":"B-BTC_INR","ts":ts,"vs":13}})

    def test_upstox_book_updates_do_not_repeat_last_trade_volume(self):
        ts=int(datetime.now(timezone.utc).timestamp()*1000);state={}
        market={"ltpc":{"ltp":100,"ltq":5,"ltt":str(ts)},"vtt":"100","marketLevel":{"bidAskQuote":[{"bidP":99,"askP":101,"bidQ":10,"askQ":20}]}}
        message={"currentTs":str(ts),"feeds":{"EQ":{"fullFeed":{"marketFF":market}}}}
        first=upstox_events(message,state);second=upstox_events({**message,"currentTs":str(ts+1)},state)
        self.assertEqual(sum(e["kind"]=="TRADE" for e in first),1)
        self.assertEqual(sum(e["kind"]=="TRADE" for e in second),0)
        market["vtt"]="105";market["ltpc"]["ltt"]=str(ts+2)
        third=upstox_events({**message,"currentTs":str(ts+2)},state)
        self.assertEqual(next(e for e in third if e["kind"]=="TRADE")["quantity"],"5")

    def test_advanced_routes_auth_replay_label_and_review(self):
        app=create_app(self.store,start_worker=False);app.state.auth.create_owner("owner","test-owner-password-2026")
        client=TestClient(app)
        self.assertEqual(client.get("/advanced/status").status_code,401)
        login=client.post("/auth/login",json={"username":"owner","password":"test-owner-password-2026"})
        headers={"x-csrf-token":login.json()["csrf"]}
        self.assertEqual(client.get("/advanced/status").status_code,200)
        row={"id":"fx-usdt","asset":"USDT","bid":"90","ask":"91","ts":now(),"source_url":"https://licensed.example/fx"}
        self.assertEqual(client.post("/advanced/reference",headers=headers,json={"password":"wrong","fx_quotes":[row]}).status_code,403)
        response=client.post("/advanced/reference",headers=headers,json={"password":"test-owner-password-2026","fx_quotes":[row]})
        self.assertTrue(response.json()["all_succeeded"])
        self.assertEqual(client.post("/streaming/replay",headers=headers,json={"events":[{"venue":"UPSTOX"}]}).status_code,422)

    def test_activation_is_bound_to_the_target_database(self):
        with self.store.transaction() as tx:
            tx.put("live_activations","UPSTOX",{"venue":"UPSTOX","enabled":True,"database_binding":"old-database","expires_at":(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()})
        self.assertFalse(self.platform.readiness("UPSTOX")["checks"]["owner_live_activation"])
        with self.store.transaction() as tx:
            row=tx.get("live_activations","UPSTOX");row["database_binding"]=self.store.binding;tx.put("live_activations","UPSTOX",row)
        self.assertTrue(self.platform.readiness("UPSTOX")["checks"]["owner_live_activation"])
