#!/usr/bin/env python3
"""Package cloud source, excluding secrets, databases, caches and dependencies."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import tarfile

from source_integrity import check_sources

ROOT = Path(__file__).resolve().parents[1]
DIRECTORIES = ("apps", "services", "scripts", "infra", "docs")
EXCLUDED_DIRECTORIES = {"node_modules", ".next", ".vercel", "dist", "__pycache__", ".venv", ".git", ".ssh", ".pytest_cache", "data", "backups", "artifacts", "test-results", "playwright-report"}
ROOT_FILES = (".env.example", ".gitignore", "package.json", "docker-compose.supabase.yml", "README.md", "START_HERE.md", "ADVANCED_GUIDE.md")
EXCLUDED_SUFFIXES = {".pyc", ".pyo", ".db", ".sqlite", ".log", ".pem", ".key", ".crt", ".p12", ".tsbuildinfo"}


def cloud_files(root: Path):
    for name in ROOT_FILES:
        path = root / name
        if path.is_file() and not path.is_symlink():
            yield path
    for directory in DIRECTORIES:
        for base, folders, names in os.walk(root / directory):
            folders[:] = [folder for folder in folders if folder not in EXCLUDED_DIRECTORIES and not (Path(base) / folder).is_symlink()]
            for name in sorted(names):
                path = Path(base) / name
                if path.is_symlink() or (name.startswith(".env") and name != ".env.example") or path.suffix in EXCLUDED_SUFFIXES or ".corrupt" in name:
                    continue
                yield path


def package(root: Path, destination: Path):
    integrity = check_sources(root)
    if not integrity["passed"]:
        raise ValueError("Source integrity failed; run scripts/source_integrity.py first")
    paths = sorted(cloud_files(root))
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(destination, "x:gz") as archive:
        for path in paths:
            archive.add(path, arcname=path.relative_to(root).as_posix(), recursive=False)
    return {"archive": str(destination), "files": len(paths), "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(), "private_env_included": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="evidence/arixa-cloud-source.tar.gz")
    args = parser.parse_args()
    target = Path(args.output)
    if not target.is_absolute():
        target = ROOT / target
    print(json.dumps(package(ROOT, target), indent=2))
