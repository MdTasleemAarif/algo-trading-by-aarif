"""Period reports with distinct paper and actual broker accounting."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

from app.platform.contracts import TradingError, aware, money
from app.platform.store import now


def report(platform, period):
    current = datetime.now(timezone.utc)
    local = current.astimezone(ZoneInfo("Asia/Kolkata"))
    if period == "daily":
        start = local.replace(hour=0, minute=0, second=0, microsecond=0)
    elif period == "rolling24":
        start = current - timedelta(hours=24)
    elif period == "weekly":
        start = current - timedelta(days=7)
    elif period == "monthly":
        start = local.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    else:
        raise TradingError("INVALID_REPORT_PERIOD")
    if platform.mode.value in {"LIVE", "LIVE_CANARY"}:
        store = platform.store
        positions = store.list("live_positions")
        journals = [row for row in store.list("live_ledger") if aware(row["ts"]) >= start]
        adjustments = [row for row in store.list("live_adjustments") if aware(row["ts"]) >= start]
        net = -sum((money(line["amount"]) for row in journals for line in row["lines"] if line["asset"] == "INR" and line["account"] == "realised_pnl"), Decimal("0")) - sum((money(row["fee_delta_inr"]) for row in adjustments), Decimal("0"))
        income = -sum((money(line["amount"]) for row in journals for line in row["lines"] if line["asset"] == "INR" and line["account"] == "corporate_action_income"), Decimal("0"))
        resolved = store.list("charge_resolutions")
        extra = sum((money(row["additional_expense_inr"]) for row in resolved if aware(row["execution_ts"]) >= start), Decimal("0"))
        from app.platform.asset_accounting import tax_report
        end = now()
        taxes = {venue: tax_report(store, venue, start.isoformat(), end) for venue in ("UPSTOX", "COINDCX")}
        return {"period": period, "from": start.isoformat(), "to": end, "mode": platform.mode.value, "source": "ACTUAL_BROKER_EXECUTIONS_AND_STATEMENTS", "realised_pnl_provisional": str(net + income - extra), "corporate_action_income": str(income), "additional_asset_fee_expense": str(extra), "open_positions": [position for position in positions if money(position["quantity"])], "broker_accounts": store.list("live_accounts"), "fill_count": sum(aware(fill["ts"]) >= start for fill in store.list("live_fills")), "charges_final": all(fill.get("charges_complete") or any(row["fill_id"] == fill["id"] for row in store.list("live_adjustments")) or any(row["fill_id"] == fill["id"] for row in resolved) for fill in store.list("live_fills")), "income_tax": {"status": "REVIEWED_RULE_SCENARIOS", "venues": taxes, "not_a_filed_tax_return": True}, "data_limits": ["Broker account cash may include unrelated funds; it is not the bot's profit", "Final tax and unsettled/unknown charges are not inferred"]}
    snapshot = platform.snapshot()
    fills = [row for row in platform.store.list("fills") if aware(row["ts"]) >= start]
    trades = [row for row in platform.store.list("trades") if aware(row["ts"]) >= start]
    records = [row for row in platform.store.list("equity_history") if aware(row["ts"]) <= start]
    def sum_field(field):
        return sum((money(fill[field]) for fill in fills), Decimal("0"))
    income_tax = {"status": "NOT_CONFIGURED", "estimate": None, "reason": "Account-specific reviewed tax treatment is required"}
    return {"period": period, "from": start.isoformat(), "to": now(), "mode": snapshot["mode"], "starting_equity": records[-1]["equity"] if records else None, "ending_equity": snapshot["equity"], "available_cash": snapshot["available_cash"], "trading_pnl_components_before_income_tax": str(sum_field("pnl_component")), "fees": str(sum_field("fee")), "tds_withheld": str(sum_field("tds")), "tds_credit_balance": snapshot["tds_credit"], "fill_count": len(fills), "trade_closures": len(trades), "winning_closures": sum(money(trade["net_pnl"]) > 0 for trade in trades), "losing_closures": sum(money(trade["net_pnl"]) < 0 for trade in trades), "open_positions": snapshot["positions"], "controls": snapshot["controls"], "income_tax": income_tax, "operating_costs": snapshot["operating_costs"], "data_limits": ["Starting equity is unknown when no snapshot covers the start", "Paper results and tax assumptions are not actual account income"]}


def maintenance(platform):
    current = datetime.now(timezone.utc)
    snapshot = platform.snapshot()
    changed = 0
    with platform.store.transaction() as tx:
        key = current.strftime("%Y-%m-%dT%H:%M")
        if not tx.get("equity_history", key):
            tx.put("equity_history", key, {"ts": now(), "equity": snapshot["equity"], "cash": snapshot["available_cash"], "mode": snapshot["mode"]})
        for order in tx.all("orders"):
            if order["side"] == "BUY" and order["status"] in {"ACKNOWLEDGED", "PARTIALLY_FILLED"} and order.get("expires_at") and aware(order["expires_at"]) <= current:
                order.update(status="EXPIRED", reserved_cash="0")
                tx.put("orders", order["id"], order)
                tx.event("maintenance", "PAPER_ENTRY_EXPIRED", {"order_id": order["id"]})
                changed += 1
        for account in snapshot["accounts"]:
            if account["stale_inventory_mark"]:
                alert_key = f"{account['venue']}:STALE_INVENTORY"
                if not tx.get("alerts", alert_key, {}).get("active"):
                    record = {"id": alert_key, "venue": account["venue"], "active": True, "severity": "CRITICAL", "reason": "STALE_INVENTORY_MARK", "ts": now(), "delivery": "DASHBOARD_AND_SERVER_AUDIT"}
                    tx.put("alerts", alert_key, record)
                    tx.event("maintenance", "CRITICAL_ALERT", record)
        for old in tx.all("equity_history"):
            if aware(old["ts"]) < current - timedelta(days=90):
                tx.delete("equity_history", aware(old["ts"]).strftime("%Y-%m-%dT%H:%M"))
    return {"expired_entries": changed, "snapshot_at": now()}
