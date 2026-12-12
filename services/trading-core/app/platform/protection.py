"""Durable, fenced live execution independent of the prediction/web processes.

The venue must support native SELL stop-limit orders. Separate entry/stop orders
are not atomic: the fill-to-stop interval and stop-limit gap risk remain real.
Uncertain requests are queried by their stable client ID, never resubmitted.
"""
from __future__ import annotations

import asyncio
import hashlib
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from app.platform.broker_protocol import TERMINAL
from app.platform.contracts import TradingError, aware, money, floor_step
from app.platform.live_ledger import post_fill, reconcile_snapshot
from app.platform.store import canonical, now

ZERO = Decimal("0")


class ProtectionSupervisor:
    def __init__(self, platform, port, owner: str | None = None):
        self.platform, self.store, self.port = platform, platform.store, port
        self.venue = port.venue
        self.owner = owner or uuid4().hex
        self.epoch = None
        from app.platform.leadership import ServiceLease
        self.leadership=ServiceLease(self.store,"EXECUTION:"+self.venue,self.owner,30)
        # The port checks this again immediately before the actual network call.
        if hasattr(port, "authorize"):
            port.authorize = self.authorize

    def lease(self):
        try:
            self.epoch=self.leadership.acquire()["epoch"]
        except TradingError as exc:
            raise TradingError("SUPERVISOR_LEASE_HELD") from exc

    def authorize(self, operation, identifier):
        if not self.leadership.valid():
            return False
        order = self.store.read("live_orders", identifier, {})
        if operation == "place" and order.get("purpose") == "ENTRY":
            from app.platform.execution_mode import mode_allowed
            with self.store.transaction(False) as tx:
                if not mode_allowed(tx, live=True):
                    return False
                import os
                if os.getenv("RUNTIME_MODE_SWITCH_ENABLED", "false").lower() == "true":
                    activation=tx.get("live_activations",self.venue,{})
                    if not activation.get("enabled") or activation.get("database_binding")!=self.store.binding or not activation.get("expires_at") or aware(activation["expires_at"])<=datetime.now(timezone.utc):
                        return False
        expected = "SUBMITTING" if operation == "place" else "CANCELLING"
        return order.get("venue") == self.venue and order.get("state") == expected and order.get("writer_epoch") == self.epoch

    def lock(self, reason):
        with self.store.transaction() as tx:
            previous=tx.get("live_locks",self.venue,{})
            tx.put("live_locks", self.venue, {"latched": True, "reason": reason, "ts": now()})
            if previous.get("reason")!=reason or not previous.get("latched"):
                tx.event("live-supervisor", reason, {"venue": self.venue})
            active=any(a.get("venue")==self.venue and a.get("reason")==reason and a.get("active") for a in tx.all("alerts"))
            if not active:
                aid=uuid4().hex
                tx.put("alerts",aid,{"id":aid,"active":True,"venue":self.venue,"severity":"CRITICAL","reason":reason,"ts":now(),"delivery":"PENDING"})

    def enqueue(self, plan: dict, actor: str) -> dict:
        if plan["venue"] != self.venue or not plan.get("request_id"):
            raise TradingError("INVALID_LIVE_PLAN")
        digest = hashlib.sha256(canonical(plan).encode()).hexdigest()
        key = hashlib.sha256((self.venue + ":" + plan["request_id"]).encode()).hexdigest()[:30]
        with self.store.transaction() as tx:
            from app.platform.execution_mode import mode_allowed
            if not mode_allowed(tx, live=True):
                raise TradingError("LIVE_MODE_NOT_SELECTED")
            import os
            if os.getenv("RUNTIME_MODE_SWITCH_ENABLED", "false").lower() == "true":
                activation=tx.get("live_activations",self.venue,{})
                if not activation.get("enabled") or activation.get("database_binding")!=self.store.binding or not activation.get("expires_at") or aware(activation["expires_at"])<=datetime.now(timezone.utc):
                    raise TradingError("LIVE_ACTIVATION_REQUIRED")
            old = tx.get("live_jobs", key)
            if old:
                if old["plan_hash"] != digest:
                    raise TradingError("IDEMPOTENCY_CONFLICT")
                return old
            if any(j["venue"] == self.venue and j["instrument_id"] == plan["instrument_id"] and j["state"] not in {"CLOSED", "ABORTED"} for j in tx.all("live_jobs")):
                raise TradingError("LIVE_INSTRUMENT_ALREADY_OWNED_OR_PENDING")
            for name in ("quantity", "price", "stop_price", "stop_limit", "target_price"):
                money(plan[name], True)
            if not money(plan["stop_limit"]) < money(plan["stop_price"]) < money(plan["price"]) < money(plan["target_price"]):
                raise TradingError("INVALID_LIVE_STOP_GEOMETRY")
            job = {**plan, "id": key, "plan_hash": digest, "state": "QUEUED", "actor": actor, "ts": now(), "exit_requested": False}
            tx.put("live_jobs", key, job)
            tx.event(actor, "LIVE_PLAN_QUEUED", {"id": key, "plan_hash": digest})
            return job

    def request_exit(self, job_id, reason, actor="live-supervisor"):
        with self.store.transaction() as tx:
            job = tx.get("live_jobs", job_id)
            if not job or job["venue"] != self.venue:
                raise TradingError("LIVE_JOB_NOT_FOUND")
            job.update(exit_requested=True, exit_reason=reason)
            tx.put("live_jobs", job_id, job)
            tx.event(actor, "LIVE_EXIT_REQUESTED", {"job_id": job_id, "reason": reason})

    def _orders(self, job):
        return [o for o in self.store.list("live_orders") if o["job_id"] == job["id"]]

    def _new_order(self, job, purpose, quantity, price, kind="LIMIT", trigger=None):
        with self.store.transaction() as tx:
            seq = len([o for o in tx.all("live_orders") if o["job_id"] == job["id"]])
            oid = "ar" + hashlib.sha256(f'{job["id"]}:{purpose}:{seq}'.encode()).hexdigest()[:30]
            row = {"id": oid, "client_order_id": oid, "job_id": job["id"], "venue": self.venue, "instrument_id": job["instrument_id"], "purpose": purpose, "side": "BUY" if purpose == "ENTRY" else "SELL", "kind": kind, "quantity": str(quantity), "price": str(price), "trigger_price": str(trigger) if trigger is not None else None, "state": "CREATED", "filled_quantity": "0", "ts": now()}
            from app.platform.execution_learning import context
            row["execution_context"]=context(tx.get("quotes",f'{self.venue}:{job["instrument_id"]}'),quantity,row["side"])
            tx.put("live_orders", oid, row)
            tx.event("live-supervisor", "LIVE_ORDER_PREPARED", {"id": oid, "purpose": purpose, "job_id": job["id"]})
            return row

    async def _submit(self, order):
        if order["side"] == "SELL":
            try:
                instruments=[i for i in self.store.list("instruments") if i["venue"]==self.venue and i["instrument_id"]==order["instrument_id"]]
                account=reconcile_snapshot(self.store,await asyncio.wait_for(self.port.snapshot(instruments),8))
                if not account["reconciled"]:
                    self.lock("LIVE_SELL_OWNERSHIP_NOT_RECONCILED")
                    return
                owned=sum((money(p["quantity"]) for p in self.store.list("live_positions") if p["venue"]==self.venue and p["instrument_id"]==order["instrument_id"]),ZERO)
                if money(order["quantity"])>owned:
                    self.lock("LIVE_SELL_EXCEEDS_OWNERSHIP")
                    return
            except Exception:
                self.lock("LIVE_SELL_ACCOUNT_QUERY_FAILED")
                return
        # Never repeat a persisted submission after a crash, timeout or lost ACK.
        with self.store.transaction() as tx:
            current = tx.get("live_orders", order["id"])
            if current["state"] != "CREATED":
                return
            current.update(state="SUBMITTING", writer_epoch=self.epoch, submitted_at=now())
            tx.put("live_orders", current["id"], current)
            tx.event("live-supervisor", "LIVE_SUBMIT_ATTEMPT", {"id": current["id"]})
        try:
            if not self.authorize("place", current["id"]):
                raise TradingError("SUPERVISOR_FENCE_LOST")
            ack = await asyncio.wait_for(self.port.submit(current), 8)
            if not self.authorize("place",current["id"]):
                return  # A new leader reconciles the persisted SUBMITTING ID.
            if not ack.get("id") or ack.get("client_order_id", current["id"]) != current["id"]:
                raise TradingError("BROKER_ACK_ID_MISMATCH")
            with self.store.transaction() as tx:
                current = tx.get("live_orders", current["id"])
                current.update(venue_order_id=str(ack["id"]), state="ACKNOWLEDGED", acknowledged_at=now())
                tx.put("live_orders", current["id"], current)
                tx.event("live-supervisor", "LIVE_ORDER_ACKNOWLEDGED", {"id": current["id"], "venue_order_id": current["venue_order_id"]})
            # Marketable limits can fill before the next polling iteration.
            # Reconcile that ACK immediately, then cover actual entry fills
            # before observing the aggregate account and flagging a mismatch.
            synced=await self._sync(self.store.read("live_orders",current["id"]))
            if synced and current["purpose"]=="ENTRY":
                job=self.store.read("live_jobs",current["job_id"])
                await self._manage(job,True)
        except Exception:
            with self.store.transaction() as tx:
                current = tx.get("live_orders", current["id"])
                current["state"] = "UNKNOWN"
                tx.put("live_orders", current["id"], current)
            self.lock("LIVE_SUBMIT_UNCERTAIN")

    async def _sync(self, order):
        if order["state"] == "CREATED":
            return True
        try:
            remote = await asyncio.wait_for(self.port.order(order), 8)
            if not remote.get("id") or (order.get("venue_order_id") and str(remote["id"]) != str(order["venue_order_id"])):
                raise TradingError("BROKER_ORDER_ID_MISMATCH")
            if remote.get("client_order_id") and remote["client_order_id"] != order["client_order_id"]:
                raise TradingError("BROKER_CLIENT_ID_MISMATCH")
            order = {**order, "venue_order_id": str(remote["id"])}
            rows = await asyncio.wait_for(self.port.fills(order), 8)
            if not self.leadership.valid():
                return False
            for fill in sorted(rows, key=lambda f: (f["ts"], f["id"])):
                post_fill(self.store, order, fill)
            booked = sum((money(f["quantity"]) for f in self.store.list("live_fills") if f["order_id"] == order["id"]), ZERO)
            if remote.get("filled_quantity") is None or money(remote["filled_quantity"]) != booked or booked > money(order["quantity"]):
                raise TradingError("ACTUAL_FILLS_NOT_RECONCILED")
            if remote["status"] == "UNKNOWN" or (remote["status"] == "FILLED" and booked != money(order["quantity"])):
                raise TradingError("ORDER_STILL_UNCERTAIN")
            with self.store.transaction() as tx:
                current = tx.get("live_orders", order["id"])
                current.update(venue_order_id=order["venue_order_id"], state=remote["status"], filled_quantity=str(booked), checked_at=now())
                tx.put("live_orders", order["id"], current)
            return True
        except Exception as exc:
            self.lock(getattr(exc, "code", "LIVE_ORDER_QUERY_FAILED"))
            return False

    async def _cancel(self, order):
        if order["state"] in TERMINAL:
            return True
        if order["state"] == "CREATED":
            with self.store.transaction() as tx:
                order["state"] = "CANCELLED"
                tx.put("live_orders", order["id"], order)
            return True
        if order.get("cancel_attempted"):
            # An HTTP success is not proof of cancellation. Query until terminal.
            return False
        if not order.get("venue_order_id"):
            return False
        with self.store.transaction() as tx:
            current = tx.get("live_orders", order["id"])
            current.update(state="CANCELLING", cancel_attempted=True, writer_epoch=self.epoch)
            tx.put("live_orders", current["id"], current)
        try:
            if not self.authorize("cancel", current["id"]):
                raise TradingError("SUPERVISOR_FENCE_LOST")
            await asyncio.wait_for(self.port.cancel(current), 8)
        except Exception:
            self.lock("LIVE_CANCEL_UNCERTAIN")
        return await self._sync(self.store.read("live_orders", order["id"])) and self.store.read("live_orders", order["id"])["state"] in TERMINAL

    def _entry_allowed(self, job):
        if self.platform.mode.value not in {"LIVE_CANARY", "LIVE"} or not self.store.postgres:
            return False
        if not self.platform.readiness(self.venue)["ready"]:
            return False
        if self.store.read("live_locks", self.venue, {}).get("latched"):
            return False
        streaming=self.store.read("configuration","streaming",{"enabled":False})
        if streaming.get("enabled") and streaming.get("required_for_live",True):
            feed=self.store.read("feed_health",f'{self.venue}:{job["instrument_id"]}',{})
            if feed.get("state")!="HEALTHY" or not feed.get("last_event_at") or not 0<=(datetime.now(timezone.utc)-aware(feed["last_event_at"])).total_seconds()<=10:
                return False
        from app.platform.live_risk import validate_size
        if not validate_size(self.store,job):
            return False
        if self.venue == "UPSTOX":
            from zoneinfo import ZoneInfo
            instant = datetime.now(timezone.utc)
            session = self.store.read("market_sessions", instant.astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat(), {})
            if not session or not aware(session["entry_start"]) <= instant < aware(session["entry_end"]):
                return False
        for scope in (self.venue, "GLOBAL"):
            control = self.store.read("controls", scope, {})
            if control.get("state", "ACTIVE") != "ACTIVE" or control.get("latched"):
                return False
        quote = self.store.read("quotes", f'{self.venue}:{job["instrument_id"]}', {})
        if not quote or (datetime.now(timezone.utc) - aware(quote["ts"])).total_seconds() > 5:
            return False
        if aware(job["expires_at"]) <= datetime.now(timezone.utc) or money(quote["ask"]) > money(job["price"]):
            return False
        info = self.store.read("instruments", f'{self.venue}:{job["instrument_id"]}', {})
        if info.get("version") != job.get("metadata_version") or info.get("source") != "VENUE_METADATA" or not info.get("active"):
            return False
        policy = self.store.read("configuration", "risk")
        if (money(quote["ask"])-money(quote["bid"]))/money(quote["ask"]) * 100 > money(policy["max_spread_pct"]):
            return False
        allocation = money(self.store.read("live_activations", self.venue)["allocation"])
        account = self.store.read("live_accounts", self.venue)
        exposure = sum((money(p["cost_basis"]) for p in self.store.list("live_positions") if p["venue"] == self.venue), ZERO)
        pending = sum((money(j["quantity"])*money(j["price"])*Decimal("1.01") for j in self.store.list("live_jobs") if j["venue"] == self.venue and j["id"] != job["id"] and j["state"] == "QUEUED"), ZERO)
        cost = money(job["quantity"])*money(job["price"])*Decimal("1.01")
        return exposure + pending + cost <= allocation and cost <= money(account["available_cash"])

    async def _manage(self, job, synced):
        orders = self._orders(job)
        position = self.store.read("live_positions", job["id"], {"quantity": "0"})
        qty = money(position["quantity"])
        if not synced:
            return
        if job["state"] == "QUEUED" and not orders:
            if not self._entry_allowed(job):
                with self.store.transaction() as tx:
                    job.update(state="ABORTED", reason="ENTRY_REVALIDATION_FAILED")
                    tx.put("live_jobs", job["id"], job)
                return
            order = self._new_order(job, "ENTRY", money(job["quantity"]), money(job["price"]))
            await self._submit(order)
            if not self.leadership.valid():return
            with self.store.transaction() as tx:
                job["state"] = "ACTIVE"
                tx.put("live_jobs", job["id"], job)
            return
        # Recover CREATED actions after a restart. Entries are revalidated again.
        for order in orders:
            if order["state"] == "CREATED":
                if order["purpose"] == "ENTRY" and not self._entry_allowed(job):
                    await self._cancel(order)
                else:
                    await self._submit(order)
                return
        entry = [o for o in orders if o["purpose"] == "ENTRY"]
        for order in entry:
            if order["state"] not in TERMINAL and (datetime.now(timezone.utc)-aware(order["ts"])).total_seconds()>job.get("entry_wait_seconds",300):
                await self._cancel(order)
                return
        quote = self.store.read("quotes", f'{self.venue}:{job["instrument_id"]}', {})
        fresh = bool(quote and 0 <= (datetime.now(timezone.utc)-aware(quote["ts"])).total_seconds() <= 5)
        if qty and fresh and money(quote["bid"]) >= money(job["target_price"]):
            self.request_exit(job["id"], "TARGET")
        if qty and (datetime.now(timezone.utc)-aware(job["ts"])).total_seconds() >= min(86400,float(job.get("maximum_holding_seconds",86400))):
            self.request_exit(job["id"], "MAX_HOLD")
        if self.venue == "UPSTOX":
            from zoneinfo import ZoneInfo
            instant = datetime.now(timezone.utc)
            session = self.store.read("market_sessions", instant.astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat(), {})
            if not session or instant >= aware(session["exit_start"]):
                self.request_exit(job["id"], "SESSION_CUTOFF")
        for scope in (self.venue, "GLOBAL"):
            if self.store.read("controls", scope, {}).get("state") == "KILLED":
                self.request_exit(job["id"], "KILL_SWITCH")
        # Pauses and risk locks cancel the unfilled entry remainder without
        # discarding the stop on already owned quantity.
        stopped = self.store.read("live_locks",self.venue,{}).get("latched") or any(self.store.read("controls",s,{}).get("state","ACTIVE") != "ACTIVE" for s in (self.venue,"GLOBAL"))
        if stopped:
            for order in entry:
                if order["state"] not in TERMINAL:
                    await self._cancel(order)
                    return
        job = self.store.read("live_jobs", job["id"])
        if any(o["purpose"] == "PROTECTION" and o["state"] == "REJECTED" for o in orders):
            self.lock("LIVE_NATIVE_PROTECTION_REJECTED")
            self.request_exit(job["id"], "PROTECTION_FAILED")
            job = self.store.read("live_jobs", job["id"])
        if job.get("exit_requested") or (qty == 0 and any(o["purpose"] != "ENTRY" for o in orders)):
            # Cancel remaining entry first. Its final fills can change inventory.
            for order in entry:
                if order["state"] not in TERMINAL:
                    await self._cancel(order)
                    return
            for order in orders:
                if order["purpose"] == "PROTECTION" and order["state"] not in TERMINAL:
                    if qty and not fresh:
                        return  # Preserve native protection while prices are stale.
                    await self._cancel(order)
                    return
            # Re-read after every cancellation; a stop may fill during cancellation.
            qty = money(self.store.read("live_positions", job["id"], {"quantity":"0"})["quantity"])
            exits = [o for o in orders if o["purpose"] == "EXIT" and o["state"] not in TERMINAL]
            if not qty:
                with self.store.transaction() as tx:
                    job["state"] = "CLOSED"
                    tx.put("live_jobs", job["id"], job)
                return
            if not exits and fresh:
                info = self.store.read("instruments", f'{self.venue}:{job["instrument_id"]}')
                price = floor_step(money(quote["bid"])*Decimal("0.995"), money(info["tick_size"]))
                order = self._new_order(job, "EXIT", qty, price)
                await self._submit(order)
            elif exits and fresh and (datetime.now(timezone.utc)-aware(exits[0]["ts"])).total_seconds() > 5:
                await self._cancel(exits[0])
            return
        if qty:
            protection = [o for o in orders if o["purpose"] == "PROTECTION" and o["state"] not in TERMINAL]
            covered = sum((money(o["quantity"])-money(o["filled_quantity"]) for o in protection), ZERO)
            if covered > qty:
                self.lock("LIVE_PROTECTION_EXCEEDS_OWNERSHIP")
                return
            if covered < qty:
                if any(o["state"] in {"UNKNOWN", "SUBMITTING", "CANCELLING"} for o in protection):
                    self.lock("LIVE_PROTECTION_UNCERTAIN")
                    return
                order = self._new_order(job, "PROTECTION", qty-covered, money(job["stop_limit"]), "STOP_LIMIT", money(job["stop_price"]))
                await self._submit(order)
                self.lock("LIVE_PROTECTION_PENDING_CONFIRMATION") if self.store.read("live_orders", order["id"])["state"] == "UNKNOWN" else None
        elif entry and all(o["state"] in TERMINAL for o in entry):
            with self.store.transaction() as tx:
                job["state"] = "CLOSED"
                tx.put("live_jobs", job["id"], job)

    async def run_once(self):
        self.lease()
        from app.platform.live_risk import risk_state
        risk_state(self.store)
        risk_state(self.store,self.venue)
        if not self.store.integrity()["healthy"]:
            for venue in ("UPSTOX","COINDCX"):
                with self.store.transaction() as tx:
                    tx.put("live_locks",venue,{"latched":True,"reason":"AUDIT_INTEGRITY_FAILURE","ts":now()})
        jobs = [j for j in self.store.list("live_jobs") if j["venue"] == self.venue and j["state"] not in {"CLOSED", "ABORTED"}]
        outcomes = []
        for job in jobs:
            self.lease()
            synced = True
            for order in self._orders(job):
                synced = await self._sync(order) and synced
            await self._manage(job, synced)
            if not self.leadership.valid():return {"venue":self.venue,"state":"FENCE_LOST","supervisor_healthy":False}
            outcomes.append({"job_id": job["id"], "reconciled": synced})
        instruments = [i for i in self.store.list("instruments") if i["venue"] == self.venue and (any(j["instrument_id"] == i["instrument_id"] for j in jobs) or any(w["instrument_id"] == i["instrument_id"] and w["venue"] == self.venue for w in self.store.read("configuration", "automation", {"watchlist":[]})["watchlist"]))]
        try:
            account = reconcile_snapshot(self.store, await asyncio.wait_for(self.port.snapshot(instruments), 8))
            healthy = account["healthy"] and all(o["reconciled"] for o in outcomes)
        except Exception:
            self.lock("LIVE_ACCOUNT_QUERY_FAILED")
            healthy = False
        capability = self.store.read("broker_capabilities", self.venue, {})
        coverage = []
        for job in jobs:
            qty = money(self.store.read("live_positions", job["id"], {"quantity":"0"})["quantity"])
            stops = [o for o in self._orders(job) if o["purpose"] == "PROTECTION" and o["state"] in {"ACKNOWLEDGED", "PARTIALLY_FILLED"} and o.get("checked_at")]
            covered = sum((money(o["quantity"])-money(o["filled_quantity"]) for o in stops), ZERO)
            coverage.append({"job_id":job["id"],"owned":str(qty),"confirmed_protected":str(covered),"fully_protected":qty == covered})
            timer=self.store.read("unprotected_timers",job["id"],{})
            if qty>covered:
                started=timer.get("started_at") or now()
                with self.store.transaction() as tx:
                    tx.put("unprotected_timers",job["id"],{"started_at":started})
                if (datetime.now(timezone.utc)-aware(started)).total_seconds()>5:
                    self.lock("LIVE_UNPROTECTED_DEADLINE_EXCEEDED")
                    self.request_exit(job["id"],"PROTECTION_DEADLINE")
            elif timer:
                with self.store.transaction() as tx:
                    tx.delete("unprotected_timers",job["id"])
        healthy = healthy and all(c["fully_protected"] for c in coverage)
        record = {"venue": self.venue, "native_stop_verified": bool(capability.get("native_stop_verified") and capability.get("expires_at") and aware(capability["expires_at"]) > datetime.now(timezone.utc)), "supervisor_healthy": healthy, "checked_at": now(), "owner": self.owner, "epoch": self.epoch, "outcomes": outcomes, "coverage":coverage, "entry_stop_atomic":False}
        with self.store.transaction() as tx:
            tx.put("deployment_capabilities", self.venue, record)
        return record
