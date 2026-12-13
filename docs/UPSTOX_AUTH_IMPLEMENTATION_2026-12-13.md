# Upstox automatic authentication implementation — 13 December 2026

Implemented the documented individual-app PIN/TOTP token endpoint, encrypted
one-time dashboard setup and an optional server-environment opt-in. The backend
renews expired tokens, verifies the broker account, bounds expiry to the next
03:30 IST and stores the result without rewriting `.env`. Valid managed tokens
are retained. Existing manual credentials remain the fallback only when no
managed connection is configured.

REST clients read the current trading credential per request, including the
independent protection process. Streaming reconnects after credential changes.
PAPER Analytics credentials cannot become live trading credentials. Daily token
renewal changes neither execution mode nor live authorization. Saving/replacing
a connection requires a flat owned live account, revokes its existing live
activation and requires fresh reconciliation; changing app identity invalidates
previous account review attestations.

The scheduler uses database-clock leadership, attempt persistence and generation
fences. Temporary failures have five-minute backoff and a three-attempt daily
cap; invalid login settings or account identity stop for owner review. Secrets
are encrypted and excluded from status, audit payloads and record exports.
Owner session, CSRF and password/MFA step-up protect configuration actions.

Local verification:

- Full core suite: **341 tests passed**, with one PostgreSQL suite skipped
  locally because no disposable PostgreSQL test URL was supplied.
- Final focused authentication suite: **19 passed**.
- Production dashboard build and TypeScript checks passed.
- Isolated stack and browser workflow: **33 checks passed**, including encrypted
  setup, clearing secret inputs, disabled defaults, unchanged PAPER mode, empty
  real-order records, dashboard MFA, mobile layout and no JavaScript errors.
- Added a PostgreSQL contract for encrypted renewal storage, replica ownership
  and stale-result fencing. GitHub CI runs this against a disposable database,
  alongside the existing database, native recovery, build and dependency checks.

All renewal tests use fake credentials and mocked broker responses. **Actual
Upstox automatic login has not been exercised**: the owner must privately enter
the one-time broker API key, PIN and TOTP setup secret. Automatic renewal is
disabled by default. A successful broker renewal must be observed before calling
the connection verified. This feature is authentication infrastructure and does
not establish profitable trading or satisfy live strategy acceptance gates.

See [setup and runtime behavior](UPSTOX_AUTOMATIC_AUTH.md).
