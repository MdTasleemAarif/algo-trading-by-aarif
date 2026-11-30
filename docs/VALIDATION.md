# Validation — v5

The default runner strips broker/provider credentials and uses temporary PAPER state. Run `python scripts/test_all.py` after local setup. See START_HERE.md for build/browser/PostgreSQL options.

## Verified in this release

The items below describe the packaged 24 October baseline evidence. Later maintenance is recorded separately in BUILD_REPORT.md. The latest 29 November 2026 run passed 170/170 tests under Python 3.12.10, all 24 HTTP/browser checks, both builds/type-checks and both complete Node dependency audits. The source gate now rejects encoding/syntax damage even when valid cached bytecode exists. Cloud/PostgreSQL/broker acceptance remains separate.

- 149 Python tests in the clean production dependency environment, with zero errors, failures or skips.
- 22 built-stack HTTP/browser checks across all nine tabs, including neural training, reviewed reference import, MFA recovery, CSRF/cookies, actual paper entry/fill/exit/reconciliation and mobile/no-JavaScript-error checks.
- Next.js and NestJS production/TypeScript builds.
- Python production requirements and both Node production dependency audits: zero known advisories at the recorded time.
- Source syntax, YAML duplicate keys, repository/preflight, ZIP integrity and per-file SHA256 manifest.
- The archive is extracted into a fresh directory and its Python suite repeated. Dependency binaries are not bundled.

Tests cover late acknowledgements after leadership takeover, DB-bound activation, unknown submission/cancel races, actual-ID accounting, third-asset FX/basis, as-of corporate actions, immutable backfill repairs, partial bars/gaps/restarts, MFA and encrypted native recovery controls.

## Research evidence

Preceding closed bars generate features; declared horizons and cost assumptions generate labels. Train/calibration/holdout boundaries purge overlapping targets. Preprocessing and neural weights fit training only; ensemble weights and residual radius use calibration only. Holdout does not tune a model. JSON artifacts carry checksums/data hashes.

Backtests use next-bar entry, conservative stop-first intrabar assumptions, adverse gaps, cash/quantity and cost constraints. They do not reconstruct hidden liquidity or exchange queues. Ensemble disagreement, empirical radius and OOD tests can abstain; they do not promise coverage or profit under future dependence.

## Separately supplied host checks

Five tests in services/trading-core/integration/test_postgres.py run only with POSTGRES_TEST_URL. CI supplies PostgreSQL 16; local use requires a disposable dedicated database. These tests are not counted as locally passed here.

Native pg_dump/pg_restore subprocess control, redaction, encryption and restored locks are tested with mocks. Actual PostgreSQL backup/restore/failover, Docker/Kubernetes execution, TLS/static-IP operation and broker account acceptance require host/account validation. No real orders or paid provider calls supplied evidence.

Audit results are dated known-advisory checks, not proof of vulnerability absence. Evidence is retained in evidence/.
