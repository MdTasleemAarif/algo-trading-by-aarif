"""Password authentication, durable sessions and replay-resistant MFA."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from app.platform.contracts import TradingError
from app.platform.store import Store, now
from app.platform.vault import decrypt, encrypt


def totp(secret: str, counter: int) -> str:
    digest = hmac.new(base64.b32decode(secret, casefold=True), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 15
    return str((struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7fffffff) % 1000000).zfill(6)


def verify_totp(secret: str, code: str, last_counter: int = -1) -> int | None:
    if not isinstance(code, str) or len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    counter = int(time.time()) // 30
    for step in (counter, counter - 1, counter + 1):
        if step > last_counter and hmac.compare_digest(totp(secret, step), code):
            return step
    return None


def password_hash(password: str, salt: str | None = None) -> str:
    if len(password) < 12:
        raise ValueError("Use a password with at least 12 characters")
    salt = salt or secrets.token_hex(16)
    digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
    return f"scrypt${salt}${digest}"


def verify_password(password: str, encoded: str) -> bool:
    try:
        algorithm, salt, expected = encoded.split("$")
        if algorithm != "scrypt" or len(password) > 1024:
            return False
        actual = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError):
        return False


class Authentication:
    def __init__(self, store: Store) -> None:
        self.store = store

    def create_owner(self, username: str, password: str) -> None:
        if not username.strip() or len(username) > 80:
            raise ValueError("Invalid username")
        encoded = password_hash(password)
        with self.store.transaction() as tx:
            if tx.all("users"):
                raise ValueError("An owner already exists; use the local reset-password command")
            tx.put("users", username, {"username": username, "password": encoded, "role": "owner"})
            tx.event(username, "OWNER_CREATED", {})

    def _mfa(self, tx, user, code, recovery=False):
        if not user.get("mfa_enabled"):
            return True
        if recovery:
            digest = hashlib.sha256(code.encode()).hexdigest()
            codes = user.get("recovery_hashes", [])
            match = next((item for item in codes if hmac.compare_digest(item, digest)), None)
            if not match:
                return False
            codes.remove(match)
            user["recovery_hashes"] = codes
        else:
            step = verify_totp(decrypt(user["mfa_secret"]).decode(), code, user.get("last_totp_counter", -1))
            if step is None:
                return False
            user["last_totp_counter"] = step
        tx.put("users", user["username"], user)
        return True

    def login(self, username: str, password: str, address: str, otp: str = "", recovery: bool = False) -> tuple[str, str] | None:
        bucket = hashlib.sha256(address.encode()).hexdigest()
        with self.store.transaction() as tx:
            attempts = tx.get("auth_attempts", bucket, {"times": []})
            recent = [stamp for stamp in attempts["times"] if stamp > time.time() - 300]
            if len(recent) >= 8:
                raise ValueError("Too many attempts; wait five minutes")
            user = tx.get("users", username)
            encoded = user["password"] if user else password_hash("constant-dummy-password", "0" * 32)
            if not verify_password(password, encoded) or not user or not self._mfa(tx, user, otp, recovery):
                tx.put("auth_attempts", bucket, {"times": recent + [time.time()]})
                return None
            tx.delete("auth_attempts", bucket)
            token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            key = hashlib.sha256(token.encode()).hexdigest()
            tx.put("sessions", key, {"username": username, "role": user["role"], "csrf": csrf, "mfa_verified": bool(user.get("mfa_enabled")), "expires": (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat()})
            tx.event(username, "LOGIN", {})
            return token, csrf

    def session(self, token: str) -> dict | None:
        if not token or len(token) > 200:
            return None
        user = self.store.read("sessions", hashlib.sha256(token.encode()).hexdigest())
        if not user or datetime.fromisoformat(user["expires"]) <= datetime.now(timezone.utc):
            return None
        return user

    def logout(self, token: str) -> None:
        with self.store.transaction() as tx:
            tx.delete("sessions", hashlib.sha256(token.encode()).hexdigest())

    def reauthenticate(self, username: str, password: str, otp: str = "") -> bool:
        with self.store.transaction() as tx:
            key = "stepup:" + username
            recent = [stamp for stamp in tx.get("auth_attempts", key, {"times": []})["times"] if stamp > time.time() - 300]
            if len(recent) >= 8:
                return False
            user = tx.get("users", username)
            valid = bool(user and verify_password(password, user["password"]) and self._mfa(tx, user, otp))
            tx.put("auth_attempts", key, {"times": [] if valid else recent + [time.time()]})
            return valid

    def begin_mfa(self, username: str, password: str):
        if not self.reauthenticate(username, password):
            raise TradingError("PASSWORD_REAUTHENTICATION_REQUIRED")
        with self.store.transaction() as tx:
            user = tx.get("users", username)
            if user.get("mfa_enabled"):
                raise TradingError("MFA_ALREADY_ENABLED")
            secret = base64.b32encode(secrets.token_bytes(20)).decode()
            tx.put("mfa_pending", username, {"secret": encrypt(secret.encode()), "expires_at": time.time() + 300})
        return {"secret": secret, "otpauth_uri": f"otpauth://totp/Arixa:{quote(username)}?secret={secret}&issuer=Arixa&algorithm=SHA1&digits=6&period=30", "expires_in": 300}

    def confirm_mfa(self, username: str, code: str):
        with self.store.transaction() as tx:
            pending = tx.get("mfa_pending", username)
            if not pending or pending["expires_at"] < time.time():
                raise TradingError("MFA_SETUP_EXPIRED")
            if pending.get("attempts", 0) >= 8:
                raise TradingError("MFA_SETUP_RATE_LIMIT")
            step = verify_totp(decrypt(pending["secret"]).decode(), code)
            if step is None:
                pending["attempts"] = pending.get("attempts", 0) + 1
                tx.put("mfa_pending", username, pending)
                return None
            codes = [secrets.token_hex(10) for _ in range(8)]
            user = tx.get("users", username)
            user.update(mfa_enabled=True, mfa_secret=pending["secret"], last_totp_counter=step, recovery_hashes=[hashlib.sha256(item.encode()).hexdigest() for item in codes])
            tx.put("users", username, user)
            tx.delete("mfa_pending", username)
            tx.sql("DELETE FROM platform_records WHERE collection='sessions'")
            tx.event(username, "MFA_ENABLED", {})
            return {"enabled": True, "recovery_codes": codes, "sign_in_again": True}
