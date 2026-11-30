from __future__ import annotations

import asyncio
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Awaitable

from app.adapters.base import TradingVenueAdapter
from app.domain.types import OrderStatus, Venue
from app.infra.postgres import PostgresRepository


@dataclass(frozen=True)
class RemoteOrderState:
    status: OrderStatus
    filled_quantity: Decimal
    average_price: Decimal | None
    venue_order_id: str | None
    raw: dict[str, Any]


def _first_mapping(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    data = raw.get("data", raw)
    if isinstance(data, list):
        return data[-1] if data and isinstance(data[-1], dict) else {}
    if isinstance(data, dict):
        if isinstance(data.get("orders"), list) and data["orders"]:
            return data["orders"][-1]
        return data
    return raw


def normalize_remote_order(venue: Venue, raw: dict[str, Any], local: dict[str, Any]) -> RemoteOrderState:
    item = _first_mapping(raw)
    text = str(item.get("status") or item.get("order_status") or "unknown").strip().lower().replace(" ", "_")
    mapping = {
        "complete": OrderStatus.FILLED,
        "completed": OrderStatus.FILLED,
        "filled": OrderStatus.FILLED,
        "partially_filled": OrderStatus.PARTIALLY_FILLED,
        "partial": OrderStatus.PARTIALLY_FILLED,
        "open": OrderStatus.SUBMITTED,
        "pending": OrderStatus.SUBMITTED,
        "trigger_pending": OrderStatus.SUBMITTED,
        "cancelled": OrderStatus.CANCELLED,
        "canceled": OrderStatus.CANCELLED,
        "rejected": OrderStatus.REJECTED,
        "expired": OrderStatus.EXPIRED,
    }
    status = mapping.get(text, OrderStatus.UNKNOWN)
    qty_candidates = (
        item.get("filled_quantity"), item.get("filled_qty"), item.get("executed_quantity"),
        item.get("total_quantity") if status == OrderStatus.FILLED else None,
        local.get("quantity") if status == OrderStatus.FILLED else None,
    )
    quantity = Decimal("0")
    for value in qty_candidates:
        if value not in (None, ""):
            quantity = Decimal(str(value)); break
    price_candidates = (
        item.get("average_price"), item.get("avg_price"), item.get("filled_price"),
        item.get("price_per_unit"), item.get("price"), local.get("price"),
    )
    avg_price = None
    for value in price_candidates:
        if value not in (None, "", 0, "0"):
            avg_price = Decimal(str(value)); break
    venue_order_id = item.get("order_id") or item.get("id") or local.get("venue_order_id")
    return RemoteOrderState(status, quantity, avg_price, str(venue_order_id) if venue_order_id else None, raw)


class OrderLifecycleWorker:
    """Polls broker truth for non-terminal orders and materializes filled positions/trades."""

    def __init__(
        self,
        repository: PostgresRepository,
        adapter_factory: Callable[[Venue], TradingVenueAdapter],
        interval_seconds: float = 5.0,
    ) -> None:
        self.repository = repository
        self.adapter_factory = adapter_factory
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.last_error: str | None = None
        self.cycles = 0

    async def process_venue(self, venue: Venue) -> int:
        rows = await self.repository.open_orders(venue.value)
        if not rows:
            return 0
        adapter = self.adapter_factory(venue)
        changed = 0
        try:
            for order in rows:
                try:
                    raw = await adapter.get_order(order.get("venue_order_id"), order.get("client_order_id"))
                    state = normalize_remote_order(venue, raw, order)
                    await self.repository.mark_order_status(
                        order["internal_order_id"], state.status.value, state.raw, state.venue_order_id
                    )
                    if state.status == OrderStatus.FILLED and state.average_price is not None and state.filled_quantity > 0:
                        if str(order.get("purpose") or "ENTRY") == "ENTRY":
                            await self.repository.open_position_from_order(order, state.average_price, state.filled_quantity)
                        else:
                            await self.repository.close_position_from_order(order, state.average_price, state.filled_quantity)
                    changed += 1
                except Exception as exc:
                    self.last_error = f"{venue.value}:{type(exc).__name__}:{exc}"
            return changed
        finally:
            await adapter.close()

    async def run_once(self) -> int:
        total = 0
        for venue in (Venue.UPSTOX, Venue.COINDCX):
            try:
                total += await self.process_venue(venue)
            except Exception as exc:
                self.last_error = f"{venue.value}:{type(exc).__name__}:{exc}"
        self.cycles += 1
        return total

    async def start(self) -> None:
        if self._task and not self._task.done():
            return
        self._stop.clear()

        async def loop() -> None:
            while not self._stop.is_set():
                await self.run_once()
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.interval_seconds)
                except asyncio.TimeoutError:
                    pass

        self._task = asyncio.create_task(loop(), name="order-lifecycle-worker")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task
            self._task = None
