# Multi-market PAPER automation

The watchlist supports **10 CoinDCX INR spot pairs and 10 Upstox NSE cash
equities**, 20 instruments total. Upstox is not a crypto venue in this platform.
Each instrument requires an active listing, authentic closed market history,
its own trained model and a completed backtest. Selection does not certify a
profitable strategy or guarantee income.

## Preparation and selection

Under **Automation & security**, pause new decisions, choose the markets and
the number of instruments per market, then select **Prepare and start PAPER**.
Preparation requires a flat paper account and retains existing money and history.
It imports real data, trains and backtests each candidate before paper promotion.
If fewer instruments can be prepared, the result is explicitly `PARTIAL`.

CoinDCX selection uses a bounded core-asset list, active INR markets, minimum
order affordability and current order-book evidence. Pairs currently passing
spread and executable depth screens rank ahead of watch-only candidates.
Watch-only candidates can be monitored while awaiting improved liquidity; they
still cannot bypass execution spread, participation or capital constraints.
Stablecoins and unknown listings are not added merely because of reported volume.
Upstox selection uses verified NSE cash instruments and needs a current access
token and usable market data. It remains pending until credentials are available.

## Decisions and concurrent positions

All configured instruments are evaluated. Eligible PAPER signals are ranked by
estimated net return, then estimated probability; both are model estimates.
The current floors remain 60% probability and 0.15% expected net return after the
model's assumed costs. Invalid, stale, uncertain, conflicting or otherwise
ineligible observations cannot authorize entry.

Preparing more than one instrument opts the paper account into **two concurrent
positions per venue, at most two total**. Available cash and risk can allow fewer.
This PAPER profile does not raise the live position ceilings. Total starting
virtual capital remains INR 2,000, initially INR 1,000 per venue. The 50% cash
reserve, 0.25% planned risk per trade, loss controls and no-leverage rules remain.
Combined planned stop risk is capped at 0.50% of venue and global starting capital;
correlated assets receive no diversification credit. Gaps can exceed planned risk.

Before submission, the engine rechecks model approval, owner-enabled automation,
worker lease, candle generation, signal policy, news restrictions, feature age,
quote freshness and deterministic money limits under its writer transaction.
Simultaneous ownership does not imply concurrent unaudited order mutations.

## Monitoring, resources and operations

Open positions and pending paper orders are supervised by a separate bounded
monitoring task, including when new entries are paused or history downloads are
waiting. Every exposed instrument is monitored without watchlist truncation.
This runs in the same backend process, so backend/database/network outages can
still interrupt PAPER supervision. Real-money native protection and independent
live supervisors remain separate deployment requirements.

History downloads use bounded concurrency and venue pacing. Recent decision
windows are cached by durable candle generation and refreshed after imports or
stream updates. SQL reads fetch at most 60 recent bars per selected instrument;
approved model headers select immutable artifacts, avoiding repeated full-model
downloads. New decisions and audit events are batched atomically with a continuous
audit chain. Existing fee, latency and capacity limitations still apply.

No additional secret is needed for CoinDCX public-market PAPER operation.
Keep `TRADING_MODE=PAPER`. Live remains gated by existing validation and explicit
authorization. Two or three days of observation do not satisfy the platform's
60-day/200-qualifying-fill live evidence requirements. There is no guaranteed
INR 200,000 monthly return from INR 2,000 capital.

## Validation for this release

Local validation completed 269 Python tests (268 passed, one external-environment
test skipped), the production dashboard build and all 26 existing full-stack
browser checks. New regressions cover 20 instrument decisions, two owned crypto
positions selected by rank, combined stop losses after fees/slippage, pending
order risk, independent exits during a blocked history refresh, cache invalidation,
pause/history/worker fences, duplicate limits and batched audit integrity.
An isolated public-market run prepared and scanned ten CoinDCX models with actual
closed candles and completed backtests. It sent no real orders. PostgreSQL SQL
contracts and hosted deployment acceptance run separately through CI/rollout;
these local results do not prove profitable live execution.

Hosted validation also exposed an English-collation prefix-ordering difference
between Supabase and local SQLite. Recent-window SQL explicitly uses byte ordering
on PostgreSQL. A disposable PostgreSQL regression exercises an installed English
collation; missing history still fails closed instead of authorizing an order.
