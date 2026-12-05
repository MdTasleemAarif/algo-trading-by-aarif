# GitHub deployment

The application source repository is https://github.com/MdTasleemAarif/algo-trading-by-aarif.
GitHub owner authorization, the AWS timer, and the Vercel GitHub connection were
configured on 30 November 2026. The dashboard is available at
https://algo-trading-by-aarif.vercel.app and the backend runs in PAPER mode.

## Update sequence

1. Push changes to `main`. GitHub Actions runs Python tests, disposable PostgreSQL
   integration tests, both Node builds and dependency audits, and Compose checks.
2. Successful checks advance `deploy/backend` to that commit.
3. AWS checks that public branch every minute using outbound HTTPS. It builds
   commit-tagged Docker images and checks the real database connection.
4. Pending migrations require an encrypted PostgreSQL backup before transactional
   schema changes. Applied migration files cannot be edited or removed. New files
   belong in `services/trading-core/migrations/NNNN_description.sql`.
5. AWS starts the containers and checks HTTPS, PAPER mode, and the exact revision.
   A failed service upgrade attempts to restart the previous images. Schema changes
   remain additive; no automated database restore or deletion happens.
6. Actions advances `deploy/production` only after AWS confirms the new revision.
   Vercel's native GitHub integration then builds the dashboard.

CI also exercises native encrypted backup and empty-target restore against
disposable databases. The backup image includes PostgreSQL 16, 17 and 18 clients
and selects the matching major version. Restore reuses the empty target's existing
public schema and disables live activations after recovering application records.

Configure the Vercel project root as `apps/web`, its production branch as
`deploy/production`, and its `CORE_API_URL` environment variable as the backend
HTTPS origin. The checked-in Vercel configuration disables deployments from other
branches. GitHub's `BACKEND_HEALTH_URL` Actions variable may override the default
backend health URL in the workflow.

## Persistent configuration and data

The AWS deployment root is `/home/ubuntu/arixa-deploy`. Secrets stay in
`shared/.env`, certificates in `shared/certs`, and encrypted migration backups in
`shared/backups`. Every release uses those same locations. Supabase records and
Docker named volumes survive updates. GitHub pushes update schema through migration
files; they do not copy local records into Supabase or reset the database.

Do not commit `.env`, database exports, broker keys, certificates with private keys,
or generated build output. Frontend code must never receive broker or database
credentials. Vercel needs only its public backend URL for the server-side proxy.
Changing an environment value requires updating the relevant service configuration;
it does not propagate through Git.

## AWS setup and diagnosis

Prepare the private `shared/.env` with `TRADING_MODE=PAPER`, `APP_ENV=production`,
the existing persistent application encryption key, a backup encryption key,
database/admin settings, dashboard HTTPS origin, and `BACKEND_DOMAIN`. Native
backups must connect to the same Supabase project using its direct endpoint or
session pooler on port 5432. Preserve both encryption keys separately from backups.

Run as `ubuntu` from an uploaded source checkout:

```sh
python3 scripts/install_auto_deploy.py \
  --repository https://github.com/MdTasleemAarif/algo-trading-by-aarif.git \
  --health-url https://algo-trading-by-aarif-api.16-178-65-68.sslip.io/health
```

Inspect `systemctl status arixa-deploy.timer`, `journalctl -u arixa-deploy.service`,
and the private `/home/ubuntu/arixa-deploy/deploy.log` on the server. Native command
output stays in that private log. Failed CI or deployment checks prevent the
dashboard production branch from advancing. GitHub Actions and Vercel deployment
pages show their own build results.

Automatic deployments deliberately require PAPER mode. Live-mode maintenance,
broker requirements, service reliability, and strategy validation require separate
review before any real orders. Hosting tests do not demonstrate profitable trading.

## Hosted automatic paper trading

After the expected revision is healthy on AWS and the dashboard deployment is
ready, sign in at `https://algo-trading-by-aarif.vercel.app`. Open **Automation &
security**, select **CoinDCX public market data**, and use **Prepare and start
PAPER**. Leave Upstox deferred until its current market-data access is configured.
Preparation imports actual closed candles, trains and backtests a paper candidate,
then enables the hosted worker. Review its setup result and recent worker timestamp.
This setup uses public CoinDCX market data; it does not need private trading keys.

The **AI Decision** page displays measured/required signal checks and refreshes
while visible. **Orders** and **Positions** show the cloud paper ledger. A running
worker may legitimately record NO_TRADE; deployment does not force entries or
weaken thresholds. Failed preparation, stale data, and failed signal/risk checks
must remain visible and must not be represented as completed trades.

The cloud backend and Supabase records continue independently of the owner's
laptop and browser. Local SQLite history and models are not copied into Supabase.
Verify hosted readiness and a recent worker cycle before shutting down the local
test stack. Keep the backend in PAPER mode throughout this acceptance period.
