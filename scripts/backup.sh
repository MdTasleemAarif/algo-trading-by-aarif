#!/usr/bin/env sh
set -eu
if [ "$#" -ne 1 ]; then
  echo "Usage: backup.sh /absolute/path/consistent-paper-backup.db" >&2
  exit 2
fi
exec python -m app.cli backup --destination "$1"
