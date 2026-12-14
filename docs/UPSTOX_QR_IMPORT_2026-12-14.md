# Private Upstox authenticator import — 14 December 2026

The hosted automatic-auth connection was checked through its protected status
API before this change. It was unconfigured and disabled. The local environment
had no API key, broker PIN or TOTP setup secret. No secrets were displayed and no
broker authentication request was made during this check.

Added a browser-only importer for the existing Google Authenticator account.
The owner exports only Upstox from Google Authenticator, scans that QR with the
laptop camera or chooses a locally saved QR image, and verifies a current Upstox
code locally. The masked setup-secret field fills only after a code matches.
The owner then saves through the existing password/MFA-protected secure-link
endpoint. QR images, migration payloads and verification codes are not uploaded;
the extracted key is submitted only on the explicit secure-link save.

The importer rejects unrelated issuers, multiple accounts, multipart exports,
unsupported authentication parameters and malformed payloads. It supports the
standard otpauth URI and Google migration format version 1. These export details
are not an official Google API; unsupported future formats fail closed. No
browser storage is used. Camera tracks stop after scanning, on unmount and when
the page is hidden, including late camera-permission responses.

Validation completed locally:

- Seven parser/TOTP test groups passed, including RFC 6238 SHA1 vectors and
  malformed, mixed-account and unsupported-parameter rejection cases.
- Production dashboard build and TypeScript checks passed.
- All 39 isolated stack/browser checks passed. New checks cover synthetic
  Google-export camera scanning, incorrect-code rejection, correct-code import,
  camera cleanup, permission denial, private file import and no upload before
  explicit save. The test fixture contains only a public RFC test key.
- Existing 19 backend authentication regression tests passed.
- Dependency audit reported no vulnerabilities. Added parser tests to web CI.

The existing local Next.js dependency tree contained missing files. It was moved
to an ignored workspace backup and restored from the lockfile; the build then
passed. Existing user changes to `.env.example` and `next-env.d.ts` are preserved.

Actual connection completion still needs the owner's phone export and private
dashboard save. No working TOTP setup was reset. This change does not enable
LIVE or establish successful broker token renewal before private setup.
