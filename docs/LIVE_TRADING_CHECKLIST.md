# Live deployment checklist — v5

The supplied defaults remain PAPER. Passing tests or setting LIVE is insufficient. Complete these steps with independently checked account/deployment evidence; do not fabricate an approval.

The runtime configuration now requires verified PostgreSQL TLS (`PGSSLMODE=verify-full` with an existing CA file) for LIVE/LIVE_CANARY. On the supplied cloud containers, mount the certificate under `/app/certs` and verify its hostname/CA chain before activation.

1. Verify current broker/regulatory/data-licence requirements, permissions, registered IP and account-product contracts. Use an account/instruments dedicated to the bot's allocation. Confirm no leverage, shorting, margin/futures or automatic fund transfers.
2. Verify the native stop contract on the exact product/account. Upstox SL transport is implemented. CoinDCX spot support is unverified by default; do not use derivatives payloads or metadata examples as proof.
3. Review the current total fee and tax/withholding treatment. Configure costs, then attest that exact cost version. Missing fee currencies and unknown charges remain provisional and block new exposure.
4. Deploy PostgreSQL and independently monitor each venue supervisor. Test lease contention, lost acknowledgements, partial fills, fill/cancel races, native rejection, stale prices and account mismatches using a permitted controlled environment.
5. Run the supplied PostgreSQL integration contracts and actual replicated-host failover/native restore drills (HA_AND_RECOVERY.md). Test backups/restores, secret recovery/rotation, alert delivery, TLS/origin/firewall settings, time synchronisation and outage procedures. Demonstrate the model/web service can stop while native protective orders and the independent supervisor remain available.
6. Gather permitted historical/live data and credible cost-adjusted strategy evidence. Approval requires the current model's own market-quality paper observations, not synthetic examples or a different model's history. Research acceptance thresholds are prerequisites, not proof of future profitability.
7. Configure owner MFA. Record reviewed compliance, fees/tax, account permissions, execution, protection, reconciliation, restore, alert, holdout, paper and resource-budget evidence. Owner attestations are labelled as such.
8. Start the independent supervisor without enabling entries. Observe the authenticated account and reconcile owned/external holdings, active orders and spendable cash. Resolve all uncertainty and audit failures.
9. Approve an economically eligible model, complete current readiness, then explicitly activate a venue allocation for at most eight hours. Combined allocations stay at or below ₹2,000. Enable the bounded automation watchlist only when ready.
10. Monitor actual fills, fee/tax statements, provisional P&L, unprotected quantities, account changes and persistent locks. Use controlled exit/reconciliation procedures for incidents. Do not automatically rearm after a loss or restart.

Entry and stop requests are not atomic. Native stop-limit orders and emergency limits can fail to fill, and observed account state can race external activity. The five-second protection deadline is a detection/escalation rule, not a maximum-loss guarantee.

No real orders were placed in creating this source release. Account acceptance, profitability and monthly income remain unverified.
