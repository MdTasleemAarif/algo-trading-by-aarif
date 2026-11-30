CREATE EXTENSION IF NOT EXISTS timescaledb;

CREATE TABLE IF NOT EXISTS instruments (
  venue TEXT NOT NULL,
  instrument_id TEXT NOT NULL,
  symbol TEXT NOT NULL,
  base_asset TEXT,
  quote_asset TEXT,
  tick_size NUMERIC(30, 12),
  qty_step NUMERIC(30, 12),
  min_qty NUMERIC(30, 12),
  min_notional NUMERIC(30, 12),
  active BOOLEAN NOT NULL DEFAULT TRUE,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (venue, instrument_id)
);
CREATE INDEX IF NOT EXISTS idx_instruments_active ON instruments(venue, active);

CREATE TABLE IF NOT EXISTS candles (
  venue TEXT NOT NULL,
  instrument_id TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  ts TIMESTAMPTZ NOT NULL,
  open NUMERIC(30, 12) NOT NULL,
  high NUMERIC(30, 12) NOT NULL,
  low NUMERIC(30, 12) NOT NULL,
  close NUMERIC(30, 12) NOT NULL,
  volume NUMERIC(38, 12) NOT NULL DEFAULT 0,
  PRIMARY KEY (venue, instrument_id, timeframe, ts)
);
SELECT create_hypertable('candles', 'ts', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS idx_candles_lookup ON candles(venue, instrument_id, timeframe, ts DESC);

CREATE TABLE IF NOT EXISTS feature_snapshots (
  venue TEXT NOT NULL,
  instrument_id TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  ts TIMESTAMPTZ NOT NULL,
  feature_version TEXT NOT NULL,
  values JSONB NOT NULL,
  PRIMARY KEY(venue,instrument_id,timeframe,ts,feature_version)
);
SELECT create_hypertable('feature_snapshots','ts',if_not_exists=>TRUE);

CREATE TABLE IF NOT EXISTS predictions (
  prediction_id UUID PRIMARY KEY,
  venue TEXT NOT NULL,
  instrument_id TEXT NOT NULL,
  model_version TEXT NOT NULL,
  feature_version TEXT NOT NULL,
  prediction_ts TIMESTAMPTZ NOT NULL,
  p_up NUMERIC(10, 8) NOT NULL,
  p_flat NUMERIC(10, 8) NOT NULL,
  p_down NUMERIC(10, 8) NOT NULL,
  expected_return NUMERIC(18, 10) NOT NULL,
  expected_downside NUMERIC(18, 10) NOT NULL,
  uncertainty NUMERIC(10, 8) NOT NULL,
  payload JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_predictions_lookup ON predictions(venue,instrument_id,prediction_ts DESC);

CREATE TABLE IF NOT EXISTS trade_intents (
  trade_id UUID PRIMARY KEY,
  decision_id UUID NOT NULL UNIQUE,
  venue TEXT NOT NULL,
  instrument_id TEXT NOT NULL,
  side TEXT NOT NULL,
  reference_price NUMERIC(30,12) NOT NULL,
  proposed_quantity NUMERIC(30,12) NOT NULL,
  stop_price NUMERIC(30,12) NOT NULL,
  target_price NUMERIC(30,12) NOT NULL,
  expected_net_return NUMERIC(18,10) NOT NULL,
  uncertainty NUMERIC(10,8) NOT NULL,
  strategy_version TEXT NOT NULL,
  prediction_id UUID,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS risk_decisions (
  risk_decision_id UUID PRIMARY KEY,
  trade_id UUID NOT NULL,
  venue TEXT NOT NULL,
  decision TEXT NOT NULL,
  reason_code TEXT NOT NULL,
  approved_quantity NUMERIC(30, 12) NOT NULL DEFAULT 0,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  snapshot JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_risk_trade ON risk_decisions(trade_id,created_at DESC);

CREATE TABLE IF NOT EXISTS orders (
  internal_order_id UUID PRIMARY KEY,
  client_order_id TEXT NOT NULL UNIQUE,
  trade_id UUID NOT NULL,
  venue TEXT NOT NULL,
  instrument_id TEXT NOT NULL,
  side TEXT NOT NULL,
  order_type TEXT NOT NULL,
  quantity NUMERIC(30, 12) NOT NULL,
  price NUMERIC(30, 12),
  purpose TEXT NOT NULL DEFAULT 'ENTRY',
  status TEXT NOT NULL,
  venue_order_id TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  raw JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_orders_open ON orders(venue,status,created_at);

CREATE TABLE IF NOT EXISTS order_events (
  id BIGSERIAL PRIMARY KEY,
  internal_order_id UUID NOT NULL,
  event_type TEXT NOT NULL,
  event_ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  payload JSONB NOT NULL DEFAULT '{}'::jsonb
);
SELECT create_hypertable('order_events', 'event_ts', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS positions (
  position_id UUID PRIMARY KEY,
  trade_id UUID NOT NULL UNIQUE,
  venue TEXT NOT NULL,
  instrument_id TEXT NOT NULL,
  quantity NUMERIC(30, 12) NOT NULL,
  average_entry NUMERIC(30, 12) NOT NULL,
  stop_price NUMERIC(30, 12),
  target_price NUMERIC(30, 12),
  last_price NUMERIC(30, 12),
  realized_pnl NUMERIC(30, 12) NOT NULL DEFAULT 0,
  status TEXT NOT NULL,
  opened_at TIMESTAMPTZ NOT NULL,
  closed_at TIMESTAMPTZ,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);
CREATE INDEX IF NOT EXISTS idx_positions_status ON positions(venue,status);

CREATE TABLE IF NOT EXISTS trades (
  trade_id UUID PRIMARY KEY,
  venue TEXT NOT NULL,
  instrument_id TEXT NOT NULL,
  strategy_version TEXT NOT NULL,
  model_version TEXT NOT NULL,
  entry_ts TIMESTAMPTZ,
  exit_ts TIMESTAMPTZ,
  gross_pnl NUMERIC(30, 12) NOT NULL DEFAULT 0,
  fees NUMERIC(30, 12) NOT NULL DEFAULT 0,
  slippage NUMERIC(30, 12) NOT NULL DEFAULT 0,
  net_pnl NUMERIC(30, 12) NOT NULL DEFAULT 0,
  status TEXT NOT NULL,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS account_snapshots (
  venue TEXT NOT NULL,
  ts TIMESTAMPTZ NOT NULL,
  equity NUMERIC(30, 12) NOT NULL,
  available_cash NUMERIC(30, 12) NOT NULL,
  realized_pnl NUMERIC(30, 12) NOT NULL DEFAULT 0,
  unrealized_pnl NUMERIC(30, 12) NOT NULL DEFAULT 0,
  PRIMARY KEY (venue, ts)
);
SELECT create_hypertable('account_snapshots', 'ts', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS model_registry (
  model_id UUID PRIMARY KEY,
  venue TEXT NOT NULL,
  name TEXT NOT NULL,
  version TEXT NOT NULL,
  status TEXT NOT NULL,
  feature_version TEXT NOT NULL,
  artifact_uri TEXT,
  artifact_sha256 TEXT,
  metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  UNIQUE (venue, name, version)
);

CREATE TABLE IF NOT EXISTS training_runs (
  training_run_id UUID PRIMARY KEY,
  venue TEXT NOT NULL,
  started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  finished_at TIMESTAMPTZ,
  dataset_from TIMESTAMPTZ,
  dataset_to TIMESTAMPTZ,
  feature_version TEXT,
  label_version TEXT,
  sample_count BIGINT NOT NULL DEFAULT 0,
  status TEXT NOT NULL,
  metrics JSONB NOT NULL DEFAULT '{}'::jsonb,
  metadata JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS reconciliation_runs (
  id BIGSERIAL PRIMARY KEY,
  venue TEXT NOT NULL,
  healthy BOOLEAN NOT NULL,
  issues JSONB NOT NULL DEFAULT '[]'::jsonb,
  checked_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_reconcile_venue ON reconciliation_runs(venue,checked_at DESC);

CREATE TABLE IF NOT EXISTS risk_events (
  id BIGSERIAL PRIMARY KEY,
  venue TEXT,
  event_type TEXT NOT NULL,
  severity TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  payload JSONB NOT NULL DEFAULT '{}'::jsonb
);

CREATE TABLE IF NOT EXISTS configuration_versions (
  config_id UUID PRIMARY KEY,
  version TEXT NOT NULL UNIQUE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  active BOOLEAN NOT NULL DEFAULT FALSE,
  payload JSONB NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_logs (
  id BIGSERIAL PRIMARY KEY,
  ts TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  actor TEXT NOT NULL,
  action TEXT NOT NULL,
  resource_type TEXT NOT NULL,
  resource_id TEXT,
  payload JSONB NOT NULL DEFAULT '{}'::jsonb
);
SELECT create_hypertable('audit_logs', 'ts', if_not_exists => TRUE);

CREATE TABLE IF NOT EXISTS system_controls (
  scope TEXT PRIMARY KEY,
  state TEXT NOT NULL DEFAULT 'ACTIVE',
  reason TEXT,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
INSERT INTO system_controls(scope,state,reason) VALUES
  ('GLOBAL','ACTIVE','initial'),('UPSTOX','ACTIVE','initial'),('COINDCX','ACTIVE','initial')
ON CONFLICT(scope) DO NOTHING;
