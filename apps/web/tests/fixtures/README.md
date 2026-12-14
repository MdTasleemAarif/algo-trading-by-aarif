# Synthetic QR fixture

`upstox-test-only-qr.png` is a generated Google Authenticator migration-format
test QR. It contains one fictional Upstox account, schema version 1, SHA1,
six digits and TOTP. Its public test key is the RFC 6238 ASCII string
`12345678901234567890`. It contains no real broker credentials.

The browser tests scan this fixture through an artificial camera stream and a
local file input, check a current synthetic TOTP, and confirm that QR data and
codes are not sent over the network before the explicit secure-link save.
