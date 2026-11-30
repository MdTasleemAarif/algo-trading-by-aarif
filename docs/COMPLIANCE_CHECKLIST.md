# Compliance and owner-readiness checklist

Checked: 25 October 2026. This checklist is conservative and is not legal or tax advice. The system stays in `PAPER`/`SHADOW` unless every applicable item is supported by current broker/account evidence and explicit owner approval.

## Indian cash-equity automation

- [ ] Confirm with Upstox that this account/app is eligible for Client Direct API / retail algo trading and record the applicable app/strategy classification.
- [ ] Confirm the currently registered primary/secondary static IP. The application now verifies it through read-only `GET /v2/user/ip`; it does not register or change IPs.
- [ ] Confirm whether `X-Algo-Name` is required for this app/strategy and record the configured value. Public Upstox pages currently use different wording, so account-specific confirmation is required.
- [ ] Keep combined order-message traffic below the account's applicable limits. The public regular-algo table currently shows 10 requests/second, 500/minute and 2,000/30 minutes.
- [ ] Record any exchange registration/tagging requirement. The SEBI framework became applicable to all stock brokers on 1 April 2026, and NSE's current retail-algo page references later operational circulars as well as the 5 May 2025 implementation standards.
- [ ] Confirm allowed order types, intraday square-off timing, native stop behavior, market/IOC restrictions and broker kill-switch behavior for NSE cash equity.
- [ ] Review every material strategy change for possible re-registration/reapproval obligations; never infer exemption solely from staying below an order-rate threshold.
- [ ] Keep the platform for the owner's own account. A client-facing, signal-selling, managed-money or public product requires a separate legal/broker/exchange assessment.

Primary references: [SEBI retail-algo circular](https://www.sebi.gov.in/legal/circulars/feb-2025/safer-participation-of-retail-investors-in-algorithmic-trading_91614.html), [SEBI implementation extension](https://www.sebi.gov.in/sebi_data/attachdocs/sep-2025/1759232056254.pdf), [NSE retail-algo page](https://www.nseindia.com/static/trade/platform-services-non-neat-decision-support-tools-algorithm-trading), [Upstox algo announcement](https://upstox.com/developer/api-documentation/announcements/algo-trading-circular/).

## Data, news and model use

- [ ] Record the licence/terms for each price, news, corporate-action and reference-data source, including retention, training, display and redistribution rights.
- [ ] Do not assume broker/API access grants unrestricted model-training or redistribution rights. NSE states that usage and redistribution depend on the relevant agreement.
- [ ] Preserve source and first-seen timestamps; reject future/open candle leakage and revised-history look-ahead.
- [ ] Treat all article text and LLM output as untrusted. It may veto a trade but cannot place orders, change risk, reveal secrets or promote a live model.
- [ ] Keep synthetic, backtest, paper, shadow and live results visibly separate. Do not advertise a return or win rate as assured.

Primary references: [NSE data policy](https://www.nseindia.com/static/market-data/nse-data-policy), [SEBI circular on performance/return claims](https://www.sebi.gov.in/legal/circulars/sep-2022/performance-return-claimed-by-unregulated-platforms-offering-algorithmic-strategies-for-trading_62628.html).

## Crypto spot and tax records

- [ ] Use CoinDCX spot only: no futures, margin, lending, shorting, withdrawals, transfers or automatic top-ups.
- [ ] Restrict API-key permissions and source IPs where the account supports it; trading keys must not permit withdrawals.
- [ ] Confirm native spot protection. Futures stop examples are not proof of spot support; the platform blocks ambiguous spot stop behavior.
- [ ] Reconcile actual fills, fees, fee assets, INR value, TDS credits and statements. Never treat withheld TDS as a trading loss or final tax.
- [ ] Obtain professional advice for the owner's facts and current law. Official material currently describes 1% withholding on covered VDA transfers and expanded crypto-asset reporting/definitions effective from 1 April 2026; software reports remain estimates, not a filed return.

Primary references: [CoinDCX API reference](https://docs.coindcx.com/), [Income-tax Act section 194S](https://www.incometaxindia.gov.in/w/section-194s-4), [Finance Act 2025 crypto highlights](https://incometaxindia.gov.in/news/highlights-to-finance-act-2025.pdf).

## Operational approval

- [ ] Install the documented Python 3.12+ toolchain and reproduce all tests/builds on the deployment host.
- [ ] Use PostgreSQL for live state; complete actual backup/restore, failover, fencing, alert and incident drills.
- [ ] Configure MFA, secret storage, TLS, static egress, monitoring and off-host encrypted backups.
- [ ] Measure hosting, static IP, data, news, LLM, storage and backup costs; do not fund them from the ₹2,000 trading balance by assumption.
- [ ] Complete at least the predeclared paper/shadow horizon and evidence thresholds without forcing trades or changing criteria after seeing results.
- [ ] Require explicit, time-limited owner activation. Restarts, model training, CI, LLM output and elapsed time must never activate live orders.

