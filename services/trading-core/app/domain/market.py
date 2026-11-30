from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any

from app.domain.types import Venue


class MarketState(str, Enum):
    CLOSED = "CLOSED"
    PRE_OPEN = "PRE_OPEN"
    OPEN = "OPEN"
    ENTRY_CUTOFF = "ENTRY_CUTOFF"
    EXIT_ONLY = "EXIT_ONLY"
    ACTIVE_24_7 = "ACTIVE_24_7"
    DEGRADED = "DEGRADED"
    MAINTENANCE = "MAINTENANCE"


@dataclass(frozen=True)
class Instrument:
    venue: Venue
    instrument_id: str
    symbol: str
    base_asset: str | None = None
    quote_asset: str | None = None
    tick_size: Decimal | None = None
    qty_step: Decimal | None = None
    min_qty: Decimal | None = None
    min_notional: Decimal | None = None
    active: bool = True
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Tick:
    venue: Venue
    instrument_id: str
    price: Decimal
    quantity: Decimal = Decimal("0")
    bid: Decimal | None = None
    ask: Decimal | None = None
    exchange_ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    received_ts: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def spread_pct(self) -> Decimal:
        if self.bid is None or self.ask is None or self.bid <= 0 or self.ask <= 0:
            return Decimal("0")
        mid = (self.bid + self.ask) / Decimal("2")
        return ((self.ask - self.bid) / mid) * Decimal("100") if mid > 0 else Decimal("0")


@dataclass(frozen=True)
class Candle:
    venue: Venue
    instrument_id: str
    timeframe: str
    ts: datetime
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal = Decimal("0")


@dataclass(frozen=True)
class FeatureVector:
    venue: Venue
    instrument_id: str
    timeframe: str
    ts: datetime
    feature_version: str
    values: dict[str, float]


@dataclass(frozen=True)
class ReconciliationIssue:
    venue: Venue
    issue_type: str
    severity: str
    detail: str
    local: Any = None
    remote: Any = None


@dataclass(frozen=True)
class ReconciliationReport:
    venue: Venue
    healthy: bool
    issues: tuple[ReconciliationIssue, ...] = ()
    checked_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
