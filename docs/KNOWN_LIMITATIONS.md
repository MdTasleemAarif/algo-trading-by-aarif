# Scope and external acceptance — v5

The previously listed ensemble, execution learning, corporate-action/FX/third-asset accounting, durable streams, replicated deployment and PostgreSQL recovery code is implemented. These implementations have bounded scope and do not establish production account acceptance or profitability.

## Account and deployment evidence

- PAPER market-data connections have been exercised with real provider data. Broker execution fixtures verify parsing, signing and safety invariants; actual native stop acceptance, charges, settlement and account permissions must be verified separately.
- CoinDCX spot stop support is account/product specific. Unsupported or uncertain protection remains blocked. Upstox authorization renewal may need owner interaction; OTP, CAPTCHA, MFA and registered-IP rules are not bypassed.
- Native BUY/stop requests are separate. A detected protection deadline triggers a lock/exit request; it cannot guarantee broker acceptance or filling. Stops can gap or remain unfilled.
- Use exclusive control of allocated instruments. External/manual holdings are quarantined. External account snapshots cannot atomically prevent a human from trading concurrently.
- AWS Docker deployment and disposable PostgreSQL integration/native encrypted backup/empty-target restore have passed their deployment/CI checks. Multi-region failover and account-specific live protection are not established. Mocked native-client tests are labelled as such.
- The replicated manifest uses synchronous PostgreSQL and database fencing within one cluster. It is not a tested multi-region SLA or a complete hosted commercial service. Application writes intentionally serialize financial mutations.

## Data and model boundaries

A three-member compact neural ensemble and the earlier linear family are implemented; no model has been demonstrated profitable on the owner's permitted data. Calibration/residual bands are empirical under historical dependence, not guaranteed forecast coverage. Exchange queues, hidden liquidity and every market event cannot be inferred from candles.

The watchlist is bounded to ten instruments per venue, twenty total. SQL event retention/backpressure and restartable bars support this research/execution scope, not an exchange-scale high-frequency engine. Upstox LTPC/cumulative-volume updates are not a complete trade tape: reconstructed partial bars are withheld, and official closed OHLC/REST backfill supplies history. Gaps remain visible. Unobserved trades and zero-volume bars are never invented.

Execution learning needs sufficient varied observations; its default fallback is deterministic and its learned output can only reduce or reject approved risk. Paper data cannot approve a live execution model. Model promotion always requires review.

Corporate-action adjusted history is an as-of research view, not an execution price. Raw evidence remains intact. Effective actions and numeric backfill corrections invalidate affected champions; corrected permitted history must be reviewed/retrained. A generic licensed reference provider is configurable; no paid corporate-action/FX/statement feed is bundled.

## Accounting boundaries

Third-asset fees are recorded using actual quantities and as-of reference FX. Valuation does not invent INR cash conversion. Missing FX/basis/actual charges stays unresolved. Historical lot imports are reviewed evidence, not automatic recovery of an unknown entire account history.

Tax reports apply explicitly reviewed effective rules and label estimates separately from withholding and cash. They do not implement every jurisdiction's return forms, exemptions, residency rules or a filed tax return. No default statutory tax rate is supplied.

Encrypted native backups are bounded to a 256 MiB dump and restore to a separate empty database. A suspended daily CronJob is supplied; off-host retention, encryption-key custody and a real recovery drill are operational tasks. It is not WAL/PITR archiving.

No code or AI guarantees 100% profitable trades or ₹200,000 monthly profit from ₹2,000. The income target never changes sizing, risk limits or abstention. Data, hosting and provider costs may exceed returns.

## Primary integration references

- https://upstox.com/developer/api-documentation/v3/place-order/
- https://upstox.com/developer/api-documentation/get-trades-by-order/
- https://upstox.com/developer/api-documentation/get-funds-and-margin-v3/
- https://upstox.com/developer/api-documentation/v3/get-market-data-feed/
- https://upstox.com/developer/api-documentation/streamer-function/
- https://docs.coindcx.com/
- https://cloudnative-pg.github.io/docs/1.28/cloudnative-pg.v1
- https://www.postgresql.org/docs/current/app-pgdump.html
- https://www.postgresql.org/docs/current/app-pgrestore.html

Revision: 12 December 2026. See the dated implementation report for context research and Analytics-token support. Recheck account-specific contracts before real-money operation.
