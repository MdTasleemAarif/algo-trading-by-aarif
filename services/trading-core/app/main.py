from __future__ import annotations

import csv
import asyncio
import io
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from app.platform.contracts import Mode, TradingError
from app.platform.engine import TradingPlatform
from app.platform.live import LiveDeployment
from app.platform.news import ingest_news
from app.platform.research import backtest, dataset, import_candles, promote_paper, train
from app.platform.reports import report
from app.platform.security import Authentication
from app.platform.store import Store, now
from app.platform.venues import AutomationWorker, VenueService

VenueName = Literal["UPSTOX", "COINDCX"]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Login(Strict):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=1024)
    otp: str = Field(default="",max_length=100)
    recovery: bool = False


class PaperTokenRequest(Strict):
    access_token: SecretStr = Field(min_length=20, max_length=8192)
    expires_at: str = Field(min_length=20, max_length=40)
    password: SecretStr = Field(min_length=1, max_length=1024)
    otp: str = Field(default="", max_length=6)
    credential_kind: Literal["DAILY","ANALYTICS"] = "DAILY"


class BrokerAuthAction(Strict):
    password: SecretStr = Field(min_length=1, max_length=1024)
    otp: str = Field(default="", max_length=6)


class UpstoxAutoAuthRequest(BrokerAuthAction):
    api_key: SecretStr = Field(min_length=8, max_length=200)
    pin: SecretStr = Field(min_length=6, max_length=6)
    totp_secret: SecretStr = Field(min_length=16, max_length=160)
    enabled: bool = False


class InstrumentRequest(Strict):
    venue: VenueName
    instrument_id: str = Field(min_length=1, max_length=150)
    symbol: str = Field(min_length=1, max_length=100)
    tick_size: Decimal = Field(gt=0, max_digits=30, decimal_places=18)
    qty_step: Decimal = Field(gt=0, max_digits=30, decimal_places=18)
    min_qty: Decimal = Field(gt=0, max_digits=30, decimal_places=18)
    min_notional: Decimal = Field(gt=0, max_digits=30, decimal_places=18)
    active: bool = True


class QuoteRequest(Strict):
    venue: VenueName
    instrument_id: str = Field(min_length=1, max_length=150)
    event_id: str = Field(min_length=1, max_length=150)
    ts: str
    bid: Decimal = Field(gt=0, max_digits=30, decimal_places=18)
    ask: Decimal = Field(gt=0, max_digits=30, decimal_places=18)
    available_quantity: Decimal = Field(ge=0, max_digits=30, decimal_places=18)


class EntryRequest(Strict):
    venue: VenueName
    instrument_id: str = Field(min_length=1, max_length=150)
    request_id: str = Field(min_length=8, max_length=200)
    limit_price: Decimal = Field(gt=0, max_digits=30, decimal_places=18)
    quantity: Decimal = Field(gt=0, max_digits=30, decimal_places=18)
    stop_price: Decimal = Field(gt=0, max_digits=30, decimal_places=18)
    target_price: Decimal = Field(gt=0, max_digits=30, decimal_places=18)


class ControlRequest(Strict):
    reason: str = Field(min_length=3, max_length=500)
    password: str | None = None
    otp: str = Field(default="",max_length=6)


class RiskRequest(Strict):
    password: str
    otp: str = Field(default="",max_length=6)
    changes: dict


class CostRequest(Strict):
    fee_bps: Decimal = Field(ge=0, le=1000)
    fixed_fee: Decimal = Field(ge=0, le=100)
    tds_pct: Decimal = Field(ge=0, le=100)


class CandleBatch(Strict):
    rows: list[dict] = Field(min_length=1, max_length=20000)


class ResearchRequest(Strict):
    venue: VenueName
    instrument_id: str = Field(min_length=1, max_length=150)
    timeframe: Literal["1m", "3m", "5m", "15m", "30m", "1h", "4h", "1d"] = "15m"
    horizon: int = Field(default=5, ge=1, le=100)
    model_id: str | None = None
    family: Literal["linear","ensemble","contextual"] = "linear"


class BackfillRequest(Strict):
    venue: VenueName
    instrument_id: str
    timeframe: str = "15m"
    from_date: str | None = None
    to_date: str | None = None


class NewsRequest(Strict):
    title: str = Field(min_length=1, max_length=300)
    text: str = Field(min_length=1, max_length=20000)
    url: str = Field(max_length=2000)
    published_at: str
    entities: list[str] = Field(default_factory=list, max_length=20)


class AutomationRequest(Strict):
    enabled: bool
    watchlist: list[dict] = Field(default_factory=list, max_length=20)


class PaperSetupRequest(Strict):
    venues: list[VenueName] = Field(default_factory=lambda: ["COINDCX"], min_length=1, max_length=2)
    limit_per_venue: int = Field(default=1, ge=1, le=10)


class ContextStudyRequest(Strict):
    days: int = Field(default=60, ge=7, le=60)
    require_context: bool = True
    password: SecretStr = Field(min_length=1, max_length=1024)
    otp: str = Field(default="", max_length=6)


class ModeRequest(Strict):
    mode: Literal["PAPER", "LIVE"]
    venues: list[VenueName] = Field(default_factory=lambda:["COINDCX"], min_length=1, max_length=2)
    allocation: Decimal = Field(default=Decimal("2000"), gt=0, le=2000)
    password: str = Field(default="", max_length=1024)
    otp: str = Field(default="", max_length=6)


class EvidenceRequest(Strict):
    password: str
    otp: str = Field(default="",max_length=6)
    kind: str
    source_url: str
    notes: str = Field(min_length=20, max_length=4000)


class ActivationRequest(Strict):
    password: str
    otp: str = Field(default="",max_length=6)
    allocation: Decimal = Field(gt=0, le=2000)


class MfaBegin(Strict):
    password: str = Field(max_length=1024)


class MfaConfirm(Strict):
    code: str = Field(min_length=6,max_length=6)


class CapabilityRequest(Strict):
    password: str = Field(max_length=1024)
    otp: str = Field(default="",max_length=6)
    source_url: str = Field(max_length=2000)
    notes: str = Field(min_length=40,max_length=4000)
    spot_stop_order_type: str | None = None
    spot_trigger_field: str | None = None


class StatementRequest(Strict):
    password: str
    otp: str = Field(default="",max_length=6)
    fill_id: str = Field(max_length=200)
    statement_id: str = Field(min_length=8,max_length=200)
    fee_inr: Decimal = Field(ge=0)
    tds_inr: Decimal = Field(ge=0)


def create_app(store: Store | None = None, start_worker: bool = True) -> FastAPI:
    if store is None:
        from app.platform.configuration import require_runtime_configuration
        require_runtime_configuration()
    storage = store or Store(os.getenv("PLATFORM_DB_PATH", "data/platform.db"), os.getenv("DATABASE_URL", ""))
    if store is None:
        storage.enable_pool(2)
    platform = TradingPlatform(storage, os.getenv("TRADING_MODE", "PAPER"))
    auth = Authentication(storage)
    if os.getenv("ADMIN_PASSWORD") and not storage.list("users"):
        auth.create_owner(os.getenv("ADMIN_USERNAME", "admin"), os.environ["ADMIN_PASSWORD"])
    venues = VenueService(platform)
    deployment = LiveDeployment(platform, venues)
    from app.platform.execution_mode import ExecutionMode
    execution_mode = ExecutionMode(platform)
    worker = AutomationWorker(platform, venues, deployment)
    from app.platform.paper_setup import PaperSetup
    paper_setup = PaperSetup(platform, venues)
    from app.platform.feed_manager import FeedManager
    feeds=FeedManager(platform,venues)
    from app.platform.context_study import ContextStudy
    context_study=ContextStudy(platform,venues)
    from app.platform.upstox_auth import UpstoxAuthRenewal
    upstox_auth=UpstoxAuthRenewal(platform)

    @asynccontextmanager
    async def lifespan(application):
        try:
            reconciliation = platform.reconcile()
            if start_worker and reconciliation["healthy"]:
                await upstox_auth.start()
                await worker.start()
                await feeds.start()
            yield
        finally:
            try:
                await context_study.stop()
                await upstox_auth.stop()
                await paper_setup.stop()
                await worker.stop()
                await feeds.stop()
            finally:
                if store is None:
                    storage.close()

    app = FastAPI(title="Arixa Trading Research Platform", version="5.0.0", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.platform, app.state.auth, app.state.worker = platform, auth, worker
    app.state.upstox_auth=upstox_auth

    @app.exception_handler(TradingError)
    async def trading_error(request: Request, exc: TradingError):
        return JSONResponse({"error": exc.code, "detail": str(exc)}, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        # Validation errors must not reflect credential inputs to clients/logs.
        return JSONResponse({"detail": [{"loc": list(e["loc"]), "type": e["type"], "msg": e["msg"]} for e in exc.errors()]}, status_code=422)

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        await asyncio.to_thread(execution_mode.sync)
        try:
            too_large = int(request.headers.get("content-length", "0") or "0") > 5_000_000
        except ValueError:
            return JSONResponse({"error": "INVALID_CONTENT_LENGTH"}, status_code=400)
        if too_large:
            return JSONResponse({"error": "REQUEST_TOO_LARGE"}, status_code=413)
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            origin = request.headers.get("origin")
            allowed = {o.strip() for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000").split(",")}
            if origin and origin not in allowed:
                return JSONResponse({"error": "ORIGIN_REJECTED"}, status_code=403)
        result = await call_next(request)
        result.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin"})
        return result

    def owner(request: Request):
        session = auth.session(request.cookies.get("trading_session", ""))
        if not session:
            raise HTTPException(401, "Authentication required")
        if request.method not in {"GET", "HEAD", "OPTIONS"}:
            if session.get("role") != "owner":
                raise HTTPException(403,"Owner permission required")
            import hmac
            if not hmac.compare_digest(session["csrf"], request.headers.get("x-csrf-token", "")):
                raise HTTPException(403, "CSRF validation failed")
        return session

    @app.get("/health")
    def health():
        return {"healthy": True, "service": "trading-core", "version": "5.0.0", "mode": platform.mode.value, "revision": os.getenv("DEPLOYMENT_REVISION", "unversioned")}

    @app.get("/health/ready")
    def database_ready():
        try:
            with storage.transaction(False) as tx:
                healthy=tx.sql("SELECT 1").fetchone()[0]==1
            return {"healthy":healthy,"database":"reachable"}
        except Exception:
            return JSONResponse({"healthy":False,"database":"unavailable"},status_code=503)

    @app.get("/auth/setup-status")
    def setup_status():
        return {"owner_configured": bool(storage.list("users"))}

    @app.post("/auth/login")
    def login(body: Login, request: Request, response: Response):
        try:
            credentials = auth.login(body.username, body.password, request.client.host if request.client else "unknown",body.otp,body.recovery)
        except ValueError as exc:
            raise HTTPException(429, str(exc)) from exc
        if not credentials:
            raise HTTPException(401, "Invalid credentials")
        token, csrf = credentials
        response.set_cookie("trading_session", token, httponly=True, secure=os.getenv("APP_ENV") == "production", samesite="strict", max_age=28800, path="/")
        return {"username": body.username, "csrf": csrf, "expires_in": 28800}

    @app.get("/auth/me")
    def me(user=Depends(owner)):
        return {k: user[k] for k in ("username", "role", "csrf", "expires")}

    @app.post("/auth/logout")
    def logout(request: Request, response: Response, user=Depends(owner)):
        auth.logout(request.cookies.get("trading_session", ""))
        response.delete_cookie("trading_session", path="/")
        return {"logged_out": True}

    @app.get("/status")
    def status(user=Depends(owner)):
        return platform.snapshot()

    @app.get("/execution/mode")
    def mode_status(user=Depends(owner)):
        return execution_mode.status()

    @app.post("/execution/mode")
    def change_mode(body: ModeRequest, user=Depends(owner)):
        if body.mode == "LIVE":
            report = execution_mode.status(body.venues)
            if not report["can_start_live"]:
                return JSONResponse({"error":"LIVE_READINESS_NOT_ESTABLISHED","detail":"Real trading is blocked until the listed validations pass","readiness":report},status_code=409)
            if not storage.read("users",user["username"],{}).get("mfa_enabled") or not auth.reauthenticate(user["username"],body.password,body.otp):
                raise HTTPException(403,"Owner password and fresh authenticator code required")
        return execution_mode.switch(body.mode,body.venues,body.allocation,user["username"])

    @app.get("/auth/mfa/status")
    def mfa_status(user=Depends(owner)):
        row=storage.read("users",user["username"],{})
        return {"enabled":bool(row.get("mfa_enabled")),"recovery_codes_remaining":len(row.get("recovery_hashes",[]))}

    @app.post("/auth/mfa/begin")
    def mfa_begin(body:MfaBegin,user=Depends(owner)):
        return auth.begin_mfa(user["username"],body.password)

    @app.post("/auth/mfa/confirm")
    def mfa_confirm(body:MfaConfirm,user=Depends(owner)):
        result=auth.confirm_mfa(user["username"],body.code)
        if not result:
            raise HTTPException(403,"Invalid authenticator code")
        return result

    @app.get("/live/status")
    def live_status(user=Depends(owner)):
        collections={"accounts":"live_accounts","jobs":"live_jobs","positions":"live_positions","orders":"live_orders","fills":"live_fills","locks":"live_locks","supervisors":"deployment_capabilities","adjustments":"live_adjustments","risk":"live_risk_state"}
        with storage.transaction(False) as tx:
            tx.prefetch(collections.values())
            return {"mode":platform.mode.value,**{key:tx.all(collection) for key,collection in collections.items()},"pnl_status":"PROVISIONAL_UNTIL_ACTUAL_CHARGES_RECONCILED"}

    @app.get("/live/history")
    def live_history(venue: VenueName | None = None, from_date: str | None = None, to_date: str | None = None, limit: int = 100, offset: int = 0, user=Depends(owner)):
        from app.platform.trade_history import history
        return history(storage, venue, from_date, to_date, limit, offset)

    @app.get("/live/history.csv")
    def live_history_csv(venue: VenueName | None = None, from_date: str | None = None, to_date: str | None = None, offset: int = 0, user=Depends(owner)):
        from app.platform.trade_history import CSV_FIELDS, history
        result = history(storage, venue, from_date, to_date, 500, offset)
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for row in result["items"]:
            safe = {}
            for field in CSV_FIELDS:
                value = "" if row.get(field) is None else str(row[field])
                safe[field] = "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value
            writer.writerow(safe)
        return Response(output.getvalue(), media_type="text/csv", headers={"Content-Disposition": 'attachment; filename="real-trading-history.csv"', "X-History-Has-More": str(result["has_more"]).lower()})

    @app.post("/venues/UPSTOX/calendar")
    async def calendar(user=Depends(owner)):
        return await venues.calendar(user["username"])

    @app.get("/readiness")
    def readiness(user=Depends(owner)):
        return {"venues": [platform.readiness(v) for v in ("UPSTOX", "COINDCX")], "audit": storage.integrity(), "mode": platform.mode.value}

    @app.get("/records/{collection}")
    def records(collection: str, limit: int = 200, user=Depends(owner)):
        if collection not in {"orders", "fills", "positions", "trades", "ledger", "audit", "models", "backtests", "news", "decisions", "instruments", "policy_history", "reconciliations", "venue_health", "alerts", "equity_history", "live_orders", "live_positions", "live_fills", "live_ledger", "live_jobs", "live_adjustments", "deployment_capabilities", "news_extractions", "training_jobs", "drift"}:
            raise HTTPException(404, "Unknown collection")
        return {"items": storage.list(collection)[-max(1, min(limit, 2000)):]}

    @app.post("/instruments")
    def instrument(body: InstrumentRequest, user=Depends(owner)):
        return platform.add_instrument(body.model_dump(mode="json"), user["username"])

    @app.post("/paper/quote")
    def quote(body: QuoteRequest, user=Depends(owner)):
        if platform.mode not in {Mode.PAPER, Mode.REPLAY}:
            raise TradingError("PAPER_MODE_REQUIRED")
        return platform.ingest_quote(body.model_dump(mode="json"))

    @app.post("/paper/orders")
    def entry(body: EntryRequest, user=Depends(owner)):
        return platform.request_entry(body.model_dump(mode="json"), user["username"])

    @app.post("/orders/{order_id}/cancel")
    def cancel(order_id: str, user=Depends(owner)):
        return platform.cancel_order(order_id, user["username"])

    @app.post("/positions/{position_id}/close")
    def close(position_id: str, user=Depends(owner)):
        return platform.close_position(position_id, user["username"])

    @app.post("/control/{scope}/{action}")
    def control(scope: str, action: str, body: ControlRequest, user=Depends(owner)):
        if action == "rearm" and not auth.reauthenticate(user["username"], body.password or "",body.otp):
            raise HTTPException(403, "Password reauthentication required")
        return platform.set_control(scope, action, body.reason, user["username"])

    @app.post("/configuration/risk")
    def risk(body: RiskRequest, user=Depends(owner)):
        if not auth.reauthenticate(user["username"], body.password,body.otp):
            raise HTTPException(403, "Password reauthentication required")
        return platform.update_policy(body.changes, user["username"])

    @app.post("/configuration/costs/{venue}")
    def costs(venue: VenueName, body: CostRequest, user=Depends(owner)):
        return platform.set_costs(venue, body.model_dump(mode="json"), user["username"])

    @app.post("/reconcile")
    def reconcile(user=Depends(owner)):
        return platform.reconcile(user["username"])

    @app.post("/data/import")
    def import_data(body: CandleBatch, user=Depends(owner)):
        return import_candles(storage, body.rows, "USER_IMPORT_UNVERIFIED", user["username"])

    @app.get("/data/candles")
    def candles(venue: VenueName, instrument_id: str, timeframe: str = "15m", user=Depends(owner)):
        return {"items": dataset(storage, venue, instrument_id, timeframe)[-1000:]}

    @app.post("/models/train")
    def training(body: ResearchRequest, user=Depends(owner)):
        return train(storage, body.venue, body.instrument_id, body.timeframe, body.horizon, user["username"],body.family)

    @app.get("/research/context-study")
    def context_study_status(user=Depends(owner)):
        return context_study.status()

    @app.post("/research/context-study", status_code=202)
    async def start_context_study(body: ContextStudyRequest, user=Depends(owner)):
        if not auth.reauthenticate(user["username"],body.password.get_secret_value(),body.otp):
            raise HTTPException(403,"Reauthentication failed")
        return await context_study.start(body.days,body.require_context,user["username"])

    @app.post("/models/{model_id}/promote-paper")
    def promote(model_id: str, user=Depends(owner)):
        return promote_paper(storage, model_id, user["username"])

    @app.post("/backtests")
    def testing(body: ResearchRequest, user=Depends(owner)):
        return backtest(storage, body.venue, body.instrument_id, body.timeframe, user["username"], body.model_id)

    @app.post("/news")
    def news(body: NewsRequest, user=Depends(owner)):
        return ingest_news(storage, body.model_dump(mode="json"), user["username"])

    @app.get("/venues/status")
    def venue_status(user=Depends(owner)):
        from app.platform.contracts import aware
        items=storage.list("venue_health")
        for row in items:
            if row.get("venue")=="UPSTOX" and row.get("expires_at") and aware(row["expires_at"])<=datetime.now(timezone.utc):
                row.update(healthy=False,auth_state="AUTH_EXPIRED")
        return {"items":items}

    @app.post("/venues/{venue}/check")
    async def venue_check(venue: VenueName, user=Depends(owner)):
        return await venues.status(venue)

    @app.post("/venues/UPSTOX/paper-token")
    async def paper_market_data_token(body: PaperTokenRequest, user=Depends(owner)):
        if not auth.reauthenticate(user["username"], body.password.get_secret_value(), body.otp):
            raise HTTPException(403, "Reauthentication failed")
        from app.platform.paper_credentials import save_upstox_token
        return await save_upstox_token(platform, body.access_token.get_secret_value(), body.expires_at, user["username"], body.credential_kind)

    @app.get("/venues/UPSTOX/auto-auth")
    def upstox_auto_auth_status(user=Depends(owner)):
        if user.get('role')!='owner':raise HTTPException(403,'Owner permission required')
        return upstox_auth.status()

    @app.post("/venues/UPSTOX/auto-auth/configure")
    def upstox_auto_auth_configure(body: UpstoxAutoAuthRequest, user=Depends(owner)):
        if not auth.reauthenticate(user["username"],body.password.get_secret_value(),body.otp):
            raise HTTPException(403,"Reauthentication failed")
        return upstox_auth.configure(body.api_key.get_secret_value(),body.pin.get_secret_value(),body.totp_secret.get_secret_value(),body.enabled,user["username"])

    @app.post("/venues/UPSTOX/auto-auth/disable")
    def upstox_auto_auth_disable(body: BrokerAuthAction, user=Depends(owner)):
        if not auth.reauthenticate(user["username"],body.password.get_secret_value(),body.otp):
            raise HTTPException(403,"Reauthentication failed")
        return upstox_auth.disable(user["username"])

    @app.post("/venues/UPSTOX/auto-auth/renew")
    async def upstox_auto_auth_renew(body: BrokerAuthAction, user=Depends(owner)):
        if not await asyncio.to_thread(auth.reauthenticate,user["username"],body.password.get_secret_value(),body.otp):
            raise HTTPException(403,"Reauthentication failed")
        return await upstox_auth.run_once()

    @app.post("/venues/{venue}/sync")
    async def venue_sync(venue: VenueName, user=Depends(owner)):
        return await venues.sync(venue, user["username"])

    @app.post("/universe/{venue}/discover")
    async def universe_discover(venue: VenueName, limit: int = 10, user=Depends(owner)):
        return await venues.discover(venue, limit)

    @app.post("/data/backfill")
    async def historical(body: BackfillRequest, user=Depends(owner)):
        return await venues.backfill(body.venue, body.instrument_id, body.timeframe, user["username"], body.from_date, body.to_date)

    @app.get("/automation/status")
    def automation_status(user=Depends(owner)):
        with storage.transaction(False) as tx:
            tx.prefetch(("configuration","worker_status","paper_setup","paper_recovery"))
            from app.platform.portfolio import paper_limits
            return {"configuration":tx.get("configuration","automation",{"enabled":False,"watchlist":[]}),"worker":tx.get("worker_status","automation",{}),"setup":tx.get("paper_setup","latest",{}),"recovery":tx.all("paper_recovery"),"mode":platform.mode.value,"paper_portfolio":paper_limits(tx,tx.get("configuration","risk")),"watchlist_limits":{"per_venue":10,"total":20},"protection":tx.get("worker_status","paper_protection",{})}

    @app.post("/automation/paper/setup", status_code=202)
    async def prepare_automatic_paper(body: PaperSetupRequest, user=Depends(owner)):
        return paper_setup.start(body.venues, body.limit_per_venue, user["username"])

    @app.post("/automation")
    def automation(body: AutomationRequest, user=Depends(owner)):
        if platform.mode not in {Mode.PAPER, Mode.SHADOW, Mode.LIVE, Mode.LIVE_CANARY}:
            raise TradingError("PAPER_OR_SHADOW_REQUIRED")
        from app.platform.portfolio import validate_watchlist
        validate_watchlist(body.watchlist)
        for item in body.watchlist:
            if set(item) - {"venue", "instrument_id", "timeframe"} or item.get("venue") not in {"UPSTOX", "COINDCX"} or not storage.read("instruments", f'{item["venue"]}:{item.get("instrument_id", "")}'):
                raise TradingError("INVALID_WATCHLIST")
        with storage.transaction() as tx:
            tx.put("configuration", "automation", body.model_dump())
            if platform.mode == Mode.PAPER and not body.enabled:
                from app.platform.contracts import ACTIVE_ORDERS
                for order in tx.all("orders"):
                    if order["side"] == "BUY" and order["status"] in ACTIVE_ORDERS and order.get("model_version") not in {None, "none"}:
                        order.update(status="CANCELLED", reserved_cash="0")
                        tx.put("orders", order["id"], order)
                        tx.event(user["username"], "AUTOMATIC_PAPER_ENTRY_CANCELLED", {"order_id":order["id"]})
            tx.event(user["username"], "AUTOMATION_CONFIGURED", body.model_dump())
        return body.model_dump()

    @app.post("/automation/run-once")
    async def run_once(user=Depends(owner)):
        return await worker.run_once()

    @app.post("/live/execute")
    async def live_execution(body: ResearchRequest | None = None, user=Depends(owner)):
        if body is None or not platform.readiness(body.venue)["ready"]:
            raise HTTPException(409, {"reason": "LIVE_READINESS_NOT_ESTABLISHED", "venues": [platform.readiness(v) for v in ("UPSTOX", "COINDCX")]})
        return await deployment.evaluate(body.venue, body.instrument_id, body.timeframe, user["username"])

    @app.post("/live/{venue}/review")
    def review(venue: VenueName, body: EvidenceRequest, user=Depends(owner)):
        if not auth.reauthenticate(user["username"], body.password,body.otp):
            raise HTTPException(403, "Password reauthentication required")
        return deployment.add_review(venue, body.kind, body.source_url, body.notes, user["username"])

    @app.post("/live/{venue}/observe-account")
    async def observe_account(venue: VenueName, user=Depends(owner)):
        return await deployment.refresh_broker_account(venue)

    @app.post("/live/{venue}/activate")
    def activate(venue: VenueName, body: ActivationRequest, user=Depends(owner)):
        if not auth.reauthenticate(user["username"], body.password,body.otp):
            raise HTTPException(403, "Password reauthentication required")
        return deployment.activate(venue, str(body.allocation), user["username"])

    @app.post("/models/{model_id}/approve-live")
    def approve_live(model_id: str, body: Login, user=Depends(owner)):
        if body.username != user["username"] or not auth.reauthenticate(user["username"], body.password,body.otp):
            raise HTTPException(403, "Password reauthentication required")
        return deployment.approve_champion(model_id, user["username"])

    @app.post("/live/{venue}/native-stop-contract")
    def native_stop_contract(venue:VenueName,body:CapabilityRequest,user=Depends(owner)):
        if not auth.reauthenticate(user["username"],body.password,body.otp):
            raise HTTPException(403,"Password and configured MFA required")
        return deployment.verify_capability(venue,body.source_url,body.notes,user["username"],body.spot_stop_order_type,body.spot_trigger_field)

    @app.post("/live/jobs/{job_id}/exit")
    def live_exit(job_id:str,body:ControlRequest,user=Depends(owner)):
        from app.platform.protection import ProtectionSupervisor
        from types import SimpleNamespace
        job=storage.read("live_jobs",job_id)
        if not job:
            raise HTTPException(404,"Live job not found")
        ProtectionSupervisor(platform,SimpleNamespace(venue=job["venue"])).request_exit(job_id,body.reason,user["username"])
        return {"exit_requested":True,"job_id":job_id}

    @app.post("/live/statement-charge")
    def live_charge(body:StatementRequest,user=Depends(owner)):
        from app.platform.live_ledger import statement_charge
        if not auth.reauthenticate(user["username"],body.password,body.otp):
            raise HTTPException(403,"Password and configured MFA required")
        return statement_charge(storage,body.fill_id,body.statement_id,str(body.fee_inr),str(body.tds_inr),user["username"])

    @app.post("/live/{venue}/rearm")
    def live_rearm(venue:VenueName,body:ControlRequest,user=Depends(owner)):
        from app.platform.live_risk import risk_state
        from app.platform.contracts import aware
        if not auth.reauthenticate(user["username"],body.password or "",body.otp):
            raise HTTPException(403,"Password and configured MFA required")
        account=storage.read("live_accounts",venue,{})
        if not account.get("reconciled") or not account.get("checked_at") or (datetime.now(timezone.utc)-aware(account["checked_at"])).total_seconds()>10 or not storage.integrity()["healthy"]:
            raise TradingError("FRESH_RECONCILIATION_REQUIRED")
        jobs=[j for j in storage.list("live_jobs") if j["state"] not in {"CLOSED","ABORTED"}]
        if any(j["venue"]==venue for j in jobs):
            raise TradingError("LIVE_REARM_REQUIRES_FLAT_SETTLED_ACCOUNT")
        if any(risk_state(storage,s)["breaches"] or risk_state(storage,s)["unresolved_charges"] for s in (None,venue)):
            raise TradingError("LIVE_RISK_LIMIT_STILL_BREACHED")
        with storage.transaction() as tx:
            tx.put("live_locks",venue,{"latched":False,"reason":body.reason,"reviewed_by":user["username"],"ts":now()})
            for alert in tx.all("alerts"):
                if alert.get("venue")==venue and alert.get("active"):
                    alert.update(active=False,resolved_at=now(),resolved_by=user["username"])
                    tx.put("alerts",alert["id"],alert)
            for scope in ([venue,"GLOBAL"] if not jobs else [venue]):
                tx.put("controls",scope,{"scope":scope,"state":"ACTIVE","latched":False,"reason":body.reason,"ts":now()})
            tx.event(user["username"],"LIVE_LOCK_REARMED",{"venue":venue,"reason":body.reason})
        return {"rearmed":True,"venue":venue}

    @app.post("/configuration/costs/{venue}/verify")
    def verify_costs(venue:VenueName,body:EvidenceRequest,user=Depends(owner)):
        if body.kind != "fee_schedule" or not auth.reauthenticate(user["username"],body.password,body.otp):
            raise HTTPException(403,"Fee schedule review and reauthentication required")
        evidence=deployment.add_review(venue,body.kind,body.source_url,body.notes,user["username"])
        with storage.transaction() as tx:
            costs=tx.get("costs",venue)
            costs.update(verified=True,expires_at=evidence["expires_at"],evidence_id=evidence["id"])
            tx.put("costs",venue,costs)
            tx.event(user["username"],"LIVE_COST_SCHEDULE_ATTESTED",{"venue":venue,"version":costs["version"]})
        return costs

    @app.get("/export/{collection}.csv")
    def export(collection: str, user=Depends(owner)):
        if collection not in {"trades", "fills", "orders", "ledger", "live_fills", "live_orders", "live_ledger", "live_adjustments"}:
            raise HTTPException(404, "Export not available")
        rows = storage.list(collection)
        fields = sorted(set().union(*(row.keys() for row in rows))) if rows else ["id"]
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            safe = {}
            for key, value in row.items():
                text = str(value)
                safe[key] = "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text
            writer.writerow(safe)
        return Response(output.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="{collection}.csv"'})

    @app.get("/metrics")
    def metrics(user=Depends(owner)):
        snapshot = platform.snapshot()
        live=platform.mode in {Mode.LIVE,Mode.LIVE_CANARY}
        live_positions=sum(Decimal(p["quantity"])>0 for p in storage.list("live_positions"))
        return Response(f'trading_paper_equity_inr {snapshot["equity"]}\ntrading_paper_open_positions {len(snapshot["positions"])}\ntrading_live_mode {int(live)}\ntrading_live_open_positions {live_positions}\n', media_type="text/plain")

    @app.post("/paper/demo")
    def demonstration(user=Depends(owner)):
        return seed_demonstration(platform, user["username"])

    @app.get("/reports/{period}")
    def period_report(period: str, user=Depends(owner)):
        return report(platform, period)

    from app.platform.advanced_api import install
    install(app,storage,platform,auth,owner,venues,feeds)
    from app.platform.analysis_api import install as install_analysis
    install_analysis(app,storage,owner)
    return app


def seed_demonstration(platform: TradingPlatform, actor: str) -> dict:
    import math
    import random
    if platform.mode != Mode.PAPER:
        raise TradingError("PAPER_MODE_REQUIRED")
    rng = random.Random(42)
    start = datetime.now(timezone.utc).replace(second=0, microsecond=0) - timedelta(minutes=15 * 650)
    result = []
    for venue, instrument in (("UPSTOX", "PAPER_EQ"), ("COINDCX", "PAPER_COIN")):
        platform.add_instrument({"venue": venue, "instrument_id": instrument, "symbol": instrument, "tick_size": "0.01", "qty_step": "1" if venue == "UPSTOX" else "0.001", "min_qty": "1" if venue == "UPSTOX" else "0.001", "min_notional": "1", "active": True, "source": "SYNTHETIC_REPLAY", "quote_asset": "INR"}, actor)
        price, rows = 100.0, []
        for i in range(640):
            opened = price
            price *= 1 + 0.001 * math.sin(i / 20) + rng.uniform(-0.003, 0.003)
            rows.append({"venue": venue, "instrument_id": instrument, "timeframe": "15m", "ts": (start + timedelta(minutes=15 * i)).isoformat(), "open": str(round(opened, 4)), "high": str(round(max(opened, price) * 1.002, 4)), "low": str(round(min(opened, price) * 0.998, 4)), "close": str(round(price, 4)), "volume": "10000"})
        import_candles(platform.store, rows, "SYNTHETIC_REPLAY", actor)
        platform.ingest_quote({"venue": venue, "instrument_id": instrument, "bid": "99.98", "ask": "100", "available_quantity": "10000", "ts": now(), "event_id": str(uuid4())})
        result.append({"venue": venue, "instrument_id": instrument, "candles": len(rows)})
    return {"source": "SYNTHETIC_REPLAY", "items": result, "note": "Synthetic fixtures demonstrate functionality; results are not economic evidence"}


app = create_app()
