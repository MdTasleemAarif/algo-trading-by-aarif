# Authenticated API — v5

The Python core listens on 8000 locally. The dashboard calls /api/* through NestJS on 3001. Cookie and CSRF headers pass through the gateway. Financial GET routes require a server session; state-changing routes require owner role, the session CSRF token and an allowed Origin. MFA-protected reauthentication additionally accepts password and a fresh otp field.

## Main route groups

| Routes | Purpose |
| --- | --- |
| GET /health, /health/ready, /auth/setup-status; POST /auth/login | Public health/setup and password + optional OTP/recovery login |
| GET /auth/me; POST /auth/logout | Current session/revocation |
| GET /auth/mfa/status; POST /auth/mfa/begin, /auth/mfa/confirm | Encrypted TOTP enrolment, session revocation, one-time recovery codes |
| GET /status, /readiness, /metrics | Labelled paper status, readiness checks and separate live metrics |
| GET /records/{collection}; /export/{collection}.csv | Allowlisted records and formula-safe CSV; users/sessions/seeds are never exportable |
| POST /instruments, /paper/quote, /paper/orders | Paper metadata/quote/order workflow; account balances are not accepted from clients |
| POST /orders/{id}/cancel, /positions/{id}/close | Paper cancellation and controlled exit |
| POST /control/{scope}/{action} | GLOBAL/UPSTOX/COINDCX pause, resume, kill, explicit rearm |
| POST /configuration/risk, /configuration/costs/{venue} | Flat-account policy/cost settings within the hard envelope |
| POST /configuration/costs/{venue}/verify | Reauthenticated evidence for the current cost version |
| POST /data/import, /data/backfill; GET /data/candles | Closed candles with source and first-observation provenance |
| POST /models/train, /backtests, /models/{id}/promote-paper | Research and explicit paper registry workflow |
| POST /models/{id}/approve-live | Economic/paper evidence approval; accepts username, password, otp |
| POST /news; GET /reports/{period} | Manual news evidence and paper/live-separated reports |
| POST /venues/{venue}/check, /sync; /venues/UPSTOX/calendar | Read-only venue and official NSE session observations |
| POST /venues/UPSTOX/paper-token | Owner + password/MFA + CSRF; verify and encrypt PAPER-only token with actual expiry; never returns credentials |
| POST /universe/{venue}/discover | Rotating bounded coarse liquidity scan |
| GET /automation/status; POST /automation, /automation/run-once | Watchlist/worker controls; no bypass of live gates |
| GET /live/status | Separate actual jobs, orders, fills, positions, coverage, locks and provisional charges |
| GET /live/history, /live/history.csv | Bot-owned actual trades, P&L/charges, India-date filters, daily/monthly summaries and paginated export |
| POST /live/{venue}/observe-account, /review | Authenticated broker observation and clearly labelled owner attestations |
| POST /live/{venue}/native-stop-contract | Account-specific native stop contract attestation |
| POST /live/{venue}/activate, /rearm | MFA/password review, allocation and persistent lock management |
| POST /live/execute | Model evaluation queues an expiring plan; the API does not place it directly |
| POST /live/jobs/{id}/exit | Request a quantity-safe supervised live exit |
| POST /live/statement-charge | Immutable INR fee/TDS statement totals; correction is posted as a delta |

## Request examples

Login: `{"username":"admin","password":"your-private-password","otp":"123456","recovery":false}`. Omit otp when MFA has not been configured. Recovery codes require recovery=true.

Automation: `{"enabled":true,"watchlist":[{"venue":"UPSTOX","instrument_id":"NSE_EQ|permitted-key","timeframe":"15m"}]}`.

Live evaluation: `{"venue":"UPSTOX","instrument_id":"NSE_EQ|permitted-key","timeframe":"15m"}`.

Evidence: `{"password":"private","otp":"fresh-code","kind":"compliance","source_url":"https://official-or-reviewed-evidence","notes":"Specific reviewed evidence for this account and product."}`.

Activation: `{"password":"private","otp":"fresh-code","allocation":"1000"}`. Combined live allocations cannot exceed ₹2,000.

Statement: `{"password":"private","otp":"fresh-code","fill_id":"broker-execution-id","statement_id":"unique-statement-reference","fee_inr":"1.00","tds_inr":"2.00"}`. These are reviewed actual totals for that fill, not estimates. Repeating an identical reference is idempotent; changing its contents is rejected.

## Added v5 routes

| Routes | Purpose |
| --- | --- |
| GET /advanced/status | Owner-only ensemble/execution/reference/feed/leadership inspection |
| POST /advanced/reference | Reauthenticated typed immutable actions/FX/lots/actual statements/tax-rule import |
| POST /advanced/reconcile | Idempotent due-action and third-asset charge resolution |
| GET /advanced/adjusted-candles | As-of research view; raw executable prices remain separate |
| GET /advanced/tax-report | Effective reviewed-rule scenario, with missing-charge/basis blockers |
| POST /advanced/execution/train | Chronological fill/cost learner from sufficient observations |
| POST /advanced/execution/{id}/approve | Password/MFA review and PAPER/LIVE evidence boundaries |
| POST /streaming/config | Enable read-only watchlist feeds and optional live recovery gate |
| POST /streaming/replay | Typed normalized events, PAPER/REPLAY only, synthetic provenance |

POST /models/train accepts family=linear or family=ensemble. See ../ADVANCED_GUIDE.md for complete new request schemas. /health/ready checks database connectivity and exposes no account data.

Trading/validation rejection returns HTTP 409 with a stable reason code. Authentication/role/CSRF errors return 401/403. Invalid request schemas return 422. The removed legacy /execute path is not supported.

History accepts optional `venue`, `from_date` and `to_date` (`YYYY-MM-DD`, inclusive India dates), plus `offset` and JSON `limit` (1–500). A trade groups one execution job, not every partial fill as a new trade. Final net P&L is null until the position is closed and actual charges are resolved; known realised P&L is shown separately. TDS is a credit rather than a trading expense. CSV returns up to 500 rows from the supplied offset; `X-History-Has-More` indicates additional pages. This history does not import unrelated or pre-existing broker trades.
