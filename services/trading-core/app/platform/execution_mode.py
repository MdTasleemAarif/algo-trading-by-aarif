"""Owner-controlled mode changes with a deployment ceiling and database fencing."""
import os
from datetime import datetime, timedelta, timezone

from app.platform.configuration import configuration_errors
from app.platform.contracts import ACTIVE_ORDERS, Mode, TradingError, money
from app.platform.broker_protocol import TERMINAL
from app.platform.store import now


def mode_allowed(tx, live):
    if os.getenv("RUNTIME_MODE_SWITCH_ENABLED", "false").lower() != "true":
        return True  # Existing explicitly configured deployment behavior.
    state = tx.get("configuration", "execution_mode", {"mode":"PAPER"})
    current = state.get("mode") if isinstance(state,dict) else None
    if not isinstance(current,str):
        return False
    return current in {"LIVE", "LIVE_CANARY"} if live else current == "PAPER"


class ExecutionMode:
    def __init__(self, platform):
        self.platform, self.store = platform, platform.store
        self.ceiling = platform.mode
        self.enabled = os.getenv("RUNTIME_MODE_SWITCH_ENABLED", "false").lower() == "true"
        platform.execution_mode = self
        self.sync()

    def sync(self):
        if self.enabled:
            state = self.store.read("configuration", "execution_mode", {"mode":"PAPER"})
            requested = state.get("mode") if isinstance(state,dict) else None
            if not isinstance(requested,str):
                self.platform.mode = Mode.DISABLED
                return
            if requested == "PAPER":
                self.platform.mode = Mode.PAPER
            elif requested in {"LIVE", "LIVE_CANARY"} and self.ceiling in {Mode.LIVE, Mode.LIVE_CANARY}:
                self.platform.mode = self.ceiling
            else:
                self.platform.mode = Mode.DISABLED

    def status(self, venues=None):
        self.sync()
        venues = venues or ["COINDCX"]
        blockers = []
        if not self.enabled:
            blockers.append("RUNTIME_MODE_SWITCH_ENABLED must be true on the live-capable backend")
        if self.ceiling not in {Mode.LIVE, Mode.LIVE_CANARY}:
            blockers.append("Backend deployment is PAPER-only; live-capable deployment must be configured first")
        if not self.store.postgres:
            blockers.append("Live execution requires PostgreSQL; this local SQLite account is PAPER-only")
        blockers.extend(configuration_errors({**os.environ, "TRADING_MODE":"LIVE"}))
        watchlist = self.store.read("configuration", "automation", {"watchlist":[]}).get("watchlist", [])
        reports = []
        for venue in venues:
            report = self.platform.readiness(venue)
            reports.append(report)
            blockers.extend(f"{venue}: {key}" for key in report["blockers"] if key != "owner_live_activation")
            selected = [i for i in watchlist if i["venue"] == venue]
            if not selected:
                blockers.append(f"{venue}: a prepared watchlist is required")
            approved = {(m["instrument_id"],m["timeframe"]) for m in self.store.list("models") if m.get("venue")==venue and m.get("status")=="APPROVED_CHAMPION" and m.get("live_eligible")}
            if any((i["instrument_id"],i.get("timeframe","15m")) not in approved for i in selected):
                blockers.append(f"{venue}: each selected strategy requires live approval")
        return {"mode":self.platform.mode.value,"deployment_mode":self.ceiling.value,"runtime_switch_enabled":self.enabled,
                "can_start_live":not blockers,"blockers":list(dict.fromkeys(blockers)),"venues":reports,
                "maximum_total_capital_inr":"2000","minimum_live_paper_days":60,"minimum_qualifying_fills":200}

    def switch(self, mode, venues, allocation, actor):
        if mode not in {"PAPER","LIVE"} or not venues or set(venues)-{"UPSTOX","COINDCX"} or len(set(venues))!=len(venues):
            raise TradingError("INVALID_MODE_REQUEST")
        value = money(allocation, True)
        if value > 2000:
            raise TradingError("TOTAL_ALLOCATION_EXCEEDS_2000")
        with self.store.lock:
            if mode == "LIVE":
                report = self.status(venues)
                if not report["can_start_live"]:
                    raise TradingError("LIVE_READINESS_NOT_ESTABLISHED", "; ".join(report["blockers"]))
            with self.store.transaction() as tx:
                paper_open = any(money(p["quantity"])>0 for p in tx.all("positions")) or any(o["status"] in ACTIVE_ORDERS for o in tx.all("orders"))
                live_open = any(money(p["quantity"])>0 for p in tx.all("live_positions")) or any(j["state"] not in {"CLOSED","ABORTED"} for j in tx.all("live_jobs"))
                live_open = live_open or any(o["state"] not in TERMINAL for o in tx.all("live_orders"))
                if mode == "LIVE" and (paper_open or live_open):
                    raise TradingError("MODE_SWITCH_REQUIRES_FLAT_RECONCILED_ACCOUNTS")
                if mode == "PAPER":
                    for activation in tx.all("live_activations"):
                        activation.update(enabled=False, revoked_at=now())
                        tx.put("live_activations",activation["venue"],activation)
                    config=tx.get("configuration","automation",{"enabled":False,"watchlist":[]})
                    if self.platform.mode != Mode.PAPER:
                        config["enabled"]=False
                        tx.put("configuration","automation",config)
                    # Protective supervision remains running until actual positions close.
                    if live_open:
                        tx.event(actor,"LIVE_ENTRIES_PAUSED_MODE_SWITCH_PENDING",{})
                    elif self.enabled:
                        tx.put("configuration","execution_mode",{"mode":"PAPER","actor":actor,"ts":now()})
                else:
                    per_venue = value / len(venues)
                    for venue in venues:
                        account=tx.get("live_accounts",venue,{})
                        if money(account.get("available_cash","0")) < per_venue:
                            raise TradingError("ALLOCATION_EXCEEDS_CONFIRMED_BROKER_CASH", venue)
                    for activation in tx.all("live_activations"):
                        activation["enabled"]=False
                        tx.put("live_activations",activation["venue"],activation)
                    for venue in venues:
                        tx.put("live_activations",venue,{"venue":venue,"enabled":True,"allocation":str(per_venue),"approved_by":actor,"approved_at":now(),"expires_at":(datetime.now(timezone.utc)+timedelta(hours=8)).isoformat(),"database_binding":self.store.binding})
                    tx.put("configuration","execution_mode",{"mode":self.ceiling.value,"actor":actor,"ts":now()})
                    config=tx.get("configuration","automation",{"watchlist":[]})
                    config["watchlist"]=[i for i in config["watchlist"] if i["venue"] in venues]
                    config["enabled"]=True
                    tx.put("configuration","automation",config)
                tx.event(actor,"EXECUTION_MODE_REQUESTED",{"requested":mode,"venues":venues,"capital":str(value),"live_positions_pending":live_open})
            self.sync()
            pending_config = mode == "PAPER" and self.platform.mode != Mode.PAPER and not live_open
            return {"mode":self.platform.mode.value,"requested":mode,"live_entries_paused":mode=="PAPER","pending_open_live_positions":live_open,
                    "pending_mode_reconfiguration":pending_config,
                    "message":"New live entries are paused. Configure reviewed runtime switching or restart the backend in PAPER mode" if pending_config else "Live entries paused; existing positions remain under protective supervision" if mode=="PAPER" and live_open else "Execution mode updated"}
