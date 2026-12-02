# Arixa AI Trading Platform — v5

A runnable trading research, paper simulation and gated live-execution platform for Upstox NSE cash equities and CoinDCX INR spot. This release updates the existing project, retains its earlier functionality, and implements the previously listed ensemble, execution learning, reference accounting, streaming and deployment/recovery components.

## Run locally

To start just the dashboard from the project root (Node.js 22+):

```bash
npm --prefix apps/web ci
npm run dev
```

Open http://localhost:3000. This starts the frontend and reads only `CORE_API_URL`
from the root `.env`; it does not start the Python core or API gateway. Production
backend origin restrictions still apply to local browser requests. Use the
[hosted dashboard](https://algo-trading-by-aarif.vercel.app) for the configured cloud login.

Install Python 3.12 and Node.js 22+, extract the ZIP, enter `ai-trading-platform`, then run:

```bash
python scripts/run_local.py --install --build
```

Create your owner password when prompted. Open http://localhost:3000 and sign in as `admin`. Later starts use `python scripts/run_local.py`. Stop with Ctrl+C. Setup requires internet access to install dependencies; the ZIP contains source and lockfiles.

Default mode is PAPER with **₹2,000 total virtual capital**, split between venue accounts. The local launcher supports paper, shadow and replay modes. Provider access, optional streams and live execution are disabled by default.

## Implemented software

- Nine-tab authenticated Next.js dashboard, NestJS gateway and Python API; owner/viewer roles, CSRF, HttpOnly sessions, encrypted authenticator MFA and single-use recovery codes.
- Durable SQLite/PostgreSQL accounting, partial fills, reservations, stops, targets, controlled exits, risk limits, audit chain, reconciliation, reports and CSV exports.
- Linear research models and a three-member neural ensemble with chronological training, calibration, purged holdout, model checksums, disagreement abstention and cost-aware backtests. Explainable candle-shape inputs include body/wicks, doji, hammer, shooting-star, engulfing and inside-bar flags; they are tested features, not assumed edges.
- Learned fill/cost execution models with separate paper/live evidence and authority only to reduce or reject an existing risk-approved plan.
- Closed-candle provenance, immutable revisions, official backfill resolution, as-of split/bonus/dividend views, holdings/cash reconciliation, FX valuation, third-asset fee lots and reviewed tax scenarios.
- Durable bounded market-event queue, restartable bar processing, Upstox V3/SDK and CoinDCX stream adapters, disconnect/version-gap detection and authenticated REST recovery.
- Optional allowlisted news, budgeted tool-free LLM extraction, normalized reference/statement provider, drift checks and isolated scheduled challengers. Promotion stays explicit.
- Independent live supervisor, database-clock leases and fencing, stable order IDs, actual execution ledger, native stop coverage and cancellation/fill race reconciliation.
- Container/Compose definitions, three-instance synchronous PostgreSQL and replicated application manifests, encrypted native PostgreSQL backup/empty-target restore, CI and reproducible test scripts.

The deployed PAPER dashboard is [algo-trading-by-aarif.vercel.app](https://algo-trading-by-aarif.vercel.app). See [automatic GitHub deployment](docs/GITHUB_DEPLOYMENT.md), [current AWS setup](docs/FREE_CLOUD_BACKEND.md), [START_HERE.md](START_HERE.md), [Supabase + Vercel deployment](docs/SUPABASE_VERCEL_DEPLOYMENT.md), [ADVANCED_GUIDE.md](ADVANCED_GUIDE.md), [API capability matrix](docs/API_CAPABILITY_MATRIX.md), [HA_AND_RECOVERY.md](docs/HA_AND_RECOVERY.md) and [requirements traceability](docs/REQUIREMENTS_TRACEABILITY.md).

Current owner preference is cloud execution on a free tier initially. Follow the [free cloud backend guide](docs/FREE_CLOUD_BACKEND.md); your computer can stay off after the server is verified. The dashboard includes Real Trading History for bot-owned broker executions, per-trade P&L, charges, date/venue filters and CSV export.

## Test

After first setup:

```bash
python scripts/test_all.py
python scripts/validate_repo.py
python scripts/preflight.py
```

Optional: `python scripts/test_all.py --build` installs/builds both Node apps. Browser checks additionally require `pip install -r services/trading-core/requirements-dev.txt` in the local virtual environment and `playwright install chromium`; then use `python scripts/test_all.py --browser`. Dedicated PostgreSQL tests require a disposable POSTGRES_TEST_URL and `--postgres`.

On 30 November 2026, AWS source acceptance passed **177 Python tests and ten PostgreSQL integration contracts** with disposable test data. GitHub checks passed both application builds and production dependency audits. Public deployment checks covered the dashboard page, PAPER health, owner login, secure cookies, authenticated session, trading history and logout. Native encrypted backup/restore has a separate disposable-database regression test. Generated evidence stays local and is excluded from this public repository.

## Live acceptance and returns

The deployed system uses the owner's private Supabase and dashboard settings in PAPER mode. Broker execution is not activated by deployment. Kubernetes failover, live workload capacity and broker account acceptance require separate validation. Native stops are separate requests and can fail or gap. Unsupported or ambiguous account capabilities remain blocked. See [KNOWN_LIMITATIONS.md](docs/KNOWN_LIMITATIONS.md) and the [live checklist](docs/LIVE_TRADING_CHECKLIST.md).

**AI cannot guarantee 100% profitable trades or ₹2 lakh monthly profit from ₹2,000.** The income goal never changes risk limits or forces a trade. Training on synthetic data demonstrates software behavior, not a market edge.

The active runtime is `app.main`; archived v2 files and the original master specification are retained for reference.
