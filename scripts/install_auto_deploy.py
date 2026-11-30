#!/usr/bin/env python3
"""Install the one-minute outbound deploy timer on the owner's Ubuntu VM."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from auto_deploy import read_mode, validate_config, atomic_json


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--repository", required=True)
    parser.add_argument("--health-url", required=True)
    args = parser.parse_args()
    root = Path("/home/ubuntu/arixa-deploy")
    shared = root / "shared"
    config = {"root": str(root), "repository": args.repository, "branch": "deploy/backend", "health_url": args.health_url}
    validate_config(config)
    if sys.platform != "linux" or Path.home() != Path("/home/ubuntu"):
        raise SystemExit("Run this installer as ubuntu on the AWS VM")
    root.mkdir(mode=0o700, exist_ok=True)
    shared.mkdir(mode=0o700, exist_ok=True)
    if not (shared / ".env").is_file():
        raise SystemExit("Prepare /home/ubuntu/arixa-deploy/shared/.env privately before installation")
    read_mode(shared / ".env")
    os.chmod(shared / ".env", 0o600)
    (shared / "certs").mkdir(mode=0o755, exist_ok=True)
    (shared / "backups").mkdir(mode=0o700, exist_ok=True)
    subprocess.run(["sudo", "-n", "chown", "10001:10001", str(shared / "backups")], check=True)
    source = Path(__file__).resolve().parent
    shutil.copyfile(source / "auto_deploy.py", root / "auto_deploy.py")
    os.chmod(root / "auto_deploy.py", 0o700)
    atomic_json(root / "config.json", config)
    for name in ("arixa-deploy.service", "arixa-deploy.timer"):
        subprocess.run(["sudo", "-n", "install", "-m", "0644", str(source.parent / "infra/systemd" / name), "/etc/systemd/system/" + name], check=True)
    subprocess.run(["sudo", "-n", "systemctl", "daemon-reload"], check=True)
    subprocess.run(["sudo", "-n", "systemctl", "enable", "--now", "arixa-deploy.timer"], check=True)
    print(json.dumps({"installed": True, "poll_interval_seconds": 60, "mode": "PAPER", "inbound_ssh_access_for_github_required": False}))


if __name__ == "__main__":
    main()
