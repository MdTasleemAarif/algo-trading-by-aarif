"""Durable one-shot submission boundary for risk-approved broker orders."""
from __future__ import annotations

import hashlib
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from app.domain.types import OrderPlan, OrderResult, OrderStatus
from app.platform.contracts import TradingError, aware, money
from app.platform.store import Store, canonical, now


class DurableBrokerOutbox:
    """Persist approval consumption before submitting; never retry uncertainty."""

    def __init__(self, store: Store, writer_id: str, preflight: Callable[[str], bool]) -> None:
        self.store = store
        self.writer_id = writer_id
        self.preflight = preflight

    def lease(self, venue: str, seconds: int = 60) -> int:
        with self.store.transaction() as tx:
            old = tx.get("execution_leases", venue)
            current = datetime.now(timezone.utc)
            if old and aware(old["expires_at"]) > current and old["writer_id"] != self.writer_id:
                raise TradingError("EXECUTION_WRITER_ALREADY_ACTIVE")
            if old and old["writer_id"] != self.writer_id and any(row["venue"] == venue and row["status"] in {"RECONCILIATION_REQUIRED", "SUBMITTING", "UNKNOWN"} for row in tx.all("broker_outbox")):
                raise TradingError("WRITER_TAKEOVER_REQUIRES_RECONCILIATION")
            epoch = old["epoch"] if old and old["writer_id"] == self.writer_id else old["epoch"] + 1 if old else 1
            tx.put("execution_leases", venue, {"venue": venue, "writer_id": self.writer_id, "epoch": epoch, "expires_at": (current + timedelta(seconds=seconds)).isoformat()})
            return epoch

    def approve(self, plan: OrderPlan, risk_snapshot: dict, epoch: int, seconds: int = 5) -> dict:
        """Called by deterministic risk checks, never from request balances."""
        if not self.preflight(plan.venue.value):
            raise TradingError("LIVE_READINESS_NOT_ESTABLISHED")
        if risk_snapshot.get("source") != "BROKER_RECONCILED" or not risk_snapshot.get("healthy"):
            raise TradingError("BROKER_TRUTH_REQUIRED")
        if (datetime.now(timezone.utc) - aware(risk_snapshot["checked_at"])).total_seconds() > 10:
            raise TradingError("ACCOUNT_SNAPSHOT_EXPIRED")
        if plan.price is None or plan.quantity <= 0 or plan.quantity * plan.price > money(risk_snapshot["available_cash"]):
            raise TradingError("ORDER_EXCEEDS_VERIFIED_CASH")
        if plan.purpose != "ENTRY" or plan.side.value != "BUY":
            raise TradingError("NEW_EXPOSURE_APPROVAL_SCOPE")
        payload = asdict(plan)
        fingerprint = hashlib.sha256(canonical(payload).encode()).hexdigest()
        record = {"id": str(plan.risk_decision_id), "venue": plan.venue.value, "plan_hash": fingerprint, "writer_id": self.writer_id, "epoch": epoch, "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat(), "consumed": False, "account_snapshot_id": risk_snapshot["id"]}
        with self.store.transaction() as tx:
            if tx.get("broker_approvals", record["id"]):
                raise TradingError("APPROVAL_ALREADY_ISSUED")
            tx.put("broker_approvals", record["id"], record)
            tx.event("risk-guardian", "BROKER_APPROVAL_ISSUED", record)
        return record

    async def dispatch(self, plan: OrderPlan, epoch: int, submit: Callable[[OrderPlan], Awaitable[OrderResult]]) -> dict:
        if not self.preflight(plan.venue.value):
            raise TradingError("LIVE_READINESS_NOT_ESTABLISHED")
        key = plan.client_order_id
        fingerprint = hashlib.sha256(canonical(asdict(plan)).encode()).hexdigest()
        with self.store.transaction() as tx:
            existing = tx.get("broker_outbox", key)
            if existing:
                if existing["plan_hash"] != fingerprint:
                    raise TradingError("CLIENT_ORDER_ID_CONFLICT")
                return existing
            lease = tx.get("execution_leases", plan.venue.value)
            if not lease or lease["writer_id"] != self.writer_id or lease["epoch"] != epoch or aware(lease["expires_at"]) <= datetime.now(timezone.utc):
                raise TradingError("EXECUTION_WRITER_FENCED")
            approval = tx.get("broker_approvals", str(plan.risk_decision_id))
            if not approval or approval["plan_hash"] != fingerprint or approval["consumed"] or aware(approval["expires_at"]) <= datetime.now(timezone.utc) or approval["epoch"] != epoch or approval["writer_id"] != self.writer_id:
                raise TradingError("RISK_APPROVAL_INVALID_OR_EXPIRED")
            approval["consumed"] = True
            tx.put("broker_approvals", approval["id"], approval)
            pending = {"id": key, "venue": plan.venue.value, "plan_hash": fingerprint, "plan": asdict(plan), "epoch": epoch, "writer_id": self.writer_id, "status": "SUBMITTING", "submitted_at": now(), "venue_order_id": None}
            tx.put("broker_outbox", key, pending)
            tx.event("execution", "BROKER_SUBMITTING", {"id": key, "plan_hash": fingerprint})
        try:
            result = await submit(plan)
            status, venue_id = result.status.value, result.venue_order_id
            if status not in {"ACKNOWLEDGED", "SUBMITTED", "PARTIALLY_FILLED", "FILLED", "REJECTED"} or (status != "REJECTED" and not venue_id):
                status = "UNKNOWN"
            error = None
        except Exception as exc:
            status, venue_id = "UNKNOWN", None
            error = type(exc).__name__
        with self.store.transaction() as tx:
            record = tx.get("broker_outbox", key)
            record.update(status=status, venue_order_id=venue_id, error_type=error, updated_at=now())
            tx.put("broker_outbox", key, record)
            if status == "UNKNOWN":
                tx.put("live_locks", plan.venue.value, {"venue": plan.venue.value, "latched": True, "reason": "UNKNOWN_ORDER_REQUIRES_RECONCILIATION", "ts": now()})
            tx.event("execution", "BROKER_SUBMISSION_RESULT", {"id": key, "status": status, "venue_order_id": venue_id, "error_type": error})
            return record

    def reconcile_submission(self, client_order_id: str, remote: dict) -> dict:
        """Consume authenticated query evidence, never a failed-POST guess."""
        if remote.get("source") != "AUTHENTICATED_VENUE_QUERY" or remote.get("client_order_id") != client_order_id:
            raise TradingError("UNTRUSTED_RECONCILIATION_EVIDENCE")
        if remote.get("status") not in {"SUBMITTED", "ACKNOWLEDGED", "PARTIALLY_FILLED", "CANCELLED", "FILLED", "REJECTED"}:
            raise TradingError("ORDER_STILL_UNCERTAIN")
        with self.store.transaction() as tx:
            record = tx.get("broker_outbox", client_order_id)
            if not record:
                raise TradingError("ORDER_NOT_FOUND")
            if not remote.get("venue_order_id"):
                raise TradingError("VENUE_ORDER_ID_REQUIRED")
            record.update(status=remote["status"], venue_order_id=remote["venue_order_id"], reconciled_at=now())
            tx.put("broker_outbox", client_order_id, record)
            tx.event("reconciliation", "BROKER_ORDER_RECONCILED", {"id": client_order_id, "status": remote["status"]})
            return record
