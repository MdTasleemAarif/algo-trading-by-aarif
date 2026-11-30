# Operations — v5

## Defaults and secrets

PAPER starts with ₹1,000 virtual cash per venue. The local launcher binds services to loopback, loads a private .env and rejects LIVE/LIVE_CANARY. All live activation, account state and approvals reside in the selected PostgreSQL store.

The server holds broker/provider/database keys. No key belongs in browser code, prompts, source control or an exported ZIP. MFA seeds use APP_ENCRYPTION_KEY; encrypted backups use a separate BACKUP_ENCRYPTION_KEY. Preserve both outside database backups and restrict file access. Passwords use scrypt; sessions are stored as token hashes with eight-hour expiry.

Use the broker's supported authorisation renewal. A read-only Upstox analytics token is not a trading token. Current registered-IP, account permissions, product restrictions and compliance requirements must be checked with the broker.

## Optional configured providers

| Variables | Effect |
| --- | --- |
| NEWS_ENABLED, NEWS_FEED_URL, NEWS_ALLOWED_HOSTS, NEWS_API_KEY | Licensed JSON news feed; disabled by default |
| LLM_ENDPOINT, LLM_ALLOWED_HOSTS, LLM_MODEL, LLM_API_KEY | Tool-free structured extraction using a chat-completions-shaped provider contract |
| LLM_DAILY_BUDGET_INR, LLM_MAX_REQUEST_COST_INR, LLM_DAILY_REQUEST_LIMIT | Durable conservative request budget; failures/unknown responses keep reservations |
| AUTO_RETRAIN_ENABLED, AUTO_RETRAIN_FAMILY | One bounded challenger process at a time, six-hour per-instrument schedule, no automatic promotion |
| ALERT_WEBHOOK_URL, ALERT_ALLOWED_HOSTS | Optional critical alert delivery with stable idempotency key and explicit unknown-send state |
| ENCRYPTED_BACKUP_DIRECTORY, BACKUP_ENCRYPTION_KEY | Daily encrypted local SQLite snapshots; disabled unless configured |
| REFERENCE_FEED_ENABLED, REFERENCE_FEED_URL, REFERENCE_ALLOWED_HOSTS, REFERENCE_API_KEY | Optional normalized licensed reference/statement feed, off by default |
| PGSSLMODE, PGSSLROOTCERT | PostgreSQL connection verification and CA path |

Allowlisted endpoints must use HTTPS, no URL credentials, no redirects and no private/reserved DNS addresses. Use reputable fixed provider hosts; this is not an arbitrary-URL web scraper. LLM results are schema-validated and cannot issue orders or alter policy. They may cause a conservative news blackout, never increase sizing.

## Run the independent live supervisor

Set LIVE_CANARY/LIVE and DATABASE_URL only after deployment/account review. Use the same store and account configuration as the API:

```bash
python -m app.supervisor --venue UPSTOX
python -m app.supervisor --venue COINDCX
```

Run each venue in its own monitored process/container. Database leases fence competing supervisors. Native stop and account capability must be verified first; the supervisor can run with no entries while readiness is blocked. Heartbeats expire within seconds. No dashboard callback is needed for existing protection.

Pause stops new exposure and cancels entry remainders. Kill requests controlled exits while keeping protective actions available. Unknown broker outcomes are queried rather than blindly retried. For persistent ambiguity, use the broker's verified account/order view and reconcile before any explicit rearm. Do not reset database records to bypass locks.

## Backup and recovery

Use the encrypted backup CLI and restore commands in START_HERE.md. Restore only to a new offline path, verify SQLite/audit integrity, preserve broker IDs and disable old writers. The restore utility revokes sessions, disables live activations and locks new entries. A restored snapshot may lag the broker; complete actual-fill/account reconciliation before considering activation.

PostgreSQL native encrypted pg-backup/pg-restore, a dedicated client image and suspended daily CronJob are implemented. Restore requires a different empty target, revokes sessions/activations and locks entries. See HA_AND_RECOVERY.md for commands, key custody, off-host retention and the required actual restore drill. SQLite's helper remains specific to SQLite.

## Host operations

Supply TLS, the actual ALLOWED_ORIGINS, production cookie settings, firewall rules, registered outbound IP, clock monitoring, least-privilege account keys, secret rotation and resource measurements. Observe actual stop coverage, stale marks, alerts, unknown charges and reconciliation failures.

Docker and PostgreSQL runtime/restore were not executable on the build host. Test them and the broker contracts on the deployment host. A source ZIP is not a deployed HA service or a regulated commercial platform.
