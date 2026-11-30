# Build report — v5

Revision: 24 October 2026. Updated the existing v4 source archive. No real financial credentials were used and no real orders were placed.

## Completed engineering

The existing paper/research, authentication, accounting, live supervisor and risk controls remain. This revision implements:

| Area | Delivered implementation |
| --- | --- |
| Neural research | Three two-hidden-layer members, block bootstrap, chronological scaling/calibration/holdout, weighted direction/return inference and disagreement abstention |
| Execution learning | Durable order/quote/fill observations, fill classifier, adverse-cost regression, calibrated residual bound and conservative sizing advice; actual/paper evidence separated |
| Corporate actions | Immutable split/bonus/dividend references, as-of adjusted views, holdings/cost-basis reconciliation, actual dividend statement matching and model revalidation |
| FX and fees | As-of bid/ask FX, reviewed third-asset charges, noncash INR valuation, FIFO lot basis and effective reviewed tax scenarios separate from cash/TDS |
| Streaming | Durable bounded SQL event queue, dedup/restart, partial-bar handling, official Upstox closed OHLC, CoinDCX depth version checks, read-only feed workers and REST repair |
| Replication/fencing | Database-clock monotonic leases, stale-ACK fencing, singleton automation/feed workers, concurrent schema initialization and database-bound live activation |
| Backup/recovery | Encrypted native pg_dump bundle, checksum/version guard, empty different-target pg_restore, session/activation revocation and recovery locks |
| Deployment | Replicated application and synchronous three-instance CloudNativePG manifest, dedicated backup image/CronJob, PostgreSQL integration CI |
| User controls | Ninth Advanced platform tab, reference JSON import, stream health, ensemble/execution controls and tax scenario inspection |

## Verification performed

- **149 Python tests passed** in a clean environment installed from the production requirements. They include original compatibility, accounting/risk, MFA, provider, broker-fixture, ensemble, asset/reference, stream, fencing and recovery-control tests.
- **22/22 HTTP/browser checks passed** against the built three-service paper stack, including all nine tabs, ensemble training, reviewed reference import, order/fill/exit/ledger/export/report flow, proxy sessions/CSRF, MFA recovery, mobile width and no JavaScript errors.
- Next.js and NestJS production builds and TypeScript checks passed.
- Python production requirements and both Node production dependency sets: zero known advisories at the recorded audit time.
- Source parsing, YAML duplicate-key validation, repository/preflight checks and archive checksums verified. The final ZIP was extracted and the test runner repeated against its source.

Generated records are in evidence/. Dependency audits are dated observations. Screenshots, installed dependencies, private credentials, state and models are excluded from the archive.

## Safety maintenance verification — 25 October 2026

This follow-up adds read-only Upstox registered-IP comparison, a fail-closed Upstox algo-name gate in the actual broker bridge, explicit current capability/compliance records, feature version `features-1.1` with explainable candle-shape inputs, consistent 0.25% default per-trade risk, loop-safe worker construction and a Windows-safe read-only restore audit.

- **153/153 Python tests passed**, with no broker/provider credentials inherited and temporary PAPER state only.
- **14/14 current built-stack HTTP checks passed** for authentication/proxy/CSRF, synthetic paper entry/fill/target exit, ledger reconciliation, export/reporting and live-route blocking. Browser automation was not rerun.
- Python source compilation, repository validation and PAPER preflight passed.
- Current NestJS and Next.js type-checks and production builds passed.
- Both current Node production dependency audits reported zero known advisories.
- The available host has Python 3.9, so this run used compatible local dependency versions. The pinned production requirements correctly reject that interpreter and require Python 3.12+. An exact-pin Python 3.12 rerun, browser suite, PostgreSQL contracts and Python dependency audit remain required before a new release is certified.

## Supabase/Vercel deployment verification — 22 November 2026

This follow-up adds the cost-conscious Supabase PostgreSQL, Vercel dashboard and separate static-IP backend layout, a production preflight, Caddy TLS proxy, profile-gated encrypted native backups, and direct-database backup support when the application uses a Supabase session pooler. It also recovered two previously byte-corrupted source modules and patched the current Next.js and Node development-tool advisories.

- **154/154 Python tests passed** under Python 3.12.10 with isolated PAPER state and no broker/provider credentials.
- **22/22 HTTP/browser checks passed**, including all tabs, ensemble training, reviewed reference import, MFA recovery, paper execution/accounting, mobile layout and zero JavaScript errors.
- Next.js 16.4.6 and NestJS production builds/type-checks passed.
- Both complete Node dependency audits, including development dependencies, reported zero known advisories.
- Local and production-style preflight, repository structure, and the six-service Supabase Compose YAML structure passed.
- Docker was not installed on this Windows host, so actual image/container startup remains a deployment-host check.

## Source recovery and cloud preparation — 29 November 2026

The audit found four more byte-corrupted modules: storage, authentication, durable submission and period reporting. Earlier successful unit imports could use cached `.pyc` files despite damaged source. The modules were restored against their cached code objects and existing contracts; originals and recovery bytecode are preserved in `evidence/recovery-quarantine/20261129/`. The source checker now decodes and compiles source directly, and container builds force source compilation. A regression check verifies that valid bytecode cannot mask a damaged source file.

- **170/170 Python tests passed**, including restored accounting/authentication/order controls, production configuration, source integrity, cloud packaging and actual trade-history calculations.
- **24/24 HTTP/browser checks passed**, including the new Real Trading History screen, empty paper/live separation and CSV response headers through the gateway.
- Current web and API production builds/type-checks passed; both full Node audits reported zero known advisories. Damaged installed Next.js files were replaced by a clean lockfile install.
- The backend cloud launcher starts detached PAPER containers after validating configuration and read-only PostgreSQL/TLS connectivity. Compose now supports optional backup setup, CA certificate mounts and bounded logs. Docker restart policies and daemon startup are documented.
- PostgreSQL application and market-event tables now enable row-level security. The PostgreSQL integration suite includes a schema contract for those flags; it still needs execution on a database/CI host.
- Real Trading History groups actual bot executions by job, accounts for partial fills and immutable fee corrections, separates TDS credits, and exposes date/venue filters, summaries and bounded CSV export. Unknown charges keep final net P&L unset.
- The configured Supabase URL failed a read-only probe because an unescaped `@` in the password changes libpq's interpretation of the hostname. No database records were changed. Correct the password encoding privately and repeat the probe on the cloud host.
- ARM wheel availability was checked for the direct binary dependencies; the installed Upstox SDK is pure Python and its release needs a source package build. This is not a complete ARM image acceptance test.

Evidence: `evidence/cloud-readiness-tests.json`, `evidence/cloud-readiness-browser.json` and `evidence/cloud-readiness-summary.json`. No broker credentials were used by tests and no actual orders were placed. The Oracle account/VM does not yet exist; actual cloud Docker startup, TLS/DNS, PostgreSQL integration and account-specific broker acceptance remain outstanding.

## External acceptance still required

Five PostgreSQL integration contracts are supplied as a dedicated CI job and host command, but were not run here. Native PostgreSQL backup/restore control flow is tested with mocks; actual database restore and failover drills are not certified. Docker/Kubernetes were not executed on this host.

Broker fixtures and feed decoder tests do not certify an actual account, native stop availability, current tax/charges, market-data licensing or strategy profitability. The software blocks missing/ambiguous evidence and does not manufacture it.

The HA manifest describes a single-cluster replicated deployment, not a certified multi-region service. Operating it needs real images, secrets, storage, ingress/TLS, monitoring, off-host backups and host verification.

The project contains no guarantee of a 100% win rate, a maximum realised loss or ₹200,000 minimum monthly profit.
