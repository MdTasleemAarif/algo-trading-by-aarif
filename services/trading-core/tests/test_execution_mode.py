"""Mode transitions are tested with gate fixtures, never a broker connection."""
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.platform.contracts import Mode, TradingError
from app.platform.engine import TradingPlatform
from app.platform.execution_mode import ExecutionMode
from app.platform.protection import ProtectionSupervisor
from app.platform.store import Store, now


class ModeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.env=patch.dict(os.environ,{"RUNTIME_MODE_SWITCH_ENABLED":"true","APP_ENV":"development"});self.env.start()
        self.store=Store(str(Path(self.temp.name)/"test.db"))
        self.platform=TradingPlatform(self.store,"LIVE")
        self.manager=ExecutionMode(self.platform)
        with self.store.transaction() as tx:tx.put("live_accounts","COINDCX",{"available_cash":"2000","reconciled":True,"auth_valid":True,"checked_at":now()})

    def tearDown(self):
        self.env.stop();self.temp.cleanup()

    def test_live_capable_deployment_still_starts_paper_until_authorized(self):
        self.assertEqual(self.platform.mode,Mode.PAPER)
        self.assertFalse(self.manager.status()["can_start_live"])
        with self.assertRaises(TradingError) as failure:
            self.manager.switch("LIVE",["COINDCX"],"2000","owner")
        self.assertEqual(failure.exception.code,"LIVE_READINESS_NOT_ESTABLISHED")
        self.assertEqual(self.store.list("live_activations"),[])

    def test_mocked_readiness_transition_and_reversal_preserve_separate_ledgers(self):
        with patch.object(self.manager,"status",return_value={"can_start_live":True}):
            self.manager.switch("LIVE",["COINDCX"],"2000","owner")
        self.assertEqual(self.platform.mode,Mode.LIVE)
        self.assertEqual(self.store.read("live_activations","COINDCX")["allocation"],"2000")
        self.assertEqual(self.store.list("live_orders"),[])
        self.manager.switch("PAPER",["COINDCX"],"2000","owner")
        self.assertEqual(self.platform.mode,Mode.PAPER)
        self.assertFalse(self.store.read("live_activations","COINDCX")["enabled"])
        self.assertEqual(self.platform.snapshot()["equity"],"2000")

    def test_existing_live_position_pauses_entries_without_abandoning_protection(self):
        with patch.object(self.manager,"status",return_value={"can_start_live":True}):
            self.manager.switch("LIVE",["COINDCX"],"1000","owner")
        with self.store.transaction() as tx:tx.put("live_positions","open",{"quantity":"1"})
        result=self.manager.switch("PAPER",["COINDCX"],"1000","owner")
        self.assertTrue(result["pending_open_live_positions"])
        self.assertEqual(self.platform.mode,Mode.LIVE)
        self.assertFalse(self.store.read("live_activations","COINDCX")["enabled"])

    def test_stale_paper_writer_cannot_enter_after_mode_fence_changes(self):
        stale=TradingPlatform(self.store,"PAPER")
        with patch.object(self.manager,"status",return_value={"can_start_live":True}):
            self.manager.switch("LIVE",["COINDCX"],"1000","owner")
        with self.assertRaisesRegex(TradingError,"PAPER_EXECUTION_ONLY"):
            stale.request_entry({"venue":"COINDCX","instrument_id":"TESTINR","request_id":"stale-fixture"})
        self.assertEqual(self.store.list("orders"),[])

    def test_live_queue_is_fenced_when_paper_is_selected(self):
        broker=type("FakeBroker",(),{"venue":"COINDCX"})()
        supervisor=ProtectionSupervisor(self.platform,broker)
        with self.assertRaisesRegex(TradingError,"LIVE_MODE_NOT_SELECTED"):
            supervisor.enqueue({"venue":"COINDCX","instrument_id":"TESTINR","request_id":"fixture"},"owner")

    def test_capital_over_2000_never_authorized(self):
        with self.assertRaisesRegex(TradingError,"TOTAL_ALLOCATION_EXCEEDS_2000"):
            self.manager.switch("LIVE",["COINDCX"],"2001","owner")

    def test_virtual_position_blocks_live_transition(self):
        with self.store.transaction() as tx:tx.put("positions","paper",{"quantity":"1"})
        with patch.object(self.manager,"status",return_value={"can_start_live":True}):
            with self.assertRaisesRegex(TradingError,"MODE_SWITCH_REQUIRES_FLAT"):
                self.manager.switch("LIVE",["COINDCX"],"1000","owner")
        self.assertEqual(self.platform.mode,Mode.PAPER)

    def test_invalid_or_incompatible_persisted_mode_fails_closed(self):
        with self.store.transaction() as tx:tx.put("configuration","execution_mode",{"mode":"LIVE"})
        self.manager.ceiling=Mode.PAPER
        self.manager.sync()
        self.assertEqual(self.platform.mode,Mode.DISABLED)
        for malformed in ({"mode":"invalid"},{"mode":[]},{}):
            with self.store.transaction() as tx:tx.put("configuration","execution_mode",malformed)
            self.manager.sync()
            self.assertEqual(self.platform.mode,Mode.DISABLED)

    def test_live_queue_requires_unexpired_activation_even_with_live_selected(self):
        with self.store.transaction() as tx:tx.put("configuration","execution_mode",{"mode":"LIVE"})
        broker=type("FakeBroker",(),{"venue":"COINDCX"})()
        supervisor=ProtectionSupervisor(self.platform,broker)
        with self.assertRaisesRegex(TradingError,"LIVE_ACTIVATION_REQUIRED"):
            supervisor.enqueue({"venue":"COINDCX","instrument_id":"TESTINR","request_id":"inactive-fixture"},"owner")

    def test_revocation_blocks_entry_authorization_but_keeps_protection_authorization(self):
        broker=type("FakeBroker",(),{"venue":"COINDCX"})()
        supervisor=ProtectionSupervisor(self.platform,broker)
        supervisor.lease()
        with self.store.transaction() as tx:
            tx.put("configuration","execution_mode",{"mode":"LIVE"})
            tx.put("live_orders","entry",{"venue":"COINDCX","purpose":"ENTRY","state":"SUBMITTING","writer_epoch":supervisor.epoch})
            tx.put("live_orders","stop",{"venue":"COINDCX","purpose":"PROTECTION","state":"SUBMITTING","writer_epoch":supervisor.epoch})
        self.assertFalse(supervisor.authorize("place","entry"))
        self.assertTrue(supervisor.authorize("place","stop"))

    def test_unknown_live_order_blocks_mode_switch_until_reconciled(self):
        with patch.object(self.manager,"status",return_value={"can_start_live":True}):
            self.manager.switch("LIVE",["COINDCX"],"1000","owner")
        with self.store.transaction() as tx:tx.put("live_orders","unknown",{"state":"UNKNOWN"})
        result=self.manager.switch("PAPER",["COINDCX"],"1000","owner")
        self.assertTrue(result["pending_open_live_positions"])
        self.assertEqual(self.platform.mode,Mode.LIVE)
        with self.store.transaction() as tx:tx.put("live_orders","unknown",{"state":"CANCELLED"})
        self.manager.switch("PAPER",["COINDCX"],"1000","owner")
        self.assertEqual(self.platform.mode,Mode.PAPER)

    def test_allocation_cannot_exceed_actual_available_cash(self):
        with self.store.transaction() as tx:tx.put("live_accounts","COINDCX",{"available_cash":"1000"})
        with patch.object(self.manager,"status",return_value={"can_start_live":True}):
            with self.assertRaises(TradingError) as failure:
                self.manager.switch("LIVE",["COINDCX"],"2000","owner")
        self.assertEqual(failure.exception.code,"ALLOCATION_EXCEEDS_CONFIRMED_BROKER_CASH")
        self.assertEqual(self.platform.mode,Mode.PAPER)
        self.assertEqual(self.store.list("live_activations"),[])
