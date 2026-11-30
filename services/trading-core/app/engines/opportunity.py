from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.domain.types import Prediction, Side, TradeIntent, Venue


@dataclass(frozen=True)
class OpportunityConfig:
    min_probability: Decimal = Decimal("0.58")
    max_uncertainty: Decimal = Decimal("0.35")
    min_expected_net_return_pct: Decimal = Decimal("0.15")
    min_reward_risk: Decimal = Decimal("1.50")
    allow_short_upstox: bool = False
    allow_short_coindcx: bool = False


class OpportunityEngine:
    def __init__(self, config: OpportunityConfig = OpportunityConfig()) -> None:
        self.config = config

    def to_intent(self, prediction: Prediction, reference_price: Decimal, proposed_quantity: Decimal, estimated_cost_pct: Decimal, stop_pct: Decimal = Decimal("0.50"), target_pct: Decimal = Decimal("1.00")) -> TradeIntent | None:
        net = prediction.expected_return_pct - estimated_cost_pct
        dominant = max(prediction.p_up, prediction.p_down)
        if dominant < self.config.min_probability or prediction.uncertainty > self.config.max_uncertainty:
            return None
        if net < self.config.min_expected_net_return_pct or prediction.expected_downside_pct <= 0:
            return None
        if net / prediction.expected_downside_pct < self.config.min_reward_risk:
            return None

        side = Side.BUY if prediction.p_up >= prediction.p_down else Side.SELL
        if side == Side.SELL:
            if prediction.venue == Venue.COINDCX and not self.config.allow_short_coindcx:
                return None
            if prediction.venue == Venue.UPSTOX and not self.config.allow_short_upstox:
                return None

        if side == Side.BUY:
            stop = reference_price * (Decimal("1") - stop_pct / Decimal("100"))
            target = reference_price * (Decimal("1") + target_pct / Decimal("100"))
        else:
            stop = reference_price * (Decimal("1") + stop_pct / Decimal("100"))
            target = reference_price * (Decimal("1") - target_pct / Decimal("100"))

        return TradeIntent(
            prediction.venue, prediction.instrument_id, side, reference_price, proposed_quantity,
            stop, target, net, prediction.uncertainty, prediction_id=prediction.prediction_id
        )
