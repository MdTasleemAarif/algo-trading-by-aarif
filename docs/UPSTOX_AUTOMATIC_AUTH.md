# Automatic Upstox trading token renewal

The backend supports Upstox's official individual-app PIN/TOTP endpoint:
https://upstox.com/developer/api-documentation/get-token/#via-totp

Regular trading tokens still expire at the next 03:30 IST. The app expiry in
Developer Apps is unrelated. This implementation generates and securely stores
a replacement after token expiry; it does not extend the old token's expiry.

## One-time setup

1. Enable TOTP on your Upstox account using Upstox's account security process.
   Keep your authenticator and recovery information safe.
   Upstox's [official setup guide](https://upstox.com/help-center/t-260346/)
   uses **Profile → Time-based OTP (TOTP) → Enable TOTP**, followed by the
   mobile OTP and authenticator setup. Keep the setup QR/secret private.
2. In this dashboard, open **Operations → Upstox automatic token renewal →
   One-time secure Upstox connection**.
3. Enter your individual app's API key, six-digit Upstox PIN, and the Base32
   TOTP setup secret associated with your Upstox account. This secret is not
   the changing six-digit authenticator code or the dashboard's own MFA secret.
4. Tick **Enable automatic daily renewal for this app**. Enter your dashboard
   owner password and fresh dashboard MFA code, when enabled, in the security
   section. Click **Save secure Upstox link**.
5. Check the connection status. The running backend checks every 30 seconds.
   **Check renewal now** performs the same bounded check; it does not rotate a
   valid managed token. `AUTH_VALID` confirms a stored, verified token.

Creating a token revokes that app's previous token. Do the first setup while
flat; the app rejects link changes while it owns active Upstox live positions,
orders or execution jobs. Do not generate competing tokens in another process.
Saving a link disables any existing Upstox live activation and requires fresh
account reconciliation. A different API key also invalidates previous account
review attestations. Routine daily renewal retains the verified account binding
and does not reset live approvals.

Do not send broker secrets in chat, add them to Vercel, or push `.env` to GitHub.
The dashboard sends setup values to the authenticated backend over HTTPS. Login
settings and tokens are encrypted using the existing persistent
`APP_ENCRYPTION_KEY`, never returned by status, and excluded from record exports.
Keep that key and your encrypted database backups safe; changing or losing it
requires relinking the connection. Local and AWS databases are separate, so
configure the connection on the backend you intend to keep running.

## Optional server environment setup

Instead of the dashboard, privately configure these once on the backend server:

```dotenv
UPSTOX_AUTO_TOKEN_RENEWAL_ENABLED=true
UPSTOX_API_KEY="your-individual-app-api-key"
UPSTOX_LOGIN_PIN="your-six-digit-upstox-pin"
UPSTOX_TOTP_SECRET="your-upstox-base32-setup-secret"
```

Restart/redeploy once after changing server environment settings. A dashboard
link takes precedence over these environment settings, including when disabled.
Do not change `APP_ENCRYPTION_KEY` when deploying. With renewal configured,
`UPSTOX_ACCESS_TOKEN` and `UPSTOX_TOKEN_EXPIRES_AT` do not need daily editing;
the managed encrypted token and actual expiry take precedence. Without a managed
link or environment opt-in, existing manual token behavior is retained.

## Runtime behavior and limits

- The backend generates a current TOTP and calls the documented token API, then
  verifies the new token through the broker's user profile endpoint before
  storing it. Subsequent renewals must match the linked broker account.
- Daily-token expiry is bounded to the next 03:30 IST. Analytics tokens cannot
  enter this trading credential store. PAPER Analytics tokens remain read-only
  and are preferred for PAPER data.
- The web worker and independent live protection service coordinate through a
  database-clock lease and generation fences. Attempts are recorded before the
  network call; replicas and restarts share retry state.
- Temporary failures wait at least five minutes; at most three attempts are
  made per IST calendar day. Incorrect PIN/TOTP, unsupported apps, inactive or
  changed accounts, and invalid responses stop for owner review. Correct the
  settings and save the link again. Requests are skipped within one minute of
  the 03:30 expiry boundary to avoid rotating an about-to-expire token.
- Token reads happen on each authenticated REST request, including long-running
  protection clients. Streams reconnect when the credential changes. An expired
  managed token blocks authenticated requests; it cannot fall back to an old
  environment token. Broker order requests are never automatically retried by
  the renewal code.
- Disabling renewal stops future generation; an already verified managed token
  remains usable until expiry. It does not revoke broker access or close trades.
- The backend server must remain running, its clock synchronized, and its network
  and database available. No implementation can guarantee uninterrupted broker
  access. Monitor the connection status and error alerts.

Linking authenticates the app only. It does not activate LIVE, change PAPER
balances, approve a strategy, or bypass static IP, owner authorization, broker
permissions, reconciliation, native protection, or deterministic risk limits.

Automated tests use fake credentials and mocked broker responses. Actual broker
renewal remains unverified until the owner privately configures this connection
and the backend reports a successful renewal.
