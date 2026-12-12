from __future__ import annotations

import hashlib
import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from app.platform.contracts import ACTIVE_ORDERS, DEFAULT_COSTS, DEFAULT_POLICY, LIVE_EVIDENCE, Mode, TradingError, aware, floor_step, money
from app.platform.store import Store, Transaction, canonical, now

ZERO = Decimal("0")
HUNDRED = Decimal("100")


class TradingPlatform:
    """Durable single-transaction paper execution, accounting and risk domain.

    Live account state is never populated from these virtual accounts. The
    broker outbox module has its own activation and venue reconciliation gates.
    """

    def __init__(self, store: Store, mode: str = "PAPER") -> None:
        self.store = store
        self.mode = Mode(mode.upper())
        with store.transaction() as tx:
            if not tx.get("meta", "initialised"):
                tx.put("meta", "initialised", {"version": 3, "created_at": now()})
                tx.put("configuration", "risk", DEFAULT_POLICY)
                for venue in ("UPSTOX", "COINDCX"):
                    tx.put("accounts", venue, {"venue": venue, "mode": "PAPER", "initial_capital": "1000", "cash": "1000", "tds_credit": "0", "peak_equity": "1000"})
                    tx.put("costs", venue, DEFAULT_COSTS[venue])
                    self._journal(tx, venue, "OPENING", [("CASH", "1000"), ("CONTRIBUTED_CAPITAL", "-1000")])
                for scope in ("GLOBAL", "UPSTOX", "COINDCX"):
                    tx.put("controls", scope, {"scope": scope, "state": "ACTIVE", "reason": "Paper trading initial state", "latched": False})
                tx.event("system", "PLATFORM_INITIALISED", {"mode": "PAPER", "total_virtual_capital": "2000"})
            # Startup does not reset controls, positions, reservations or approvals.
            policy = tx.get("configuration", "risk")
            added = {key:value for key,value in DEFAULT_POLICY.items() if key not in policy}
            if added:
                tx.put("configuration", "risk", {**policy, **added})
                tx.event("system", "RISK_POLICY_DEFAULTS_EXTENDED", {"fields":sorted(added)})

    @staticmethod
    def _journal(tx: Transaction, venue: str, reference: str, postings: list[tuple[str, str]]) -> None:
        amounts = [money(v) for _, v in postings]
        if sum(amounts, ZERO) != 0:
            raise TradingError("UNBALANCED_JOURNAL")
        key = hashlib.sha256(f"{venue}:{reference}".encode()).hexdigest()
        existing = tx.get("ledger", key)
        record = {"id": key, "venue": venue, "reference": reference, "ts": now(), "postings": [{"account": a, "amount": str(v)} for (a, _), v in zip(postings, amounts)]}
        if existing:
            if existing["postings"] != record["postings"]:
                raise TradingError("JOURNAL_ID_CONFLICT")
            return
        tx.put("ledger", key, record)

    def configure_paper_capital(self, allocations: dict[str, str], actor: str) -> None:
        if self.mode != Mode.PAPER:
            raise TradingError("PAPER_MODE_REQUIRED")
        if set(allocations) != {"UPSTOX", "COINDCX"}:
            raise TradingError("BOTH_ALLOCATIONS_REQUIRED")
        amounts = {v: money(a) for v, a in allocations.items()}
        if any(a < 0 for a in amounts.values()) or sum(amounts.values()) > 2000:
            raise TradingError("TOTAL_CAPITAL_EXCEEDS_2000")
        with self.store.transaction() as tx:
            if tx.all("fills") or tx.all("orders"):
                raise TradingError("CAPITAL_ALREADY_IN_USE", "Create a separate paper database to start another experiment")
            for venue, value in amounts.items():
                account = tx.get("accounts", venue)
                delta = value - money(account["cash"])
                account.update(initial_capital=str(value), cash=str(value), peak_equity=str(value))
                tx.put("accounts", venue, account)
                self._journal(tx, venue, "REALLOCATE", [("CASH", str(delta)), ("CONTRIBUTED_CAPITAL", str(-delta))])
            tx.event(actor, "PAPER_CAPITAL_ALLOCATED", {k: str(v) for k, v in amounts.items()})

    def add_instrument(self, record: dict, actor: str = "owner") -> dict:
        venue = record.get("venue")
        if venue not in {"UPSTOX", "COINDCX"}:
            raise TradingError("INVALID_VENUE")
        instrument = str(record["instrument_id"])
        if not 1 <= len(instrument) <= 150:
            raise TradingError("INVALID_INSTRUMENT")
        for k in ("tick_size", "qty_step", "min_qty", "min_notional"):
            money(record[k], positive=True)
        if venue == "UPSTOX" and money(record["qty_step"]) < 1:
            raise TradingError("EQUITY_INTEGER_QUANTITY_REQUIRED")
        item = {**record, "updated_at": now(), "version": hashlib.sha256(canonical(record).encode()).hexdigest()[:16]}
        with self.store.transaction() as tx:
            tx.put("instruments", f"{venue}:{instrument}", item)
            tx.event(actor, "INSTRUMENT_UPDATED", {"venue": venue, "instrument_id": instrument, "version": item["version"]})
        return item

    @staticmethod
    def _positions(tx: Transaction, venue: str | None = None) -> list[dict]:
        return [p for p in tx.all("positions") if money(p["quantity"]) > 0 and (venue is None or p["venue"] == venue)]

    def _account(self, tx: Transaction, venue: str) -> dict:
        base = tx.get("accounts", venue)
        if not base:
            raise TradingError("ACCOUNT_NOT_CONFIGURED")
        policy = tx.get("configuration", "risk")
        positions = self._positions(tx, venue)
        inventory, unrealised = ZERO, ZERO
        stale = False
        for p in positions:
            quote = tx.get("quotes", f'{venue}:{p["instrument_id"]}')
            price = money(quote["bid"]) if quote else money(p["average_entry"])
            if not quote or (datetime.now(timezone.utc) - aware(quote["received_at"])).total_seconds() > policy["max_quote_age_seconds"]:
                stale = True
            inventory += price * money(p["quantity"])
            unrealised += (price - money(p["average_entry"])) * money(p["quantity"])
        reserved = sum((money(o["reserved_cash"]) for o in tx.all("orders") if o["venue"] == venue and o["status"] in ACTIVE_ORDERS), ZERO)
        equity = money(base["cash"]) + inventory + money(base["tds_credit"])
        components = [f for f in tx.all("fills") if f["venue"] == venue]
        current = datetime.now(timezone.utc)
        session_start = current.astimezone(__import__("zoneinfo").ZoneInfo("Asia/Kolkata")).replace(hour=0, minute=0, second=0, microsecond=0)
        def pnl(since):
            return sum((money(f["pnl_component"]) for f in components if aware(f["ts"]) >= since), ZERO) + unrealised
        grouped = {}
        for trade in tx.all("trades"):
            if trade["venue"] != venue:
                continue
            position = tx.get("positions", trade["position_id"])
            if position and money(position["quantity"]) > 0:
                continue
            group = grouped.setdefault(trade["position_id"], {"net_pnl": ZERO, "ts": trade["ts"]})
            group["net_pnl"] += money(trade["net_pnl"])
            group["ts"] = max(group["ts"], trade["ts"])
        closed = sorted(grouped.values(), key=lambda t: t["ts"], reverse=True)
        consecutive = 0
        for t in closed:
            if money(t["net_pnl"]) >= 0:
                break
            consecutive += 1
        peak = max(money(base["peak_equity"]), equity)
        return {**base, "equity": str(equity), "available_cash": str(max(ZERO, money(base["cash"]) - reserved)), "reserved_cash": str(reserved), "inventory_value": str(inventory), "unrealised_pnl": str(unrealised), "daily_pnl": str(pnl(session_start)), "rolling_24h_pnl": str(pnl(current - timedelta(hours=24))), "weekly_pnl": str(pnl(current - timedelta(days=7))), "monthly_pnl":str(pnl(session_start.replace(day=1))), "peak_equity": str(peak), "consecutive_losses": consecutive, "stale_inventory_mark": stale}

    def _risk_lock(self, tx: Transaction) -> str | None:
        policy = tx.get("configuration", "risk")
        accounts = [self._account(tx, v) for v in ("UPSTOX", "COINDCX")]
        checks = [(a["venue"], [a]) for a in accounts] + [("GLOBAL", accounts)]
        first_reason = None
        for scope, group in checks:
            baseline = sum((money(a["initial_capital"]) for a in group), ZERO)
            if baseline <= 0:
                continue
            reason = None
            for metric, limit in (("daily_pnl", "daily_loss_pct"), ("rolling_24h_pnl", "rolling_24h_loss_pct"), ("weekly_pnl", "weekly_loss_pct"), ("monthly_pnl", "monthly_loss_pct")):
                if sum((money(a[metric]) for a in group), ZERO) <= -baseline * money(policy[limit]) / HUNDRED:
                    reason = metric.upper() + "_LOCK"
            peak = sum((money(a["peak_equity"]) for a in group), ZERO)
            equity = sum((money(a["equity"]) for a in group), ZERO)
            if peak > 0 and peak - equity >= peak * money(policy["drawdown_pct"]) / HUNDRED:
                reason = "DRAWDOWN_LOCK"
            if any(a["consecutive_losses"] >= policy["max_consecutive_losses"] for a in group):
                reason = "CONSECUTIVE_LOSS_LOCK"
            if reason:
                current = tx.get("controls", scope)
                if not current["latched"]:
                    tx.put("controls", scope, {"scope": scope, "state": "RISK_LOCKED", "latched": True, "reason": reason, "ts": now()})
                    tx.event("risk-guardian", "RISK_LOCKED", {"scope": scope, "reason": reason})
                first_reason = first_reason or reason
        return first_reason

    def set_control(self, scope: str, action: str, reason: str, actor: str) -> dict:
        if scope not in {"GLOBAL", "UPSTOX", "COINDCX"} or action not in {"pause", "resume", "kill", "rearm"}:
            raise TradingError("INVALID_CONTROL")
        if not reason.strip():
            raise TradingError("REASON_REQUIRED")
        with self.store.transaction() as tx:
            current = tx.get("controls", scope)
            if current["latched"] and action == "resume":
                raise TradingError("EXPLICIT_REARM_REQUIRED")
            if action == "rearm" and self.mode not in {Mode.PAPER, Mode.SHADOW}:
                raise TradingError("LIVE_REARM_REQUIRES_ACCOUNT_REVIEW")
            state = {"pause": "PAUSED", "resume": "ACTIVE", "kill": "KILLED", "rearm": "ACTIVE"}[action]
            value = {"scope": scope, "state": state, "reason": reason[:500], "latched": action == "kill", "ts": now()}
            tx.put("controls", scope, value)
            if action in {"pause", "kill"}:
                for order in tx.all("orders"):
                    if order["side"] == "BUY" and order["status"] in {"PLANNED", "ACKNOWLEDGED", "PARTIALLY_FILLED"} and (scope == "GLOBAL" or order["venue"] == scope):
                        order.update(status="CANCELLED", reserved_cash="0")
                        tx.put("orders", order["id"], order)
                        tx.event(actor, "PAPER_ENTRY_CANCELLED", {"order_id": order["id"]})
            tx.event(actor, "CONTROL_CHANGED", value)
            return value

    def update_policy(self, changes: dict, actor: str) -> dict:
        allowed = set(DEFAULT_POLICY) - {"version", "auto_model_promotion", "leverage", "martingale", "profit_target", "hard_max_risk_per_trade_pct"}
        if not set(changes) <= allowed:
            raise TradingError("UNSUPPORTED_POLICY_FIELD")
        with self.store.transaction() as tx:
            if self._positions(tx) or any(o["status"] in ACTIVE_ORDERS for o in tx.all("orders")):
                raise TradingError("POLICY_CHANGE_REQUIRES_FLAT_ACCOUNT")
            if any(money(p["quantity"]) for p in tx.all("live_positions")) or any(j["state"] not in {"CLOSED","ABORTED"} for j in tx.all("live_jobs")):
                raise TradingError("POLICY_CHANGE_REQUIRES_FLAT_LIVE_ACCOUNT")
            policy = tx.get("configuration", "risk")
            for key, value in changes.items():
                if isinstance(DEFAULT_POLICY[key], int):
                    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 100000:
                        raise TradingError("INVALID_POLICY_VALUE")
                    policy[key] = value
                else:
                    policy[key] = str(money(value, positive=True))
            for key in ("risk_per_trade_pct", "daily_loss_pct", "rolling_24h_loss_pct", "weekly_loss_pct", "monthly_loss_pct", "drawdown_pct", "max_allocation_pct", "max_positions_venue", "max_positions_total", "max_consecutive_losses", "max_trades_per_day"):
                ceiling = "hard_max_risk_per_trade_pct" if key == "risk_per_trade_pct" else key
                if money(policy[key]) > money(DEFAULT_POLICY[ceiling]):
                    raise TradingError("HARD_ENVELOPE_EXCEEDED", key)
            if not Decimal("0.60") <= money(policy["signal_probability_threshold"]) < 1 or money(policy["min_edge_pct"]) < Decimal("0.15") or not 50 <= money(policy["minimum_cash_reserve_pct"]) < 100 or money(policy["minimum_price_reward_risk"]) < Decimal("1.5"):
                raise TradingError("HARD_ENVELOPE_EXCEEDED", "Signal and reserve floors cannot be weakened")
            if changes:
                for model in tx.all("models"):
                    if model.get("status") == "APPROVED_CHAMPION":
                        model.update(status="REVALIDATION_REQUIRED", live_eligible=False)
                        tx.put("models",model["id"],model)
            policy["version"] += 1
            tx.put("configuration", "risk", policy)
            tx.put("policy_history", str(policy["version"]), {**policy, "actor": actor, "ts": now()})
            tx.event(actor, "POLICY_UPDATED", policy)
            return policy

    def set_costs(self, venue: str, record: dict, actor: str) -> dict:
        if venue not in DEFAULT_COSTS:
            raise TradingError("INVALID_VENUE")
        item = {"version": str(uuid4()), "verified": False, "ts": now()}
        for key in ("fee_bps", "fixed_fee", "tds_pct"):
            value = money(record[key])
            if value < 0 or value > (1000 if key == "fee_bps" else 100):
                raise TradingError("INVALID_COST")
            item[key] = str(value)
        with self.store.transaction() as tx:
            if self._positions(tx, venue) or any(o["venue"] == venue and o["status"] in ACTIVE_ORDERS for o in tx.all("orders")):
                raise TradingError("COST_CHANGE_REQUIRES_FLAT_ACCOUNT")
            if any(p["venue"]==venue and money(p["quantity"]) for p in tx.all("live_positions")) or any(j["venue"]==venue and j["state"] not in {"CLOSED","ABORTED"} for j in tx.all("live_jobs")):
                raise TradingError("COST_CHANGE_REQUIRES_FLAT_LIVE_ACCOUNT")
            tx.put("costs", venue, item)
            tx.event(actor, "PAPER_COST_ASSUMPTIONS_UPDATED", {"venue": venue, **item})
        return item

    def _reject(self, tx: Transaction, request: dict, code: str, actor: str) -> dict:
        value = {"id": str(uuid4()), "ts": now(), "decision": "NO_TRADE", "reason": code, "venue": request.get("venue"), "instrument_id": request.get("instrument_id"), "mode": self.mode.value}
        tx.put("decisions", value["id"], value)
        tx.event(actor, "ENTRY_REJECTED", value)
        return value

    def request_entry(self, request: dict, actor: str = "strategy", guard=None) -> dict:
        if self.mode not in {Mode.PAPER, Mode.REPLAY}:
            raise TradingError("PAPER_EXECUTION_ONLY", "Live orders require the separate verified broker outbox")
        venue, instrument = request["venue"], request["instrument_id"]
        with self.store.transaction() as tx:
            tx.prefetch(("configuration","accounts","positions","orders","fills","trades","quotes","costs","instruments","controls","market_sessions","models"))
            from app.platform.execution_mode import mode_allowed
            if not mode_allowed(tx, live=False):
                raise TradingError("PAPER_EXECUTION_ONLY")
            dedup = request["request_id"]
            previous = tx.get("requests", dedup)
            fingerprint = hashlib.sha256(canonical(request).encode()).hexdigest()
            if previous:
                if previous["fingerprint"] != fingerprint:
                    raise TradingError("REQUEST_ID_CONFLICT")
                return tx.get("orders", previous["order_id"])
            if not self._paper_model_current(tx, request):
                return self._reject(tx, request, "PAPER_MODEL_OR_AUTOMATION_NOT_CURRENT", actor)
            if guard is not None:
                guard(tx)
            self._risk_lock(tx)
            for scope in ("GLOBAL", venue):
                control = tx.get("controls", scope)
                if not control or control["state"] != "ACTIVE":
                    return self._reject(tx, request, "RISK_OR_CONTROL_LOCK", actor)
            info = tx.get("instruments", f"{venue}:{instrument}")
            quote = tx.get("quotes", f"{venue}:{instrument}")
            if not info or not info.get("active", True):
                return self._reject(tx, request, "INSTRUMENT_NOT_ELIGIBLE", actor)
            policy = tx.get("configuration", "risk")
            day = datetime.now(timezone.utc).astimezone(__import__("zoneinfo").ZoneInfo("Asia/Kolkata")).date()
            entries_today = [o for o in tx.all("orders") if o["side"] == "BUY" and (money(o.get("filled_quantity","0")) > 0 or o["status"] in ACTIVE_ORDERS) and aware(o["ts"]).astimezone(__import__("zoneinfo").ZoneInfo("Asia/Kolkata")).date() == day]
            if len(entries_today) >= policy.get("max_trades_per_day", 10):
                return self._reject(tx, request, "MAX_DAILY_TRADES", actor)
            if not quote or (datetime.now(timezone.utc) - aware(quote["received_at"])).total_seconds() > policy["max_quote_age_seconds"]:
                return self._reject(tx, request, "STALE_FEED", actor)
            if venue == "UPSTOX" and quote["source"] != "SYNTHETIC_REPLAY":
                session = tx.get("market_sessions", datetime.now(timezone.utc).astimezone(__import__("zoneinfo").ZoneInfo("Asia/Kolkata")).date().isoformat())
                instant = datetime.now(timezone.utc)
                if not session or not aware(session["entry_start"]) <= instant < aware(session["entry_end"]):
                    return self._reject(tx, request, "VENUE_ENTRY_CLOSED_OR_UNVERIFIED", actor)
            spread = (money(quote["ask"]) / money(quote["bid"]) - 1) * HUNDRED
            if spread > money(policy["max_spread_pct"]):
                return self._reject(tx, request, "SPREAD_TOO_WIDE", actor)
            existing = self._positions(tx)
            orders = tx.all("orders")
            pending = [o for o in orders if o["side"] == "BUY" and o["status"] in ACTIVE_ORDERS]
            active_keys = {(p["venue"], p["instrument_id"]) for p in existing} | {(o["venue"], o["instrument_id"]) for o in pending}
            if (venue, instrument) in active_keys:
                return self._reject(tx, request, "NO_AVERAGING_OR_DUPLICATE_ENTRY", actor)
            from app.platform.portfolio import paper_limits
            limits=paper_limits(tx,policy)
            if len(active_keys) >= limits["max_positions_total"] or sum(1 for v, _ in active_keys if v == venue) >= limits["max_positions_venue"]:
                return self._reject(tx, request, "MAX_POSITIONS", actor)
            account = self._account(tx, venue)
            if account["stale_inventory_mark"]:
                return self._reject(tx, request, "STALE_INVENTORY_MARK", actor)
            price, stop, target = (money(request[k], positive=True) for k in ("limit_price", "stop_price", "target_price"))
            tick = money(info["tick_size"])
            if any(v != floor_step(v, tick) for v in (price, stop, target)) or not stop < price < target:
                return self._reject(tx, request, "INVALID_PRICE_OR_STOP", actor)
            if (target-price)/(price-stop) < money(policy.get("minimum_price_reward_risk","1.5")):
                return self._reject(tx, request, "INSUFFICIENT_PRICE_REWARD_RISK", actor)
            if abs(price / money(quote["ask"]) - 1) > Decimal("0.02"):
                return self._reject(tx, request, "ENTRY_PRICE_TOO_FAR_FROM_QUOTE", actor)
            costs = tx.get("costs", venue)
            rate, fixed = money(costs["fee_bps"]) / 10000, money(costs["fixed_fee"])
            slip = money(policy["slippage_bps"]) / 10000
            budget = min(money(account["equity"]), money(account["initial_capital"])) * money(policy["risk_per_trade_pct"]) / HUNDRED
            pending_risk = sum((money(o.get("planned_risk", "0")) for o in pending if o["venue"] == venue), ZERO)
            if tx.get("configuration","paper_portfolio",{}).get("enabled"):
                # Correlated assets share one stop-risk budget; no diversification credit.
                def committed_risk(selected):
                    total=ZERO
                    for pos in existing:
                        if selected is not None and pos["venue"]!=selected:continue
                        schedule=pos["cost_schedule"]
                        entry,stop,qty=money(pos["average_entry"]),money(pos["stop_price"]),money(pos["quantity"])
                        total+=qty*(max(ZERO,entry-stop)+stop*(money(schedule["fee_bps"])/10000+slip))+money(pos["entry_fees_remaining"])+money(schedule["fixed_fee"])
                    for order in pending:
                        if selected is not None and order["venue"]!=selected:continue
                        remaining=money(order["quantity"])-money(order.get("filled_quantity","0"))
                        total+=money(order.get("planned_risk","0"))*remaining/money(order["quantity"])
                    return total
                venue_cap=money(account["initial_capital"])*money(limits["maximum_open_risk_pct"])/HUNDRED
                global_cap=sum((money(a["initial_capital"]) for a in tx.all("accounts")),ZERO)*money(limits["maximum_open_risk_pct"])/HUNDRED
                budget=max(ZERO,min(budget,venue_cap-committed_risk(venue),global_cap-committed_risk(None))-fixed*2)
            else:
                budget = max(ZERO, budget - pending_risk - fixed * 2)
            unit_risk = price - stop + (price + stop) * rate + stop * slip
            reserve_cash = money(account["initial_capital"]) * money(policy.get("minimum_cash_reserve_pct","50")) / HUNDRED
            cap = min(max(ZERO, money(account["available_cash"])-reserve_cash), money(account["initial_capital"]) * money(policy["max_allocation_pct"]) / HUNDRED)
            if (target-price)-(price+target)*rate <= 0:
                return self._reject(tx, request, "EXPECTED_REWARD_BELOW_COSTS", actor)
            qty = floor_step(min(money(request["quantity"], positive=True), budget / unit_risk, max(ZERO, cap - fixed) / (price * (1 + rate))), money(info["qty_step"]))
            if qty < money(info["min_qty"]) or qty * price < money(info["min_notional"]):
                return self._reject(tx, request, "CAPITAL_TOO_SMALL_FOR_POLICY", actor)
            reserve = qty * price * (1 + rate) + fixed
            order = {"id": str(uuid4()), "request_id": dedup, "venue": venue, "instrument_id": instrument, "mode": "PAPER", "side": "BUY", "status": "ACKNOWLEDGED", "quantity": str(qty), "filled_quantity": "0", "limit_price": str(price), "stop_price": str(stop), "target_price": str(target), "reserved_cash": str(reserve), "planned_risk": str(qty * unit_risk + fixed * 2), "ts": now(), "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat(), "policy_version": policy["version"], "cost_schedule": costs, "metadata_version": info["version"], "strategy_version": request.get("strategy_version", "manual-paper-test"), "model_version": request.get("model_version", "none"), "after_quote": quote["event_id"], "protection": "PAPER_SYNTHETIC_ONLY"}
            model=tx.get("models",order["model_version"],{}) if order["model_version"]!="none" else {}
            if model.get("artifact",{}).get("feature_pipeline")=="technical-context-2":
                from app.platform.research import TIMEFRAMES
                seconds=model["artifact"]["context_parameters"]["maximum_holding_bars"]*TIMEFRAMES[model["timeframe"]]
                order["maximum_holding_seconds"]=min(seconds,float(policy["max_holding_hours"])*3600)
            from app.platform.execution_learning import context
            order["execution_context"]=context(quote,qty)
            tx.put("orders", order["id"], order)
            tx.put("requests", dedup, {"order_id": order["id"], "fingerprint": fingerprint})
            tx.put("decisions", order["id"], {"id": order["id"], "ts": now(), "venue": venue, "instrument_id": instrument, "decision": "PAPER_ORDER_APPROVED", "reason": "RISK_APPROVED", "planned_risk": order["planned_risk"], "mode": "PAPER"})
            tx.event(actor, "PAPER_ORDER_APPROVED", order)
            return order

    @staticmethod
    def _paper_model_current(tx, order):
        model_id = order.get("model_version")
        if model_id in {None, "none"}:
            return True  # Explicit manual paper orders use the same deterministic risk checks.
        model = tx.get("models", model_id, {})
        config = tx.get("configuration", "automation", {})
        contextual=model.get("artifact",{}).get("feature_pipeline")=="technical-context-2"
        if tx.get("configuration","contextual",{}).get("enabled") and not contextual:
            return False
        if contextual:
            report=tx.get("backtests",model.get("validation_report_id",""),{})
            if not report.get("validation",{}).get("passed") or not model.get("metrics",{}).get("validation",{}).get("passed") or report.get("model_id")!=model_id or report.get("context_parameter_hash")!=model["artifact"].get("context_parameter_hash") or report.get("policy_version")!=tx.get("configuration","risk")["version"] or report.get("cost_schedule")!=tx.get("costs",order["venue"]):return False
        return (model.get("status") == "PAPER_CHAMPION" and not model.get("live_eligible")
                and model.get("venue") == order["venue"] and model.get("instrument_id") == order["instrument_id"]
                and bool(config.get("enabled")) and any(i["venue"] == order["venue"] and i["instrument_id"] == order["instrument_id"]
                    and i.get("timeframe", "15m") == model.get("timeframe") for i in config.get("watchlist", [])))

    def cancel_order(self, order_id: str, actor: str) -> dict:
        with self.store.transaction() as tx:
            order = tx.get("orders", order_id)
            if not order:
                raise TradingError("ORDER_NOT_FOUND")
            if order["status"] in {"UNKNOWN", "SUBMITTING", "RECONCILIATION_REQUIRED"}:
                raise TradingError("RECONCILIATION_REQUIRED")
            if order["status"] in ACTIVE_ORDERS:
                order.update(status="CANCELLED", reserved_cash="0")
                tx.put("orders", order_id, order)
                tx.event(actor, "PAPER_ORDER_CANCELLED", {"id": order_id})
            return order

    def _exit(self, tx: Transaction, position: dict, reason: str, quote: dict) -> dict:
        for order in tx.all("orders"):
            if order.get("position_id") == position["id"] and order["side"] == "SELL" and order["status"] in ACTIVE_ORDERS:
                return order
        info = tx.get("instruments", f'{position["venue"]}:{position["instrument_id"]}')
        policy = tx.get("configuration", "risk")
        price = floor_step(money(quote["bid"]) * (1 - money(policy["slippage_bps"]) / 10000), money(info["tick_size"]))
        order = {"id": str(uuid4()), "venue": position["venue"], "instrument_id": position["instrument_id"], "position_id": position["id"], "mode": "PAPER", "side": "SELL", "status": "ACKNOWLEDGED", "quantity": position["quantity"], "filled_quantity": "0", "limit_price": str(price), "reserved_cash": "0", "ts": now(), "cost_schedule": position["cost_schedule"], "reason": reason, "after_quote": quote["event_id"]}
        tx.put("orders", order["id"], order)
        tx.event("position-engine", "PAPER_EXIT_PLANNED", {"id": order["id"], "reason": reason})
        return order

    def close_position(self, position_id: str, actor: str) -> dict:
        with self.store.transaction() as tx:
            pos = tx.get("positions", position_id)
            if not pos or money(pos["quantity"]) <= 0:
                raise TradingError("POSITION_NOT_OPEN")
            quote = tx.get("quotes", f'{pos["venue"]}:{pos["instrument_id"]}')
            policy = tx.get("configuration", "risk")
            if not quote or (datetime.now(timezone.utc) - aware(quote["received_at"])).total_seconds() > policy["max_quote_age_seconds"]:
                raise TradingError("STALE_FEED")
            for entry in tx.all("orders"):
                if entry.get("id") == pos["entry_order_id"] and entry["status"] in ACTIVE_ORDERS:
                    entry.update(status="CANCELLED", reserved_cash="0")
                    tx.put("orders", entry["id"], entry)
            result = self._exit(tx, pos, "OWNER_REDUCE_EXPOSURE", quote)
            tx.event(actor, "OWNER_EXIT_REQUESTED", {"position_id": position_id})
            return result

    def _fill(self, tx: Transaction, order: dict, quantity: Decimal, price: Decimal, quote: dict) -> None:
        key = hashlib.sha256(f'{order["id"]}:{quote["event_id"]}'.encode()).hexdigest()
        if tx.get("fills", key):
            return
        account = tx.get("accounts", order["venue"])
        costs = order["cost_schedule"]
        fee = quantity * price * money(costs["fee_bps"]) / 10000
        if money(order["filled_quantity"]) == 0:
            fee += money(costs["fixed_fee"])
        notional = price * quantity
        tds, gross = ZERO, ZERO
        if order["side"] == "BUY":
            if money(account["cash"]) < notional + fee:
                raise TradingError("INSUFFICIENT_CASH_AT_FILL")
            account["cash"] = str(money(account["cash"]) - notional - fee)
            position_id = order["id"]
            pos = tx.get("positions", position_id, {"id": position_id, "venue": order["venue"], "instrument_id": order["instrument_id"], "quantity": "0", "average_entry": "0", "entry_fees_remaining": "0", "entry_order_id": order["id"], "stop_price": order["stop_price"], "target_price": order["target_price"], "opened_at": now(), "strategy_version": order["strategy_version"], "model_version": order["model_version"], "cost_schedule": costs, "protection": "PAPER_SYNTHETIC_ONLY"})
            if order.get("maximum_holding_seconds") is not None:pos["maximum_holding_seconds"]=order["maximum_holding_seconds"]
            old_qty = money(pos["quantity"])
            pos["average_entry"] = str((money(pos["average_entry"]) * old_qty + notional) / (old_qty + quantity))
            pos["quantity"] = str(old_qty + quantity)
            pos["entry_fees_remaining"] = str(money(pos["entry_fees_remaining"]) + fee)
            tx.put("positions", position_id, pos)
            self._journal(tx, order["venue"], key, [("INVENTORY", str(notional)), ("FEE_EXPENSE", str(fee)), ("CASH", str(-notional - fee))])
            pnl_component = -fee
        else:
            pos = tx.get("positions", order["position_id"])
            if not pos or quantity > money(pos["quantity"]):
                raise TradingError("OVERSELL_PREVENTED")
            base_cost = money(pos["average_entry"]) * quantity
            entry_fee = money(pos["entry_fees_remaining"]) * quantity / money(pos["quantity"])
            gross = notional - base_cost
            tds = notional * money(costs["tds_pct"]) / HUNDRED
            account["cash"] = str(money(account["cash"]) + notional - fee - tds)
            account["tds_credit"] = str(money(account["tds_credit"]) + tds)
            pos["quantity"] = str(money(pos["quantity"]) - quantity)
            pos["entry_fees_remaining"] = str(money(pos["entry_fees_remaining"]) - entry_fee)
            tx.put("positions", pos["id"], pos)
            trade = {"id": key, "position_id": pos["id"], "venue": order["venue"], "instrument_id": order["instrument_id"], "quantity": str(quantity), "entry_price": pos["average_entry"], "exit_price": str(price), "gross_pnl": str(gross), "fees": str(fee + entry_fee), "net_pnl": str(gross - fee - entry_fee), "tds": str(tds), "ts": now(), "reason": order["reason"], "mode": "PAPER"}
            tx.put("trades", key, trade)
            self._journal(tx, order["venue"], key, [("CASH", str(notional - fee - tds)), ("TDS_CREDIT", str(tds)), ("FEE_EXPENSE", str(fee)), ("INVENTORY", str(-base_cost)), ("REALISED_PNL", str(-gross))])
            pnl_component = gross - fee
        tx.put("accounts", order["venue"], account)
        filled = money(order["filled_quantity"]) + quantity
        order["filled_quantity"] = str(filled)
        order["status"] = "FILLED" if filled == money(order["quantity"]) else "PARTIALLY_FILLED"
        remaining = money(order["quantity"]) - filled
        order["reserved_cash"] = str(remaining * money(order["limit_price"]) * (1 + money(costs["fee_bps"]) / 10000)) if order["side"] == "BUY" else "0"
        tx.put("orders", order["id"], order)
        fill = {"id": key, "order_id": order["id"], "venue": order["venue"], "instrument_id": order["instrument_id"], "side": order["side"], "quantity": str(quantity), "price": str(price), "fee": str(fee), "tds": str(tds), "pnl_component": str(pnl_component), "ts": now(), "quote_ts": quote["ts"], "source": quote["source"], "mode": "PAPER"}
        tx.put("fills", key, fill)
        tx.event("paper-execution", "FILL_CONFIRMED", fill)

    def ingest_quote(self, record: dict, source: str = "SYNTHETIC_REPLAY") -> dict:
        venue, instrument = record["venue"], record["instrument_id"]
        ts = aware(record["ts"])
        received = datetime.now(timezone.utc)
        if ts > received + timedelta(seconds=2):
            raise TradingError("FUTURE_QUOTE")
        if (received - ts).total_seconds() > 60:
            raise TradingError("STALE_QUOTE")
        bid, ask, volume = money(record["bid"], True), money(record["ask"], True), money(record.get("available_quantity", "0"))
        if ask < bid or volume < 0:
            raise TradingError("INVALID_BOOK")
        key = f"{venue}:{instrument}"
        quote = {"venue": venue, "instrument_id": instrument, "bid": str(bid), "ask": str(ask), "available_quantity": str(volume), "ts": ts.isoformat(), "received_at": received.isoformat(), "event_id": record["event_id"], "source": source}
        with self.store.transaction() as tx:
            tx.prefetch(("configuration","accounts","positions","orders","fills","trades","quotes","costs","instruments","controls","quote_events","market_sessions","models"))
            if tx.get("quote_events", f'{key}:{record["event_id"]}'):
                return {"duplicate": True, "fills": 0}
            previous = tx.get("quotes", key)
            if previous and aware(previous["ts"]) > ts:
                raise TradingError("OUT_OF_ORDER_QUOTE")
            info = tx.get("instruments", key)
            if not info:
                raise TradingError("INSTRUMENT_NOT_ELIGIBLE")
            tx.put("quotes", key, quote)
            tx.put("quote_events", f'{key}:{record["event_id"]}', {"key": key, "event_id": record["event_id"], "ts": quote["ts"]})
            # Retain bounded dedup evidence; old quotes are rejected by age anyway.
            for old in tx.all("quote_events"):
                if aware(old["ts"]) < received - timedelta(minutes=5):
                    tx.delete("quote_events", f'{old["key"]}:{old["event_id"]}')
            if self.mode not in {Mode.PAPER, Mode.REPLAY}:
                return {"recorded": True, "source": source, "fills": 0}
            for position in self._positions(tx, venue):
                if position["instrument_id"] != instrument:
                    continue
                reason = "STOP" if bid <= money(position["stop_price"]) else "TARGET" if bid >= money(position["target_price"]) else None
                maximum=min(position.get("maximum_holding_seconds",86400*365),tx.get("configuration", "risk")["max_holding_hours"] * 3600)
                if (received - aware(position["opened_at"])).total_seconds() > maximum:
                    reason = "TIME_EXIT"
                if venue == "UPSTOX" and source != "SYNTHETIC_REPLAY":
                    session = tx.get("market_sessions", received.astimezone(__import__("zoneinfo").ZoneInfo("Asia/Kolkata")).date().isoformat())
                    if not session or received >= aware(session["exit_start"]):
                        reason = "SESSION_EXIT"
                if reason:
                    # Cancel any remaining entry before reducing partial ownership.
                    entry = tx.get("orders", position["entry_order_id"])
                    if entry and entry["status"] in ACTIVE_ORDERS:
                        entry.update(status="CANCELLED", reserved_cash="0")
                        tx.put("orders", entry["id"], entry)
                    self._exit(tx, position, reason, quote)
            fills_before = len(tx.all("fills"))
            policy = tx.get("configuration", "risk")
            remaining_liquidity = volume * money(policy["participation_pct"]) / HUNDRED
            # Exits have priority. Never fill against stale metadata or an earlier
            # quote than submission; protective paper exits are causal at this event.
            eligible = sorted(tx.all("orders"), key=lambda o: (o["side"] == "BUY", o["ts"]))
            for order in eligible:
                if order["venue"] != venue or order["instrument_id"] != instrument or order["status"] not in {"ACKNOWLEDGED", "PARTIALLY_FILLED"}:
                    continue
                if order["side"] == "BUY" and not self._paper_model_current(tx, order):
                    order.update(status="CANCELLED", reserved_cash="0", reason="PAPER_MODEL_OR_AUTOMATION_NOT_CURRENT")
                    tx.put("orders", order["id"], order)
                    tx.event("paper-execution", "STALE_PAPER_MODEL_ENTRY_CANCELLED", {"order_id":order["id"]})
                    continue
                if order["side"] == "BUY" and order.get("expires_at") and aware(order["expires_at"]) < received:
                    order.update(status="EXPIRED", reserved_cash="0")
                    tx.put("orders", order["id"], order)
                    continue
                if order["side"] == "BUY" and order["after_quote"] == quote["event_id"]:
                    continue
                if order["side"] == "BUY" and order["metadata_version"] != info["version"]:
                    order.update(status="CANCELLED", reserved_cash="0")
                    tx.put("orders", order["id"], order)
                    continue
                price = ask * (1 + money(policy["slippage_bps"]) / 10000) if order["side"] == "BUY" else bid * (1 - money(policy["slippage_bps"]) / 10000)
                limit = money(order["limit_price"])
                if (order["side"] == "BUY" and price > limit) or (order["side"] == "SELL" and price < limit):
                    continue
                quantity = floor_step(min(money(order["quantity"]) - money(order["filled_quantity"]), remaining_liquidity), money(info["qty_step"]))
                if quantity <= 0:
                    continue
                self._fill(tx, order, quantity, price, quote)
                remaining_liquidity -= quantity
            for a in ("UPSTOX", "COINDCX"):
                snapshot = self._account(tx, a)
                account = tx.get("accounts", a)
                account["peak_equity"] = snapshot["peak_equity"]
                tx.put("accounts", a, account)
            self._risk_lock(tx)
            return {"duplicate": False, "fills": len(tx.all("fills")) - fills_before}

    def reconcile(self, actor: str = "system") -> dict:
        issues = [] if self.store.integrity()["healthy"] else ["AUDIT_CHAIN_BROKEN"]
        with self.store.transaction() as tx:
            ledger = tx.all("ledger")
            for journal in ledger:
                if sum((money(p["amount"]) for p in journal["postings"]), ZERO) != 0:
                    issues.append("UNBALANCED_JOURNAL:" + journal["id"])
            for venue in ("UPSTOX", "COINDCX"):
                account = tx.get("accounts", venue)
                cash = sum((money(p["amount"]) for j in ledger if j["venue"] == venue for p in j["postings"] if p["account"] == "CASH"), ZERO)
                tds = sum((money(p["amount"]) for j in ledger if j["venue"] == venue for p in j["postings"] if p["account"] == "TDS_CREDIT"), ZERO)
                inventory = sum((money(p["amount"]) for j in ledger if j["venue"] == venue for p in j["postings"] if p["account"] == "INVENTORY"), ZERO)
                position_cost = sum((money(p["quantity"]) * money(p["average_entry"]) for p in self._positions(tx, venue)), ZERO)
                if cash != money(account["cash"]) or tds != money(account["tds_credit"]) or abs(inventory - position_cost) > Decimal("0.0000000001"):
                    issues.append("ACCOUNT_LEDGER_MISMATCH:" + venue)
                if money(self._account(tx, venue)["reserved_cash"]) > money(account["cash"]):
                    issues.append("OVER_RESERVED:" + venue)
            if any(o["status"] in {"UNKNOWN", "SUBMITTING", "RECONCILIATION_REQUIRED"} for o in tx.all("orders")):
                issues.append("UNKNOWN_ORDER_REQUIRES_RECONCILIATION")
            result = {"id": str(uuid4()), "healthy": not issues, "issues": issues, "ts": now(), "mode": "PAPER"}
            tx.put("reconciliations", result["id"], result)
            if issues:
                tx.put("controls", "GLOBAL", {"scope": "GLOBAL", "state": "RISK_LOCKED", "latched": True, "reason": "RECONCILIATION_REQUIRED"})
            tx.event(actor, "PAPER_RECONCILIATION", result)
        return result

    def snapshot(self) -> dict:
        with self.store.transaction(False) as tx:
            tx.prefetch(("accounts","configuration","positions","orders","fills","trades","decisions","controls","costs","models","instruments","quotes","news","reconciliations"))
            accounts = [self._account(tx, v) for v in ("UPSTOX", "COINDCX")]
            positions = self._positions(tx)
            orders = tx.all("orders")
            trades = tx.all("trades")
            fills = tx.all("fills")
            fees = sum((money(f["fee"]) for f in fills), ZERO)
            net = sum((money(t["net_pnl"]) for t in trades), ZERO)
            return {"version": "5.0.0", "mode": self.mode.value, "as_of": now(), "accounts": accounts, "equity": str(sum((money(a["equity"]) for a in accounts), ZERO)), "available_cash": str(sum((money(a["available_cash"]) for a in accounts), ZERO)), "net_realised_pnl": str(net), "fees": str(fees), "tds_credit": str(sum((money(a["tds_credit"]) for a in accounts), ZERO)), "positions": positions, "orders": sorted(orders, key=lambda o: o["ts"], reverse=True)[:200], "trades": sorted(trades, key=lambda o: o["ts"], reverse=True)[:200], "decisions": sorted(tx.all("decisions"), key=lambda o: o["ts"], reverse=True)[:100], "controls": tx.all("controls"), "policy": tx.get("configuration", "risk"), "costs": tx.all("costs"), "models": tx.all("models"), "instruments": tx.all("instruments"), "quotes": tx.all("quotes"), "news": tx.all("news")[-100:], "reconciliations": tx.all("reconciliations")[-10:], "income_target": {"monthly_goal_inr": "200000", "guaranteed": False, "used_for_sizing": False}, "operating_costs": tx.get("configuration", "operating_costs", {"monthly_inr": "0", "status": "NOT_ESTIMATED"})}

    def readiness(self, venue: str) -> dict:
        # One consistent read avoids a new remote DB connection for every gate.
        import json
        collections = ("evidence","models","live_accounts","live_activations","deployment_capabilities","users","costs","venue_health","configuration","feed_health","live_locks","controls")
        with self.store.transaction(False) as tx:
            rows = tx.sql("SELECT collection,record_key,body FROM platform_records WHERE collection IN ("+",".join("?" for _ in collections)+")", collections).fetchall()
        snapshot = {}
        for collection,key,value in rows:
            snapshot.setdefault(collection,{})[key] = json.loads(value)
        def records(collection):
            return list(snapshot.get(collection,{}).values())
        def read(collection,key,default=None):
            return snapshot.get(collection,{}).get(key,default)
        evidence = {e["kind"]: e for e in records("evidence") if e["venue"] == venue}
        checks = {kind: bool(evidence.get(kind, {}).get("verified") and aware(evidence[kind]["expires_at"]) > datetime.now(timezone.utc)) for kind in LIVE_EVIDENCE}
        checks["postgresql_durability"] = self.store.postgres
        checks["no_latched_live_lock"] = not read("live_locks",venue,{}).get("latched",False)
        checks["entry_controls_active"] = all(read("controls",scope,{}).get("state")=="ACTIVE" for scope in (venue,"GLOBAL"))
        # Strategy evidence requires actual economic evaluation, not owner checkboxes.
        models = [m for m in records("models") if m.get("venue") == venue and m.get("status") == "APPROVED_CHAMPION" and m.get("live_eligible")]
        checks["validated_live_champion"] = bool(models)
        account = read("live_accounts", venue, {})
        fresh = bool(account.get("checked_at") and (datetime.now(timezone.utc) - aware(account["checked_at"])).total_seconds() < 10)
        checks["fresh_broker_reconciliation"] = fresh and account.get("reconciled", False)
        checks["verified_account_authentication"] = fresh and account.get("auth_valid", False)
        activation = read("live_activations", venue, {})
        checks["owner_live_activation"] = bool(activation.get("enabled") and activation.get("database_binding")==self.store.binding and activation.get("expires_at") and aware(activation["expires_at"]) > datetime.now(timezone.utc))
        bridge = read("deployment_capabilities", venue, {})
        checks["native_protected_entry_bridge"] = bool(bridge.get("native_stop_verified") and bridge.get("supervisor_healthy") and bridge.get("checked_at") and 0 <= (datetime.now(timezone.utc) - aware(bridge["checked_at"])).total_seconds() < 5)
        users = records("users")
        checks["owner_mfa"] = bool(users and all(u.get("mfa_enabled") for u in users if u.get("role") == "owner"))
        costs = read("costs",venue,{})
        checks["verified_cost_schedule"] = bool(costs.get("verified") and costs.get("expires_at") and aware(costs["expires_at"])>datetime.now(timezone.utc))
        if venue == "UPSTOX":
            health = read("venue_health", venue, {})
            health_fresh = bool(health.get("checked_at") and 0 <= (datetime.now(timezone.utc) - aware(health["checked_at"])).total_seconds() < 300)
            checks["upstox_algo_name_configured"] = health_fresh and bool(health.get("algo_name_configured"))
            checks["upstox_static_ip_account_match"] = health_fresh and health.get("static_ip_registration_state") == "MATCHED"
        streaming=read("configuration","streaming",{"enabled":False})
        if streaming.get("enabled") and streaming.get("required_for_live",True):
            expected={w["instrument_id"] for w in read("configuration","automation",{"watchlist":[]})["watchlist"] if w["venue"]==venue}
            feeds=[f for f in records("feed_health") if f["venue"]==venue and f["instrument_id"] in expected]
            checks["live_stream_recovered"]=bool(expected and len(feeds)==len(expected) and all(f["state"]=="HEALTHY" and f.get("last_event_at") and 0<=(datetime.now(timezone.utc)-aware(f["last_event_at"])).total_seconds()<=10 for f in feeds))
        return {"venue": venue, "ready": all(checks.values()), "checks": checks, "blockers": [k for k, value in checks.items() if not value], "mode": self.mode.value, "note": "External account, venue protection and economic evidence must be verified before live deployment"}
