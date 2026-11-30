# API capability matrix

Checked: 25 October 2026. This is an engineering record, not broker, legal, tax, or exchange approval. Account-specific evidence is still required. `VERIFIED` means the cited public contract was reviewed; it does not mean the owner's account accepted a request.

| Venue | Capability | Status | Implemented behavior | Current official evidence and restriction |
| --- | --- | --- | --- | --- |
| Upstox | Standard OAuth trading token | VERIFIED / ACCOUNT UNVERIFIED | Expiry state is tracked; expired or unverified auth blocks readiness | [Get Token](https://upstox.com/developer/api-documentation/get-token/) says the token expires at 03:30 IST the following day. The authorization-code flow can require owner interaction. |
| Upstox | Analytics token | VERIFIED READ-ONLY | Never treated as execution authority | [Analytics Token](https://upstox.com/developer/api-documentation/analytics-token/) describes one-year, GET-only access and explicitly excludes trading mutations. |
| Upstox | Registered static IP | VERIFIED / ACCOUNT UNVERIFIED | `GET /v2/user/ip` is read and compared with `UPSTOX_STATIC_IP`; only a recent exact match can satisfy live readiness. The platform never updates broker IPs. | [Get Static IPs](https://upstox.com/developer/api-documentation/get-app-static-ips/) documents `GET /v2/user/ip`. [Static-IP announcement](https://upstox.com/developer/api-documentation/announcements/static-ip-apis/) says updates are weekly and invalidate existing tokens. |
| Upstox | Algo identification | PUBLIC DOCS REQUIRE ACCOUNT REVIEW | Mutations fail locally without `UPSTOX_ALGO_NAME`; `X-Algo-Name` is sent when configured | The [algo announcement](https://upstox.com/developer/api-documentation/announcements/algo-trading-circular/) instructs Algo Apps to send the configured name, while [Place Order V3](https://upstox.com/developer/api-documentation/v3/place-order/) says the header is required when an exchange-approved strategy applies. Resolve this for the actual app/account before live use. |
| Upstox | Place/cancel/query orders | IMPLEMENTED / ACCOUNT UNVERIFIED | V3 place/cancel, stable tag, unknown-result reconciliation, partial-fill handling and mutation guard are implemented | [Place Order V3](https://upstox.com/developer/api-documentation/v3/place-order/) documents the HFT endpoint and returned order IDs. Sandbox/fixtures do not certify production acceptance. |
| Upstox | Rate limits | VERIFIED | Application polling is bounded; execution still needs a deployment-level limiter and account observation | [Rate limits](https://upstox.com/developer/api-documentation/rate-limiting/) lists combined regular-algo limits of 10 requests/second, 500/minute and 2,000/30 minutes; registered algos have a different per-second ceiling. |
| Upstox | Native stop protection | API SHAPE VERIFIED / ACCOUNT UNVERIFIED | Live readiness requires an owner-reviewed native protection contract and a healthy supervisor | Public order contracts show `SL`/`SL-M`, but product, instrument, app and account acceptance must be demonstrated without assuming fills or gap protection. |
| Upstox/NSE | Market data and retention | LICENCE UNVERIFIED | Bounded watchlist, raw provenance and no redistribution by default | The [NSE data policy](https://www.nseindia.com/static/market-data/nse-data-policy) makes permitted use, display, retention and redistribution agreement-specific. Broker access alone is not a blanket training/redistribution licence. |
| CoinDCX | HMAC authenticated spot APIs | VERIFIED / ACCOUNT UNVERIFIED | Exact JSON is signed with HMAC-SHA256; keys remain server-side | [CoinDCX API reference](https://docs.coindcx.com/) documents `X-AUTH-APIKEY`, `X-AUTH-SIGNATURE` and timestamped request bodies. |
| CoinDCX | Spot order create/status/cancel | IMPLEMENTED / ACCOUNT UNVERIFIED | Long-only spot orders, stable `client_order_id`, status query, cancel and fill filtering are implemented | [CoinDCX API reference](https://docs.coindcx.com/) documents spot order endpoints and requires a unique client order ID per user/order. |
| CoinDCX | Spot rate limits | VERIFIED | Runtime throttles conservatively; production observations remain required | [CoinDCX API reference](https://docs.coindcx.com/) currently lists 2,000 create/status/cancel requests per 60 seconds and lower limits for some bulk/active-order operations. |
| CoinDCX | Native spot stop/OCO | UNVERIFIED, BLOCKED | No live spot protection call is allowed until an account-specific contract identifies the exact supported spot order type and trigger field | The public reference contains stop-loss examples in derivatives sections; that is not evidence of spot support. The generic spot create-order section does not establish native spot stop/OCO behavior. |
| CoinDCX | Transfers, withdrawals, margin, futures, lending | OUT OF SCOPE | No automation path is enabled | These capabilities are intentionally excluded even where the public API lists them. |

## Live blockers that code cannot manufacture

- Current owner account permissions, app classification, registered IP match and authentication behavior.
- Actual minimum quantity/notional/tick metadata for the chosen instruments.
- Native protection acceptance and lifecycle for each product, including partial fills and cancellation races.
- Current fee, charge, withholding, settlement and tax evidence from account statements.
- Licensed data/news rights and a measured, net-of-cost strategy edge.

