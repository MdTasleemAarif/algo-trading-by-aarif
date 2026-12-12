# Arixa AI Trading Platform — v5

See the [12 December context strategy and validation audit](docs/IMPLEMENTATION_STATUS_2026-12-12.md)
for the expanded requirements, tested changes, remaining gaps, manual environment
fields, and live-mode gates. The expanded specification is not represented as fully
complete or accepted for real-money execution.

A runnable trading research, paper simulation and gated live-execution platform for Upstox NSE cash equities and CoinDCX INR spot. This release updates the existing project, retains its earlier functionality, and implements the previously listed ensemble, execution learning, reference accounting, streaming and deployment/recovery components.

## Run locally

To start the complete local PAPER stack from the project root (Python 3.12+ and Node.js 22+):

```bash
# First setup only, if dependencies are not installed:
python scripts/run_local.py --install --dev
# Later starts:
npm run dev
```

Open the URL printed by the launcher (normally http://localhost:3000; port 3100 is
used when 3000 belongs to another app). The launcher starts the Python backend, API gateway,
and dashboard together. It reads owner-login settings from the root `.env` and
creates a separate SQLite database and encryption key under `data/local-paper/`.
Cloud database settings and private broker trading secrets are excluded.
On first startup, the local owner is created with
those admin credentials. Local PAPER records are independent of cloud records.

Install Python 3.12 and Node.js 22+, extract the ZIP, enter `ai-trading-platform`, then run:

```bash
python scripts/run_local.py --install --build
```

If no admin password is configured, create one when prompted. Later starts can
use `npm run dev` or `python scripts/run_local.py`. Stop with Ctrl+C. Setup requires
internet access to install dependencies; the ZIP contains source and lockfiles.
`--build` runs a production-style local build. `npm run dev:web` starts only the
dashboard using the configured backend URL; use the complete stack for local testing.

Default local mode is PAPER with **₹2,000 total virtual capital**, split between venue accounts. The local launcher always uses PAPER. Provider access, optional streams and live execution are disabled by default.

For automatic paper trading, set `PAPER_MARKET_DATA_ENABLED=true` in `.env` and
restart `npm run dev`. Open **Automation & security → Automatic paper trading**,
leave **CoinDCX public market data** selected, and click **Prepare and start PAPER**.
The background setup discovers affordable INR markets, imports closed 15-minute
candles, trains and backtests a candidate, selects it for paper use, and enables
the watchlist. Setup progress, errors, and current decisions are shown on the page.
CoinDCX public data does not require its private API secret. Selecting Upstox later
can use a read-only `UPSTOX_ANALYTICS_TOKEN` and its actual
`UPSTOX_ANALYTICS_TOKEN_EXPIRES_AT`. The local launcher loads these PAPER data
fields when market-data access is enabled. Ordinary daily tokens remain supported.

For the context strategy family, use **Automation & security → Context strategy
research and validation**. The authenticated background study collects up to 60
days of verified history and requires historical acceptance before PAPER
promotion. Failed evidence can leave the watchlist scanning without entries.
Progress persists on the backend; a local backend still needs the laptop on.

The worker checks the watchlist approximately every ten seconds after completing
each cycle. It can return `NO_TRADE` when signal, freshness, spread or risk checks
fail. A prepared strategy is not proof of profitability. The pause button cancels
pending automatic entries and continues quoting open paper positions for protective
exits. Keep the local backend running; local SQLite and paper records are not
published to GitHub or merged into cloud trading records.

On AWS, the backend continues independently of your laptop while the instance
and database are available. Enabled PAPER watchlists automatically retrain and
backtest a replacement when a model requires revalidation. Recovery has a bounded
process timeout and a five-minute failure retry delay; progress appears under
**Automatic PAPER model recovery**. It never approves real trading or relaxes
signal/risk checks. Initial setup completion is separate from current worker state.

## Implemented software

Multi-market PAPER setup supports up to 10 instruments per market (20 total),
ranked qualifying signals and a separate open-position monitoring task. A PAPER
portfolio profile permits up to two positions total within the existing capital,
reserve and loss constraints. See [multi-market PAPER operation](docs/MULTI_MARKET_PAPER.md)
for selection, resource limits and the separate live-readiness requirements.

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
