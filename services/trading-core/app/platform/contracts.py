from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN
from enum import Enum


class TradingError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        super().__init__(detail or code)


class Mode(str, Enum):
    DISABLED = "DISABLED"
    REPLAY = "REPLAY"
    PAPER = "PAPER"
    SHADOW = "SHADOW"
    LIVE_CANARY = "LIVE_CANARY"
    LIVE = "LIVE"


def money(value, positive: bool = False) -> Decimal:
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise TradingError("INVALID_DECIMAL") from exc
    if not d.is_finite() or abs(d) > Decimal("1e18") or d.as_tuple().exponent < -64 or (positive and d <= 0):
        raise TradingError("INVALID_DECIMAL")
    return d


def floor_step(value: Decimal, step: Decimal) -> Decimal:
    if step <= 0:
        raise TradingError("INVALID_PRECISION")
    return (value / step).to_integral_value(rounding=ROUND_DOWN) * step


def aware(value: str | datetime) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    except (ValueError, TypeError) as exc:
        raise TradingError("INVALID_DATETIME") from exc
    if not isinstance(parsed, datetime):
        raise TradingError("INVALID_DATETIME")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise TradingError("TIMEZONE_REQUIRED")
    return parsed.astimezone(timezone.utc)


DEFAULT_POLICY = {
    "version": 1, "risk_per_trade_pct": "0.25", "hard_max_risk_per_trade_pct": "0.50",
    "daily_loss_pct": "1", "rolling_24h_loss_pct": "1", "weekly_loss_pct": "3", "monthly_loss_pct": "5",
    "max_trades_per_day": 10, "minimum_cash_reserve_pct": "50", "minimum_price_reward_risk": "1.5",
    "signal_probability_threshold": "0.60",
    "drawdown_pct": "5", "max_consecutive_losses": 3, "max_positions_venue": 1,
    "max_positions_total": 2, "max_allocation_pct": "50", "max_spread_pct": "0.5",
    "slippage_bps": "5", "max_quote_age_seconds": 30, "max_holding_hours": 24,
    "min_edge_pct": "0.15", "participation_pct": "5", "auto_model_promotion": False,
    "leverage": False, "martingale": False, "profit_target": None,
}

DEFAULT_COSTS = {
    "UPSTOX": {"version": "paper-assumptions-1", "fee_bps": "10", "fixed_fee": "0", "tds_pct": "0", "verified": False},
    "COINDCX": {"version": "paper-assumptions-1", "fee_bps": "20", "fixed_fee": "0", "tds_pct": "1", "verified": False},
}

ACTIVE_ORDERS = {"PLANNED", "ACKNOWLEDGED", "PARTIALLY_FILLED", "SUBMITTING", "UNKNOWN", "CANCEL_PENDING", "RECONCILIATION_REQUIRED"}
LIVE_EVIDENCE = (
    "compliance", "fee_schedule", "tax_review", "static_ip", "native_protection",
    "account_permissions", "execution_contracts", "reconciliation", "restore_drill", "alerts",
    "strategy_holdout", "paper_evaluation", "resource_budget",
)
