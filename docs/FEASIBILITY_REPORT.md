# Feasibility at INR 2,000

Trading capital is separate from computer, development, data, API and hosting budgets. No project expenses or profitable strategy are assumed affordable from this deposit. Local paper operation is the default so feasibility can be measured without placing orders.

At the default 0.25% risk, INR 2,000 corresponds to INR 5 total planned risk before allocating between venues. Splitting into INR 1,000 accounts corresponds to INR 2.50 per venue per entry budget, subject to the other constraints. Actual minimums, both order legs' fees, spread and slippage can make a valid position infeasible. The system returns CAPITAL_TOO_SMALL_FOR_POLICY rather than adding leverage or widening risk.

The supplied paper fee/withholding assumptions are examples; they are not a quote of current Upstox/CoinDCX account charges. Use real account schedules and observed executions for a later feasibility calculation. Withheld TDS can consume spendable cash during repeated turnover even when it remains a tax credit. Final taxes and loss treatment must be reviewed for the actual account and effective law.

Hosting, static IP, backup, licensed data/news and paid LLM costs are NOT_ESTIMATED. Do not label the project profitable without subtracting relevant operating expenses or disclosing their absence. The local launcher deliberately avoids provisioning paid services. Current API capabilities and compliance questions are tracked in [API_CAPABILITY_MATRIX.md](API_CAPABILITY_MATRIX.md) and [COMPLIANCE_CHECKLIST.md](COMPLIANCE_CHECKLIST.md).

Public documentation reviewed on 25 October 2026 confirms that Upstox order traffic is subject to registered-IP/algo controls and account-specific order limits. The code can now compare a configured execution IP with Upstox's read-only account record, but the owner still needs a fixed execution host and broker-approved account/app. CoinDCX public spot documentation does not establish a native spot stop/OCO contract; therefore live CoinDCX remains blocked unless the exact account-specific contract is separately evidenced.

The monthly INR 200,000 goal has no demonstrated expected return, probability or timeline. Earning that profit on INR 2,000 would require a 10,000% return before costs/taxes. No AI architecture establishes such a minimum. Trade selection and sizing therefore never use this goal.

**Current decision:** local `PAPER` research is feasible. Live feasibility is `NOT ESTABLISHED`; with ₹2,000, a candidate can legitimately resolve to `CAPITAL_TOO_SMALL_FOR_POLICY` after minimum size, two-sided fees, spread, slippage and protection are applied.
