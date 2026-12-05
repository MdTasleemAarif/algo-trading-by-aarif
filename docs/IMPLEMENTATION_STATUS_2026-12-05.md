# Implementation and live-readiness report — 5 December 2026

This is an engineering status report, not a profitability certificate. The entire
expanded specification is **not complete or accepted for live trading**. The live
mode control must not be interpreted as approval to trade an unvalidated model.

## Audit scope

The starting source inventory covered 140 Python/TypeScript/JavaScript/SQL and
deployment files (15,425 lines, 116 Python modules). The inventory is saved locally
under `evidence/code-audit-inventory.json`. Static inventory and source validation
were followed by focused review of the active API, financial transactions, risk
rules, broker bridge, supervisors, recovery, paper worker, data/model lineage,
configuration, authentication, frontend integration, and tests. Inventory does not
prove every behavior correct. Legacy modules were retained for compatibility;
new behavior extends the active `app.platform` runtime and the existing store.

## Delivered in this change

- Header Paper Trading / Real Trading control, server readiness report, owner
  password and single-use MFA authorization. LIVE is blocked on the local PAPER
  deployment. A reviewed live-capable deployment can opt into runtime switching.
- Durable mode selection, a deployment ceiling, cross-process entry fencing,
  an atomic capital allocation/activation transition, and revocation of new live
  entries when PAPER is requested. Open live positions retain independent
  protection; a full mode switch waits for reconciliation and flat accounts.
- Monthly loss limit, maximum daily entries, a cash reserve, minimum price
  reward/risk, positive reward after assumed fees, configurable model thresholds,
  and hard floors/ceilings that cannot be weakened through the settings API.
- Risk settings form with password/MFA reauthentication. Live champions are
  marked for revalidation when policy changes. Historical paper records remain.
- Persistent automatic-decision explanations, deduplicated per signal/cutoff so
  repeated polling does not create the same NO_TRADE row every ten seconds.
- Read-only AI Decision dashboard and authenticated analysis API: closed-candle
  trend/regime, indicators, levels, structure, candlestick candidates, geometric
  chart candidates, potential trap signals, volume provenance, timeframe
  availability, recorded model decision, and actual stored paper order details.
- Conservative timeframe aggregation: full contiguous crypto buckets only.
  Missing candles are not fabricated. Unsupported history remains unavailable.
- Readiness gates now use one database snapshot rather than opening a connection
  per check. Restores clear mode authorization and disable automatic entries.
- Statement fee/TDS corrections now use immutable accounting deltas rather than
  timestamp order. Equal or backwards clocks cannot select an older fee total.
- Repeated imports of an already resolved candle repair are idempotent, including
  decimal formatting differences. Genuine price/volume changes still invalidate
  affected models and retain the original observation and revision history.
- Shared signal checks now serve paper decisions, live planning and model backtests.
  Backtests honor the configured probability/net-return thresholds and record their
  policy version. Missing, non-finite or inconsistent model outputs cannot authorize
  entry. Existing 60% probability / 0.15% estimated net-return floors are unchanged.
- AI Decision shows each signal check's measured value and requirement, with a normal
  waiting state instead of treating a rejected opportunity as a backend error. It
  refreshes every 15 seconds while visible, without overlapping scheduled requests.
- Hosted acceptance exposed request timeouts during synchronous remote database
  work. Account/live/automation snapshots and multi-timeframe history now use
  batched reads. Candle imports pipeline new rows within the original transaction;
  cached reads reflect upserts/deletes and remain isolated from caller mutation.
  Background maintenance, history import and paper execution hand off blocking
  work so the API event loop can continue processing requests.
- The paper quote/entry transactions prefetch their risk inputs under the same
  database writer lock and retain read-after-write accounting. Observation/charge
  collection also uses batched snapshots. Worker configuration/exposure is read
  together and an unchanged history snapshot is reused within its cycle. These
  reduce quote-update delays without relaxing freshness or financial limits.
- PAPER model lineage now records the exact training/calibration/holdout candle
  span. Later candles cannot invalidate that historical model; actual revisions
  or filled gaps inside its captured span still require revalidation. Live
  approvals retain conservative invalidation. Paper promotion rechecks the
  captured dataset hash under the database writer lock to close the training race.
- Enabled PAPER watchlists recover a missing/invalidated model using a separate
  credential-restricted training/backtest process. A shared lease, job deadline,
  180-second process timeout, five-minute failure cooldown and final mode/watchlist
  fence prevent duplicate or unauthorized activation. Recovery cannot approve
  LIVE, reset money/history, override entry checks or force trades. Recovery state
  is displayed separately from initial setup. Model validity is rechecked at
  paper entry submission and before additional entry fills; existing exits remain.
- The hosted browser acceptance found analysis timeouts under concurrent account
  polling. Analysis now reads history, instrument, orders and worker state in one
  snapshot. The API reuses at most two PostgreSQL connections, checks connections
  before checkout and closes the pool on shutdown; writer locks and atomic
  rollback remain unchanged. A read-only laptop-to-Supabase benchmark measured
  median transaction time of 0.750 seconds with reuse versus 1.812 seconds with
  new connections. This is a connection benchmark, not a live-trading capacity test.

The new technical analysis is **research evidence only**. It does not silently
replace the features of existing trained models, vote a strategy into production,
or authorize orders. Retraining and testing are required before a new feature
family becomes part of an execution strategy.

## Scope against the expanded requirements

I = implemented within the stated scope; P = partial; E = external evidence/data
or operational acceptance required. A candidate rule being implemented does not
mean the pattern has demonstrated predictive or profitable value.

| # | Requirement | Status and remaining boundary |
|---|---|---|
| 1 | Trend | P: EMA direction/slope, ADX/DI and regime facts; predictive early detection/exhaustion strategies are unvalidated. |
| 2 | Support/resistance | P: ranges, confirmed swings, touch counts, EMA, Fibonacci, floor pivots, psychological grid and swing trendlines; observed day/week coverage is labelled, not assumed complete. Supply/demand and role-reversal strategies need validation. |
| 3 | Candlesticks | I/P: contextual geometric rules for the listed shapes, including stars, harami, marubozu and tweezers; named fixtures plus closed-data tests. Current-bar candidates require later confirmation; no performance claim. |
| 4 | Chart patterns | P: deterministic double/triple tops/bottoms, shoulder structures, triangles, wedges, channels, rectangles, flag/pennant and cup/handle candidates. Heuristic tolerance and confirmation state are explicit; full pattern-specific economic validation remains. |
| 5 | Indicators | P: RSI, MACD, EMA 9/20/50/100/200, SMA20, session/anchored VWAP, ATR, ADX/DI, Bollinger, raw Stoch RSI, SAR, current unshifted Ichimoku, MFI, CCI and crossovers. Smoothing initialization is documented. General divergence detection and configurable event anchors remain. |
| 6 | Structure | P: HH/HL/LH/LL, range breaks, gaps and FVG candidates; full validated BOS/CHoCH/MSS, order-block and accumulation/distribution strategies remain. |
| 7 | Volume | P: OBV, relative volume, spikes, VWAP and estimated close-location pressure. Verified buy/sell volume, trade-level profile, delta and CVD require a real aggressor-side tape. They return unavailable, not invented values. |
| 8 | Timeframes | P: stored supported intraday/daily data and complete upward crypto aggregation. Lower frames cannot be inferred from 15-minute bars. Weekly/monthly analysis needs longer history and calendar-aware aggregation. |
| 9 | News/sentiment | P/E: allowlisted normalized news, timestamp/dedup/provenance, budgeted extraction and blackout code exists. No compatible news provider is configured. Global/sector/FII/DII, breadth, VIX and event datasets are not bundled. |
| 10 | Derivatives | E/out of active scope: NSE cash and INR crypto spot only. Options/futures, OI/PCR/IV/Greeks and derivative execution are not implemented by this spot system. |
| 11 | Entries | I/P: actual model prediction, uncertainty abstention, fee-aware expected return threshold and deterministic size/risk checks. The trained linear/ensemble model is not a universal multi-strategy selector. |
| 12 | Exits | P: paper stop/target, time/session exits, owner/emergency exits; supervised live exits/native protection code. Trailing, break-even and partial-profit strategy variants are not fully implemented/accepted. |
| 13 | Capital/risk | I/P: total 2,000 cap, per-trade/day/week/month loss, reserve, position/allocation/trade-count limits, consecutive loss/drawdown locks, no leverage/martingale. Empirical sector/correlation allocation remains; live aggregate risk assumes full correlation. |
| 14 | Execution | I/E: durable IDs, partial/unknown/rejected handling, reservation/accounting, cancellation races, broker-specific order mapping and reconciliation. Actual funded-account/native-stop acceptance and fill quality remain unverified. |
| 15 | Learning/performance | P: chronological train/calibration/holdout, fixed-selection walk-forward, backtest, paper and drift checks. Full Sharpe/Sortino/strategy attribution and robustness acceptance remain. |
| 16 | Safety | I/E: freshness, authentication, CSRF/MFA, hard risk bounds, locks, audit, manual override and independent supervisor. Hosted outage/resource capacity/alert delivery require operational verification. |
| 17 | AI core | P: bounded liquidity ranking, trained-model decisions and deterministic quantity/stop/target. Full validated strategy/timeframe switching and adaptive exit selection remain. |
| 18 | Regime | P: deterministic trend/weak-range classification. A validated regime-to-strategy router is not implemented. |
| 19 | Advanced data | P/E: book spread/depth, participation and data gaps; verified volume delta/CVD, benchmark/sector correlation and manipulation evidence require additional data. |
| 20 | Selection | P: active INR instruments, affordability, bounded liquidity ranking, metadata and spread/risk rejection. Full sector breadth, independent gainers/losers and blacklist governance remain. |
| 21 | Strategies | P: linear/ensemble threshold execution and a research baseline. Not all listed strategy families are implemented or validated; applying all simultaneously is deliberately avoided. |
| 22 | Time | P/E: broker NSE timing/calendar, entry/end-of-day restrictions and maximum holding. Derivative expiry, full event calendar and configurable cooldown strategy acceptance remain. |
| 23 | Advanced risk | P: fixed protected stops, exposure and unrealized loss controls. Volatility-adaptive exits, empirically verified sector limits and gap-risk models remain. |
| 24 | AI quality | P: chronological probability calibration, OOD/ensemble uncertainty, artifact checksums and logged predictions. New signals are not given fabricated probability/confidence labels. |
| 25 | Data | I/P: validated closed OHLCV, duplicate/revision provenance, gap recovery, reference adjustments and explicit freshness. Licensed reference feed is not configured; not every market event is observable. |
| 26 | Robustness | P: leakage/purge, conservative candle execution and cost/slippage backtest. Full Monte Carlo, crash/regime suite, survivorship-controlled datasets and acceptance remain. |
| 27 | P&L | I/P: balanced decimal journals, real/virtual separation, realized/unrealized and fee/TDS separation, period reports/exports. Final real charges/tax depend on statements and reviewed rules. Full strategy attribution remains. |
| 28 | Compliance | P/E: rate bounds, metadata constraints, registered-IP checks and audit. Current broker/account/SEBI/exchange requirements need independent account acceptance; source links below. |
| 29 | Recovery | I/E: durable orders, leases/fences, backups, empty-target native restore and entry/session revocation. Cloud outage recovery, HA failover and native-client tools need host verification. |
| 30 | Self-improvement | P: isolated challengers, drift and reviewed model versions. No untested automatic live promotion; full self-optimization/rollback orchestration remains. |
| 31 | No-trade rules | I/P: missing/stale data, low confidence/edge, spread, control/loss limits and account readiness reject entries. Unconfigured news/sector datasets cannot be treated as verified absence of risk. |
| 32 | Separation/logic | I/P: research, risk and execution are separate; deterministic approval remains authoritative. Newly added chart facts do not silently change a trained strategy. |
| 33 | Decision engine | P: model weights/calibration and abstention exist; independent strategy-group arbitration and calibrated multi-signal fusion remain. |
| 34 | Configuration | I/P: starting capital method, hard-bound risk settings API/UI, watchlist and supported timeframes. Not every new research indicator parameter has an editable control. |
| 35 | Monitoring | I/E: bounded paper polling, independent actual-fill supervision and exposure/protection state. Complete trade-tape anomaly verification and hosted continuity remain. |
| 36 | Decision dashboard | I/P: source/cutoff, trend/regime, pattern candidates, recorded reason/prediction and stored order plan. No expected exit/order is fabricated when no order exists. |
| 37 | Traps | P: sweeps/false breakouts, low-volume breakouts and abnormal range candidates. No claim to know manipulation or a pump-and-dump from candles. |
| 38 | Strategy evaluation | P: model/backtest records and live approval gates; full multi-family regime ranking/automatic deactivation and robust selection remain. |
| 39 | Costs/performance | I/P: programmatic analysis, no required LLM calls for indicators, provider budgets, bounded polling and batched readiness reads. Hosted load/capacity and costs need measurement. |
| 40 | Emergency | I/E: native protection bridge, deadlines, unknown-order reconciliation, hard locks and owner control. Gap/native-stop availability and off-host alerts are external acceptance items. |
| 41 | Tests/acceptance | I/E: unit, source/build and local stack/browser tests described below. No funded live acceptance, real failure injection or profitability result is claimed. |
| 42 | Completion | P: inventory, missing-feature matrix, integration work and report delivered. The expanded system is not represented as 100% complete or live-ready. |

## Financial plan and mode rules

- Maximum total allocation: INR 2,000, no leverage, no martingale, no forced profit target.
- Current paper account starts with INR 1,000 per venue. CoinDCX is active; Upstox
  remains deferred. Data and trades from a paper account are never broker cash.
- Planned risk: 0.25% per venue allocation (INR 2.50 on a 1,000 venue account;
  INR 5 on a future single-venue 2,000 allocation), with an absolute 0.50% ceiling.
- Default daily/weekly/monthly loss limits: 1% / 3% / 5%, also enforced globally.
  Default minimum reserve 50%, maximum ten daily entries, one position per venue,
  two total, minimum gross price reward/risk 1.5. Fees also require positive target
  reward and are included in sizing. Stops can gap; planned loss is not guaranteed.
- INR 200,000 monthly profit from INR 2,000 equals 10,000% of starting capital.
  It is an aspiration, not a credible minimum return this code can promise.
- Existing live-model approval requires at least 60 observation days, 200 qualifying
  market-data paper fills, 200 holdout samples, acceptable calibration and a
  qualifying cost-aware backtest. These are application gates, not a regulatory
  waiting-period rule. Two or three days of paper observation do not satisfy them.

## Manual environment work (no private values are printed)

No additional secret is required for current CoinDCX public-data PAPER operation.
Keep `TRADING_MODE=PAPER` and the existing `PAPER_MARKET_DATA_ENABLED=true`.

The new optional `RUNTIME_MODE_SWITCH_ENABLED=false` field is documented only in
`.env.example`. The owner must set it manually to true **only on a reviewed
live-capable backend**, with `TRADING_MODE=LIVE_CANARY` or `LIVE`, PostgreSQL and
separately running independent supervisors. Local `npm run dev` remains PAPER-only
and intentionally does not import private trading secrets or cloud database URLs.

Before LIVE: configure `PGSSLMODE=verify-full` and `PGSSLROOTCERT`, verify current
CoinDCX key permissions/static-IP binding and actual broker balances/fees/protection,
configure/test `ALERT_WEBHOOK_URL` and `ALERT_ALLOWED_HOSTS`, and verify recovery.
The CA path must be accessible inside the backend process/container, for example
`/app/certs/supabase-ca.crt` when that actual CA file is mounted there; a Windows
download path alone will not configure the Linux server.
Database/backup URLs and encryption-key fields are already filled locally; their
presence is not a connection or restore acceptance test. Never rotate existing
encryption keys as a workaround. Do not place backend secrets in Vercel.

News still needs a compatible `NEWS_FEED_URL`, `NEWS_ALLOWED_HOSTS` and, where
required, `NEWS_API_KEY`. LLM extraction is optional and separately needs its
endpoint/model/key/allowlist/budget. A generic RSS or provider URL is not assumed
to satisfy the application's normalized schema. Upstox token/registered IP/algo
configuration and approval are deferred until that venue is resumed.

## Validation and current limitations

The latest Python run completed **257 tests: 256 passed and one external-environment
test skipped**, with no failures. The TypeScript check and production Next.js build
passed. All **26 local stack/browser workflow checks passed**, including
authentication/CSRF, paper entry/fill/exit, ledger reconciliation, MFA/recovery,
real-history separation, blocked live activation, AI Decision, and mobile overflow.
Regression tests cover mode fences/flat accounts/unresolved orders, confirmed cash,
capital/loss limits, signal floors, pattern fixtures, finite outputs, no look-ahead,
gap-preserving aggregation, clock-independent statement corrections and idempotent
candle repairs. Signal follow-up tests also exercise exact threshold boundaries,
stricter configured limits, model-replay consistency, uncertainty abstention and
rejection of non-finite forecasts before order submission. Hosted performance
regressions cover atomic bulk rollback, isolated cached reads, bounded history
round trips, timeframe/repair preservation and async request responsiveness during
slow maintenance. Recovery tests execute an actual training/backtest subprocess,
exercise captured versus future candle revisions and missing historical bars,
check promotion races, expired-leader replacement, pause/mode changes, timeout,
retry cooldown and secret-restricted child environments. Stale automatic paper
models cannot submit or continue filling entries. The PostgreSQL CI contracts
also exercise bulk writes/rollback, paper promotion/recovery fences, actual pooled
connection reuse, aborted transactions and replacement of a closed connection.
Latest local test evidence: `evidence/database-reuse-unit-tests.log`,
`evidence/recovery-web-build.log`, `evidence/database-reuse-e2e.json` and
`evidence/database-reuse-benchmark.json`.

The owner's actual local account also passed desktop/mobile browser checks with
CoinDCX public-data BTC/INR analysis, no JavaScript errors and no real orders/fills.
The refreshed BTC/INR 15-minute paper champion has 272 holdout samples. Its backtest
selected zero trades, so no profitable expectancy has been established. Automatic
paper decisions are enabled. At the final observation the worker returned
`NO_TRADE / NO_VALIDATED_EDGE` because the observation was out of distribution and
the estimated net return was negative. No signal or risk threshold was relaxed.
Evidence: `evidence/expanded-actual-paper/result.json` and desktop/mobile captures.
On the later signal-rejection investigation, a fresh observed forecast was about
45.1% probability versus the 60% requirement and -0.38% estimated net return versus
the +0.15% requirement. This was a normal rejection of a weak opportunity. The
follow-up fixes make that explanation visible and fix threshold consistency; they
do not change the model's forecast or establish profitable expectancy. No order
was forced to remove `NO_VALIDATED_EDGE`, and no private `.env` value was changed.
The restarted local account also passed the new diagnostics/visible-page polling
check on desktop/mobile with no JavaScript errors. Evidence:
`evidence/signal-validation-actual/result.json`. A subsequent observed signal was
58.9% probability and -0.05% estimated net return; both remained below their
unchanged requirements. Rejections continue to be recorded for audit.
The development runtime is available at `http://localhost:3100` while the local
backend stays running. Local PAPER observation stops when this computer/backend
stops. The owner authorized publishing these changes on 5 December 2026. Hosted
releases follow [the GitHub deployment procedure](GITHUB_DEPLOYMENT.md): successful
CI advances AWS first and Vercel second. Public `/health` reports the actual backend
revision and mode. This implementation report alone does not certify a rollout.
Cloud records remain separate from local SQLite; initialize and verify the hosted
CoinDCX paper setup through the authenticated Automation & security page.

Live-positive transition tests use mocked readiness fixtures only. They do not
assert actual PostgreSQL/broker/static-IP/native-stop acceptance. No real order is
needed or authorized during this engineering check. Publishing a PAPER deployment
does not authorize live trading or establish profitable expectancy.

## Primary sources checked on 5 December 2026

- [SEBI framework implementation timeline](https://www.sebi.gov.in/sebi_data/attachdocs/sep-2025/1759232056254.pdf).
- [NSE decision support / algorithmic trading](https://www.nseindia.com/static/trade/platform-services-non-neat-decision-support-tools-algorithm-trading).
- [Upstox algo and registered-IP requirements](https://upstox.com/developer/api-documentation/announcements/algo-trading-circular/).
- [Upstox order header requirements](https://upstox.com/developer/api-documentation/place-order/).
- [CoinDCX API contracts](https://docs.coindcx.com/).

These sources do not establish that this owner's account has completed the
required acceptance or that any strategy is profitable.

The project's current Upstox adapter conservatively requires an algo name for
mutations. The linked broker order documentation describes a conditional
`X-Algo-Name` requirement for exchange-approved strategies. The app display name
must not be guessed as the registered strategy name; account-specific handling
needs review before that venue's live acceptance.
