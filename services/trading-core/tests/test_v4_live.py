import asyncio
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import sys
import tempfile
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from app.platform.broker_protocol import exact_json, normalise_order, timestamp
from app.platform.contracts import TradingError
from app.platform.engine import TradingPlatform
from app.platform.live_ledger import post_fill, reconcile_snapshot, statement_charge
from app.platform.protection import ProtectionSupervisor
from app.platform.store import Store, now


class FakeBroker:
    venue = "COINDCX"
    def __init__(self):
        self.orders, self.trades, self.calls = {}, [], []
        self.lose_ack = False
        self.cancel_race = False

    async def submit(self, spec):
        self.calls.append(("place",spec["purpose"]))
        remote = {**spec,"venue_order_id":"broker-"+spec["id"],"status":"ACKNOWLEDGED","filled_quantity":"0"}
        self.orders[spec["id"]] = remote
        if self.lose_ack:
            self.lose_ack = False
            raise TimeoutError("Response lost after broker accepted")
        return {"id":remote["venue_order_id"],"client_order_id":spec["id"]}

    def fill(self, oid, qty, price="100"):
        order = self.orders[oid]
        order["filled_quantity"] = str(Decimal(order["filled_quantity"])+Decimal(qty))
        order["status"] = "FILLED" if Decimal(order["filled_quantity"]) == Decimal(order["quantity"]) else "PARTIALLY_FILLED"
        row = {"id":"trade-"+str(len(self.trades)),"venue":self.venue,"order_id":oid,"venue_order_id":order["venue_order_id"],"instrument_id":order["instrument_id"],"side":order["side"],"quantity":qty,"price":price,"fee_amount":"0","fee_asset":"INR","tds_amount":"0","ts":now(),"source":"AUTHENTICATED_BROKER_TRADE"}
        self.trades.append(row)
        return row

    async def order(self, spec):
        row = self.orders[spec["id"]]
        return {"id":row["venue_order_id"],"client_order_id":spec["id"],"status":row["status"],"filled_quantity":row["filled_quantity"]}

    async def fills(self, spec):
        return [f for f in self.trades if f["order_id"] == spec["id"]]

    async def cancel(self, spec):
        self.calls.append(("cancel",spec["purpose"]))
        if self.cancel_race and spec["purpose"] == "PROTECTION":
            self.cancel_race = False
            left = Decimal(spec["quantity"])-Decimal(self.orders[spec["id"]]["filled_quantity"])
            self.fill(spec["id"],str(left),"99")
        else:
            self.orders[spec["id"]]["status"] = "CANCELLED"

    async def snapshot(self, instruments):
        qty = sum((Decimal(t["quantity"])*(1 if t["side"]=="BUY" else -1) for t in self.trades),Decimal("0"))
        return {"id":"actual-snapshot","venue":self.venue,"source":"AUTHENTICATED_BROKER_SNAPSHOT","checked_at":now(),"balances":{"INR":{"free":"1000","total":"1000"}},"holdings":{"BTCINR":str(qty)},"orders":[{"id":o["venue_order_id"],"status":o["status"].lower()} for o in self.orders.values()]}


class IsolatedSupervisor(ProtectionSupervisor):
    """Test harness only: production entry gates are NOT relaxed in app code."""
    def _entry_allowed(self, job):
        return True


class LiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(self.tmp.name+"/test.db")
        self.platform = TradingPlatform(self.store)
        self.platform.add_instrument({"venue":"COINDCX","instrument_id":"BTCINR","symbol":"BTC/INR","tick_size":"0.01","qty_step":"0.001","min_qty":"0.001","min_notional":"1","base_asset":"BTC","active":True},"test")
        self.platform.ingest_quote({"venue":"COINDCX","instrument_id":"BTCINR","bid":"99.9","ask":"100","available_quantity":"1000","event_id":"fresh","ts":now()})
        self.broker = FakeBroker()
        self.supervisor = IsolatedSupervisor(self.platform,self.broker,"test-owner")
        self.plan = {"venue":"COINDCX","instrument_id":"BTCINR","request_id":"test-request-123","quantity":"2","price":"100","stop_price":"99","stop_limit":"98.5","target_price":"102","expires_at":(datetime.now(timezone.utc)+timedelta(seconds=10)).isoformat()}
        self.job = self.supervisor.enqueue(self.plan,"test")

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self):
        return asyncio.run(self.supervisor.run_once())

    def order(self, purpose, index=-1):
        return [o for o in self.store.list("live_orders") if o["purpose"] == purpose][index]

    def test_default_paper_supervisor_cannot_submit_entry(self):
        real = ProtectionSupervisor(self.platform,self.broker,"other")
        asyncio.run(real.run_once())
        self.assertEqual(self.broker.calls,[])
        self.assertEqual(self.store.read("live_jobs",self.job["id"])["state"],"ABORTED")

    def test_partial_fills_are_protected_once_and_ledger_idempotent(self):
        self.tick()
        self.broker.fill(self.order("ENTRY")["id"],"1")
        self.tick()
        self.assertEqual(self.order("PROTECTION")["quantity"],"1")
        self.tick()
        self.assertEqual(len(self.store.list("live_fills")),1)
        self.broker.fill(self.order("ENTRY")["id"],"1")
        self.tick()
        self.assertEqual(len([o for o in self.store.list("live_orders") if o["purpose"]=="PROTECTION"]),2)
        self.assertEqual(self.store.read("live_positions",self.job["id"])["quantity"],"2")
        for journal in self.store.list("live_ledger"):
            for asset in {x["asset"] for x in journal["lines"]}:
                self.assertEqual(sum(Decimal(x["amount"]) for x in journal["lines"] if x["asset"]==asset),0)
        self.assertEqual(self.store.list("fills"),[])
        self.assertTrue(self.store.integrity()["healthy"])

    def test_lost_ack_is_queried_and_never_resubmitted(self):
        self.broker.lose_ack = True
        self.tick()
        self.assertEqual(self.order("ENTRY")["state"],"UNKNOWN")
        self.tick()
        self.tick()
        self.assertEqual(self.broker.calls.count(("place","ENTRY")),1)
        self.assertEqual(self.order("ENTRY")["state"],"CANCELLED")

    def test_fill_during_stop_cancel_cannot_create_extra_sell(self):
        self.tick()
        self.broker.fill(self.order("ENTRY")["id"],"2")
        self.tick()
        self.tick()
        self.supervisor.request_exit(self.job["id"],"MANUAL")
        self.broker.cancel_race = True
        self.tick()
        self.tick()
        self.assertFalse(any(o["purpose"]=="EXIT" for o in self.store.list("live_orders")))
        self.assertEqual(self.store.read("live_positions",self.job["id"])["quantity"],"0")
        self.assertEqual(self.store.read("live_jobs",self.job["id"])["state"],"CLOSED")

    def test_stop_preserved_when_exit_quote_is_stale(self):
        self.tick()
        self.broker.fill(self.order("ENTRY")["id"],"2")
        self.tick()
        with self.store.transaction() as tx:
            quote=tx.get("quotes","COINDCX:BTCINR")
            quote["ts"]=(datetime.now(timezone.utc)-timedelta(seconds=90)).isoformat()
            tx.put("quotes","COINDCX:BTCINR",quote)
        self.supervisor.request_exit(self.job["id"],"MANUAL")
        self.tick()
        self.assertNotIn(("cancel","PROTECTION"),self.broker.calls)

    def test_native_stop_rejection_exits_and_does_not_loop_stop_submissions(self):
        self.tick()
        self.broker.fill(self.order("ENTRY")["id"],"2")
        self.tick()
        self.broker.orders[self.order("PROTECTION")["id"]]["status"]="REJECTED"
        self.tick()
        self.assertEqual(self.broker.calls.count(("place","PROTECTION")),1)
        self.assertEqual(self.broker.calls.count(("place","EXIT")),1)
        self.assertTrue(self.store.read("live_locks","COINDCX")["latched"])

    def test_second_supervisor_cannot_take_healthy_lease(self):
        self.tick()
        other=IsolatedSupervisor(self.platform,self.broker,"another-owner")
        with self.assertRaises(TradingError):
            asyncio.run(other.run_once())

    def test_immediate_entry_fill_is_booked_and_protected_in_same_cycle(self):
        original=self.broker.submit
        async def instant(spec):
            ack=await original(spec)
            if spec["purpose"]=="ENTRY":
                self.broker.fill(spec["id"],spec["quantity"])
            return ack
        self.broker.submit=instant
        result=self.tick()
        self.assertEqual(self.store.read("live_positions",self.job["id"])["quantity"],"2")
        self.assertEqual(self.order("PROTECTION")["quantity"],"2")
        self.assertTrue(self.store.read("live_accounts","COINDCX")["reconciled"])
        self.assertFalse(self.store.read("live_locks","COINDCX",{}).get("latched",False))

    def test_changed_plan_same_request_rejected(self):
        with self.assertRaises(TradingError):
            self.supervisor.enqueue({**self.plan,"quantity":"3"},"test")

    def test_repeated_incident_has_one_active_alert_with_stable_id(self):
        self.supervisor.lock("UNCERTAIN_TEST_ORDER")
        self.supervisor.lock("UNCERTAIN_TEST_ORDER")
        alerts=self.store.list("alerts")
        self.assertEqual(len(alerts),1)
        self.assertTrue(alerts[0]["id"])
        self.assertTrue(alerts[0]["active"])

    def test_external_inventory_quarantined(self):
        snapshot=asyncio.run(self.broker.snapshot([]))
        snapshot["holdings"]["BTCINR"]="5"
        result=reconcile_snapshot(self.store,snapshot)
        self.assertFalse(result["reconciled"])
        self.assertEqual(self.store.list("live_positions"),[])

    def test_statement_adjustments_are_idempotent_and_not_tds_profit(self):
        self.tick()
        fill=self.broker.fill(self.order("ENTRY")["id"],"2")
        self.tick()
        row=statement_charge(self.store,fill["id"],"statement-2026-123","1","2","owner")
        same=statement_charge(self.store,fill["id"],"statement-2026-123","1","2","owner")
        self.assertEqual(row,same)
        lines=self.store.read("live_ledger",row["id"])["lines"]
        self.assertEqual(sum(Decimal(x["amount"]) for x in lines),0)
        self.assertEqual(self.store.read("live_positions",self.job["id"])["realised_pnl"],"0")

    def test_changed_execution_rejected(self):
        self.tick()
        fill=self.broker.fill(self.order("ENTRY")["id"],"1")
        self.tick()
        with self.assertRaises(TradingError):
            post_fill(self.store,self.order("ENTRY"),{**fill,"price":"101"})

    def test_decimal_json_and_broker_order_mapping(self):
        self.assertEqual(exact_json({"qty":Decimal("0.123456789123456789")}),b'{"qty":0.123456789123456789}')
        self.assertEqual(normalise_order({"id":"x","status":"partially_cancelled","total_quantity":"4","remaining_quantity":"1"})["filled_quantity"],"3")
        self.assertEqual(timestamp("03-Aug-2017 15:03:42"),"2017-08-03T09:33:42+00:00")
