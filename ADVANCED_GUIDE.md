# Advanced platform guide — v5

The Advanced platform tab exposes the added components through the same owner session and CSRF boundary. All timestamps are timezone-aware ISO-8601 UTC. Amounts/quantities use decimal strings. Keep the existing research and live-readiness review flow.

## Neural ensemble

Load synthetic history for a local demonstration, select an instrument in Advanced platform and choose Train neural ensemble. The API equivalent is:

```json
{"venue":"UPSTOX","instrument_id":"PAPER_EQ","timeframe":"15m","horizon":5,"family":"ensemble"}
```

POST /models/train also accepts family=linear, which remains the backward-compatible default. Three compact neural members use two tanh hidden layers, block bootstrap diversity, train-only scaling and joint directional/return outputs. Calibration data determines member weights and empirical residual radius; holdout remains separate. Feature-domain checks and member disagreement can abstain.

Use Research to inspect backtests and promote a reviewed paper candidate. Synthetic data cannot authorize a live champion. AUTO_RETRAIN_FAMILY=ensemble selects scheduled challengers without granting promotion authority. Intervals and member probabilities are uncertain historical estimates.

## Execution learning

The order path captures a decision-time book/size context and collects ten-second partial/full-fill outcomes. Advanced platform → Train execution-cost model requires 80–20,000 observations, fill/no-fill class variation and enough filled calibration/holdout examples. Insufficient data returns a clear rejection.

The classifier estimates full-fill likelihood; the regression estimates adverse execution cost with a calibration residual bound. Approval for PAPER is available in the registry after entering your review password. The live API POST /advanced/execution/{model_id}/approve requires password, fresh OTP and mode=LIVE. Live approval additionally requires at least 200 actual-broker-only observations and holdout quality thresholds. Paper observations cannot be relabelled live.

A learned plan can lower quantity, lower a buy limit, or reject an entry. It cannot expand a risk-approved plan. Without an approved model the deterministic execution policy applies. A ten-second observation/cancellation horizon is not an assurance of a fill or exchange cancellation.

## Reference imports

Use Corporate actions, FX and actual charge statements → JSON import. Enter the owner password and a fresh OTP if MFA is configured. The body has these optional arrays:

```json
{
  "actions": [],
  "fx_quotes": [],
  "asset_lots": [],
  "charges": [],
  "tax_rules": [],
  "cash_statements": []
}
```

POST /advanced/reference adds password and otp to that object. HTTP 422 rejects schema errors; item outcomes report accepted/rejected reference rows. Imports use immutable IDs/content hashes: an identical reference is idempotent; changing its contents conflicts. Review sources before ingestion. An HTTPS source URL records evidence, not automatic verification of the assertion.

| Array | Required fields | Optional fields |
| --- | --- | --- |
| actions | id, venue=UPSTOX, instrument_id, kind, announced_at, effective_at, source_url | record_at; ratio default 1; cash_per_unit default 0 |
| fx_quotes | id, asset, bid, ask, ts, source_url | quote_asset=INR |
| asset_lots | id, asset, quantity, cost_inr, acquired_at, source_url | None |
| charges | fill_id, statement_id, fee_asset, fee_amount, tds_inr, source_url | None |
| tax_rules | id, venue, effective_from, effective_to, rate_pct, source_url | surcharge_pct=0, allow_loss_offset=false, deduct_additional_fees=false |
| cash_statements | action_id, statement_id, gross_inr, tds_inr, source_url | None |

SPLIT and BONUS ratios mean **new units / old units**: a 2-for-1 split or a 1-for-1 bonus uses ratio "2". DIVIDEND uses positive cash_per_unit and a reviewed record_at. Corporate actions apply only to the matching instrument. Fractional unsupported quantities remain blocked. Paper pending entries are cancelled; stale pre-action quotes are invalidated. Paper holdings scale quantity/price while preserving cost basis.

Live split reconciliation needs no active orders and a fresh authenticated broker quantity matching the expected post-action quantity. An active-order conflict locks/requests controlled exit rather than rewriting orders as accepted. Review the resulting action status before rearming.

Dividend eligibility is reconstructed from owned fills at record date. Paper dividends credit virtual cash. Actual live income waits for a matching cash statement; gross income, net cash and withholding credit are booked separately. Gross/withholding values are totals for the owned entitlement, not per-unit values.

GET /advanced/adjusted-candles accepts venue, instrument_id, timeframe, as_of and total_return. The view uses actions known by that as-of time; raw evidence and executable quotes remain unchanged. Actions and numeric official backfill corrections mark affected models for revalidation. Review corrected permitted history and retrain before promotion.

For example, a **paper-only schema illustration** (replace dates, ID and source with reviewed evidence before any use):

```json
{
  "actions": [{
    "id": "demo-split-001",
    "venue": "UPSTOX",
    "instrument_id": "PAPER_EQ",
    "kind": "SPLIT",
    "announced_at": "2026-10-24T00:00:00+00:00",
    "effective_at": "2026-11-01T00:00:00+00:00",
    "ratio": "2",
    "source_url": "https://example.com/reviewed-demo-reference"
  }]
}
```

Resolve due actions and asset charges reruns idempotent reconciliation. Operations also runs reconciliation in the background.

## FX, third-asset fees and tax scenarios

FX is bid/ask against INR, timestamped and first-known-time guarded. It uses the reference mid for valuation, with a 24-hour default maximum age. A stablecoin never inherits USD or INR parity. No future FX quote can value a past fee.

Import actual third-asset fee quantities against a known live fill. Import matching permitted FX and reviewed acquisition lots. Resolution books a noncash INR expense and a per-asset fee journal; it does not invent INR cash conversion or silently alter a base-asset balance behind active protection. FIFO fee-asset disposal records identify missing lot basis.

Do not mix v4 INR statement adjustment and v5 asset-statement resolution for the same fill. Repeated/changed statements cannot double-book charges. Missing actual charges, FX or basis remains explicit and may block live entry or a tax estimate.

Tax scenario reports use actual ledger timestamps and a single reviewed effective rule covering the selected period. Rates, surcharge and loss/fee treatment must be supplied for the account; none is presented as current law. The report separates realized gains, fee disposals, additional expense, estimated tax and recorded withholding credits. It does not file a return or turn withheld tax into spendable cash. Overlapping rules and unresolved basis/charges produce a blocked estimate.

## Optional normalized reference provider

Set REFERENCE_FEED_ENABLED=true, REFERENCE_FEED_URL, REFERENCE_ALLOWED_HOSTS and REFERENCE_API_KEY. The configured provider returns the same batch object, without password/otp. It is polled at most every five minutes, over allowlisted HTTPS with bounded JSON and redirects disabled. API credentials stay server-side. This is an adapter contract for your licensed reference/statement source, not a bundled data subscription.

## Streams, recovery and replay

Save the automation watchlist first, then enable Market streams. Upstox uses the pinned official V3 SDK in full mode; CoinDCX uses read-only Socket.IO subscriptions. Feed workers share database-clock leases so competing application replicas do not intentionally duplicate subscriptions.

Events are normalized as TRADE, BOOK or closed CANDLE, durably queued, deduplicated and processed after restart. Bounded queues, missing/reversed versions, reconnects and stale inputs trigger visible recovery and official REST history repair. The initial partial bucket and incomplete/gapped bars are withheld. Upstox cumulative-volume/LTPC data is not a full tape; official closed OHLC and REST recovery supply candle truth.

When enabled with required_for_live=true, fresh recovered watchlist feeds are an additional live gate. Disabling streams does not remove the independent quote/account/model/native-protection gates.

POST /streaming/replay is available only in PAPER/REPLAY and labels events SYNTHETIC_REPLAY. Provide at most 1,000 normalized events for registered instruments:

```json
{"events":[{"id":"demo-trade-1","venue":"UPSTOX","instrument_id":"PAPER_EQ","kind":"TRADE","ts":"2026-10-24T00:00:01+00:00","price":"100","quantity":"1"}]}
```

BOOK requires bid, ask and optional available_quantity. CANDLE requires timeframe, open/high/low/close/volume and a closed bucket timestamp. Optional nonnegative sequence and contiguous_sequence support gap detection. Old quotes can build history but are not represented as currently executable. Invalid schemas return 422; conflicting replay IDs are rejected.
