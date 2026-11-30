#!/usr/bin/env python3
"""Outbound Git polling for CI-approved PAPER deployments on the owner's VM."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import subprocess
import sys
import tarfile
import tempfile
from urllib.parse import urlsplit


class DeploymentError(RuntimeError):
    pass


def source_archive_member(member: tarfile.TarInfo, destination: str) -> tarfile.TarInfo:
    """Keep safe extraction while making public source readable inside images."""
    filtered = tarfile.data_filter(member, destination)
    if filtered.isdir():
        # The data filter omits directory modes, so the service's 0077 umask
        # otherwise makes nested COPY directories unreadable to container users.
        filtered = filtered.replace(mode=0o755)
    return filtered


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + ".", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as output:
            json.dump(value, output, indent=2)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_mode(path: Path) -> str:
    mode = "PAPER"
    for line in path.read_text().splitlines():
        match = re.match(r"^\s*(?:export\s+)?TRADING_MODE\s*=\s*(.*?)\s*$", line)
        if match:
            values = shlex.split(match[1], comments=True)
            if len(values) != 1:
                raise DeploymentError("TRADING_MODE must be explicitly PAPER")
            mode = values[0]
    if mode.upper() != "PAPER":
        raise DeploymentError("Automatic deployment requires PAPER mode")
    return mode.upper()


def validate_config(config: dict) -> None:
    parsed = urlsplit(config["repository"])
    if parsed.scheme != "https" or parsed.hostname != "github.com" or parsed.username or parsed.query or parsed.fragment or not re.fullmatch(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git", parsed.path):
        raise DeploymentError("Use an ordinary GitHub HTTPS repository URL")
    if not re.fullmatch(r"deploy/[A-Za-z0-9_.-]+", config.get("branch", "")):
        raise DeploymentError("A CI-controlled deploy branch is required")
    health = urlsplit(config["health_url"])
    if health.scheme != "https" or not health.hostname or health.username or health.port not in (None, 443) or health.path != "/health" or health.query or health.fragment:
        raise DeploymentError("Use the public HTTPS backend /health URL")


class Deployment:
    def __init__(self, config: dict):
        validate_config(config)
        self.config = config
        self.root = Path(config["root"]).resolve()
        self.shared = self.root / "shared"
        self.releases = self.root / "releases"
        self.repository = self.root / "repository.git"
        self.state_file = self.root / "state.json"
        self.log_file = self.root / "deploy.log"
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def command(self, args: list[str], *, cwd: Path | None = None, timeout: int = 1200) -> str:
        environment = os.environ.copy()
        environment.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never")
        result = subprocess.run(args, cwd=cwd, env=environment, capture_output=True, text=True, timeout=timeout)
        descriptor = os.open(self.log_file, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(descriptor, "w") as log:
            log.write(result.stdout)
            log.write(result.stderr)
        if result.returncode:
            # Detailed native output stays on the owner's server, never in CI status.
            raise DeploymentError(f"{Path(args[0]).name} failed; inspect the private deploy.log")
        return result.stdout.strip()

    def compose(self, release: Path, revision: str, *args: str) -> str:
        return self.command(["sudo", "-n", "env", "DEPLOYMENT_REVISION=" + revision,
            "docker", "compose", "--project-name", "arixa-cloud-backend", "--file", str(release / "docker-compose.supabase.yml"), *args], cwd=release)

    def state(self) -> dict:
        return json.loads(self.state_file.read_text()) if self.state_file.exists() else {}

    def checkout(self, revision: str) -> Path:
        if not re.fullmatch(r"[0-9a-f]{40}", revision):
            raise DeploymentError("Invalid Git revision")
        self.releases.mkdir(mode=0o700, exist_ok=True)
        release = self.releases / revision
        if release.exists():
            if release.is_symlink() or release.resolve().parent != self.releases.resolve():
                raise DeploymentError("Unsafe release directory")
            marker = release / ".source_revision"
            if not marker.is_file() or marker.read_text().strip() != revision:
                raise DeploymentError("An incomplete release requires inspection")
            return release
        staging = Path(tempfile.mkdtemp(prefix="stage-", dir=self.releases))
        descriptor, archive_name = tempfile.mkstemp(dir=self.root, suffix=".tar")
        os.close(descriptor)
        archive_path = Path(archive_name)
        try:
            self.command(["git", "--git-dir", str(self.repository), "archive", "--format=tar", "--output", str(archive_path), revision])
            with tarfile.open(archive_path) as archive:
                members = archive.getmembers()
                for member in members:
                    target = (staging / member.name).resolve()
                    if not target.is_relative_to(staging.resolve()) or member.issym() or member.islnk():
                        raise DeploymentError("Unsafe Git archive member")
                    if Path(member.name).name.startswith(".env") and Path(member.name).name != ".env.example":
                        raise DeploymentError("Private environment file was committed")
                archive.extractall(staging, filter=source_archive_member)
            for name, target in ((".env", self.shared / ".env"), ("certs", self.shared / "certs"), ("backups", self.shared / "backups")):
                if (staging / name).exists() or (staging / name).is_symlink():
                    raise DeploymentError("Repository contains a reserved deployment path")
                (staging / name).symlink_to(target, target_is_directory=name != ".env")
            (staging / ".source_revision").write_text(revision + "\n")
            os.replace(staging, release)
        finally:
            archive_path.unlink(missing_ok=True)
            if staging.exists():
                if staging.is_symlink() or staging.resolve().parent != self.releases.resolve():
                    raise DeploymentError("Unsafe staging directory")
                shutil.rmtree(staging)
        return release

    def assert_health(self, revision: str) -> None:
        import time
        host = urlsplit(self.config["health_url"]).hostname
        for attempt in range(48):
            try:
                body = self.command(["curl", "--silent", "--show-error", "--fail", "--max-time", "8", "--resolve", host + ":443:127.0.0.1", self.config["health_url"]], timeout=15)
                health = json.loads(body)
                if health.get("healthy") is True and health.get("mode") == "PAPER" and health.get("revision") == revision:
                    return
            except (DeploymentError, ValueError):
                pass
            time.sleep(5)
        raise DeploymentError("The public HTTPS proxy did not confirm the new PAPER revision")

    def cleanup(self, keep: set[str]) -> None:
        for child in self.releases.iterdir():
            if child.name in keep or not re.fullmatch(r"[0-9a-f]{40}", child.name):
                continue
            if child.is_symlink() or child.resolve().parent != self.releases.resolve():
                raise DeploymentError("Unsafe old release path")
            shutil.rmtree(child)
        # Image removal is limited to this application's old commit tags.
        rows = self.command(["sudo", "-n", "docker", "image", "ls", "--format", "{{.Repository}} {{.Tag}}"])
        for line in rows.splitlines():
            repository, tag = line.split()
            if repository in {"arixa-cloud-backend-trading-core", "arixa-cloud-backend-api", "arixa-cloud-backend-postgres-backup"} and re.fullmatch(r"[0-9a-f]{40}", tag) and tag not in keep:
                self.command(["sudo", "-n", "docker", "image", "rm", repository + ":" + tag])

    def run(self) -> dict:
        import fcntl
        descriptor = os.open(self.root / "deploy.lock", os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(descriptor, "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return {"status": "another_deployment_running"}
            if not (self.shared / ".env").is_file():
                raise DeploymentError("Prepare the private shared/.env first")
            read_mode(self.shared / ".env")
            os.chmod(self.shared / ".env", 0o600)
            running = self.command(["sudo", "-n", "docker", "ps", "--filter", "label=com.docker.compose.project=arixa-cloud-backend", "--format", '{{.Label "com.docker.compose.service"}}'])
            if any(line.startswith("supervisor-") for line in running.splitlines()):
                raise DeploymentError("Live supervisors must be handled through a separate maintenance procedure")
            if not self.repository.exists():
                self.command(["git", "clone", "--bare", self.config["repository"], str(self.repository)])
            self.command(["git", "--git-dir", str(self.repository), "fetch", "--prune", "origin", "+refs/heads/*:refs/heads/*"])
            try:
                revision = self.command(["git", "--git-dir", str(self.repository), "rev-parse", "--verify", "refs/heads/" + self.config["branch"]])
            except DeploymentError:
                return {"status": "waiting_for_ci_release"}
            previous = self.state()
            if previous.get("revision") == revision:
                return {"status": "unchanged", "revision": revision}
            if shutil.disk_usage(self.root).free < 3 * 1024**3:
                raise DeploymentError("At least 3 GiB free disk is required before building")
            release = self.checkout(revision)
            self.command([sys.executable, str(release / "scripts/source_integrity.py")])
            self.compose(release, revision, "config", "--quiet")
            self.compose(release, revision, "build", "trading-core")
            self.compose(release, revision, "build", "api")
            self.compose(release, revision, "run", "--rm", "--no-deps", "trading-core", "python", "-m", "app.cli", "check-database")
            migration_status = json.loads(self.compose(release, revision, "run", "--rm", "--no-deps", "trading-core", "python", "-m", "app.cli", "migrate-db", "--check"))
            if migration_status["pending"]:
                self.compose(release, revision, "--profile", "backup", "build", "postgres-backup")
                self.compose(release, revision, "--profile", "backup", "run", "--rm", "--no-deps", "postgres-backup", "python", "-m", "app.cli", "migrate-db", "--destination", "/backups")
            try:
                self.compose(release, revision, "up", "-d", "--no-build", "--wait", "--wait-timeout", "180", "trading-core", "api", "caddy")
                self.assert_health(revision)
            except Exception:
                old_revision = previous.get("revision")
                if old_revision and re.fullmatch(r"[0-9a-f]{40}", old_revision):
                    old_release = self.releases / old_revision
                    self.compose(old_release, old_revision, "up", "-d", "--no-build", "--wait", "trading-core", "api", "caddy")
                raise
            result = {"status": "deployed", "revision": revision, "previous_revision": previous.get("revision"), "mode": "PAPER", "ts": datetime.now(timezone.utc).isoformat()}
            atomic_json(self.state_file, result)
            current_link = self.root / "current"
            temporary_link = self.root / "current.new"
            temporary_link.unlink(missing_ok=True)
            temporary_link.symlink_to(release, target_is_directory=True)
            os.replace(temporary_link, current_link)
            replacement = (release / "scripts/auto_deploy.py").read_bytes()
            compile(replacement, "auto_deploy.py", "exec")
            script_temp = self.root / "auto_deploy.py.new"
            script_temp.write_bytes(replacement)
            os.chmod(script_temp, 0o700)
            os.replace(script_temp, self.root / "auto_deploy.py")
            try:
                self.cleanup({value for value in (revision, previous.get("revision")) if value})
            except DeploymentError:
                result["cleanup_warning"] = True
            return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", required=True)
    args = parser.parse_args()
    try:
        config = json.loads(Path(args.config).read_text())
        result = Deployment(config).run()
        print(json.dumps(result), flush=True)
        return 0
    except Exception as exc:
        # Only our stable error messages are public; native output stays private.
        message = str(exc) if isinstance(exc, DeploymentError) else "Deployment failed; inspect the private server log"
        print(json.dumps({"status": "failed", "detail": message}), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
