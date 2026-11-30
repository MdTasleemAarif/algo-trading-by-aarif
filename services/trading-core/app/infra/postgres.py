from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from decimal import Decimal
import json
from typing import Any, Iterable

from app.domain.market import Candle, FeatureVector, Instrument, ReconciliationReport
from app.domain.types import OrderPlan, OrderResult, Prediction, RiskDecision, TradeIntent


def _json_default(value: Any) -> Any:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if hasattr(value, "value"):
        return value.value
    return str(value)


class PostgresRepository:
    """Persistent repository using asyncpg, imported lazily for testability."""

    def __init__(self, database_url: str) -> None:
        if not database_url:
            raise ValueError("database_url is required")
        self.database_url = database_url
        self.pool = None

    async def connect(self) -> None:
        if self.pool is not None:
            return
        import asyncpg  # lazy: unit tests can run without DB dependency installed
        self.pool = await asyncpg.create_pool(self.database_url, min_size=1, max_size=10, command_timeout=15)

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()
            self.pool = None

    async def ping(self) -> bool:
        await self.connect()
        assert self.pool is not None
        return bool(await self.pool.fetchval("SELECT 1"))

    async def upsert_instruments(self, instruments: Iterable[Instrument]) -> int:
        await self.connect(); assert self.pool is not None
        rows = list(instruments)
        if not rows:
            return 0
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.executemany(
                    """
                    INSERT INTO instruments(venue,instrument_id,symbol,base_asset,quote_asset,tick_size,qty_step,min_qty,min_notional,active,metadata,updated_at)
                    VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11::jsonb,NOW())
                    ON CONFLICT(venue,instrument_id) DO UPDATE SET
                      symbol=EXCLUDED.symbol,base_asset=EXCLUDED.base_asset,quote_asset=EXCLUDED.quote_asset,
                      tick_size=EXCLUDED.tick_size,qty_step=EXCLUDED.qty_step,min_qty=EXCLUDED.min_qty,
                      min_notional=EXCLUDED.min_notional,active=EXCLUDED.active,metadata=EXCLUDED.metadata,updated_at=NOW()
                    """,
                    [(i.venue.value,i.instrument_id,i.symbol,i.base_asset,i.quote_asset,i.tick_size,i.qty_step,i.min_qty,i.min_notional,i.active,json.dumps(i.metadata,default=_json_default)) for i in rows],
                )
        return len(rows)

    async def get_instrument(self, venue: str, instrument_id: str) -> dict[str, Any] | None:
        await self.connect(); assert self.pool is not None
        row = await self.pool.fetchrow(
            "SELECT * FROM instruments WHERE venue=$1 AND instrument_id=$2", venue, instrument_id
        )
        return dict(row) if row else None

    async def active_instruments(self, venue: str, limit: int = 500) -> list[dict[str, Any]]:
        await self.connect(); assert self.pool is not None
        rows = await self.pool.fetch(
            "SELECT * FROM instruments WHERE venue=$1 AND active=TRUE ORDER BY symbol LIMIT $2", venue, limit
        )
        return [dict(r) for r in rows]

    async def save_candles(self, candles: Iterable[Candle]) -> int:
        await self.connect(); assert self.pool is not None
        rows = list(candles)
        if not rows: return 0
        await self.pool.executemany(
            """
            INSERT INTO candles(venue,instrument_id,timeframe,ts,open,high,low,close,volume)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9)
            ON CONFLICT(venue,instrument_id,timeframe,ts) DO UPDATE SET
              open=EXCLUDED.open,high=EXCLUDED.high,low=EXCLUDED.low,close=EXCLUDED.close,volume=EXCLUDED.volume
            """,
            [(c.venue.value,c.instrument_id,c.timeframe,c.ts,c.open,c.high,c.low,c.close,c.volume) for c in rows],
        )
        return len(rows)

    async def load_candles(self, venue: str, instrument_id: str, timeframe: str, limit: int = 500) -> list[dict[str, Any]]:
        await self.connect(); assert self.pool is not None
        rows = await self.pool.fetch(
            """SELECT * FROM candles WHERE venue=$1 AND instrument_id=$2 AND timeframe=$3 ORDER BY ts DESC LIMIT $4""",
            venue, instrument_id, timeframe, limit,
        )
        return [dict(r) for r in reversed(rows)]

    async def save_feature(self, feature: FeatureVector) -> None:
        await self.connect(); assert self.pool is not None
        await self.pool.execute(
            """
            INSERT INTO feature_snapshots(venue,instrument_id,timeframe,ts,feature_version,values)
            VALUES($1,$2,$3,$4,$5,$6::jsonb)
            ON CONFLICT(venue,instrument_id,timeframe,ts,feature_version) DO UPDATE SET values=EXCLUDED.values
            """,
            feature.venue.value,feature.instrument_id,feature.timeframe,feature.ts,feature.feature_version,json.dumps(feature.values),
        )

    async def save_prediction(self, p: Prediction) -> None:
        await self.connect(); assert self.pool is not None
        await self.pool.execute(
            """
            INSERT INTO predictions(prediction_id,venue,instrument_id,model_version,feature_version,prediction_ts,p_up,p_flat,p_down,expected_return,expected_downside,uncertainty,payload)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,'{}'::jsonb) ON CONFLICT(prediction_id) DO NOTHING
            """,
            p.prediction_id,p.venue.value,p.instrument_id,p.model_version,p.feature_version,p.timestamp,p.p_up,p.p_flat,p.p_down,p.expected_return_pct,p.expected_downside_pct,p.uncertainty,
        )

    async def save_intent(self, intent: TradeIntent) -> None:
        await self.connect(); assert self.pool is not None
        await self.pool.execute(
            """
            INSERT INTO trade_intents(trade_id,decision_id,venue,instrument_id,side,reference_price,proposed_quantity,stop_price,target_price,expected_net_return,uncertainty,strategy_version,prediction_id,created_at)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,NOW()) ON CONFLICT(trade_id) DO NOTHING
            """,
            intent.trade_id,intent.decision_id,intent.venue.value,intent.instrument_id,intent.side.value,intent.reference_price,intent.proposed_quantity,intent.stop_price,intent.target_price,intent.expected_net_return_pct,intent.uncertainty,intent.strategy_version,intent.prediction_id,
        )

    async def save_risk(self, trade_id, venue: str, risk: RiskDecision, snapshot: dict[str, Any] | None = None) -> None:
        await self.connect(); assert self.pool is not None
        await self.pool.execute(
            """
            INSERT INTO risk_decisions(risk_decision_id,trade_id,venue,decision,reason_code,approved_quantity,snapshot)
            VALUES($1,$2,$3,$4,$5,$6,$7::jsonb) ON CONFLICT(risk_decision_id) DO NOTHING
            """,
            risk.risk_decision_id,trade_id,venue,risk.decision.value,risk.reason_code,risk.approved_quantity,json.dumps(snapshot or risk.metadata,default=_json_default),
        )

    async def save_order_plan(self, plan: OrderPlan, status: str = "PLANNED") -> None:
        await self.connect(); assert self.pool is not None
        await self.pool.execute(
            """
            INSERT INTO orders(internal_order_id,client_order_id,trade_id,venue,instrument_id,side,order_type,quantity,price,purpose,status)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11)
            ON CONFLICT(client_order_id) DO NOTHING
            """,
            plan.internal_order_id,plan.client_order_id,plan.trade_id,plan.venue.value,plan.instrument_id,plan.side.value,plan.order_type.value,plan.quantity,plan.price,plan.purpose,status,
        )

    async def update_order_result(self, result: OrderResult) -> None:
        await self.connect(); assert self.pool is not None
        await self.pool.execute(
            """UPDATE orders SET venue_order_id=$2,status=$3,raw=$4::jsonb,updated_at=NOW() WHERE internal_order_id=$1""",
            result.internal_order_id,result.venue_order_id,result.status.value,json.dumps(result.raw,default=_json_default),
        )
        await self.pool.execute(
            """INSERT INTO order_events(internal_order_id,event_type,payload) VALUES($1,$2,$3::jsonb)""",
            result.internal_order_id,result.status.value,json.dumps(result.raw,default=_json_default),
        )

    async def open_orders(self, venue: str) -> list[dict[str, Any]]:
        await self.connect(); assert self.pool is not None
        rows = await self.pool.fetch(
            """SELECT * FROM orders WHERE venue=$1 AND status IN ('SUBMITTING','SUBMITTED','ACKNOWLEDGED','PARTIALLY_FILLED','UNKNOWN','RECONCILIATION_REQUIRED') ORDER BY created_at""",
            venue,
        )
        return [dict(r) for r in rows]

    async def save_reconciliation(self, report: ReconciliationReport) -> None:
        await self.connect(); assert self.pool is not None
        payload = [asdict(i) for i in report.issues]
        await self.pool.execute(
            """INSERT INTO reconciliation_runs(venue,healthy,issues,checked_at) VALUES($1,$2,$3::jsonb,$4)""",
            report.venue.value,report.healthy,json.dumps(payload,default=_json_default),report.checked_at,
        )

    async def register_model(self, venue: str, name: str, version: str, status: str, feature_version: str, artifact_uri: str, sha256: str, metrics: dict[str, Any]) -> str:
        from uuid import uuid4
        await self.connect(); assert self.pool is not None
        model_id = uuid4()
        await self.pool.execute(
            """
            INSERT INTO model_registry(model_id,venue,name,version,status,feature_version,artifact_uri,artifact_sha256,metrics)
            VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb)
            ON CONFLICT(venue,name,version) DO UPDATE SET status=EXCLUDED.status,artifact_uri=EXCLUDED.artifact_uri,artifact_sha256=EXCLUDED.artifact_sha256,metrics=EXCLUDED.metrics
            """,
            model_id,venue,name,version,status,feature_version,artifact_uri,sha256,json.dumps(metrics,default=_json_default),
        )
        return str(model_id)

    async def save_account_snapshot(self, venue: str, equity: Decimal, available_cash: Decimal, realized_pnl: Decimal = Decimal("0"), unrealized_pnl: Decimal = Decimal("0")) -> None:
        from datetime import timezone
        await self.connect(); assert self.pool is not None
        await self.pool.execute(
            """INSERT INTO account_snapshots(venue,ts,equity,available_cash,realized_pnl,unrealized_pnl) VALUES($1,NOW(),$2,$3,$4,$5)""",
            venue,equity,available_cash,realized_pnl,unrealized_pnl,
        )

    async def audit(self, actor: str, action: str, resource_type: str, resource_id: str | None = None, payload: dict[str, Any] | None = None) -> None:
        await self.connect(); assert self.pool is not None
        await self.pool.execute(
            """INSERT INTO audit_logs(actor,action,resource_type,resource_id,payload) VALUES($1,$2,$3,$4,$5::jsonb)""",
            actor,action,resource_type,resource_id,json.dumps(payload or {},default=_json_default),
        )

    async def get_open_positions(self, venue: str | None = None, instrument_id: str | None = None) -> list[dict[str, Any]]:
        await self.connect(); assert self.pool is not None
        clauses = ["status='OPEN'"]
        args: list[Any] = []
        if venue is not None:
            args.append(venue); clauses.append(f"venue=${len(args)}")
        if instrument_id is not None:
            args.append(instrument_id); clauses.append(f"instrument_id=${len(args)}")
        sql = "SELECT * FROM positions WHERE " + " AND ".join(clauses) + " ORDER BY opened_at"
        rows = await self.pool.fetch(sql, *args)
        return [dict(r) for r in rows]

    async def has_active_entry(self, venue: str, instrument_id: str) -> bool:
        await self.connect(); assert self.pool is not None
        found = await self.pool.fetchval(
            """SELECT EXISTS(
                 SELECT 1 FROM orders
                 WHERE venue=$1 AND instrument_id=$2 AND purpose='ENTRY'
                   AND status IN ('PLANNED','RISK_APPROVED','SUBMITTING','SUBMITTED','ACKNOWLEDGED','PARTIALLY_FILLED','UNKNOWN','RECONCILIATION_REQUIRED')
               )""",
            venue, instrument_id,
        )
        return bool(found)

    async def has_active_exit(self, trade_id) -> bool:
        await self.connect(); assert self.pool is not None
        found = await self.pool.fetchval(
            """SELECT EXISTS(
                 SELECT 1 FROM orders
                 WHERE trade_id=$1 AND purpose='EXIT'
                   AND status IN ('PLANNED','RISK_APPROVED','SUBMITTING','SUBMITTED','ACKNOWLEDGED','PARTIALLY_FILLED','UNKNOWN','RECONCILIATION_REQUIRED')
               )""",
            trade_id,
        )
        return bool(found)

    async def get_trade_intent(self, trade_id) -> dict[str, Any] | None:
        await self.connect(); assert self.pool is not None
        row = await self.pool.fetchrow("SELECT * FROM trade_intents WHERE trade_id=$1", trade_id)
        return dict(row) if row else None

    async def get_order_row(self, internal_order_id) -> dict[str, Any] | None:
        await self.connect(); assert self.pool is not None
        row = await self.pool.fetchrow("SELECT * FROM orders WHERE internal_order_id=$1", internal_order_id)
        return dict(row) if row else None

    async def mark_order_status(self, internal_order_id, status: str, raw: dict[str, Any] | None = None, venue_order_id: str | None = None) -> None:
        await self.connect(); assert self.pool is not None
        await self.pool.execute(
            """UPDATE orders SET status=$2, raw=COALESCE($3::jsonb,raw), venue_order_id=COALESCE($4,venue_order_id), updated_at=NOW()
               WHERE internal_order_id=$1""",
            internal_order_id, status, json.dumps(raw,default=_json_default) if raw is not None else None, venue_order_id,
        )
        await self.pool.execute(
            "INSERT INTO order_events(internal_order_id,event_type,payload) VALUES($1,$2,$3::jsonb)",
            internal_order_id, status, json.dumps(raw or {},default=_json_default),
        )

    async def open_position_from_order(self, order: dict[str, Any], fill_price: Decimal, filled_quantity: Decimal) -> str:
        from uuid import NAMESPACE_URL, uuid5
        await self.connect(); assert self.pool is not None
        intent = await self.get_trade_intent(order["trade_id"])
        if intent is None:
            raise ValueError(f"missing trade intent for {order['trade_id']}")
        position_id = uuid5(NAMESPACE_URL, f"trading-position:{order['trade_id']}")
        metadata = {"entry_order_id": str(order["internal_order_id"]), "client_order_id": order["client_order_id"]}
        await self.pool.execute(
            """INSERT INTO positions(position_id,trade_id,venue,instrument_id,quantity,average_entry,stop_price,target_price,last_price,status,opened_at,metadata)
               VALUES($1,$2,$3,$4,$5,$6,$7,$8,$6,'OPEN',NOW(),$9::jsonb)
               ON CONFLICT(trade_id) DO UPDATE SET quantity=EXCLUDED.quantity,average_entry=EXCLUDED.average_entry,last_price=EXCLUDED.last_price,status='OPEN',metadata=positions.metadata||EXCLUDED.metadata""",
            position_id, order["trade_id"], order["venue"], order["instrument_id"], filled_quantity, fill_price,
            intent["stop_price"], intent["target_price"], json.dumps(metadata),
        )
        model_version = "unknown"
        prediction_id = intent.get("prediction_id")
        if prediction_id:
            value = await self.pool.fetchval("SELECT model_version FROM predictions WHERE prediction_id=$1", prediction_id)
            if value: model_version = str(value)
        await self.pool.execute(
            """INSERT INTO trades(trade_id,venue,instrument_id,strategy_version,model_version,entry_ts,status,metadata)
               VALUES($1,$2,$3,$4,$5,NOW(),'OPEN',$6::jsonb)
               ON CONFLICT(trade_id) DO UPDATE SET entry_ts=COALESCE(trades.entry_ts,EXCLUDED.entry_ts),status='OPEN'""",
            order["trade_id"], order["venue"], order["instrument_id"], intent["strategy_version"], model_version, json.dumps(metadata),
        )
        return str(position_id)

    async def update_position_mark(self, position_id, price: Decimal) -> None:
        await self.connect(); assert self.pool is not None
        await self.pool.execute("UPDATE positions SET last_price=$2 WHERE position_id=$1 AND status='OPEN'", position_id, price)

    async def close_position_from_order(self, order: dict[str, Any], exit_price: Decimal, filled_quantity: Decimal, fees: Decimal = Decimal('0'), slippage: Decimal = Decimal('0')) -> None:
        await self.connect(); assert self.pool is not None
        pos = await self.pool.fetchrow("SELECT * FROM positions WHERE trade_id=$1 AND status='OPEN'", order["trade_id"])
        if not pos:
            return
        qty = min(Decimal(str(pos["quantity"])), filled_quantity)
        gross = (exit_price - Decimal(str(pos["average_entry"]))) * qty
        net = gross - fees - slippage
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute(
                    """UPDATE positions SET status='CLOSED',closed_at=NOW(),last_price=$2,realized_pnl=$3,metadata=metadata||$4::jsonb
                       WHERE position_id=$1""",
                    pos["position_id"], exit_price, net, json.dumps({"exit_order_id": str(order["internal_order_id"])}),
                )
                await conn.execute(
                    """UPDATE trades SET exit_ts=NOW(),gross_pnl=$2,fees=$3,slippage=$4,net_pnl=$5,status='CLOSED',metadata=metadata||$6::jsonb
                       WHERE trade_id=$1""",
                    order["trade_id"], gross, fees, slippage, net, json.dumps({"exit_price": str(exit_price)}),
                )

    async def risk_stats(self, venue: str) -> dict[str, Any]:
        await self.connect(); assert self.pool is not None
        daily = await self.pool.fetchval("SELECT COALESCE(SUM(net_pnl),0) FROM trades WHERE venue=$1 AND status='CLOSED' AND exit_ts >= date_trunc('day', NOW())", venue)
        rolling = await self.pool.fetchval("SELECT COALESCE(SUM(net_pnl),0) FROM trades WHERE venue=$1 AND status='CLOSED' AND exit_ts >= NOW()-INTERVAL '24 hours'", venue)
        weekly = await self.pool.fetchval("SELECT COALESCE(SUM(net_pnl),0) FROM trades WHERE venue=$1 AND status='CLOSED' AND exit_ts >= NOW()-INTERVAL '7 days'", venue)
        total_positions = await self.pool.fetchval("SELECT COUNT(*) FROM positions WHERE status='OPEN'")
        venue_positions = await self.pool.fetchval("SELECT COUNT(*) FROM positions WHERE venue=$1 AND status='OPEN'", venue)
        recent = await self.pool.fetch("SELECT net_pnl FROM trades WHERE venue=$1 AND status='CLOSED' ORDER BY exit_ts DESC LIMIT 20", venue)
        consecutive_losses = 0
        for row in recent:
            if Decimal(str(row["net_pnl"])) < 0: consecutive_losses += 1
            else: break
        peak = await self.pool.fetchval("SELECT MAX(equity) FROM account_snapshots WHERE venue=$1", venue)
        return {
            "daily_pnl": Decimal(str(daily or 0)), "rolling_24h_pnl": Decimal(str(rolling or 0)),
            "weekly_pnl": Decimal(str(weekly or 0)), "open_positions_total": int(total_positions or 0),
            "open_positions_venue": int(venue_positions or 0), "consecutive_losses": consecutive_losses,
            "peak_equity": Decimal(str(peak or 0)),
        }

    async def get_model(self, model_id) -> dict[str, Any] | None:
        await self.connect(); assert self.pool is not None
        row = await self.pool.fetchrow("SELECT * FROM model_registry WHERE model_id=$1", model_id)
        return dict(row) if row else None

    async def latest_models(self, venue: str) -> list[dict[str, Any]]:
        await self.connect(); assert self.pool is not None
        rows = await self.pool.fetch("SELECT * FROM model_registry WHERE venue=$1 ORDER BY created_at DESC LIMIT 50", venue)
        return [dict(r) for r in rows]

    async def promote_model(self, venue: str, model_id, status: str = 'CHAMPION') -> None:
        await self.connect(); assert self.pool is not None
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("UPDATE model_registry SET status='RETIRED' WHERE venue=$1 AND status='CHAMPION'", venue)
                await conn.execute("UPDATE model_registry SET status=$3 WHERE venue=$1 AND model_id=$2", venue, model_id, status)

    async def control_state(self, scope: str) -> str:
        await self.connect(); assert self.pool is not None
        value = await self.pool.fetchval("SELECT state FROM system_controls WHERE scope=$1", scope)
        return str(value or "ACTIVE")

    async def trading_allowed(self, venue: str) -> bool:
        global_state = await self.control_state("GLOBAL")
        venue_state = await self.control_state(venue)
        return global_state == "ACTIVE" and venue_state == "ACTIVE"

    async def set_control_state(self, scope: str, state: str, reason: str, actor: str = "admin") -> None:
        if scope not in {"GLOBAL", "UPSTOX", "COINDCX"}:
            raise ValueError("invalid control scope")
        if state not in {"ACTIVE", "PAUSED", "KILLED"}:
            raise ValueError("invalid control state")
        await self.connect(); assert self.pool is not None
        await self.pool.execute(
            """INSERT INTO system_controls(scope,state,reason,updated_at) VALUES($1,$2,$3,NOW())
               ON CONFLICT(scope) DO UPDATE SET state=EXCLUDED.state,reason=EXCLUDED.reason,updated_at=NOW()""",
            scope,state,reason,
        )
        await self.audit(actor, f"CONTROL_{state}", "system_control", scope, {"reason": reason})

    async def control_snapshot(self) -> dict[str, dict[str, Any]]:
        await self.connect(); assert self.pool is not None
        rows = await self.pool.fetch("SELECT scope,state,reason,updated_at FROM system_controls ORDER BY scope")
        return {str(r["scope"]): {"state": str(r["state"]), "reason": r["reason"], "updated_at": r["updated_at"].isoformat()} for r in rows}
