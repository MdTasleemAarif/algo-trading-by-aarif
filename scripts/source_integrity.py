#!/usr/bin/env python3
"""Validate deployable source bytes without importing or trusting .pyc caches."""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIRECTORIES = ("services", "apps", "scripts", "infra", ".github")
SKIP = {"node_modules", ".next", ".vercel", "dist", "__pycache__", ".venv", ".git"}
EXTENSIONS = {".py", ".mjs", ".ts", ".tsx", ".json", ".yaml", ".yml", ".sql"}


def check_sources(root: Path = ROOT) -> dict:
    failures = []
    checked = 0
    paths = []
    if (root / "package.json").is_file():
        paths.append(root / "package.json")
    for directory in DIRECTORIES:
        for base, folders, names in os.walk(root / directory):
            folders[:] = [folder for folder in folders if folder not in SKIP]
            paths.extend(Path(base) / name for name in names if Path(name).suffix in EXTENSIONS)
    for path in sorted(paths):
        relative = path.relative_to(root)
        if not path.is_file():
            continue
        checked += 1
        code = None
        try:
            raw = path.read_bytes()
            source = raw.decode("utf-8-sig")
            if "\x00" in source:
                code = "NULL_BYTES"
            elif path.suffix == ".py":
                compile(raw, str(path), "exec")
            elif path.suffix == ".json":
                json.loads(source)
        except UnicodeError:
            code = "INVALID_UTF8"
        except SyntaxError:
            code = "PYTHON_SYNTAX"
        except json.JSONDecodeError:
            code = "JSON_SYNTAX"
        except OSError:
            code = "UNREADABLE_FILE"
        if code:
            failures.append({"path": relative.as_posix(), "reason": code})
    return {"checked": checked, "passed": checked > 0 and not failures, "failures": failures}


if __name__ == "__main__":
    result = check_sources()
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result["passed"] else 1)
