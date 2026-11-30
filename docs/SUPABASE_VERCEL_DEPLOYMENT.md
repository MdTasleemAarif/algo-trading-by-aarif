# Supabase + Vercel deployment

This is the supported cost-conscious cloud layout for a personal deployment. It does not promise profit and it deliberately starts in `PAPER` mode. For beginner account signup and the detached free-VM startup workflow, follow [FREE_CLOUD_BACKEND.md](FREE_CLOUD_BACKEND.md).

## Current hosting preference — 29 November 2026

- Run the application and initial PAPER acceptance on a cloud server. The owner's computer does not need to run the backend.
- Use a free server tier initially, subject to its actual compute, storage, networking and availability limits. Paid hosting is deferred to a later owner decision; no income target is evidence that an upgrade will be affordable.
- Keep Supabase as the cloud PostgreSQL database. The dashboard can use Vercel if the selected plan's eligibility and limits fit.
- The server provider/account is not yet confirmed. Oracle Cloud Always Free is a candidate, not a provisioned or certified deployment. Check capacity, reserved public IP availability, ARM dependency support and current charges before choosing resources.
- Oracle documents possible reclamation of idle free VMs and no free-tier SLA. Do not promise uninterrupted trading on a free tier or generate artificial load to avoid provider policies. See [Always Free resources](https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm) and [Free Tier FAQ](https://www.oracle.com/cloud/free/faq/).
- Broker credentials alone do not enable real-money trading. Keep `PAPER` until the cloud deployment and existing live acceptance requirements are verified. The corrupt source modules were restored on 29 November; source validation and actual cloud acceptance must still precede deployment approval.
- Runtime `.env` settings and certificate paths must refer to the cloud server and deployed dashboard, rather than the owner's Windows machine. Preserve existing encryption keys when transferring configuration securely.

## Architecture

```text
Browser
  -> Vercel: Next.js dashboard only
  -> HTTPS api.your-domain.example
  -> Caddy on an always-on static-IP host
  -> NestJS API -> Python trading core/supervisors
  -> Supabase PostgreSQL
                 |
                 +-> Upstox / CoinDCX / optional data providers
```

Do not deploy the execution supervisor to Vercel. Broker streams and order supervision require an always-on process, and Upstox requires order API traffic to originate from the registered static IP. Keep all database, broker, encryption, news and AI secrets off Vercel; Vercel needs only `CORE_API_URL`.

## Cost stages

As checked on 21 November 2026:

- Development and paper testing can use Supabase Free and Vercel Hobby (only when its personal/non-commercial eligibility applies). The backend can run locally, but this is not a 24/7 deployment.
- A real-money deployment should budget for an always-on host with a fixed outbound IPv4 address and a domain. Supabase Pro starts at USD 25/month and includes daily backups; the free database can pause after inactivity and has no backups. Vercel Pro starts at USD 20 per user/month if Hobby eligibility or limits do not fit.
- Broker charges, taxes, spreads, slippage and paid data are separate. AI/news APIs are optional and should remain disabled initially.

Official references: [Supabase pricing](https://supabase.com/pricing), [Supabase database connections](https://supabase.com/docs/guides/database/connecting-to-postgres), [Vercel Hobby](https://vercel.com/docs/plans/hobby), [Vercel terms](https://vercel.com/legal/terms), and [Upstox static-IP APIs](https://upstox.com/developer/api-documentation/announcements/static-ip-apis/).

With only Rs 2,000 of trading capital, recurring production infrastructure may cost more than the capital and any plausible return. Use the free paper stage first. Never increase risk to pursue an income target.

## 1. Supabase

Create a project and copy the PostgreSQL connection details from **Connect**.

- On an IPv4-only backend, use the Supabase session pooler URL for `DATABASE_URL`. Do not use the transaction pooler for this persistent backend.
- If the host has working IPv6, the direct URL can be used for `DATABASE_URL`.
- Set `BACKUP_DATABASE_URL` to the direct connection URL because `pg_dump` and restore do not use a pooler. If the host cannot reach that IPv6 endpoint, obtain a compatible direct connection option before enabling native backups.
- Percent-encode special characters in the password inside a URL.
- Set `PGSSLMODE=require`. For hostname and CA verification, use `verify-full` and set `PGSSLROOTCERT` to the downloaded Supabase CA path on the backend host.

The schema is initialized by the trading core on its first connection. Do not put either connection string in the Vercel project.

## 2. Private backend `.env`

Copy `.env.example` to `.env` on the backend host and fill at least:

```dotenv
APP_ENV=production
TRADING_MODE=PAPER
DATABASE_URL=postgresql://...
BACKUP_DATABASE_URL=postgresql://...
PGSSLMODE=require
PGSSLROOTCERT=
ALLOWED_ORIGINS=https://your-dashboard.vercel.app
BACKEND_DOMAIN=api.your-domain.example
APP_ENCRYPTION_KEY=<persistent generated key>
BACKUP_ENCRYPTION_KEY=<different persistent generated key>
```

Generate each key separately:

```powershell
$env:PYTHONPATH="services/trading-core"
.\.venv\Scripts\python.exe -m app.cli generate-key
```

Store the keys outside the database and outside backups. Do not commit `.env`, paste secrets into chat, or prefix a browser-visible variable with `NEXT_PUBLIC_`.

For later authenticated read-only data, fill the relevant Upstox/CoinDCX values. Leave `NEWS_ENABLED`, `REFERENCE_FEED_ENABLED`, LLM settings, and all live activation controls disabled until each provider and budget has been reviewed.

## 3. Backend host and DNS

Provision a small always-on Linux host with Docker Compose and a fixed public outbound IPv4 address. Create a DNS `A` record for `BACKEND_DOMAIN` pointing to it and allow inbound TCP 80/443. Caddy obtains and renews TLS automatically after DNS resolves.

Copy the repository and private `.env` to the host, then check and start the paper services:

```bash
docker compose -f docker-compose.supabase.yml config --quiet
docker compose -f docker-compose.supabase.yml up -d --build trading-core api caddy
docker compose -f docker-compose.supabase.yml run --rm trading-core python -m app.cli check-database
```

Verify `https://api.your-domain.example/health`. Inspect logs without printing the environment:

If `ADMIN_PASSWORD` was configured and the database had no users, the owner is initialized automatically. Otherwise use the interactive `init-admin` command once. It does not reset an existing owner.

```bash
docker compose -f docker-compose.supabase.yml ps
docker compose -f docker-compose.supabase.yml logs --tail=100 trading-core api caddy
```

Create an encrypted native backup on demand with a unique filename:

```bash
docker compose -f docker-compose.supabase.yml --profile backup run --rm postgres-backup
```

Move encrypted backups off the host and conduct a restore drill into a separate empty database. The project also needs Supabase platform backups appropriate to the selected plan.

## 4. Vercel dashboard

Import the repository into Vercel and set the project root directory to `apps/web`. The included `vercel.json` uses the Next.js build. Add this server-side environment variable for Production and Preview as appropriate:

```dotenv
CORE_API_URL=https://api.your-domain.example
```

Deploy and add the final dashboard URL to backend `ALLOWED_ORIGINS`, then restart the backend. Confirm `https://your-dashboard.vercel.app/api/health` works through the dashboard rewrite. Do not add `DATABASE_URL`, broker keys, encryption keys, or LLM keys to Vercel.

## 5. Live remains a separate acceptance step

Keep `TRADING_MODE=PAPER`. The `live` Compose profile does not bypass MFA, readiness, reconciliation, time-limited owner activation, static-IP registration, model validation, venue rules, or the checklist in `LIVE_TRADING_CHECKLIST.md`.

Only after every readiness item is evidenced should the independent supervisors be considered. No software test can establish a profitable edge, guaranteed monthly income, or a maximum loss during market gaps or external failures.
