from __future__ import annotations

from dataclasses import asdict
from typing import Any

from app.domain.types import OrderResult, RiskDecision, TradeIntent


class MemoryRepository:
    """Simple repository for mock/local mode.

    Production deployments should persist these records to PostgreSQL using the supplied schema.
    """

    def __init__(self) -> None:
        self.intents: list[dict[str, Any]] = []
        self.risks: list[dict[str, Any]] = []
        self.orders: list[dict[str, Any]] = []

    def save_intent(self, intent: TradeIntent) -> None:
        self.intents.append(asdict(intent))

    def save_risk(self, risk: RiskDecision) -> None:
        self.risks.append(asdict(risk))

    def save_order(self, order: OrderResult) -> None:
        self.orders.append(asdict(order))

    def summary(self) -> dict[str, int]:
        return {"intents": len(self.intents), "risk_decisions": len(self.risks), "orders": len(self.orders)}
