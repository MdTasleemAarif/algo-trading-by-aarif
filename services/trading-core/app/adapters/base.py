from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import Decimal
from typing import Any

from app.domain.market import Candle, Instrument
from app.domain.types import OrderPlan, OrderResult, Venue


class TradingVenueAdapter(ABC):
    venue: Venue

    def require_mutation_authority(self, operation: str, identifier: str) -> None:
        """Low-level live adapters are closed unless an audited execution bridge
        installs an operation-specific authorizer. Legacy callers cannot trade.
        """
        checker = getattr(self, "mutation_authorizer", None)
        if checker is None or not checker(operation, identifier):
            raise PermissionError("LIVE_MUTATION_NOT_AUTHORISED")

    @abstractmethod
    async def health(self) -> dict[str, Any]: ...

    @abstractmethod
    async def balances(self) -> dict[str, Decimal]: ...

    @abstractmethod
    async def place_order(self, plan: OrderPlan) -> OrderResult: ...

    @abstractmethod
    async def cancel_order(self, venue_order_id: str, client_order_id: str | None = None) -> dict[str, Any]: ...

    @abstractmethod
    async def get_order(self, venue_order_id: str | None = None, client_order_id: str | None = None) -> dict[str, Any]: ...

    async def get_orders(self) -> list[dict[str, Any]]:
        return []

    async def get_positions(self) -> list[dict[str, Any]]:
        return []

    async def get_market_status(self) -> dict[str, Any]:
        return {"status": "NORMAL_OPEN"}

    async def list_instruments(self) -> list[Instrument]:
        return []

    async def historical_candles(self, instrument_id: str, timeframe: str, **kwargs: Any) -> list[Candle]:
        return []

    async def close(self) -> None:
        return None
