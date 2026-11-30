#!/usr/bin/env python3
import os
import sys
from pathlib import Path
from urllib.parse import urlparse


ROOT = Path(__file__).resolve().parents[1]


def load_private_env() -> None:
    """Load the local private .env without overriding deployment variables."""
    path = ROOT / ".env"
    if not path.exists():
        return
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, value = line.split("=", 1)
        os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def main():
    load_private_env()
    mode = os.getenv("TRADING_MODE", "PAPER").upper()
    sys.path.insert(0, str(ROOT / "services/trading-core"))
    from app.platform.configuration import configuration_errors
    failures = configuration_errors(os.environ)
    database_url = os.getenv("DATABASE_URL", "").strip()
    if mode in {"LIVE", "LIVE_CANARY"} and not failures:
        if not database_url:
            failures.append("Live mode requires PostgreSQL DATABASE_URL")
        else:
            sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"services/trading-core"))
            from app.platform.engine import TradingPlatform
            from app.platform.store import Store
            try:
                platform=TradingPlatform(Store(database_url=os.environ["DATABASE_URL"]),mode)
                active=[a["venue"] for a in platform.store.list("live_activations") if a.get("enabled")]
                if not active:
                    failures.append("No owner-activated live venue")
                for venue in active:
                    readiness=platform.readiness(venue)
                    failures.extend(venue+": "+b for b in readiness["blockers"])
            except Exception:
                failures.append("Live readiness could not be checked; verify database connectivity privately")
    print("Mode:", mode)
    for issue in failures:
        print("FAIL:", issue)
    if failures:
        return 2
    print("PASS: current configured mode checks. Software checks do not establish a profitable market edge.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
