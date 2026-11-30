from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import uuid4

from app.adapters.base import TradingVenueAdapter
from app.domain.types import OrderPlan, OrderResult, OrderStatus, Venue


class MockTradingVenueAdapter(TradingVenueAdapter):
    def __init__(self, venue: Venue = Venue.MOCK, starting_cash: Decimal = Decimal("1000")) -> None:
        self.venue = venue
        self.cash = starting_cash
        self.orders: dict[str, OrderResult] = {}

    async def health(self) -> dict[str, Any]:
        return {"venue": self.venue.value, "healthy": True, "mode": "mock"}

    async def balances(self) -> dict[str, Decimal]:
        return {"INR": self.cash}

    async def place_order(self, plan: OrderPlan) -> OrderResult:
        if plan.client_order_id in self.orders:
            return self.orders[plan.client_order_id]
        result = OrderResult(
            internal_order_id=plan.internal_order_id,
            client_order_id=plan.client_order_id,
            venue_order_id=f"MOCK-{uuid4().hex[:12]}",
            status=OrderStatus.FILLED,
            raw={
                "mock": True,
                "instrument": plan.instrument_id,
                "quantity": str(plan.quantity),
                "price": str(plan.price) if plan.price is not None else None,
            },
        )
        self.orders[plan.client_order_id] = result
        return result

    async def cancel_order(self, venue_order_id: str, client_order_id: str | None = None) -> dict[str, Any]:
        return {"status": "cancelled", "venue_order_id": venue_order_id, "client_order_id": client_order_id}

    async def get_order(self, venue_order_id: str | None = None, client_order_id: str | None = None) -> dict[str, Any]:
        if client_order_id and client_order_id in self.orders:
            r = self.orders[client_order_id]
            return {"status": r.status.value, "venue_order_id": r.venue_order_id}
        return {"status": "unknown", "venue_order_id": venue_order_id}
