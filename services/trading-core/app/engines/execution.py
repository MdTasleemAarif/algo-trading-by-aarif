from __future__ import annotations

from decimal import Decimal
from uuid import NAMESPACE_URL, UUID, uuid5

from app.adapters.base import TradingVenueAdapter
from app.domain.types import (
    OrderPlan,
    OrderResult,
    OrderStatus,
    OrderType,
    RiskDecision,
    RiskDecisionType,
    Side,
    TradeIntent,
    Venue,
)


class ExecutionError(RuntimeError):
    pass


class ExecutionEngine:
    """Idempotent execution coordinator.

    Client and internal IDs are deterministic. ENTRY and EXIT orders use different suffixes,
    so a retry of the same lifecycle action is safe while an exit can never collide with entry.
    """

    def __init__(self) -> None:
        self._results_by_client_order_id: dict[str, OrderResult] = {}

    @staticmethod
    def make_client_order_id(intent: TradeIntent, purpose: str = "ENTRY") -> str:
        suffix = "e" if purpose == "ENTRY" else "x"
        # Kept compact for venue tag/client-ID limits.
        return f"{intent.venue.value.lower()}-{intent.trade_id.hex[:24]}-{suffix}"

    def build_plan(self, intent: TradeIntent, risk: RiskDecision) -> OrderPlan:
        if risk.decision not in {RiskDecisionType.ALLOW, RiskDecisionType.REDUCE_SIZE}:
            raise ExecutionError(f"Risk decision blocks execution: {risk.reason_code}")
        if risk.approved_quantity <= 0:
            raise ExecutionError("Risk decision has zero approved quantity")
        client_order_id = self.make_client_order_id(intent, "ENTRY")
        internal_id = uuid5(NAMESPACE_URL, f"trading-order:{client_order_id}")
        return OrderPlan(
            trade_id=intent.trade_id,
            decision_id=intent.decision_id,
            risk_decision_id=risk.risk_decision_id,
            venue=intent.venue,
            instrument_id=intent.instrument_id,
            side=intent.side,
            order_type=OrderType.LIMIT,
            quantity=risk.approved_quantity,
            price=intent.reference_price,
            client_order_id=client_order_id,
            internal_order_id=internal_id,
            purpose="ENTRY",
        )

    def build_exit_plan(
        self,
        *,
        trade_id: UUID,
        decision_id: UUID,
        risk_decision_id: UUID,
        venue: Venue,
        instrument_id: str,
        quantity: Decimal,
        reference_price: Decimal,
    ) -> OrderPlan:
        if quantity <= 0 or reference_price <= 0:
            raise ExecutionError("exit quantity and price must be positive")
        synthetic = TradeIntent(
            venue=venue,
            instrument_id=instrument_id,
            side=Side.SELL,
            reference_price=reference_price,
            proposed_quantity=quantity,
            stop_price=reference_price,
            target_price=reference_price,
            expected_net_return_pct=Decimal("0"),
            uncertainty=Decimal("0"),
            trade_id=trade_id,
            decision_id=decision_id,
        )
        client_order_id = self.make_client_order_id(synthetic, "EXIT")
        internal_id = uuid5(NAMESPACE_URL, f"trading-order:{client_order_id}")
        return OrderPlan(
            trade_id=trade_id,
            decision_id=decision_id,
            risk_decision_id=risk_decision_id,
            venue=venue,
            instrument_id=instrument_id,
            side=Side.SELL,
            order_type=OrderType.LIMIT,
            quantity=quantity,
            price=reference_price,
            client_order_id=client_order_id,
            internal_order_id=internal_id,
            purpose="EXIT",
        )

    async def execute_plan(self, adapter: TradingVenueAdapter, plan: OrderPlan, live_enabled: bool) -> OrderResult:
        cached = self._results_by_client_order_id.get(plan.client_order_id)
        if cached is not None:
            return cached
        if not live_enabled and adapter.venue.value != "MOCK":
            result = OrderResult(
                plan.internal_order_id,
                plan.client_order_id,
                None,
                OrderStatus.REJECTED,
                {"reason": "TRADING_MODE_DISABLED"},
            )
            self._results_by_client_order_id[plan.client_order_id] = result
            return result
        result = await adapter.place_order(plan)
        self._results_by_client_order_id[plan.client_order_id] = result
        return result

    async def execute(self, adapter: TradingVenueAdapter, intent: TradeIntent, risk: RiskDecision, live_enabled: bool) -> OrderResult:
        return await self.execute_plan(adapter, self.build_plan(intent, risk), live_enabled)
