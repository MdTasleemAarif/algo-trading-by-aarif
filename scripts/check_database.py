#!/usr/bin/env python3
"""Read-only PostgreSQL/TLS probe. Never initializes tables or displays a DSN."""
from pathlib import Path
import os
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "services/trading-core"))
from preflight import load_private_env
from app.platform.database_probe import check_database


def main():
    load_private_env()
    return check_database(os.environ)


if __name__ == "__main__":
    raise SystemExit(main())
