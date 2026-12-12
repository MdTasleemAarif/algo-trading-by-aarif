from __future__ import annotations

import hashlib
import math
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

import numpy as np

from app.domain.market import Candle
from app.domain.types import Venue
from app.market_data.features import FEATURE_VERSION, compute_features
from app.platform.contracts import TradingError, aware, floor_step, money
from app.platform.store import Store, canonical, now
from app.platform.signal_validation import validate_signal

TIMEFRAMES = {"1m": 60, "3m": 180, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}


def candle(row: dict) -> Candle:
    return Candle(Venue(row["venue"]), row["instrument_id"], row["timeframe"], aware(row["ts"]), *(money(row[k], True) for k in ("open", "high", "low", "close")), money(row["volume"]))


def model_uses_candle(model: dict, row: dict) -> bool:
    """Paper lineage includes fitting, calibration and holdout, not future bars."""
    if model.get("live_eligible") or model.get("status") == "APPROVED_CHAMPION":
        return True  # Live approvals retain conservative data-revision handling.
    if model.get("status") == "RETIRED":
        return False
    try:
        scope = model.get("data_scope")
        if scope:
            first, last = aware(scope["first_ts"]), aware(scope["last_ts"])
            if first > last:
                return True
            return first <= aware(row["ts"]) <= last
        # Legacy paper models cannot have seen a candle closed after creation.
        return aware(row["available_at"]) <= aware(model["ts"])
    except (KeyError, TypeError, ValueError, TradingError):
        return True  # Unknown provenance must fail closed.


def invalidate_models(tx, row, key, reason, models=None):
    for model in tx.all("models") if models is None else models:
        if (model["venue"], model["instrument_id"], model["timeframe"]) != (row["venue"], row["instrument_id"], row["timeframe"]):
            continue
        if model.get("status")!="REVALIDATION_REQUIRED" and model_uses_candle(model, row):
            model.update(previous_status=model.get("status"), status="REVALIDATION_REQUIRED", live_eligible=False,
                         data_revision_at=now(), data_revision_key=key, revalidation_reason=reason)
            tx.put("models", model["id"], model)


def touch_candle_generation(tx, venue, instrument, timeframe):
    key=f"{venue}:{instrument}:{timeframe}"
    previous=tx.get("candle_generations",key,{"version":0})
    tx.put("candle_generations",key,{"key":key,"version":previous["version"]+1,"updated_at":now()})


def import_candles(store: Store, rows: list[dict], source: str, actor: str) -> dict:
    if not 1 <= len(rows) <= 20000:
        raise TradingError("CANDLE_BATCH_LIMIT")
    parsed = []
    identities = set()
    for row in rows:
        if row["timeframe"] not in TIMEFRAMES:
            raise TradingError("UNSUPPORTED_TIMEFRAME")
        c = candle(row)
        if c.high < max(c.open, c.close) or c.low > min(c.open, c.close) or c.low > c.high or c.volume < 0:
            raise TradingError("INVALID_OHLCV")
        available = aware(row.get("available_at") or (c.ts + timedelta(seconds=TIMEFRAMES[c.timeframe])).isoformat())
        if available < c.ts + timedelta(seconds=TIMEFRAMES[c.timeframe]) or available > datetime.now(timezone.utc):
            raise TradingError("CANDLE_NOT_CLOSED_OR_FUTURE")
        item = {**row, "ts": c.ts.isoformat(), "available_at": available.isoformat(), "source": source, "ingested_at": now()}
        for key in ("open", "high", "low", "close", "volume"):
            item[key] = str(money(item[key]))
        key = f'{c.venue.value}:{c.instrument_id}:{c.timeframe}:{c.ts.isoformat()}'
        if key in identities:
            raise TradingError("DUPLICATE_CANDLE_IN_BATCH")
        identities.add(key)
        parsed.append((key, item))
    with store.transaction() as tx:
        tx.prefetch(("candles","candle_resolutions","candle_revisions","models","candle_generations"))
        model_groups={}
        for model in tx.all("models"):
            model_groups.setdefault((model["venue"],model["instrument_id"],model["timeframe"]),[]).append(model)
        changed_datasets=set()
        if len(tx.all("candles")) + sum(tx.get("candles",key) is None for key,_ in parsed) > 100000:
            raise TradingError("LOCAL_RESEARCH_STORAGE_LIMIT", "Export/archive older datasets before ingesting more")
        new_candles = []
        revisions, resolutions = [], []
        for key, item in parsed:
            previous = tx.get("candles", key)
            resolution = tx.get("candle_resolutions",key)
            if previous and resolution:
                previous = tx.get("candle_revisions",resolution["revision_key"],previous)
            numeric = ("open", "high", "low", "close", "volume")
            changed = previous and any(money(previous[k]) != money(item[k]) for k in numeric)
            if previous and (changed or previous["source"] != item["source"]):
                # Corrections are retained separately; never overwrite historical evidence.
                revisions.append((f"{key}:{item['ingested_at']}", item))
                if source=="VENUE_BACKFILL":
                    resolutions.append((key,{"key":key,"revision_key":f"{key}:{item['ingested_at']}","resolved_at":now(),"source":"VERIFIED_VENUE_REPAIR"}))
                    if changed:
                        invalidate_models(tx, item, key, "CAPTURED_CANDLE_REVISED",model_groups.get((item["venue"],item["instrument_id"],item["timeframe"]),[]))
                    changed_datasets.add((item["venue"],item["instrument_id"],item["timeframe"]))
                continue
            if not previous:
                new_candles.append((key,item))
                invalidate_models(tx, item, key, "CAPTURED_HISTORY_GAP_FILLED",model_groups.get((item["venue"],item["instrument_id"],item["timeframe"]),[]))
                changed_datasets.add((item["venue"],item["instrument_id"],item["timeframe"]))
        tx.put_many("candle_revisions",revisions)
        tx.put_many("candle_resolutions",resolutions)
        tx.put_many("candles",new_candles)
        for venue,instrument,timeframe in changed_datasets:touch_candle_generation(tx,venue,instrument,timeframe)
        tx.event(actor, "CANDLES_IMPORTED", {"count": len(parsed), "source": source})
    return {"received": len(parsed), "source": source, "revision_policy": "first-observation-immutable"}


def dataset(store: Store, venue: str, instrument: str, timeframe: str) -> list[dict]:
    return datasets(store,venue,instrument).get(timeframe,[])


def datasets(store: Store, venue: str, instrument: str) -> dict[str,list[dict]]:
    """Read the instrument's corrected history for all timeframes consistently."""
    with store.transaction(False) as tx:
        tx.prefetch(("candles","candle_resolutions","candle_revisions"))
        return transaction_datasets(tx, venue, instrument)


def transaction_datasets(tx, venue: str, instrument: str) -> dict[str,list[dict]]:
    """Also usable under the promotion writer lock to fence data changes."""
    rows=[r for r in tx.all("candles") if r["venue"]==venue and r["instrument_id"]==instrument]
    resolutions={r["key"]:r for r in tx.all("candle_resolutions")}
    revisions={f'{r["venue"]}:{r["instrument_id"]}:{r["timeframe"]}:{r["ts"]}:{r["ingested_at"]}':r for r in tx.all("candle_revisions")}
    for i,row in enumerate(rows):
        key=f'{venue}:{instrument}:{row["timeframe"]}:{row["ts"]}'
        if key in resolutions:
            revision_key=resolutions[key]["revision_key"]
            selected=revisions.get(revision_key)
            if selected:rows[i]=selected
    result={}
    for row in sorted(rows,key=lambda r:r["ts"]):result.setdefault(row["timeframe"],[]).append(row)
    return result


def samples(rows: list[dict], horizon: int = 5, cost_pct: float = 0.3) -> tuple[np.ndarray, np.ndarray, list[str], list[int]]:
    if not 1 <= horizon <= 100:
        raise TradingError("INVALID_HORIZON")
    cs = [candle(r) for r in rows]
    features, labels, indices, names = [], [], [], []
    for i in range(40, len(cs) - horizon - 1):
        decision_at = aware(rows[i - 1]["available_at"])
        # Features need to have become available before this next-bar entry.
        if any(aware(r["available_at"]) > decision_at for r in rows[i - 40:i]):
            continue
        entry = float(cs[i].open)
        future = float(cs[i + horizon].close)
        fv = compute_features(cs[i - 40:i])
        names = sorted(fv.values)
        features.append([fv.values[n] for n in names])
        labels.append((future / entry - 1) * 100 - cost_pct)
        indices.append(i)
    if not features:
        raise TradingError("INSUFFICIENT_DATA")
    return np.asarray(features, dtype=float), np.asarray(labels, dtype=float), names, indices


def sigmoid(x):
    return 1 / (1 + np.exp(-np.clip(x, -30, 30)))


def fit(x: np.ndarray, returns: np.ndarray) -> dict:
    mean = x.mean(axis=0)
    scale = np.maximum(x.std(axis=0), 1e-6)
    z = np.clip((x - mean) / scale, -10, 10)
    z = np.column_stack((np.ones(len(z)), z))
    labels = (returns > 0).astype(float)
    if len(set(labels)) < 2:
        raise TradingError("SINGLE_CLASS_TRAINING_DATA")
    weights = np.zeros(z.shape[1])
    for _ in range(350):
        weights -= 0.05 * (z.T @ (sigmoid(z @ weights) - labels) / len(z) + 0.01 * weights)
    ridge = np.linalg.solve(z.T @ z + np.eye(z.shape[1]) * 10, z.T @ returns)
    downside=np.linalg.solve(z.T@z+np.eye(z.shape[1])*10,z.T@np.minimum(returns,0))
    volatility=np.linalg.solve(z.T@z+np.eye(z.shape[1])*10,z.T@np.abs(returns))
    residual=returns-z@ridge
    return {"mean": mean.tolist(), "scale": scale.tolist(), "weights": weights.tolist(), "return_weights": ridge.tolist(),"downside_weights":downside.tolist(),"volatility_weights":volatility.tolist(),"residual_quantiles":np.quantile(residual,[0.05,0.95]).tolist(), "calibration": [1.0, 0.0]}


def infer(artifact: dict, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    if artifact.get("family")=="DEEP_ENSEMBLE_V1":
        from app.platform.ensemble import predict
        return predict(artifact,x)
    z = np.clip((x - np.asarray(artifact["mean"])) / np.asarray(artifact["scale"]), -10, 10)
    z = np.column_stack((np.ones(len(z)), z))
    logits = z @ np.asarray(artifact["weights"])
    a, b = artifact["calibration"]
    return sigmoid(a * logits + b), z @ np.asarray(artifact["return_weights"])


def block_interval(values: np.ndarray, seed: int = 42) -> list[float]:
    if len(values) < 20:
        return [float("-1e9"), float("1e9")]
    rng = np.random.default_rng(seed)
    block = max(2, int(math.sqrt(len(values))))
    means = []
    for _ in range(300):
        chunks = [values[(np.arange(block) + rng.integers(len(values))) % len(values)] for _ in range(math.ceil(len(values) / block))]
        means.append(float(np.concatenate(chunks)[:len(values)].mean()))
    return [float(x) for x in np.quantile(means, [0.025, 0.975])]


def train(store: Store, venue: str, instrument: str, timeframe: str, horizon: int, actor: str, family: str = "linear") -> dict:
    if family=="contextual":
        from app.platform.contextual_research import train_contextual
        return train_contextual(store,venue,instrument,timeframe,horizon,actor)
    rows = dataset(store, venue, instrument, timeframe)
    if len(rows)>10000:
        raise TradingError("TRAINING_RESOURCE_BUDGET_EXCEEDED")
    costs = store.read("costs", venue)
    cost_pct = float(money(costs["fee_bps"]) / 50) + 0.1
    x, returns, names, indices = samples(rows, horizon, cost_pct)
    if len(x) < 350:
        raise TradingError("INSUFFICIENT_TRAINING_DATA", "At least 350 usable chronological examples required")
    cut, calibration_end = int(len(x) * 0.55), int(len(x) * 0.75)
    # Purge overlapping label horizons at BOTH train/calibration/holdout boundaries.
    train_end = max(0, cut - horizon - 1)
    calibration_start = cut
    holdout_start = calibration_end + horizon + 1
    if family not in {"linear","ensemble"}:
        raise TradingError("UNSUPPORTED_MODEL_FAMILY")
    from app.platform.ensemble import fit_ensemble,calibrate_members
    factory=fit_ensemble if family=="ensemble" else fit
    artifact = factory(x[:train_end], returns[:train_end])
    cal_x, cal_y = x[calibration_start:calibration_end], returns[calibration_start:calibration_end] > 0
    if family=="ensemble":
        calibrate_members(artifact,cal_x,returns[calibration_start:calibration_end])
    p, _ = infer(artifact, cal_x)
    logits = np.log(np.clip(p, 1e-8, 1 - 1e-8) / np.clip(1 - p, 1e-8, 1))
    a, b = 1.0, 0.0
    for _ in range(200):
        error = sigmoid(a * logits + b) - cal_y
        a -= 0.03 * float(np.mean(error * logits))
        b -= 0.03 * float(np.mean(error))
    artifact["calibration"] = [a, b]
    prob, prediction = infer(artifact, x[holdout_start:])
    truth = returns[holdout_start:]
    selected = (prob >= 0.6) & (prediction >= 0.15)
    chosen = truth[selected]
    interval = block_interval(chosen)
    folds = []
    for end in (int(cut * 0.55), int(cut * 0.75), cut):
        start = end + horizon + 1
        test_end = min(start + max(20, int(cut * 0.15)), calibration_end)
        if end < 60 or test_end <= start:
            continue
        try:
            candidate = factory(x[:end], returns[:end])
            fp, _ = infer(candidate, x[start:test_end])
            folds.append({"train_end": indices[end - 1], "test_start": indices[start], "samples": len(fp), "brier": float(np.mean((fp - (returns[start:test_end] > 0)) ** 2))})
        except TradingError:
            continue
    metrics = {"samples": len(x), "holdout_samples": len(truth), "selected_holdout": int(selected.sum()), "brier": float(np.mean((prob - (truth > 0)) ** 2)), "return_mae_pct": float(np.mean(abs(prediction - truth))), "selected_mean_net_return_pct": float(chosen.mean()) if len(chosen) else 0, "mean_net_return_95_interval": interval, "walk_forward": folds, "cost_assumption_pct": cost_pct, "purge_bars": horizon + 1, "holdout_start_ts": rows[indices[holdout_start]]["ts"], "selection_rule": "p(net-positive)>=0.60 and expected_net_return>=0.15%; fixed before holdout", "caveat": "Overlapping hypothetical labels are not executed portfolio P&L"}
    artifact.update(features=names, horizon=horizon, output="Probability of positive net return over the specified horizon; binary event", feature_version=FEATURE_VERSION)
    version = str(uuid4())
    model = {"id": version, "venue": venue, "instrument_id": instrument, "timeframe": timeframe, "status": "CANDIDATE", "artifact": artifact, "artifact_sha256": hashlib.sha256(canonical(artifact).encode()).hexdigest(), "dataset_sha256": hashlib.sha256(canonical(rows).encode()).hexdigest(), "data_scope":{"first_ts":rows[0]["ts"], "last_ts":rows[-1]["ts"], "last_available_at":rows[-1]["available_at"], "candle_count":len(rows)}, "metrics": metrics, "ts": now(), "sources": sorted({r["source"] for r in rows}), "live_eligible": False}
    with store.transaction() as tx:
        tx.put("models", version, model)
        tx.event(actor, "CANDIDATE_TRAINED", {"id": version, "dataset_sha256": model["dataset_sha256"], "metrics": metrics})
    return model


def model_predict(model: dict, rows: list[dict]) -> dict:
    if hashlib.sha256(canonical(model["artifact"]).encode()).hexdigest() != model["artifact_sha256"]:
        raise TradingError("MODEL_CHECKSUM_MISMATCH")
    if len(rows) < 40:
        raise TradingError("INSUFFICIENT_FEATURE_HISTORY")
    artifact = model["artifact"]
    contextual=None
    if artifact.get("feature_pipeline")=="technical-context-2":
        from app.platform.strategy_context import context,parameter_hash
        if parameter_hash(artifact["context_parameters"])!=artifact.get("context_parameter_hash"):
            raise TradingError("CONTEXT_PARAMETERS_CHANGED")
        contextual=context(rows,model["timeframe"],artifact["context_parameters"],rows[-1]["available_at"])
        values=contextual["features"]
    else:
        values = compute_features([candle(r) for r in rows[-40:]]).values
    x = np.asarray([[values[n] for n in artifact["features"]]], dtype=float)
    scaled = np.abs((x[0] - np.asarray(artifact["mean"])) / np.asarray(artifact["scale"]))
    probability, expected = infer(artifact, x)
    ensemble_uncertainty={"abstain":False}
    if artifact.get("family")=="DEEP_ENSEMBLE_V1":
        from app.platform.ensemble import uncertainty
        ensemble_uncertainty=uncertainty(artifact,x)
    z=np.column_stack((np.ones(len(x)),np.clip((x-np.asarray(artifact["mean"]))/np.asarray(artifact["scale"]),-10,10)))
    specialists={"downside_return_pct":float(min(0,(z@np.asarray(artifact["downside_weights"]))[0])) if "downside_weights" in artifact else None,"absolute_return_pct":float(max(0,(z@np.asarray(artifact["volatility_weights"]))[0])) if "volatility_weights" in artifact else None,"return_band_pct":[float(expected[0]+v) for v in artifact.get("residual_quantiles",[])],"band_status":"TRAINING_RESIDUAL_BAND_NOT_CALIBRATED_FORECAST_INTERVAL"}
    if artifact.get("calibration_return_radius_pct") is not None:
        radius=artifact["calibration_return_radius_pct"]
        specialists.update(return_band_pct=[float(expected[0]-radius),float(expected[0]+radius)],downside_return_pct=float(min(0,expected[0]-radius)),absolute_return_pct=float(abs(expected[0])+radius),band_status=ensemble_uncertainty["band_status"])
    result={"model_id": model["id"], "probability_net_positive": float(probability[0]), "expected_net_return_pct": float(expected[0]), "ood": bool(np.any(scaled > 8) or ensemble_uncertainty["abstain"]),"uncertainty":ensemble_uncertainty,"family":artifact.get("family","LINEAR_V1"),"drift_max_standard_deviations":float(scaled.max()),"specialists":specialists, "features": values, "event": artifact["output"], "horizon_bars": artifact["horizon"], "data_cutoff": rows[-1]["available_at"], "cost_assumption_pct":model.get("metrics",{}).get("cost_assumption_pct"), "calibrated_on": "chronological calibration slice; future reliability unproven"}
    if contextual:result["context"]=contextual["summary"]
    return result


def backtest(store: Store, venue: str, instrument: str, timeframe: str, actor: str, model_id: str | None = None) -> dict:
    rows = dataset(store, venue, instrument, timeframe)
    if len(rows) < 80:
        raise TradingError("INSUFFICIENT_BACKTEST_DATA")
    info = store.read("instruments", f"{venue}:{instrument}")
    if not info:
        raise TradingError("INSTRUMENT_NOT_ELIGIBLE")
    policy, costs = store.read("configuration", "risk"), store.read("costs", venue)
    rate, fixed = money(costs["fee_bps"]) / 10000, money(costs["fixed_fee"])
    slip = money(policy["slippage_bps"]) / 10000
    cash, credit = Decimal("1000"), Decimal("0")
    position = None
    trades, curve = [], []
    model = store.read("models", model_id) if model_id else None
    if model_id and (not model or model["venue"] != venue or model["instrument_id"] != instrument or model["timeframe"] != timeframe):
        raise TradingError("MODEL_DATASET_MISMATCH")
    if model and model.get("artifact",{}).get("feature_pipeline")=="technical-context-2":
        from app.platform.contextual_research import backtest_contextual
        return backtest_contextual(store,model,rows,info,policy,costs,actor)
    evaluation_start = aware(model["metrics"]["holdout_start_ts"]) if model else None
    stop_new = False
    peak, max_dd = cash, Decimal("0")
    for i in range(40, len(rows)):
        r = rows[i]
        o, h, low, close = (money(r[k]) for k in ("open", "high", "low", "close"))
        if evaluation_start and aware(r["ts"]) < evaluation_start:
            continue
        if position:
            reason = None
            if low <= position["stop"]:
                exit_price, reason = min(o, position["stop"]) * (1 - slip), "STOP_OR_AMBIGUOUS_BAR"
            elif h >= position["target"]:
                exit_price, reason = position["target"] * (1 - slip), "TARGET"
            elif i - position["index"] >= 12 or i == len(rows) - 1 or (venue == "UPSTOX" and rows[i]["ts"][:10] != rows[position["index"]]["ts"][:10]):
                exit_price, reason = o * (1 - slip), "TIME_OR_SESSION_EXIT"
            if reason:
                qty = position["quantity"]
                proceeds = exit_price * qty
                fee, withholding = proceeds * rate + fixed, proceeds * money(costs["tds_pct"]) / 100
                cash += proceeds - fee - withholding
                credit += withholding
                net = (exit_price - position["entry"]) * qty - fee - position["fee"]
                trades.append({"entry_ts": rows[position["index"]]["ts"], "exit_ts": r["ts"], "net_pnl": str(net), "quantity": str(qty), "reason": reason, "tds": str(withholding)})
                position = None
        equity = cash + credit + (position["quantity"] * close if position else 0)
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100)
        if max_dd >= money(policy["drawdown_pct"]):
            stop_new = True
        curve.append({"ts": r["ts"], "equity": str(equity), "cash": str(cash), "tds_credit": str(credit)})
        if position or stop_new or i >= len(rows) - 1:
            continue
        history = rows[:i]
        if any(aware(z["available_at"]) > aware(r["ts"]) for z in history[-40:]):
            continue
        if model:
            pred = model_predict(model, history)
            eligible = validate_signal(pred,policy)["eligible"]
        else:
            fv = compute_features([candle(z) for z in history[-40:]]).values
            eligible = fv["momentum"] > 0.003 and fv["trend"] > 0.001 and fv["rsi_norm"] < 0.8
        if not eligible:
            continue
        entry = o * (1 + slip)
        stop, target = entry * Decimal("0.995"), entry * Decimal("1.01")
        budget = max(ZERO, min(equity, Decimal("1000")) * money(policy["risk_per_trade_pct"]) / 100 - 2 * fixed)
        unit_risk = entry - stop + (entry + stop) * rate + stop * slip
        qty = floor_step(min(budget / unit_risk, max(ZERO, min(cash, Decimal("500")) - fixed) / (entry * (1 + rate))), money(info["qty_step"]))
        if qty < money(info["min_qty"]) or qty * entry < money(info["min_notional"]):
            continue
        fee = qty * entry * rate + fixed
        cash -= qty * entry + fee
        position = {"entry": entry, "quantity": qty, "stop": stop, "target": target, "fee": fee, "index": i}
    values = np.asarray([float(t["net_pnl"]) for t in trades])
    gross_win = sum((max(Decimal("0"), money(t["net_pnl"])) for t in trades), Decimal("0"))
    gross_loss = -sum((min(Decimal("0"), money(t["net_pnl"])) for t in trades), Decimal("0"))
    result = {"id": str(uuid4()), "ts": now(), "venue": venue, "instrument_id": instrument, "timeframe": timeframe, "model_id": model_id, "kind": "BACKTEST", "sources": sorted({r["source"] for r in rows}), "dataset_sha256": hashlib.sha256(canonical(rows).encode()).hexdigest(), "starting_equity": "1000", "ending_equity": str(equity), "cash": str(cash), "tds_credit": str(credit), "net_pnl": str(equity - 1000), "trade_count": len(trades), "win_rate": float(np.mean(values > 0)) if len(values) else 0, "profit_factor": str(gross_win / gross_loss) if gross_loss > 0 else None, "max_drawdown_pct": str(max_dd), "expectancy_95_interval": block_interval(values), "cost_schedule": costs, "trades": trades, "equity_curve": curve[-2000:], "limitations": ["Candle-only execution; target/stop ambiguity resolves to stop first", "Queue/latency model and cash-tax assumptions require venue calibration", "Fixed research baseline thresholds are unvalidated", "No income-tax estimate without reviewed account rules", "Not evidence of guaranteed future returns"]}
    result["signal_thresholds"] = {"minimum_probability":float(policy.get("signal_probability_threshold","0.60")), "minimum_net_return_pct":float(policy["min_edge_pct"]), "policy_version":policy["version"]} if model else None
    with store.transaction() as tx:
        tx.put("backtests", result["id"], result)
        tx.event(actor, "BACKTEST_COMPLETED", {k: v for k, v in result.items() if k not in {"trades", "equity_curve"}})
    return result


ZERO = Decimal("0")


def promote_paper(store: Store, model_id: str, actor: str, guard=None) -> dict:
    invalidated = False
    with store.transaction() as tx:
        tx.prefetch(("models","candles","candle_resolutions","candle_revisions","backtests","configuration","costs"))
        model = tx.get("models", model_id)
        if not model:
            raise TradingError("MODEL_NOT_FOUND")
        if model["metrics"]["holdout_samples"] < 50:
            raise TradingError("INSUFFICIENT_HOLDOUT")
        if model.get("status") not in {"CANDIDATE","PAPER_CHAMPION"} or model.get("live_eligible"):
            raise TradingError("MODEL_REVALIDATION_REQUIRED")
        if not model.get("data_scope") or not model.get("dataset_sha256"):
            raise TradingError("MODEL_DATA_PROVENANCE_MISSING")
        rows = transaction_datasets(tx, model["venue"], model["instrument_id"]).get(model["timeframe"], [])
        captured = [r for r in rows if model_uses_candle(model, r)]
        if hashlib.sha256(canonical(captured).encode()).hexdigest() != model["dataset_sha256"]:
            invalidated = True
            model.update(status="REVALIDATION_REQUIRED", live_eligible=False, revalidation_reason="DATA_CHANGED_BEFORE_PROMOTION", data_revision_at=now())
            tx.put("models", model_id, model)
            tx.event(actor, "PAPER_PROMOTION_DATA_CHANGED", {"id":model_id})
        else:
            if model.get("artifact",{}).get("feature_pipeline")=="technical-context-2":
                from app.platform.contextual_research import promotion_evidence
                report=promotion_evidence(tx,model,rows)
                model["validation_report_id"]=report["id"]
            if guard:
                guard(tx, model)
            for old in tx.all("models"):
                if old["venue"] == model["venue"] and old["instrument_id"] == model["instrument_id"] and old["timeframe"] == model["timeframe"] and old["status"] == "PAPER_CHAMPION":
                    old["status"] = "RETIRED"
                    tx.put("models", old["id"], old)
            model.update(status="PAPER_CHAMPION", approved_by=actor, approved_at=now(), live_eligible=False)
            tx.put("models", model_id, model)
            tx.event(actor, "PAPER_MODEL_PROMOTED", {"id": model_id})
    if invalidated:
        raise TradingError("MODEL_REVALIDATION_REQUIRED")
    return model
