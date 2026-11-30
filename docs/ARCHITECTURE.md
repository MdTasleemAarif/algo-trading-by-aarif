# Active v5 architecture

The user interface and model planner have no direct broker mutation authority. The separately deployed supervisor is the only active live writer. Paper and live records never share financial collections.

```mermaid
flowchart TD
    UI["Next.js dashboard"] --> API["NestJS gateway"]
    API --> Core["Authenticated Python core"]
    Core --> Planner["Research and candidate plans"]
    Core --> Paper["Paper risk and fills"]
    Planner --> DB["Transactional state and audit"]
    Paper --> DB
    DB --> Supervisor["Independent fenced supervisor"]
    Supervisor --> Broker["Native venue orders and queries"]
    Broker --> Supervisor
    Supervisor --> DB
```

## Processes and persistence

- `app.main`: authentication, CSRF/origin boundaries, research, paper simulation, owner review, live plan queue and reports.
- `AutomationWorker`: bounded data snapshots/history, model inference, news blackout, challenger scheduling and operations. It cannot directly place live orders.
- `app.retrain`: a bounded subprocess with broker/provider secrets stripped; outputs a candidate JSON artifact only.
- `app.supervisor`: separate per-venue process, database lease fencing, actual trade ingestion, protective stop management, exit/cancel races and account reconciliation. Price/session recovery and optional critical alert delivery continue without the dashboard/model service.
- `Store`: SQLite WAL/FULL/BEGIN IMMEDIATE locally; psycopg PostgreSQL transactions with a shared advisory lock for deployed financial mutations.
- Audit records are hash chained. This detects accidental/event-chain tampering, not a malicious database administrator who can replace all state and keys.

## Live state flow

A plan pins its request ID, model hash, metadata version, risk policy and short expiry. Before entry, the supervisor checks current activation, account reconciliation, quote, model, costs, cash, concentration and loss limits.

Orders persist CREATED → SUBMITTING before network I/O. Lost acknowledgement becomes UNKNOWN and is queried by stable ID, never blindly resent. Actual executions are deduplicated by immutable execution ID. Native stop coverage follows known owned fills; the coverage view never treats an unconfirmed ACK as confirmed protection.

Controlled exits cancel the unfilled entry, confirm cancellation of stops, ingest any racing fills, re-read owned quantity, then send only the verified residual. Stale data preserves native protection. Unknown cancellations block competing exits.

Native stops and entries are separate requests; this does not eliminate gap, outage, dust or broker acceptance risk. See KNOWN_LIMITATIONS.md.

## Added v5 paths

FeedManager uses per-venue database leases and read-only stream adapters. TickPipeline persists a bounded deduplicated event queue, restartable bar state and explicit gap recovery; official backfill resolution keeps original evidence immutable. Unavailable/incomplete data can block new exposure.

Research dispatches linear or three-member neural artifacts. Execution learning observes fills separately from price prediction; its advice only reduces or rejects risk-approved plans. Candidate promotion is explicit.

Reference/asset accounting stores reviewed corporate actions, FX, actual fee statements and historical lots. Adjusted views are as-of research outputs; actual quotes and raw evidence remain separate. Derived asset expense and reviewed tax estimates do not invent cash conversions or spendable tax credits.

Automation and feed workers have singleton database-clock leases across application replicas. Supervisor fencing validates epochs before financial writes and broker submissions. Activations are bound to the current database identity. Native PostgreSQL restore also revokes authorization/leases and locks entries.

infra/ha contains replicated application/synchronous PostgreSQL templates and a suspended backup CronJob. Host deployment and actual failover require verification; see HA_AND_RECOVERY.md.

Legacy compatibility modules and archived v2 files are retained for traceability. They are not an alternative way to enable live trading.
