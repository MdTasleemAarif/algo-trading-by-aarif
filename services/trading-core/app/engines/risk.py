from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN

from app.domain.types import AccountState, RiskDecision, RiskDecisionType, TradeIntent, Venue


@dataclass(frozen=True)
class RiskConfig:
    risk_per_trade_pct: Decimal = Decimal("0.25")
    hard_max_risk_per_trade_pct: Decimal = Decimal("0.50")
    max_daily_loss_pct: Decimal = Decimal("2.00")
    max_rolling_24h_loss_pct: Decimal = Decimal("2.00")
    max_weekly_loss_pct: Decimal = Decimal("4.00")
    max_account_drawdown_pct: Decimal = Decimal("8.00")
    max_consecutive_losses: int = 3
    max_total_open_positions: int = 2
    max_upstox_open_positions: int = 1
    max_coindcx_open_positions: int = 1
    max_capital_per_position_pct: Decimal = Decimal("50")


class RiskGuardian:
    def __init__(self, config: RiskConfig) -> None:
        self.config = config

    @staticmethod
    def _pct_amount(equity: Decimal, pct: Decimal) -> Decimal:
        return equity * pct / Decimal("100")

    def evaluate(self, intent: TradeIntent, account: AccountState) -> RiskDecision:
        if not account.healthy:
            return RiskDecision(RiskDecisionType.REJECT, "ACCOUNT_OR_VENUE_UNHEALTHY")
        if not account.reconciled:
            return RiskDecision(RiskDecisionType.REJECT, "RECONCILIATION_REQUIRED")
        if account.equity <= 0 or account.available_cash <= 0:
            return RiskDecision(RiskDecisionType.REJECT, "NO_AVAILABLE_CAPITAL")
        if account.open_positions_total >= self.config.max_total_open_positions:
            return RiskDecision(RiskDecisionType.REJECT, "MAX_TOTAL_OPEN_POSITIONS")
        venue_limit = self.config.max_upstox_open_positions if intent.venue == Venue.UPSTOX else self.config.max_coindcx_open_positions
        if account.open_positions_venue >= venue_limit:
            return RiskDecision(RiskDecisionType.REJECT, "MAX_VENUE_OPEN_POSITIONS")
        if account.consecutive_losses >= self.config.max_consecutive_losses:
            return RiskDecision(RiskDecisionType.REJECT, "MAX_CONSECUTIVE_LOSSES")

        if account.daily_pnl <= -self._pct_amount(account.equity, self.config.max_daily_loss_pct):
            return RiskDecision(RiskDecisionType.REJECT, "DAILY_LOSS_LOCK")
        if intent.venue == Venue.COINDCX and account.rolling_24h_pnl <= -self._pct_amount(account.equity, self.config.max_rolling_24h_loss_pct):
            return RiskDecision(RiskDecisionType.REJECT, "ROLLING_24H_LOSS_LOCK")
        if account.weekly_pnl <= -self._pct_amount(account.equity, self.config.max_weekly_loss_pct):
            return RiskDecision(RiskDecisionType.REJECT, "WEEKLY_LOSS_LOCK")

        peak = account.peak_equity if account.peak_equity > 0 else account.equity
        drawdown = peak - account.equity
        if drawdown >= self._pct_amount(peak, self.config.max_account_drawdown_pct):
            return RiskDecision(RiskDecisionType.REJECT, "ACCOUNT_DRAWDOWN_LOCK")

        stop_distance = abs(intent.reference_price - intent.stop_price)
        if stop_distance <= 0:
            return RiskDecision(RiskDecisionType.REJECT, "INVALID_STOP_DISTANCE")

        risk_budget = self._pct_amount(account.equity, self.config.risk_per_trade_pct)
        hard_risk_budget = self._pct_amount(account.equity, self.config.hard_max_risk_per_trade_pct)
        risk_budget = min(risk_budget, hard_risk_budget)
        risk_qty = (risk_budget / stop_distance).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)

        capital_cap = min(
            account.available_cash,
            self._pct_amount(account.equity, self.config.max_capital_per_position_pct),
        )
        capital_qty = (capital_cap / intent.reference_price).quantize(Decimal("0.00000001"), rounding=ROUND_DOWN)
        approved = min(intent.proposed_quantity, risk_qty, capital_qty)
        if intent.venue == Venue.UPSTOX:
            approved = approved.quantize(Decimal("1"), rounding=ROUND_DOWN)
        if approved <= 0:
            return RiskDecision(RiskDecisionType.REJECT, "POSITION_SIZE_ZERO")

        decision = RiskDecisionType.ALLOW if approved == intent.proposed_quantity else RiskDecisionType.REDUCE_SIZE
        return RiskDecision(
            decision=decision,
            reason_code="RISK_APPROVED" if decision == RiskDecisionType.ALLOW else "SIZE_REDUCED",
            approved_quantity=approved,
            metadata={"risk_budget": str(risk_budget), "stop_distance": str(stop_distance)},
        )
