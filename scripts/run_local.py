#!/usr/bin/env python3
"""Run the complete local PAPER stack, isolated from cloud credentials and data."""
from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import venv

ROOT = Path(__file__).resolve().parents[1]
SYSTEM_VARIABLES = {
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMDATA", "HOME", "LANG", "LC_ALL", "NUMBER_OF_PROCESSORS", "OS",
    "PROCESSOR_ARCHITECTURE", "TERM", "COLORTERM", "SSL_CERT_FILE", "SSL_CERT_DIR",
}


def owner_settings(root: Path, node: str) -> dict:
    """Read only the two owner-login fields with Node's dotenv parser."""
    if not (root / ".env").exists():
        return {}
    script = """
      import {readFileSync} from 'node:fs';
      import {parseEnv} from 'node:util';
      const s=parseEnv(readFileSync('.env','utf8').replace(/^\\uFEFF/,''));
      console.log(JSON.stringify({ADMIN_USERNAME:s.ADMIN_USERNAME,ADMIN_PASSWORD:s.ADMIN_PASSWORD}));
    """
    result = subprocess.run([node, "--input-type=module", "-e", script], cwd=root, capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        raise RuntimeError("Could not read the owner-login settings from .env")
    return json.loads(result.stdout)


def paper_data_settings(root: Path, node: str) -> dict:
    if not (root / ".env").exists():
        return {}
    script = """
      import {readFileSync} from 'node:fs'; import {parseEnv} from 'node:util';
      const s=parseEnv(readFileSync('.env','utf8').replace(/^\\uFEFF/,''));
      console.log(JSON.stringify(Object.fromEntries(['PAPER_MARKET_DATA_ENABLED','UPSTOX_ACCESS_TOKEN','UPSTOX_TOKEN_EXPIRES_AT','UPSTOX_ANALYTICS_TOKEN','UPSTOX_ANALYTICS_TOKEN_EXPIRES_AT'].map(k=>[k,s[k]]))));
    """
    result = subprocess.run([node, "--input-type=module", "-e", script], cwd=root, capture_output=True, text=True, encoding="utf-8")
    if result.returncode:
        raise RuntimeError("Could not read paper market-data settings")
    return json.loads(result.stdout)


def local_environment(root: Path, settings: dict, *, port: int = 3000,
                      core_port: int = 8000, api_port: int = 3001,
                      inherited: dict | None = None, market_data: dict | None = None) -> dict:
    """Keep OS variables and owner login; use an independent local database/key."""
    from cryptography.fernet import Fernet
    source = os.environ if inherited is None else inherited
    env = {key: value for key, value in source.items() if key.upper() in SYSTEM_VARIABLES}
    state = root / "data" / "local-paper"
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    key_file = state / "encryption.key"
    if not key_file.exists():
        if (state / "platform.db").exists():
            raise RuntimeError("The local encryption.key is missing. Restore it before opening the existing local database.")
        with key_file.open("xb") as output:
            output.write(Fernet.generate_key())
        if os.name != "nt":
            key_file.chmod(0o600)
    key = key_file.read_text(encoding="ascii").strip()
    Fernet(key.encode())
    env.update(
        APP_ENV="development", TRADING_MODE="PAPER", DATABASE_URL="",
        BACKUP_DATABASE_URL="", BACKUP_ENCRYPTION_KEY="", PGSSLMODE="", PGSSLROOTCERT="",
        PLATFORM_DB_PATH=str(state / "platform.db"), APP_ENCRYPTION_KEY=key,
        ADMIN_USERNAME=settings.get("ADMIN_USERNAME") or "admin",
        ADMIN_PASSWORD=settings.get("ADMIN_PASSWORD") or "",
        PYTHONPATH=str(root / "services" / "trading-core"), PYTHONUTF8="1", PYTHONUNBUFFERED="1",
        NEXT_TELEMETRY_DISABLED="1", CORE_URL=f"http://127.0.0.1:{core_port}",
        CORE_API_URL=f"http://127.0.0.1:{api_port}",
        ALLOWED_ORIGINS=f"http://localhost:{port},http://127.0.0.1:{port}",
        NEWS_ENABLED="false", AUTO_RETRAIN_ENABLED="false",
    )
    data = market_data or {}
    enabled = str(data.get("PAPER_MARKET_DATA_ENABLED", "false")).lower() == "true"
    env["PAPER_MARKET_DATA_ENABLED"] = str(enabled).lower()
    if enabled:
        for name in ("UPSTOX_ACCESS_TOKEN", "UPSTOX_TOKEN_EXPIRES_AT", "UPSTOX_ANALYTICS_TOKEN", "UPSTOX_ANALYTICS_TOKEN_EXPIRES_AT"):
            if data.get(name):
                env[name] = data[name]
    return env


def require_free_port(port: int):
    try:
        connection = socket.create_connection(("localhost", port), timeout=0.3)
    except OSError:
        pass
    else:
        connection.close()
        raise RuntimeError(f"Port {port} is already in use. Stop the previous local server before starting again.")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            raise RuntimeError(f"Port {port} is already in use. Stop the previous local server before starting again.") from None


def wait_ready(url: str, children: list, timeout: int = 90):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for child in children:
            if child.poll() is not None:
                raise RuntimeError("A local service stopped. Check the output above.")
        try:
            with opener.open(url, timeout=2) as response:
                if response.status == 200:
                    return
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(0.2)
    raise RuntimeError("The local backend did not become ready. Check the output above.")


def stop_child(child):
    if child.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run([str(Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"),
                        "/PID", str(child.pid), "/T", "/F"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        child.terminate()
    try:
        child.wait(timeout=10)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=5)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", action="store_true", help="Install pinned Python and Node dependencies")
    parser.add_argument("--build", action="store_true", help="Build and run a production-style local dashboard")
    parser.add_argument("--dev", action="store_true", help="Run the dashboard with live source updates")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()
    if args.port is None:
        args.port = 3000
        try:
            require_free_port(args.port)
        except RuntimeError:
            args.port = 3100
            print("Port 3000 is already in use; trading dashboard will use port 3100.", flush=True)
    if not 1 <= args.port <= 65535 or args.port in {8000, 3001}:
        parser.error("Choose a dashboard port from 1 to 65535, excluding 8000 and 3001")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    node = shutil.which("node")
    if not npm or not node:
        parser.error("Install Node.js 22 or newer, including npm")
    python = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    if args.install and not python.exists():
        venv.create(ROOT / ".venv", with_pip=True)
    if not python.exists():
        parser.error("Run python scripts/run_local.py --install --dev first")
    if Path(sys.prefix).resolve() != python.parent.parent.resolve():
        return subprocess.call([str(python), str(Path(__file__).resolve()), *sys.argv[1:]])
    if args.install:
        subprocess.run([str(python), "-m", "pip", "install", "-r", str(ROOT / "services/trading-core/requirements.txt")], check=True)
        for application in ("api", "web"):
            subprocess.run([npm, "ci", "--no-audit", "--no-fund"], cwd=ROOT / "apps" / application, check=True)
    for port in (8000, 3001, args.port):
        require_free_port(port)
    settings = owner_settings(ROOT, node)
    if not settings.get("ADMIN_PASSWORD") and not (ROOT / "data/local-paper/platform.db").exists():
        password = getpass.getpass("Create local owner password (12+ characters): ")
        if len(password) < 12 or password != getpass.getpass("Confirm local owner password: "):
            parser.error("Use matching passwords of at least 12 characters")
        settings["ADMIN_PASSWORD"] = password
    env = local_environment(ROOT, settings, port=args.port, market_data=paper_data_settings(ROOT, node))
    print("Starting local PAPER services with SQLite. Cloud database and private broker trading secrets are excluded.", flush=True)
    print("Read-only paper market data: " + env["PAPER_MARKET_DATA_ENABLED"], flush=True)
    subprocess.run([npm, "run", "build"], cwd=ROOT / "apps/api", env=env, check=True)
    children = []
    try:
        children.append(subprocess.Popen([str(python), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000"], cwd=ROOT, env=env))
        wait_ready("http://127.0.0.1:8000/health/ready", children)
        children.append(subprocess.Popen([node, "dist/main.js"], cwd=ROOT / "apps/api", env={**env, "PORT": "3001"}))
        wait_ready("http://127.0.0.1:3001/health", children)
        if args.build:
            subprocess.run([npm, "run", "build"], cwd=ROOT / "apps/web", env=env, check=True)
            standalone = ROOT / "apps/web/.next/standalone"
            shutil.copytree(ROOT / "apps/web/.next/static", standalone / ".next/static", dirs_exist_ok=True)
            command, directory = [node, "server.js"], standalone
            web_env = {**env, "HOSTNAME": "127.0.0.1", "PORT": str(args.port)}
        else:
            command = [node, str(ROOT / "apps/web/node_modules/next/dist/bin/next"), "dev", "--hostname", "127.0.0.1", "--port", str(args.port)]
            directory, web_env = ROOT / "apps/web", env
        children.append(subprocess.Popen(command, cwd=directory, env=web_env))
        wait_ready(f"http://localhost:{args.port}/api/health", children)
        print(f"Local stack ready: http://localhost:{args.port} | Owner: {env['ADMIN_USERNAME']} | PAPER", flush=True)
        print("Use your local owner credentials (initially read from .env). Ctrl+C stops all local services.", flush=True)
        while True:
            if any(child.poll() is not None for child in children):
                raise RuntimeError("A local service stopped. Check the output above.")
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for child in reversed(children):
            stop_child(child)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (RuntimeError, subprocess.CalledProcessError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
