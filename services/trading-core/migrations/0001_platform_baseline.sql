-- Existing application tables are preserved when adopting versioned migrations.
CREATE TABLE IF NOT EXISTS platform_records (
    collection TEXT NOT NULL,
    record_key TEXT NOT NULL,
    body TEXT NOT NULL,
    PRIMARY KEY (collection, record_key)
);
ALTER TABLE platform_records ENABLE ROW LEVEL SECURITY;
CREATE TABLE IF NOT EXISTS market_events (
    event_id TEXT PRIMARY KEY,
    venue TEXT NOT NULL,
    instrument TEXT NOT NULL,
    event_ts TEXT NOT NULL,
    received_at TEXT NOT NULL,
    payload TEXT NOT NULL,
    processed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS market_events_pending ON market_events(processed,event_ts);
ALTER TABLE market_events ENABLE ROW LEVEL SECURITY;
