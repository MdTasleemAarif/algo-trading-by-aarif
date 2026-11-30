"""Authenticated encryption with an operator-managed key held outside the DB."""
import os
from cryptography.fernet import Fernet, InvalidToken
from app.platform.contracts import TradingError


def cipher(variable="APP_ENCRYPTION_KEY"):
    key = os.getenv(variable, "")
    if not key:
        raise TradingError("ENCRYPTION_KEY_REQUIRED")
    try:
        return Fernet(key.encode())
    except (ValueError, TypeError) as exc:
        raise TradingError("INVALID_ENCRYPTION_KEY") from exc


def encrypt(value: bytes, variable="APP_ENCRYPTION_KEY") -> str:
    return cipher(variable).encrypt(value).decode()


def decrypt(value: str, variable="APP_ENCRYPTION_KEY") -> bytes:
    try:
        return cipher(variable).decrypt(value.encode())
    except InvalidToken as exc:
        raise TradingError("CANNOT_DECRYPT_WITH_CONFIGURED_KEY") from exc
