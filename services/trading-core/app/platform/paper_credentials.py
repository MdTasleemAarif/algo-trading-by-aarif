"""Encrypted market-data credentials scoped exclusively to the PAPER runtime."""
from datetime import datetime, timezone

from app.adapters.upstox import UpstoxAdapter
from app.platform.contracts import Mode, TradingError, aware
from app.platform.execution_mode import mode_allowed
from app.platform.store import now
from app.platform.vault import decrypt, encrypt


def upstox_credential(platform):
    """Return None outside PAPER; never grant live execution this credential."""
    if platform.mode != Mode.PAPER:
        return None
    with platform.store.transaction(False) as tx:
        if not mode_allowed(tx, live=False):
            return None
        record = tx.get("paper_credentials", "UPSTOX")
    if not record:
        return None
    # An expired saved credential takes precedence over an old environment token.
    token = ""
    if aware(record["expires_at"]) > datetime.now(timezone.utc):
        token = decrypt(record["ciphertext"]).decode()
    return {"token": token, "expires_at": record["expires_at"], "source": "PAPER_OWNER_UPLOAD"}


async def save_upstox_token(platform, token, expires_at, actor):
    from app.platform.venues import token_expiry

    def require_paper(tx):
        if platform.mode != Mode.PAPER or not mode_allowed(tx, live=False):
            raise TradingError("PAPER_MODE_REQUIRED")

    with platform.store.transaction(False) as tx:
        require_paper(tx)
    expiry = aware(expires_at)
    if not datetime.now(timezone.utc) < expiry <= token_expiry():
        raise TradingError("INVALID_UPSTOX_TOKEN_EXPIRY", "Use the actual expiry, no later than the next 03:30 IST")
    if token != token.strip() or any(c.isspace() for c in token):
        raise TradingError("INVALID_UPSTOX_TOKEN")
    ciphertext = encrypt(token.encode())
    adapter = UpstoxAdapter(token)
    try:
        health = await adapter.health()
    finally:
        await adapter.close()
    if not health.get("healthy"):
        raise TradingError("UPSTOX_TOKEN_NOT_ACCEPTED")
    with platform.store.transaction() as tx:
        require_paper(tx)
        if expiry <= datetime.now(timezone.utc):
            raise TradingError("INVALID_UPSTOX_TOKEN_EXPIRY")
        record = {"ciphertext": ciphertext, "expires_at": expiry.isoformat(), "actor": actor, "updated_at": now()}
        tx.put("paper_credentials", "UPSTOX", record)
        public = {"venue": "UPSTOX", "healthy": True, "auth_state": "AUTH_VALID", "expires_at": record["expires_at"],
                  "credential_source": "PAPER_OWNER_UPLOAD", "scope": "PAPER_MARKET_DATA_ONLY", "checked_at": now()}
        tx.put("venue_health", "UPSTOX", public)
        tx.event(actor, "PAPER_MARKET_DATA_TOKEN_UPDATED", {"venue": "UPSTOX", "expires_at": record["expires_at"]})
    return public
