from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from enum import Enum
from typing import Any
from uuid import UUID, uuid4


ZERO = Decimal("0")


class Venue(str, Enum):
    UPSTOX = "UPSTOX"
    COINDCX = "COINDCX"
    MOCK = "MOCK"


class Side(str, Enum):
    BUY = "BUY"
    SELL = "SELL"


class OrderType(str, Enum):
    LIMIT = "LIMIT"
    MARKET = "MARKET"


class OrderStatus(str, Enum):
    PLANNED = "PLANNED"
    RISK_APPROVED = "RISK_APPROVED"
    SUBMITTING = "SUBMITTING"
    SUBMITTED = "SUBMITTED"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    FILLED = "FILLED"
    CANCEL_PENDING = "CANCEL_PENDING"
    CANCELLED = "CANCELLED"
    REJECTED = "REJECTED"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"


class RiskDecisionType(str, Enum):
    ALLOW = "ALLOW"
    REJECT = "REJECT"
    REDUCE_SIZE = "REDUCE_SIZE"
    EMERGENCY_EXIT = "EMERGENCY_EXIT"


@dataclass(frozen=True)
class Prediction:
    venue: Venue
    instrument_id: str
    p_up: Decimal
    p_flat: Decimal
    p_down: Decimal
    expected_return_pct: Decimal
    expected_downside_pct: Decimal
    uncertainty: Decimal
    model_version: str = "baseline-0.1"
    feature_version: str = "features-0.1"
    prediction_id: UUID = field(default_factory=uuid4)
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


@dataclass(frozen=True)
class TradeIntent:
    venue: Venue
    instrument_id: str
    side: Side
    reference_price: Decimal
    proposed_quantity: Decimal
    stop_price: Decimal
    target_price: Decimal
    expected_net_return_pct: Decimal
    uncertainty: Decimal
    strategy_version: str = "baseline-strategy-0.1"
    trade_id: UUID = field(default_factory=uuid4)
    decision_id: UUID = field(default_factory=uuid4)
    prediction_id: UUID | None = None


@dataclass(frozen=True)
class AccountState:
    venue: Venue
    equity: Decimal
    available_cash: Decimal
    daily_pnl: Decimal = ZERO
    rolling_24h_pnl: Decimal = ZERO
    weekly_pnl: Decimal = ZERO
    peak_equity: Decimal = ZERO
    consecutive_losses: int = 0
    open_positions_venue: int = 0
    open_positions_total: int = 0
    healthy: bool = True
    reconciled: bool = True


@dataclass(frozen=True)
class RiskDecision:
    decision: RiskDecisionType
    reason_code: str
    approved_quantity: Decimal = ZERO
    risk_decision_id: UUID = field(default_factory=uuid4)
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class OrderPlan:
    trade_id: UUID
    decision_id: UUID
    risk_decision_id: UUID
    venue: Venue
    instrument_id: str
    side: Side
    order_type: OrderType
    quantity: Decimal
    price: Decimal | None
    client_order_id: str
    internal_order_id: UUID = field(default_factory=uuid4)
    purpose: str = "ENTRY"


@dataclass
class OrderResult:
    internal_order_id: UUID
    client_order_id: str
    venue_order_id: str | None
    status: OrderStatus
    raw: dict[str, Any] = field(default_factory=dict)
