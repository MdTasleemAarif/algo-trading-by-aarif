"""Actual executions only. Paper cash and broker cash never share collections."""
from __future__ import annotations

import hashlib
from decimal import Decimal
from app.platform.contracts import TradingError, aware, money
from app.platform.store import canonical, now

ZERO = Decimal("0")


def post_fill(store, order: dict, fill: dict) -> bool:
    required = {"id", "venue", "order_id", "venue_order_id", "instrument_id", "side", "quantity", "price", "ts", "source"}
    if not required <= fill.keys() or fill["source"] != "AUTHENTICATED_BROKER_TRADE":
        raise TradingError("ACTUAL_EXECUTION_EVIDENCE_REQUIRED")
    if any(str(fill[k]) != str(order[k]) for k in ("venue", "instrument_id", "side")) or fill["order_id"] != order["id"] or str(fill["venue_order_id"]) != str(order["venue_order_id"]):
        raise TradingError("FILL_OWNERSHIP_MISMATCH")
    aware(fill["ts"])
    qty, price = money(fill["quantity"], True), money(fill["price"], True)
    fee = money(fill["fee_amount"]) if fill.get("fee_amount") is not None else ZERO
    tax = money(fill["tds_amount"]) if fill.get("tds_amount") is not None else ZERO
    if fee < 0 or tax < 0 or (fee and not fill.get("fee_asset")):
        raise TradingError("INVALID_ACTUAL_CHARGE")
    # A later statement is a separate immutable adjustment, never a silent rewrite.
    identity = {k: fill[k] for k in sorted(required)}
    digest = hashlib.sha256(canonical(identity).encode()).hexdigest()
    with store.transaction() as tx:
        existing = tx.get("live_fills", fill["id"])
        if existing:
            if existing["execution_hash"] != digest:
                raise TradingError("EXECUTION_ID_CONFLICT")
            return False
        position = tx.get("live_positions", order["job_id"], {"id": order["job_id"], "venue": order["venue"], "instrument_id": order["instrument_id"], "quantity": "0", "cost_basis": "0", "realised_pnl": "0", "charges_complete": True, "opened_at": fill["ts"]})
        instrument = tx.get("instruments", f'{order["venue"]}:{order["instrument_id"]}', {})
        base = instrument.get("base_asset") or instrument.get("metadata", {}).get("target_currency_short_name") or order["instrument_id"]
        base_fee = fee if fill.get("fee_asset") == base else ZERO
        quote_fee = fee if fill.get("fee_asset") == "INR" else ZERO
        gross, owned, basis = qty * price, money(position["quantity"]), money(position["cost_basis"])
        journal = []
        def line(asset, account, amount):
            journal.append({"asset": asset, "account": account, "amount": str(amount)})
        if fill["side"] == "BUY":
            if qty <= base_fee:
                raise TradingError("FEE_EXCEEDS_ACQUIRED_QUANTITY")
            position.update(quantity=str(owned + qty - base_fee), cost_basis=str(basis + gross + quote_fee))
            line("INR", "cash", -gross - quote_fee - tax)
            line("INR", "inventory_cost", gross + quote_fee)
            line(base, "owned_quantity", qty - base_fee)
            line(base, "exchange_quantity", -qty)
        else:
            disposed = qty + base_fee
            if disposed > owned or owned <= 0:
                raise TradingError("LIVE_SELL_EXCEEDS_OWNED_QUANTITY")
            cost = basis * disposed / owned
            pnl = gross - quote_fee - cost
            position.update(quantity=str(owned - disposed), cost_basis=str(basis - cost), realised_pnl=str(money(position["realised_pnl"]) + pnl))
            line("INR", "cash", gross - quote_fee - tax)
            line("INR", "inventory_cost", -cost)
            line("INR", "realised_pnl", -pnl)
            line(base, "owned_quantity", -disposed)
            line(base, "exchange_quantity", qty)
        line("INR", "tds_credit", tax)
        if base_fee:
            line(base, "fee_expense", base_fee)
        if fee and fill.get("fee_asset") not in {base, "INR"}:
            line(fill["fee_asset"], "cash", -fee)
            line(fill["fee_asset"], "fee_expense", fee)
        assets = {x["asset"] for x in journal}
        if any(sum((money(x["amount"]) for x in journal if x["asset"] == asset), ZERO) != 0 for asset in assets):
            raise TradingError("UNBALANCED_LIVE_JOURNAL")
        charges_complete = fill.get("fee_amount") is not None and (order["venue"] != "COINDCX" or fill.get("tds_amount") is not None) and fill.get("fee_asset") in {"INR", base}
        position["charges_complete"] = position["charges_complete"] and charges_complete
        position.update(updated_at=now(), status="OPEN" if money(position["quantity"]) else "CLOSED")
        record = {**fill, "execution_hash": digest, "job_id": order["job_id"], "charges_complete": charges_complete}
        tx.put("live_fills", fill["id"], record)
        tx.put("live_positions", position["id"], position)
        tx.put("live_ledger", fill["id"], {"id": fill["id"], "venue": fill["venue"], "ts": fill["ts"], "lines": journal})
        tx.event("broker-trades", "LIVE_EXECUTION_BOOKED", {"fill_id": fill["id"], "job_id": order["job_id"], "charges_complete": charges_complete})
    return True


def statement_totals(fill, adjustments, journals):
    """Recover booked totals from immutable deltas, independent of clock order."""
    fee = money(fill.get("fee_amount") or "0")
    tax = money(fill.get("tds_amount") or "0")
    for adjustment in adjustments:
        journal = journals.get(adjustment["id"])
        if not journal:
            raise TradingError("STATEMENT_JOURNAL_MISSING")
        fee += money(adjustment["fee_delta_inr"])
        tax += sum((money(line["amount"]) for line in journal["lines"]
                    if line["asset"] == "INR" and line["account"] == "tds_credit"), ZERO)
    return fee, tax


def statement_charge(store, fill_id: str, statement_id: str, fee_inr: str, tds_inr: str, actor: str) -> dict:
    """Append a statement's TOTAL charges as a delta from previously booked totals."""
    fee, tax = money(fee_inr), money(tds_inr)
    if fee < 0 or tax < 0 or not 8 <= len(statement_id) <= 200:
        raise TradingError("INVALID_STATEMENT_ADJUSTMENT")
    key = hashlib.sha256((fill_id + ":" + statement_id).encode()).hexdigest()
    with store.transaction() as tx:
        prior = tx.get("live_adjustments", key)
        if prior:
            if prior["fee_total_inr"] != str(fee) or prior["tds_total_inr"] != str(tax):
                raise TradingError("STATEMENT_ID_CONFLICT")
            return prior
        fill = tx.get("live_fills", fill_id)
        if not fill or fill.get("fee_asset") not in {None, "INR"}:
            raise TradingError("NON_INR_FEE_REQUIRES_ASSET_STATEMENT")
        previous = [a for a in tx.all("live_adjustments") if a["fill_id"] == fill_id]
        old_fee, old_tax = statement_totals(fill, previous,
            {a["id"]:tx.get("live_ledger",a["id"]) for a in previous})
        df, dt = fee - old_fee, tax - old_tax
        row = {"id": key, "fill_id": fill_id, "job_id": fill["job_id"], "venue": fill["venue"], "statement_id": statement_id, "fee_total_inr": str(fee), "tds_total_inr": str(tax), "fee_delta_inr": str(df), "ts": now(), "actor": actor}
        tx.put("live_adjustments", key, row)
        tx.put("live_ledger", key, {"id": key, "venue": fill["venue"], "ts": row["ts"], "lines": [{"asset": "INR", "account": "cash", "amount": str(-df-dt)}, {"asset": "INR", "account": "statement_fee_expense", "amount": str(df)}, {"asset": "INR", "account": "tds_credit", "amount": str(dt)}]})
        tx.event(actor, "LIVE_STATEMENT_CHARGE_POSTED", row)
        return row


def reconcile_snapshot(store, snapshot: dict) -> dict:
    if snapshot.get("source") != "AUTHENTICATED_BROKER_SNAPSHOT":
        raise TradingError("BROKER_SNAPSHOT_REQUIRED")
    venue = snapshot["venue"]
    with store.transaction() as tx:
        reasons = []
        expected = {}
        for position in tx.all("live_positions"):
            if position["venue"] == venue:
                key = position["instrument_id"]
                expected[key] = expected.get(key, ZERO) + money(position["quantity"])
        holdings = snapshot["holdings"]
        for key in set(holdings) | set(expected):
            if money(holdings.get(key, "0")) != expected.get(key, ZERO):
                reasons.append("HOLDING_MISMATCH:" + key)
        owned = {str(o.get("venue_order_id")) for o in tx.all("live_orders") if o["venue"] == venue and o.get("venue_order_id")}
        for order in snapshot["orders"]:
            status = str(order.get("status", "unknown")).lower()
            if str(order.get("order_id") or order.get("id")) not in owned and status not in {"complete", "filled", "cancelled", "canceled", "rejected", "expired"}:
                reasons.append("EXTERNAL_ACTIVE_ORDER")
        # The broker remains the authority for spendable cash. Our journal is
        # changes attributable to owned trades, not an invented opening deposit.
        available = money(snapshot["balances"].get("INR", {}).get("free", "0"))
        if available < 0:
            reasons.append("NEGATIVE_CASH")
        healthy = not reasons
        account = {**snapshot, "source": "BROKER_RECONCILED", "available_cash": str(max(available, ZERO)), "reconciled": healthy, "auth_valid": True, "healthy": healthy, "reasons": reasons}
        tx.put("live_accounts", venue, account)
        if not healthy:
            tx.put("live_locks", venue, {"latched": True, "reason": "BROKER_RECONCILIATION_FAILED", "details": reasons, "ts": now()})
            tx.event("live-supervisor", "LIVE_RECONCILIATION_FAILED", {"venue": venue, "reasons": reasons})
        return account
