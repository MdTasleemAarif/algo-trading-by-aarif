"""Encrypted market-data credentials scoped exclusively to the PAPER runtime."""
from datetime import datetime, timedelta, timezone
import os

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
        record = tx.get("paper_credentials", "UPSTOX_ANALYTICS")
        if not record and os.getenv("UPSTOX_ANALYTICS_TOKEN", "").strip():
            expiry=os.getenv("UPSTOX_ANALYTICS_TOKEN_EXPIRES_AT", "")
            token=os.getenv("UPSTOX_ANALYTICS_TOKEN", "").strip() if expiry and aware(expiry)>datetime.now(timezone.utc) else ""
            return {"token":token,"expires_at":expiry,"source":"PAPER_ANALYTICS_ENVIRONMENT","credential_kind":"ANALYTICS"}
        if not record:
            record = tx.get("paper_credentials", "UPSTOX")
    if not record:
        return None
    # An expired saved credential takes precedence over an old environment token.
    token = ""
    if aware(record["expires_at"]) > datetime.now(timezone.utc):
        token = decrypt(record["ciphertext"]).decode()
    kind=record.get("credential_kind","DAILY")
    return {"token": token, "expires_at": record["expires_at"], "source": "PAPER_ANALYTICS_OWNER_UPLOAD" if kind=="ANALYTICS" else "PAPER_OWNER_UPLOAD","credential_kind":kind}


async def save_upstox_token(platform, token, expires_at, actor, credential_kind="DAILY"):
    from app.platform.venues import token_expiry

    def require_paper(tx):
        if platform.mode != Mode.PAPER or not mode_allowed(tx, live=False):
            raise TradingError("PAPER_MODE_REQUIRED")

    with platform.store.transaction(False) as tx:
        require_paper(tx)
    expiry = aware(expires_at)
    if credential_kind not in {"DAILY","ANALYTICS"}:
        raise TradingError("INVALID_UPSTOX_CREDENTIAL_KIND")
    maximum = datetime.now(timezone.utc)+timedelta(days=366) if credential_kind=="ANALYTICS" else token_expiry()
    if not datetime.now(timezone.utc) < expiry <= maximum:
        raise TradingError("INVALID_UPSTOX_TOKEN_EXPIRY", "Use the actual broker expiry; Analytics: at most one year, daily token: next 03:30 IST")
    if token != token.strip() or any(c.isspace() for c in token):
        raise TradingError("INVALID_UPSTOX_TOKEN")
    ciphertext = encrypt(token.encode())
    adapter = UpstoxAdapter(token,market_data_only=credential_kind=="ANALYTICS")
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
        record = {"ciphertext": ciphertext, "expires_at": expiry.isoformat(), "actor": actor, "updated_at": now(),"credential_kind":credential_kind}
        tx.put("paper_credentials", "UPSTOX_ANALYTICS" if credential_kind=="ANALYTICS" else "UPSTOX", record)
        public = {"venue": "UPSTOX", "healthy": True, "auth_state": "AUTH_VALID", "expires_at": record["expires_at"],
                  "credential_source": "PAPER_ANALYTICS_OWNER_UPLOAD" if credential_kind=="ANALYTICS" else "PAPER_OWNER_UPLOAD", "scope": "PAPER_MARKET_DATA_ONLY", "checked_at": now(),"credential_kind":credential_kind,"renewal_policy":"ANNUAL" if credential_kind=="ANALYTICS" else "DAILY"}
        tx.put("venue_health", "UPSTOX", public)
        tx.event(actor, "PAPER_MARKET_DATA_TOKEN_UPDATED", {"venue": "UPSTOX", "expires_at": record["expires_at"],"credential_kind":credential_kind})
    return public
