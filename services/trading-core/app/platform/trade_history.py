"""Read-only history of bot-owned actual executions, grouped by execution job."""
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.platform.contracts import TradingError, aware, money
from app.platform.live_ledger import statement_totals
from app.platform.store import now

ZERO = Decimal("0")
IST = ZoneInfo("Asia/Kolkata")
CSV_FIELDS = ["id", "venue", "instrument_id", "status", "entry_at", "exit_at", "entry_quantity", "exit_quantity", "remaining_quantity", "average_entry", "average_exit", "gross_pnl", "fees_inr", "tds_credit_inr", "net_pnl", "realised_pnl_provisional", "charges_status", "exit_reason"]


def date_boundary(value, end=False):
    if not value:
        return None
    try:
        day = date.fromisoformat(value)
        return datetime.combine(day + timedelta(days=1) if end else day, time(), IST)
    except ValueError:
        raise TradingError("INVALID_HISTORY_DATE") from None


def history(store, venue=None, from_date=None, to_date=None, limit=100, offset=0):
    if venue not in {None, "UPSTOX", "COINDCX"}:
        raise TradingError("INVALID_HISTORY_VENUE")
    start, end = date_boundary(from_date), date_boundary(to_date, True)
    if start and end and start >= end:
        raise TradingError("INVALID_HISTORY_DATE_RANGE")
    with store.transaction(False) as tx:
        if store.postgres:
            tx.sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        jobs = {row["id"]: row for row in tx.all("live_jobs")}
        positions = {row["id"]: row for row in tx.all("live_positions")}
        orders = tx.all("live_orders")
        fills = tx.all("live_fills")
        adjustments = tx.all("live_adjustments")
        journals = {row["id"]:row for row in tx.all("live_ledger")}
        resolutions = {row["fill_id"]: row for row in tx.all("charge_resolutions")}
        instruments = {(row["venue"], row["instrument_id"]): row for row in tx.all("instruments")}
    by_fill = defaultdict(list)
    for adjustment in adjustments:
        by_fill[adjustment["fill_id"]].append(adjustment)
    grouped = defaultdict(list)
    for fill in fills:
        grouped[fill["job_id"]].append(fill)
    rows = []
    for job_id, executions in grouped.items():
        executions.sort(key=lambda row: aware(row["ts"]))
        buys = [row for row in executions if row["side"] == "BUY"]
        sells = [row for row in executions if row["side"] == "SELL"]
        if not buys:
            continue
        first = buys[0]
        if venue and first["venue"] != venue:
            continue
        position = positions.get(job_id)
        closed = position is not None and money(position["quantity"]) == ZERO
        last_at = sells[-1]["ts"] if closed and sells else executions[-1]["ts"]
        if (start and aware(last_at) < start) or (end and aware(last_at) >= end):
            continue
        info = instruments.get((first["venue"], first["instrument_id"]), {})
        base = info.get("base_asset") or info.get("metadata", {}).get("target_currency_short_name") or first["instrument_id"]
        fees = ZERO
        tds = ZERO
        charges_complete = True
        for fill in executions:
            adjustment = by_fill.get(fill["id"])
            resolution = resolutions.get(fill["id"])
            charges_complete = charges_complete and bool(fill.get("charges_complete") or adjustment or resolution)
            if adjustment:
                fill_fee, fill_tds = statement_totals(fill,adjustment,journals)
                fees += fill_fee
                tds += fill_tds
            else:
                asset = fill.get("fee_asset")
                amount = money(fill.get("fee_amount") or "0")
                if asset == "INR":
                    fees += amount
                elif asset == base:
                    fees += amount * money(fill["price"])
                if resolution:
                    fees += money(resolution["additional_expense_inr"])
                tds += money(resolution["tds_inr"] if resolution else fill.get("tds_amount") or "0")
        fee_delta = sum((money(row["fee_delta_inr"]) for row in adjustments if row["job_id"] == job_id), ZERO)
        extra = sum((money(row["additional_expense_inr"]) for row in resolutions.values() if row["job_id"] == job_id), ZERO)
        pnl = money(position["realised_pnl"]) - fee_delta - extra if position else None
        entry_qty = sum((money(row["quantity"]) for row in buys), ZERO)
        exit_qty = sum((money(row["quantity"]) for row in sells), ZERO)
        entry_value = sum((money(row["quantity"]) * money(row["price"]) for row in buys), ZERO)
        exit_value = sum((money(row["quantity"]) * money(row["price"]) for row in sells), ZERO)
        job = jobs.get(job_id, {})
        row = {"id": job_id, "venue": first["venue"], "instrument_id": first["instrument_id"], "status": "UNRECONCILED" if position is None else "CLOSED" if closed else "OPEN", "entry_at": first["ts"], "exit_at": sells[-1]["ts"] if closed and sells else None, "last_activity_at": last_at, "entry_quantity": str(entry_qty), "exit_quantity": str(exit_qty), "remaining_quantity": position["quantity"] if position else None, "average_entry": str(entry_value / entry_qty), "average_exit": str(exit_value / exit_qty) if exit_qty else None, "gross_pnl": str(pnl + fees) if closed and pnl is not None else None, "fees_inr": str(fees) if charges_complete else None, "fees_inr_known": str(fees), "tds_credit_inr": str(tds), "net_pnl": str(pnl) if closed and charges_complete and pnl is not None else None, "realised_pnl_provisional": str(pnl) if pnl is not None else None, "charges_status": "RECONCILED" if charges_complete else "PROVISIONAL", "exit_reason": job.get("exit_reason") or job.get("reason"), "orders": [order for order in orders if order["job_id"] == job_id], "fills": executions}
        rows.append(row)
    rows.sort(key=lambda row: aware(row["last_activity_at"]), reverse=True)
    closed_rows = [row for row in rows if row["status"] == "CLOSED"]
    final_rows = [row for row in closed_rows if row["net_pnl"] is not None]
    wins = sum(money(row["net_pnl"]) > ZERO for row in final_rows)
    losses = sum(money(row["net_pnl"]) < ZERO for row in final_rows)
    daily = defaultdict(lambda: {"trades": 0, "net_pnl_provisional": ZERO})
    monthly = defaultdict(lambda: {"trades": 0, "net_pnl_provisional": ZERO})
    for row in closed_rows:
        closed_at = aware(row["exit_at"]).astimezone(IST)
        for bucket, key in ((daily, closed_at.date().isoformat()), (monthly, closed_at.strftime("%Y-%m"))):
            bucket[key]["trades"] += 1
            bucket[key]["net_pnl_provisional"] += money(row["realised_pnl_provisional"])
    def summaries(bucket):
        return [{"period": key, "trades": value["trades"], "net_pnl_provisional": str(value["net_pnl_provisional"])} for key, value in sorted(bucket.items(), reverse=True)]
    total = len(rows)
    offset = max(0, int(offset))
    limit = min(500, max(1, int(limit)))
    return {"source": "ACTUAL_BROKER_EXECUTIONS", "as_of": now(), "timezone": "Asia/Kolkata", "total": total, "offset": offset, "limit": limit, "has_more": offset + limit < total, "summary": {"trades_entered": total, "trades_closed": len(closed_rows), "trades_open": sum(row["status"] == "OPEN" for row in rows), "reconciled_closed_trades": len(final_rows), "provisional_closed_trades": len(closed_rows) - len(final_rows), "winning_trades": wins, "losing_trades": losses, "breakeven_trades": len(final_rows) - wins - losses, "win_rate_pct": str((Decimal(wins) * 100 / len(final_rows)).quantize(Decimal("0.01"))) if final_rows else None, "closed_net_pnl_provisional": str(sum((money(row["realised_pnl_provisional"]) for row in closed_rows), ZERO)), "closed_net_pnl_reconciled": str(sum((money(row["net_pnl"]) for row in final_rows), ZERO)), "order_count": sum(len(row["orders"]) for row in rows), "fill_count": sum(len(row["fills"]) for row in rows)}, "daily": summaries(daily), "monthly": summaries(monthly), "items": rows[offset:offset + limit], "notes": ["Only bot-owned recorded broker executions are included; paper orders and unrelated broker history are excluded.", "One trade groups an execution job, including partial fills. Date filters use last activity/closure in Asia/Kolkata.", "P&L uses reconciled position accounting. TDS is a credit, not a trading expense; income tax and hosting costs are separate.", "Execution averages are historical fill prices; corporate actions may change quantities. Charges may remain provisional."]}
