# Context strategy integration and validation — 12 December 2026

The technical analysis now feeds a separate execution-aware strategy family,
`CONTEXTUAL_LINEAR_V2`. Historical validation is required before it can become
a PAPER champion. Profitability and live readiness have not been established.
Existing records and capital are preserved.

## Implemented

- One closed-candle feature pipeline serves inference and research. It includes
  trend/ADX, support/resistance location, EMA/SMA, RSI, MACD, ATR, Bollinger
  Bands, Stochastic RSI, MFI, CCI, Supertrend, SAR, Ichimoku components, VWAP,
  OBV, relative volume, price structure, pattern candidates and trap warnings.
- Context selects trend pullback, breakout/retest or range reversion using
  independent conditions. A subsequent closed-bar break confirms candles;
  geometric candidates do not imply calibrated probability.
- Higher timeframe bars require complete source observations. NSE aggregation
  starts at 09:15 IST and excludes shortened final hourly buckets. Missing,
  duplicate, incomplete or conflicting observations block entries.
- The shared plan uses 1.5 ATR stops, a minimum 2:1 price target, resistance-room
  checks and a 12-bar time exit within hard policy limits. Existing position
  monitoring remains independent of new-entry research.
- Labels follow the stop/target/time path after assumed fees, spread and
  slippage. Ambiguous candles resolve to the stop first. Calibration/holdout
  splits are purged; three earlier walk-forward periods and higher costs are
  tested separately. Rules are frozen before examining the holdout.
- Historical acceptance requires at least 30 closed holdout trades, positive
  net P&L, profit factor at least 1.2, five observed losses, a positive block-
  bootstrap lower bound, positive stressed costs, sufficient positive walk-
  forward periods and no risk suspension. Small/negative samples fail.
- Dataset, artifact, parameter, policy and cost lineage are checked before
  promotion. New entries and pending fills reject changed evidence. A
  historical pass cannot authorize real trading by itself.
- **Operations → Context strategy research and validation** starts an owner-
  authenticated background study of the saved watchlist, bounded to 60 days
  and 6,000 bars per instrument. One training process runs at a time without
  broker credentials. Progress persists; database leases fence replicas.
- Requesting the study with the context requirement blocks legacy automatic
  entry models. Only validated candidates can replace PAPER champions. It does
  not reset accounts or enable LIVE. Interrupted studies require a new request.
- AI Decision shows regime, setup, independent confirmations, blockers and an
  analytical ATR plan alongside recorded order evidence.
- History corrections and resolution pointers are pipelined in batches while
  preserving raw observations and atomicity. Research database waits run off
  the HTTP event loop, including execution-mode synchronization. These changes address the dashboard delay observed
  during a large hosted import; a 500-row repair has bounded SQL round trips.
  Revision lookup uses the full candle identity, preventing two instruments
  with equal ingestion timestamps from sharing a correction.
- PostgreSQL dashboard reads use concurrent, read-only repeatable snapshots.
  They do not wait for the application's writer mutex. Financial writers keep
  both the process mutex and the shared database advisory lock. SQLite keeps
  its existing locking. Research subprocesses reuse the initialized PostgreSQL
  schema instead of acquiring fresh table locks at startup. Dedicated CI
  checks verify concurrent reads, snapshot consistency and rejected read-only
  mutations, alongside the existing concurrent-money-write checks.

## Environment and Upstox renewal

Add these privately to the root `.env`, using the actual full Analytics token
and expiry shown in Upstox Developer Apps → Analytics:

```dotenv
UPSTOX_ANALYTICS_TOKEN=""
UPSTOX_ANALYTICS_TOKEN_EXPIRES_AT=""
```

Expiry format: `YYYY-MM-DDTHH:MM:SS+05:30`. For local access retain
`PAPER_MARKET_DATA_ENABLED=true`. Keep `TRADING_MODE=PAPER`. No new paid AI API
is required for this programmatic analysis/research pipeline.

The free read-only Analytics token normally lasts one year. It supports quotes,
history and the existing data stream, and cannot place or cancel orders. LIVE
mode never selects the PAPER Analytics credential. Ordinary live-order tokens
still need the broker's authorization/renewal process; OTP is not bypassed.

The deployed **Renew Upstox PAPER market data access** form verifies/encrypts
the token on AWS with owner password/MFA. Editing a local `.env` alone does not
change an already-running AWS container. Never share tokens in chat.

Reference: [Upstox Analytics Token](https://upstox.com/developer/api-documentation/analytics-token/).

## Actual historical evidence

An isolated local study collected 5,759 actual BTC/INR 15-minute candles from
13 October to 12 December 2026 through six paginated CoinDCX requests. It had
4,502 usable execution-aligned examples and 1,113 holdout samples. The frozen
strategy took **zero qualifying holdout trades**: simulated P&L zero, profit
factor and expectancy interval unavailable, validation failed. This does not
demonstrate profitability. The same study supports the other permitted pairs.

The completed local cohort covered all ten configured INR pairs: BTC, ETH,
XRP, SOL, TRX, SUI, NEAR, ADA, AVAX and XLM. Nine candidates completed testing
with zero qualifying holdout trades. TRX had insufficient usable execution-
aligned examples to train. **No candidate passed**. The frozen cost assumptions,
dataset fingerprints, history ranges and rejection checks are in the
[machine-readable results](context_research_results_2026-12-12.json).

Reports simulate an isolated ₹1,000 venue allocation, not actual broker profit
or a concurrent 20-instrument portfolio. Historical spreads are assumed and
current instrument selection has survivorship bias. Point-in-time historical
vintages/corporate-action adjustments are not independently verified. Income
tax and hosting/data charges are excluded.

## Verification and pending scope

Local checks: **320 full-suite tests passed (one PostgreSQL integration suite
skipped locally); web build passed; 30 isolated stack/browser checks passed**.
PostgreSQL integration and native encrypted backup/empty-target
restore also passed in the preceding release's GitHub CI.
Coverage includes causal features, NSE aggregation, exit ambiguity, cost stress,
negative-evidence rejection, pending-fill checks, study fences and read-only
Analytics credentials. Expired stored health cannot appear as currently valid.
Browser checks include negative study evidence and its password requirement.
Synthetic fixtures are never real profit evidence.
Hosted/CI acceptance and current study progress are checked independently.

The complete 42-part specification is broader: reliable news/event coverage,
verified aggressor tape/CVD, derivatives, complete weekly/monthly structures,
portfolio Monte Carlo/stress analysis, independent probability reliability and
sustained positive forward results are not established. Missing feeds are
labelled unavailable. No options, leverage, martingale or forced target trading.

LIVE keeps separate account/native-protection/compliance/fee/restore and
observation gates, including 60 days and 200 qualifying PAPER fills before
champion approval. Two or three days cannot satisfy those gates. ₹2,000 does
not establish a reliable path to ₹200,000 monthly income.
