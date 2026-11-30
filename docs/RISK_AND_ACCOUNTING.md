# Risk, orders and accounting — v5

Initial virtual capital is INR 1,000 per venue, INR 2,000 total. Allocations never imply transfers between brokers. Operating expenses have a separate NOT_ESTIMATED status and are not assumed recoverable from trading.

Paper risk defaults: 0.25% per trade with a 0.50% hard envelope, 1% daily/rolling-24h, 3% rolling-seven-day and 5% drawdown limits; one position per venue and two total. Percent units are explicit. These limits are settings for experimentation, not suitability advice or guaranteed loss caps.

Sizing includes stop distance, fee assumptions, slippage allowance, cash, allocation, tick/quantity/minimum notional. It floors size and rejects infeasible quantities. Deposited capital is not duplicated. A pending entry reserves cash; fills consume cash. Partial cancellation releases only unfilled reservations; existing owned quantity remains.

New-entry pauses/kills cancel pending paper entries but preserve exits. Hard-risk reduction needs no fresh ML prediction. A stale quote prevents an owner exit from being presented as filled; paper stops cannot fill during a market-data outage. Entry locks persist and require reviewed rearm; rearming cannot make a current breach disappear.

Each fill has an idempotent journal:

| Event | Debits | Credits |
| --- | --- | --- |
| Initial allocation | Cash | Contributed capital |
| Buy | Inventory at cost; fee expense | Cash |
| Sell | Cash proceeds after fee/TDS; TDS credit; fee expense | Inventory at cost; realised gain (or debit for loss) |

Every journal sums to zero in Decimal units. Reconciliation compares cash/TDS/inventory to account and owned-position state. Corrections require explicit reversal/new evidence; a mismatched account latches a lock.

Economic equity includes cash, current marked owned assets and recorded withholding credit. Available cash excludes reservations and does not include withheld amounts. Trade net P&L subtracts both entry and exit fees but does not subtract TDS as if it were a second permanent tax. Final income-tax treatment uses only explicit reviewed effective rules for the account/year; the output is a scenario, not a filed return. Paper fee/TDS percentages are configurable illustrative assumptions, not verified current charges.

## Separate actual-execution ledger

live_fills, live_positions, live_orders and live_ledger contain only authenticated broker executions associated with owned jobs. The journal balances separately in each asset; it never invents an opening broker deposit. Base-asset fees reduce owned quantity when known. Actual third-asset fees resolve through reviewed as-of FX and FIFO acquisition lots. Reference INR valuation is a noncash expense, not a cash conversion; missing FX/basis stays explicit. Fees with unknown amount/currency and unknown withholding remain provisional and block new exposure until reconciled.

INR statement adjustments append reviewed total charges as a delta, with stable statement IDs. They do not rewrite execution prices or count withholding as trading loss. Period realised P&L uses journal event timestamps, rather than moving all historical partial-exit profit into the latest position-update date.

The live guardian checks marked economic losses, daily/rolling-24h/weekly limits, drawdown, consecutive losses, cash allocation and concentration. Unknown correlation is treated conservatively as fully correlated. Missing/stale marks block new entries and remain visibly stale; they are not fabricated as a zero-value realised loss.

Broker snapshots remain authoritative for available cash and actual holdings. Observed external activity is quarantined, never adopted into bot lots. Before a live SELL, the supervisor rechecks account ownership. Cancel/fill races are reconciled before sizing a residual exit. Manual activity can still race an external account query, so exclusive account/instrument operation is required.

Corporate actions preserve raw price evidence and adjust research views as of first-known time. Paper split/bonus holdings preserve basis; actual live quantities require broker reconciliation and no conflicting active orders. Dividend eligibility is reconstructed at record date; live income waits for matching actual cash/withholding evidence. Reviewed tax scenarios keep fees, gains, TDS and available cash distinct. See ADVANCED_GUIDE.md.

Native stop-limit and entry requests are separate. Software risk budgets and detection deadlines cannot guarantee realised maximum losses through gaps, outages or uncertain broker responses.

Spot quantities never create a short sale. No martingale, forced profit target, leverage or automatic capital top-up exists. INR 200,000/month is a display goal only; no component changes risk to chase it.

The paper model is conservative but incomplete: real liquidity, queue priority, price gaps, halts, venue custody failures and taxation require further evidence. Planned stop risk is not a maximum possible loss.
