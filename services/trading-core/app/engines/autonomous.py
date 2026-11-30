from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from typing import Any, Callable
from uuid import NAMESPACE_URL, uuid5

from app.adapters.base import TradingVenueAdapter
from app.domain.market import Candle, FeatureVector, Tick
from app.domain.types import AccountState, Prediction, RiskDecisionType, Venue
from app.engines.costs import CostEngine
from app.engines.execution import ExecutionEngine
from app.engines.opportunity import OpportunityEngine
from app.engines.reconciliation import ReconciliationEngine
from app.engines.risk import RiskGuardian
from app.engines.scheduler import MarketScheduler
from app.infra.postgres import PostgresRepository
from app.models.router import ModelRouter


@dataclass(frozen=True)
class AutonomousConfig:
    enabled: bool = False
    entry_timeframe: str = "5m"
    allow_unvalidated_model_live: bool = False
    max_crypto_holding_hours: int = 24
    fee_schedule_verified: bool = False


class AutonomousCoordinator:
    """Bridges validated predictions to live execution and automatic exits.

    It intentionally fails closed on model validation, session state, reconciliation, credentials,
    pending entries, existing positions, unavailable quote balance, or any risk rejection.
    """

    def __init__(
        self,
        *,
        repository: PostgresRepository,
        model_router: ModelRouter,
        opportunity: OpportunityEngine,
        risk: RiskGuardian,
        execution: ExecutionEngine,
        reconciliation: ReconciliationEngine,
        adapter_factory: Callable[[Venue], TradingVenueAdapter],
        config: AutonomousConfig,
        live_enabled: bool,
        cost_engine: CostEngine | None = None,
        scheduler: MarketScheduler | None = None,
    ) -> None:
        self.repository = repository
        self.model_router = model_router
        self.opportunity = opportunity
        self.risk = risk
        self.execution = execution
        self.reconciliation = reconciliation
        self.adapter_factory = adapter_factory
        self.config = config
        self.live_enabled = live_enabled
        self.cost_engine = cost_engine or CostEngine()
        self.scheduler = scheduler or MarketScheduler()
        self.last_decision: dict[str, Any] = {}

    async def _account_state(self, venue: Venue, instrument_id: str, adapter: TradingVenueAdapter) -> AccountState:
        health = await adapter.health()
        balances = await adapter.balances()
        instrument = await self.repository.get_instrument(venue.value, instrument_id)
        quote = "INR" if venue == Venue.UPSTOX else str((instrument or {}).get("quote_asset") or "INR")
        available = Decimal(str(balances.get(quote, Decimal("0"))))
        stats = await self.repository.risk_stats(venue.value)
        # New entries are capped by available quote cash. For no-leverage long-only operation,
        # this is intentionally conservative. Existing positions are independently tracked.
        equity = available
        if equity <= 0:
            equity = Decimal("0")
        peak = stats["peak_equity"] if stats["peak_equity"] > 0 else equity
        await self.repository.save_account_snapshot(venue.value, equity, available)
        local_orders = await self.repository.open_orders(venue.value)
        report = await self.reconciliation.reconcile_orders(venue, adapter, local_orders)
        await self.repository.save_reconciliation(report)
        return AccountState(
            venue=venue,
            equity=equity,
            available_cash=available,
            daily_pnl=stats["daily_pnl"],
            rolling_24h_pnl=stats["rolling_24h_pnl"],
            weekly_pnl=stats["weekly_pnl"],
            peak_equity=peak,
            consecutive_losses=stats["consecutive_losses"],
            open_positions_venue=stats["open_positions_venue"],
            open_positions_total=stats["open_positions_total"],
            healthy=bool(health.get("healthy")),
            reconciled=report.healthy,
        )

    async def on_prediction(
        self,
        prediction: Prediction,
        candle: Candle,
        feature: FeatureVector,
        spread_pct: Decimal = Decimal("0"),
    ) -> dict[str, Any]:
        venue = prediction.venue
        if candle.timeframe != self.config.entry_timeframe:
            return {"decision": "OBSERVE", "reason": "NON_ENTRY_TIMEFRAME"}
        if not self.config.enabled or not self.live_enabled:
            return {"decision": "OBSERVE", "reason": "AUTONOMOUS_LIVE_DISABLED"}
        if not self.config.fee_schedule_verified:
            return {"decision": "NO_TRADE", "reason": "FEE_SCHEDULE_NOT_VERIFIED"}
        if not self.model_router.is_validated(venue) and not self.config.allow_unvalidated_model_live:
            return {"decision": "NO_TRADE", "reason": "MODEL_NOT_VALIDATED"}
        if not await self.repository.trading_allowed(venue.value):
            return {"decision": "NO_TRADE", "reason": "SYSTEM_OR_VENUE_PAUSED"}
        if not self.scheduler.can_open_new_position(venue):
            return {"decision": "NO_TRADE", "reason": "VENUE_ENTRY_CLOSED"}
        if await self.repository.has_active_entry(venue.value, prediction.instrument_id):
            return {"decision": "NO_TRADE", "reason": "ENTRY_ALREADY_PENDING"}
        if await self.repository.get_open_positions(venue.value, prediction.instrument_id):
            return {"decision": "NO_TRADE", "reason": "POSITION_ALREADY_OPEN"}

        adapter = self.adapter_factory(venue)
        try:
            if venue == Venue.UPSTOX:
                market_status = await adapter.get_market_status()
                if str(market_status.get("status")) != "NORMAL_OPEN":
                    return {"decision": "NO_TRADE", "reason": f"EXCHANGE_STATUS:{market_status.get('status', 'UNKNOWN')}"}
            account = await self._account_state(venue, prediction.instrument_id, adapter)
            if account.available_cash <= 0:
                return {"decision": "NO_TRADE", "reason": "NO_QUOTE_BALANCE"}
            try:
                costs = self.cost_engine.estimate(venue, spread_pct)
            except ValueError as exc:
                return {"decision": "NO_TRADE", "reason": f"COST_FILTER:{exc}"}
            proposed_qty = account.available_cash / candle.close
            if venue == Venue.UPSTOX:
                proposed_qty = proposed_qty.quantize(Decimal("1"), rounding=ROUND_DOWN)
            intent = self.opportunity.to_intent(
                prediction, candle.close, proposed_qty, costs.total_pct
            )
            if intent is None:
                return {"decision": "NO_TRADE", "reason": "OPPORTUNITY_FILTER"}
            risk = self.risk.evaluate(intent, account)
            await self.repository.save_intent(intent)
            await self.repository.save_risk(intent.trade_id, venue.value, risk, {"account": account.__dict__, "costs": costs.__dict__})
            if risk.decision not in {RiskDecisionType.ALLOW, RiskDecisionType.REDUCE_SIZE}:
                return {"decision": "REJECT", "reason": risk.reason_code}
            plan = self.execution.build_plan(intent, risk)
            await self.repository.save_order_plan(plan, "PLANNED")
            result = await self.execution.execute_plan(adapter, plan, live_enabled=True)
            await self.repository.update_order_result(result)
            outcome = {
                "decision": "ORDER_SENT",
                "trade_id": str(intent.trade_id),
                "client_order_id": result.client_order_id,
                "venue_order_id": result.venue_order_id,
                "status": result.status.value,
            }
            self.last_decision = outcome
            return outcome
        finally:
            await adapter.close()

    async def on_tick(self, tick: Tick) -> list[dict[str, Any]]:
        """Marks positions and submits deterministic protective exits when thresholds are crossed."""
        positions = await self.repository.get_open_positions(tick.venue.value, tick.instrument_id)
        actions: list[dict[str, Any]] = []
        for pos in positions:
            await self.repository.update_position_mark(pos["position_id"], tick.price)
            stop = Decimal(str(pos.get("stop_price") or 0))
            target = Decimal(str(pos.get("target_price") or 0))
            opened_at = pos.get("opened_at")
            time_exit = False
            if tick.venue == Venue.COINDCX and opened_at:
                age_hours = (datetime.now(timezone.utc) - opened_at).total_seconds() / 3600
                time_exit = age_hours >= self.config.max_crypto_holding_hours
            force_session_exit = self.scheduler.should_force_exit(tick.venue)
            reason = None
            if stop > 0 and tick.price <= stop: reason = "STOP"
            elif target > 0 and tick.price >= target: reason = "TARGET"
            elif time_exit: reason = "MAX_HOLDING_TIME"
            elif force_session_exit: reason = "SESSION_FORCE_EXIT"
            if reason is None:
                continue
            # Avoid duplicate exit while an exit order is already live.
            if await self.repository.has_active_exit(pos["trade_id"]):
                continue
            intent = await self.repository.get_trade_intent(pos["trade_id"])
            if intent is None:
                continue
            risk_id = uuid5(NAMESPACE_URL, f"protective-exit:{pos['trade_id']}")
            adapter = self.adapter_factory(tick.venue)
            try:
                plan = self.execution.build_exit_plan(
                    trade_id=pos["trade_id"],
                    decision_id=intent["decision_id"],
                    risk_decision_id=risk_id,
                    venue=tick.venue,
                    instrument_id=tick.instrument_id,
                    quantity=Decimal(str(pos["quantity"])),
                    reference_price=tick.price,
                )
                await self.repository.save_order_plan(plan, "PLANNED")
                result = await self.execution.execute_plan(adapter, plan, live_enabled=self.live_enabled)
                await self.repository.update_order_result(result)
                actions.append({"reason": reason, "status": result.status.value, "client_order_id": result.client_order_id})
            finally:
                await adapter.close()
        return actions
