from __future__ import annotations

from typing import Any

from app.adapters.base import TradingVenueAdapter
from app.domain.market import ReconciliationIssue, ReconciliationReport
from app.domain.types import Venue


class ReconciliationEngine:
    """Compares local open-order state with authoritative venue state.

    It deliberately fails closed on API errors or ambiguous order identifiers.
    """

    async def reconcile_orders(
        self,
        venue: Venue,
        adapter: TradingVenueAdapter,
        local_orders: list[dict[str, Any]],
    ) -> ReconciliationReport:
        issues: list[ReconciliationIssue] = []
        for local in local_orders:
            venue_order_id = local.get("venue_order_id")
            client_order_id = local.get("client_order_id")
            try:
                remote = await adapter.get_order(venue_order_id, client_order_id)
            except Exception as exc:
                issues.append(ReconciliationIssue(venue, "ORDER_QUERY_FAILED", "CRITICAL", type(exc).__name__, local=local))
                continue
            if not remote:
                issues.append(ReconciliationIssue(venue, "ORDER_NOT_FOUND", "CRITICAL", "venue returned no order", local=local))
                continue
            remote_text = str(remote).lower()
            local_status = str(local.get("status", "")).lower()
            terminal_local = local_status in {"filled", "cancelled", "rejected", "expired"}
            remote_terminal = any(x in remote_text for x in ("filled", "cancelled", "rejected", "expired", "complete"))
            if terminal_local != remote_terminal and local_status:
                issues.append(ReconciliationIssue(venue, "ORDER_STATE_MISMATCH", "HIGH", f"local={local_status}", local=local, remote=remote))
        return ReconciliationReport(venue=venue, healthy=not any(i.severity in {"CRITICAL", "HIGH"} for i in issues), issues=tuple(issues))
