# Revised specification traceability — v5

For the owner's expanded 42-section specification, this older baseline matrix is
superseded by [the 5 December audit](IMPLEMENTATION_STATUS_2026-12-05.md). Its
implementation/acceptance gaps must not be inferred complete from this baseline.

The original specification is retained in MASTER_SPECIFICATION.txt. The existing project and previously listed remaining engineering are implemented as below. External account/deployment acceptance and market outcomes are distinct from software delivery.

| Requirement area | Active implementation | Verification and boundary |
| --- | --- | --- |
| Capital/modes/risk | contracts, engine, live_risk | ₹2,000 total; no leverage, shorting or income-driven sizing |
| Auth/MFA/roles | security, vault, API and dashboard | Sessions, CSRF, TOTP/replay/recovery/viewer checks |
| Durable accounts/journals | store, engine, live_ledger | Decimal balanced journals and idempotency tested; dedicated PG tests supplied |
| Linear and deep ensemble research | research, ensemble | Three compact neural members, chronological splits/calibration, OOD/disagreement; deterministic tests |
| Backtest/walk-forward | research | Cost-aware conservative candle simulation; not exchange queue replication |
| Learned execution | execution_learning, live, venues | Captured contexts, fill/cost learning, paper/live evidence separation; advice cannot increase risk |
| News/LLM | news_pipeline | Allowlisted schema/budget/tool-free extraction; mocked provider tests |
| Schedules/drift | training_jobs, retrain, venues | Isolated linear/ensemble challengers; no automatic live promotion |
| Corporate actions | reference, advanced_api | As-of adjusted view, splits/bonus/dividends, holdings/cash reconciliation and revalidation |
| FX/third-asset charges | reference, asset_accounting | As-of mid valuation, actual-asset journals and FIFO fee disposals; unknowns explicit |
| Tax scenarios | asset_accounting, reports | Reviewed effective rules, estimates separate from TDS/cash; not a filed statutory return |
| Durable stream pipeline | streaming, feed_sources, feed_manager | SQL queue/dedup/restart/gap/backfill tested; bounded watchlist, not a complete exchange tape |
| Venue metadata/calendar/universe | venues, adapters | Supported read-only contracts, bounded scans and official NSE session recovery |
| Current API/compliance matrix | API_CAPABILITY_MATRIX, COMPLIANCE_CHECKLIST | Official sources rechecked 25 October 2026; account/legal acceptance remains external |
| Static-IP/algo order controls | upstox adapter, venues, engine readiness | Read-only registered-IP comparison; Upstox mutations require configured algo name; no automatic IP update |
| Explainable candle shapes | market_data/features | Normalised body/wicks, doji, hammer, shooting-star, engulfing and inside-bar inputs; no profitability assumption |
| Live order/protection | protection, broker_protocol, supervisor | Independent actual-fill-driven stops, cancellation races, stable-ID unknown reconciliation; account acceptance unverified |
| HA and fencing | leadership, store, infra/ha | DB clock/epoch and late-ACK tests; replicated CNPG/app manifest; actual failover unrun |
| Recovery | operations, pg_recovery, CLI | SQLite and native encrypted PG controls, empty different-target restore, session/activation locks; native PG drill unrun |
| Dashboard/export/report | apps/web, apps/api, main, advanced_api | Nine tabs and 22 built-stack HTTP/browser checks |
| Providers/reference automation | reference_feed | Optional normalized licensed feed; disabled by default, no subscription included |
| CI/container/integration | Dockerfiles, Compose, workflows, integration | Both app builds passed; PG job supplied; Docker/Kubernetes execution unrun here |
| Profitability/regulation/licensing | External evidence | No source code can manufacture acceptance or guarantee income |

The packaged baseline records 149 Python tests. The 25 October safety update passed 153/153 tests in a local compatibility environment; exact production pins still require a Python 3.12 rerun. Five additional PostgreSQL contracts require a dedicated real test database. See BUILD_REPORT.md and evidence/ for exact boundaries.
