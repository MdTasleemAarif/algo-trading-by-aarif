from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.domain.types import Venue


@dataclass(frozen=True)
class CostSchedule:
    """Versioned execution-cost assumptions.

    Fee values are deliberately configuration inputs rather than hard-coded broker claims.
    All percentages are expressed in percent (10 bps = 0.10%).
    """

    version: str = "costs-1.0"
    upstox_round_trip_fee_pct: Decimal = Decimal("0.10")
    coindcx_round_trip_fee_pct: Decimal = Decimal("0.20")
    default_slippage_pct: Decimal = Decimal("0.05")
    max_spread_pct: Decimal = Decimal("0.50")


@dataclass(frozen=True)
class CostEstimate:
    fee_pct: Decimal
    spread_pct: Decimal
    slippage_pct: Decimal
    total_pct: Decimal
    schedule_version: str


class CostEngine:
    def __init__(self, schedule: CostSchedule = CostSchedule()) -> None:
        self.schedule = schedule

    def estimate(
        self,
        venue: Venue,
        spread_pct: Decimal = Decimal("0"),
        expected_slippage_pct: Decimal | None = None,
    ) -> CostEstimate:
        if spread_pct < 0:
            raise ValueError("spread_pct cannot be negative")
        if spread_pct > self.schedule.max_spread_pct:
            raise ValueError("spread exceeds configured maximum")
        fee = (
            self.schedule.upstox_round_trip_fee_pct
            if venue == Venue.UPSTOX
            else self.schedule.coindcx_round_trip_fee_pct
        )
        slippage = expected_slippage_pct if expected_slippage_pct is not None else self.schedule.default_slippage_pct
        if slippage < 0:
            raise ValueError("expected_slippage_pct cannot be negative")
        return CostEstimate(fee, spread_pct, slippage, fee + spread_pct + slippage, self.schedule.version)
