#!/usr/bin/env bash
# Run from the cloud Ubuntu host, never from the owner's Windows machine.
set -euo pipefail
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$project_dir"
compose=(docker compose -f docker-compose.supabase.yml)
action="${1:-status}"
command -v docker >/dev/null || { echo 'Install Docker Engine and its Compose plugin first.' >&2; exit 2; }
case "$action" in
  start)
    test -f .env || { echo 'Create the private server .env first.' >&2; exit 2; }
    chmod 600 .env
    mkdir -p certs
    "${compose[@]}" config --quiet
    "${compose[@]}" build trading-core api
    "${compose[@]}" run --rm --no-deps trading-core python -c 'import os; from app.platform.configuration import require_runtime_configuration; require_runtime_configuration(); assert os.environ.get("TRADING_MODE", "PAPER").upper() == "PAPER", "This initial cloud launcher requires PAPER mode"'
    "${compose[@]}" run --rm --no-deps trading-core python -m app.cli check-database
    "${compose[@]}" up -d --wait trading-core api caddy
    "${compose[@]}" ps
    echo 'Backend started in detached PAPER mode. Closing SSH does not stop Docker.'
    ;;
  status)
    "${compose[@]}" ps
    "${compose[@]}" exec -T trading-core python -c 'import urllib.request; print(urllib.request.urlopen("http://127.0.0.1:8000/health/ready", timeout=10).read().decode())'
    ;;
  logs)
    "${compose[@]}" logs --tail=100 trading-core api caddy
    ;;
  *)
    echo 'Usage: bash scripts/cloud_backend.sh {start|status|logs}' >&2
    exit 2
    ;;
esac
