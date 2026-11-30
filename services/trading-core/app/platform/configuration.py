"""Validate runtime settings before opening a production database connection."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Mapping
from urllib.parse import parse_qs, urlparse

from cryptography.fernet import Fernet


def configuration_errors(environment: Mapping[str, str]) -> list[str]:
    errors = []
    mode = environment.get("TRADING_MODE", "PAPER").upper()
    production = environment.get("APP_ENV", "development").lower() == "production"
    if mode not in {"DISABLED", "REPLAY", "PAPER", "SHADOW", "LIVE_CANARY", "LIVE"}:
        errors.append("Unknown TRADING_MODE")
    if environment.get("ALLOW_UNVALIDATED_MODEL_LIVE", "false").lower() == "true":
        errors.append("The legacy unvalidated-model bypass is not supported")
    database_url = environment.get("DATABASE_URL", "").strip()
    host = ""
    query = {}
    if database_url:
        try:
            parsed = urlparse(database_url)
            host = (parsed.hostname or "").lower()
            if parsed.scheme not in {"postgres", "postgresql"} or not host or not parsed.path.strip("/"):
                raise ValueError()
            if parsed.port is not None and not 1 <= parsed.port <= 65535:
                raise ValueError()
            query = parse_qs(parsed.query)
            if parsed.password is not None and "@" in parsed.password:
                errors.append("DATABASE_URL password contains an unescaped @; encode it as %40 inside the password")
        except ValueError:
            errors.append("DATABASE_URL must be a valid PostgreSQL connection string")
    elif production or mode in {"LIVE", "LIVE_CANARY"}:
        errors.append("Production/live operation requires PostgreSQL DATABASE_URL")
    # psycopg keyword settings take precedence over URL query parameters.
    sslmode = (environment.get("PGSSLMODE") or query.get("sslmode", [""])[-1]).lower()
    certificate = environment.get("PGSSLROOTCERT") or query.get("sslrootcert", [""])[-1]
    supabase = host.endswith(".supabase.co") or host.endswith(".pooler.supabase.com")
    if supabase and sslmode not in {"require", "verify-ca", "verify-full"}:
        errors.append("Supabase requires encrypted PostgreSQL transport: set PGSSLMODE=require or verify-full")
    if mode in {"LIVE", "LIVE_CANARY"} and sslmode != "verify-full":
        errors.append("Live trading requires verified database TLS: set PGSSLMODE=verify-full and configure its CA file")
    if sslmode in {"verify-ca", "verify-full"} and (not certificate or not Path(certificate).is_file()):
        errors.append("Certificate verification requires PGSSLROOTCERT pointing to an existing CA file")
    for variable in ("APP_ENCRYPTION_KEY", "BACKUP_ENCRYPTION_KEY"):
        key = environment.get(variable, "")
        if variable == "APP_ENCRYPTION_KEY" and production and not key:
            errors.append("Production requires a persistent APP_ENCRYPTION_KEY")
        if key:
            try:
                Fernet(key.encode())
            except (ValueError, TypeError):
                errors.append(variable + " must be a valid Fernet key")
    if production:
        origins = [value.strip() for value in environment.get("ALLOWED_ORIGINS", "").split(",") if value.strip()]
        def valid_origin(value):
            try:
                parsed = urlparse(value)
                return parsed.scheme == "https" and bool(parsed.hostname) and parsed.hostname not in {"localhost", "127.0.0.1", "::1"} and parsed.path == "" and not parsed.query and not parsed.fragment and not parsed.username and not parsed.password
            except ValueError:
                return False
        if not origins or any(not valid_origin(value) for value in origins):
            errors.append("Production ALLOWED_ORIGINS must contain only the deployed HTTPS dashboard origins")
        domain = environment.get("BACKEND_DOMAIN", "").strip()
        if domain and ("://" in domain or "/" in domain or any(character.isspace() for character in domain)):
            errors.append("BACKEND_DOMAIN must be a hostname only, without scheme or path")
    return errors


def require_runtime_configuration() -> None:
    errors = configuration_errors(os.environ)
    if errors:
        # Stable messages only: never print environment values or DSNs.
        raise RuntimeError("Invalid runtime configuration: " + "; ".join(errors))
