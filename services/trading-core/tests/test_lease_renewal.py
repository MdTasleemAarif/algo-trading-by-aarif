from datetime import datetime,timedelta,timezone
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from app.platform.contracts import TradingError
from app.platform.leadership import ServiceLease
from app.platform.store import Store


class LeaseRenewalTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store(str(Path(self.tmp.name)/"leases.db"))
        self.time=datetime.now(timezone.utc)
        self.clock=patch("app.platform.leadership.database_time",side_effect=lambda tx:self.time)
        self.clock.start()
        self.lease=ServiceLease(self.store,"renew-test","first",ttl_seconds=90)

    def tearDown(self):
        self.clock.stop()
        self.tmp.cleanup()

    def test_active_renewal_preserves_fence_and_prevents_takeover(self):
        first=self.lease.acquire()
        self.time+=timedelta(seconds=60)
        renewed=self.lease.renew(first["epoch"])
        self.assertEqual(renewed["epoch"],first["epoch"])
        self.assertGreater(renewed["expires_at"],first["expires_at"])
        self.time+=timedelta(seconds=45)  # Beyond the original TTL.
        with self.assertRaisesRegex(TradingError,"SERVICE_LEASE_HELD"):
            ServiceLease(self.store,"renew-test","second").acquire()
        self.assertTrue(self.lease.valid())

    def test_expired_owner_cannot_revive_the_same_fence(self):
        first=self.lease.acquire()
        self.time+=timedelta(seconds=91)
        with self.assertRaisesRegex(TradingError,"SERVICE_LEASE_LOST"):
            self.lease.renew(first["epoch"])
        self.assertEqual(self.store.read("service_leases","renew-test"),first)
        self.assertGreater(self.lease.acquire()["epoch"],first["epoch"])

    def test_predecessor_cannot_renew_or_release_its_successor(self):
        first=self.lease.acquire()
        self.time+=timedelta(seconds=91)
        successor=ServiceLease(self.store,"renew-test","second")
        current=successor.acquire()
        with self.assertRaisesRegex(TradingError,"SERVICE_LEASE_LOST"):
            self.lease.renew(first["epoch"])
        self.lease.release()
        self.assertEqual(self.store.read("service_leases","renew-test"),current)
