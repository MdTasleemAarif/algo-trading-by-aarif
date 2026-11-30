import unittest
from decimal import Decimal
from uuid import uuid4

from app.domain.types import OrderStatus, Venue
from app.engines.lifecycle import normalize_remote_order


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.local = {"quantity": Decimal("2"), "price": Decimal("100"), "venue_order_id": "v1"}

    def test_upstox_complete_is_filled(self):
        raw = {"data": [{"status": "complete", "filled_quantity": 2, "average_price": 101, "order_id": "x"}]}
        state = normalize_remote_order(Venue.UPSTOX, raw, self.local)
        self.assertEqual(state.status, OrderStatus.FILLED)
        self.assertEqual(state.filled_quantity, Decimal("2"))
        self.assertEqual(state.average_price, Decimal("101"))

    def test_coindcx_partial(self):
        raw = {"status": "partially_filled", "filled_quantity": "0.4", "price_per_unit": "250"}
        state = normalize_remote_order(Venue.COINDCX, raw, self.local)
        self.assertEqual(state.status, OrderStatus.PARTIALLY_FILLED)
        self.assertEqual(state.filled_quantity, Decimal("0.4"))


if __name__ == "__main__":
    unittest.main()
