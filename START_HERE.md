# Start here — v5

## 1. Install and start

Install Python 3.12 and Node.js 22+. Extract the ZIP, open a terminal inside `ai-trading-platform`, and run:

```bash
python scripts/run_local.py --install --build
```

Use `python3` if required on your system. Setup creates a virtual environment, installs pinned dependencies, builds the applications and asks you to create a password of at least 12 characters. Open http://localhost:3000, username `admin`. Stop with Ctrl+C. Restart with `python scripts/run_local.py`.

Keep ports 3000, 3001 and 8000 available. The local services bind to loopback. The first setup creates a private .env encryption key; preserve it separately from backups. The ZIP includes no generated keys, passwords, trading database or trained live champion. Subsequent sessions retain state in data/platform.db.

## 2. Exercise paper trading

1. Overview → Load synthetic research data.
2. Research → select PAPER_EQ or PAPER_COIN → Train candidate → Run backtest.
3. Orders → submit the default paper order, then send a later synthetic quote.
4. Send bid 102.10 / ask 102.12 / available quantity 1000 to exercise a target exit.
5. Inspect positions, reservations, order states, reports, audit and CSV exports.
6. Reconcile the ledger. Entry locks preserve protective exits.
7. Advanced platform → Train neural ensemble. Its result is a candidate; use Research to review backtests and explicitly promote a paper model.

Synthetic prices and profits are demonstrations. With a small account, valid risk, fees and minimum order rules may produce NO_TRADE.

## 3. Reproduce the release checks

```bash
python scripts/test_all.py
python scripts/validate_repo.py
python scripts/preflight.py
```

The runner uses a temporary paper database and strips broker/provider keys. It writes evidence/local-acceptance.json. Use `--build` to install and build both Node apps. For browser testing, install requirements-dev.txt and Chromium into the same virtual environment first, then run `python scripts/test_all.py --browser`. Linux browser hosts may need Playwright system libraries.

Dedicated PostgreSQL checks use `POSTGRES_TEST_URL` with `python scripts/test_all.py --postgres`. Use an isolated disposable database; the tests create/drop random schemas. These checks are separate from the Python unit-suite count recorded in BUILD_REPORT.md.

## 4. Set up MFA

Automation & security → Authenticator security: re-enter your password, choose Set up authenticator, add the displayed secret to your authenticator app, then confirm a fresh code. Save the eight recovery codes privately. Existing sessions are revoked.

Recovery login uses the explicit recovery checkbox. Codes are single-use. Fresh authenticator codes are required for sensitive reviews once MFA is enabled. CLI recovery `python -m app.cli reset-mfa --username admin` revokes sessions and disables live entry activations.

Before CLI commands, use the virtual environment and set PYTHONPATH to services/trading-core. Linux/macOS: `export PYTHONPATH=services/trading-core`. PowerShell: `$env:PYTHONPATH="services/trading-core"`. CLI tools read process environment, not .env automatically.

## 5. Configure actual data and automation

Keep secrets server-side in a private .env or secret manager. Read .env.example.

- Research → sync permitted venue metadata/history with supported account credentials.
- Automation & security → save a watchlist of at most ten instruments, e.g. `[{"venue":"UPSTOX","instrument_id":"NSE_EQ|your-permitted-key","timeframe":"15m"}]`.
- Train and explicitly select a paper champion before enabling decisions.
- Advanced platform → enable market streams. Feed health records show disconnects and recovery. Book/LTPC updates are not assumed to be a full exchange trade tape.
- AUTO_RETRAIN_ENABLED=true schedules bounded challengers at most every six hours per instrument. AUTO_RETRAIN_FAMILY=ensemble selects neural challengers. Training cannot promote itself to live.
- NEWS_ENABLED and REFERENCE_FEED_ENABLED enable separately configured allowlisted providers. Both default false. The reference provider must implement the normalized schema in ADVANCED_GUIDE.md.
- Optional LLM extraction requires provider/model credentials and a nonzero reviewed budget. It has no tools or broker authority; results may cause abstention.
- Import reviewed corporate actions, FX, fee statements and tax rules through Advanced platform. Read ADVANCED_GUIDE.md before changing reference records.

Provider licensing and broker-supported authentication remain your responsibility. Login renewal may require your interaction.

## 6. Administration and backups

With the correct environment, virtual environment and PYTHONPATH:

```bash
python -m app.cli init-admin
python -m app.cli create-viewer --username viewer
python -m app.cli reconcile
python -m app.cli integrity
python -m app.cli generate-key
python -m app.cli backup-encrypted --destination backups/offline.db.fernet
python scripts/restore.py --source backups/offline.db.fernet --target data/restored.db --encrypted
```

Generate and securely configure BACKUP_ENCRYPTION_KEY before encrypted backup/restore. Keep APP_ENCRYPTION_KEY and backup keys separately from snapshots. Restore uses a new offline database, locks entries and revokes sessions.

For PostgreSQL, native pg-backup/pg-restore commands, a dedicated backup image and a suspended daily CronJob template are implemented. See docs/HA_AND_RECOVERY.md. Restore requires an empty target different from the source; actual broker/account reconciliation is required before any later activation.

## 7. Containers and real-money operation

Copy .env.example to a private .env, retain PAPER and set unique secrets:

```bash
docker compose build
docker compose run --rm trading-core python -m app.cli init-admin
docker compose up -d
```

For PostgreSQL add `-f docker-compose.yml -f docker-compose.postgres.yml` to every Compose command and configure POSTGRES_PASSWORD. Use URL-safe credentials or percent-encode a password when composing DATABASE_URL. No automatic SQLite migration is implied.

Live rollout requires the checklist in docs/LIVE_TRADING_CHECKLIST.md, a shared PostgreSQL store and independent `app.supervisor --venue UPSTOX` / `--venue COINDCX` processes. HA manifests start in PAPER and supervisors have zero replicas. Replace placeholder images/domain and supply secrets before deploying.

Live readiness needs supported native stops, fresh account reconciliation, current costs/compliance evidence, MFA, validated model-specific market-quality observations and explicit time-limited owner activation. A setting cannot substitute for those observations.

For the personal Supabase database + Vercel dashboard layout, including the separate static-IP execution host, follow [docs/SUPABASE_VERCEL_DEPLOYMENT.md](docs/SUPABASE_VERCEL_DEPLOYMENT.md).

No test result establishes future profits or a maximum possible loss.
