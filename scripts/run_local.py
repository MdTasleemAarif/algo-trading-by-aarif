#!/usr/bin/env python3
"""Start all three local applications. Use --install for first setup."""
from __future__ import annotations

import argparse
import getpass
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--install", action="store_true", help="Create .venv and install pinned Python and Node dependencies")
    parser.add_argument("--build", action="store_true", help="Build both Node applications before running")
    args = parser.parse_args()
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not npm:
        parser.error("Install Node.js 22 LTS or newer (with npm) first")
    env = dict(os.environ)
    example = ROOT / ".env"
    if example.exists():
        for line in example.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                name, value = line.split("=", 1)
                env.setdefault(name.strip(), value.strip().strip("\"'"))
    env.setdefault("TRADING_MODE", "PAPER")
    if env["TRADING_MODE"].upper() not in {"PAPER", "SHADOW", "DISABLED", "REPLAY"}:
        parser.error("This local launcher supports paper/shadow/replay only; see live deployment limitations")
    python = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if args.install:
        if not python.exists():
            venv.create(ROOT / ".venv", with_pip=True)
        subprocess.run([str(python), "-m", "pip", "install", "-r", str(ROOT / "services/trading-core/requirements.txt")], check=True)
        for application in ("api", "web"):
            subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=ROOT / "apps" / application, check=True)
    if not python.exists():
        parser.error("Run python scripts/run_local.py --install --build first")
    env.update(PYTHONPATH=str(ROOT / "services/trading-core"), PLATFORM_DB_PATH=str(ROOT / "data/platform.db"), NEXT_TELEMETRY_DISABLED="1", CORE_URL="http://127.0.0.1:8000", CORE_API_URL="http://127.0.0.1:3001")
    if not env.get("APP_ENCRYPTION_KEY") and not (ROOT/"data/platform.db").exists():
        key=subprocess.check_output([str(python),"-c","from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"],text=True).strip()
        env["APP_ENCRYPTION_KEY"]=key
        previous=example.read_text() if example.exists() else ""
        lines=[line for line in previous.splitlines() if not line.strip().startswith("APP_ENCRYPTION_KEY=")]
        example.write_text("\n".join(lines)+"\nAPP_ENCRYPTION_KEY="+key+"\n")
        if os.name!="nt":
            os.chmod(example,0o600)
    if not (ROOT / "data/platform.db").exists() and not env.get("ADMIN_PASSWORD"):
        pwd = getpass.getpass("Create owner password (12+ characters): ")
        if len(pwd) < 12 or pwd != getpass.getpass("Confirm owner password: "):
            parser.error("Use matching passwords of at least 12 characters")
        env["ADMIN_PASSWORD"] = pwd
        env.setdefault("ADMIN_USERNAME", "admin")
    if args.build or not (ROOT / "apps/api/dist/main.js").exists() or not (ROOT / "apps/web/.next/BUILD_ID").exists():
        for application in ("api", "web"):
            subprocess.run([npm, "run", "build"], cwd=ROOT / "apps" / application, env=env, check=True)
    standalone = ROOT / "apps/web/.next/standalone"
    shutil.copytree(ROOT / "apps/web/.next/static", standalone / ".next/static", dirs_exist_ok=True)
    children = []
    try:
        children.append(subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"], cwd=ROOT, env=env))
        children.append(subprocess.Popen(["node", "dist/main.js"], cwd=ROOT / "apps/api", env={**env, "PORT":"3001"}))
        children.append(subprocess.Popen(["node", "server.js"], cwd=standalone, env={**env,"HOSTNAME":"127.0.0.1","PORT":"3000"}))
        print("Open http://localhost:3000 · owner:", env.get("ADMIN_USERNAME", "admin"), "· mode:", env["TRADING_MODE"])
        print("Press Ctrl+C to stop the local processes. Persistent state stays in data/platform.db.")
        while True:
            for child in children:
                code = child.poll()
                if code is not None:
                    raise RuntimeError(f"A service exited with code {code}; inspect its preceding output")
            import time
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for child in reversed(children):
            child.terminate()
        for child in reversed(children):
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()


if __name__ == "__main__":
    main()
