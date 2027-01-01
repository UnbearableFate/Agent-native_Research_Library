"""Weekly cold copy of the search stack to the second disk. Root, because the data belongs to the
container users. The stack and the worker are stopped for the copy and started again on every exit
path; ``--recover`` does that after a run that was killed or cut by a reboot.

Restore: docs/fern01-reliability.md.
"""

import argparse
import fcntl
import json
import os
import pwd
import re
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

STAMP = "%Y%m%dT%H%M%SZ"
KEEP = 4
STATE = Path("/var/lib/anrl-backup")
IMAGES = (b"\x89PNG", b"\xff\xd8\xff")
MARKS = (
    "es/_state",
    "mysql/ibdata1",
    "minio/.minio.sys/format.json",
    "kvrocks/db/CURRENT",
    "nats/jetstream",
)
BUSY_PARSES = (
    'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -N -e '
    "\"select count(*) from rag_flow.ingestion_task where status in ('CREATED','RUNNING','STOPPING')\""
)
LEDGER_COPY = (
    "import sqlite3, sys\n"
    "src = sqlite3.connect('file:' + sys.argv[1] + '?mode=ro', uri=True)\n"
    "dst = sqlite3.connect(sys.argv[2])\n"
    "src.backup(dst)\n"
    "assert dst.execute('pragma integrity_check').fetchone() == ('ok',)\n"
    "dst.close()\n"
)

Run = Callable[..., subprocess.CompletedProcess]


def run(*cmd: str | Path, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - fixed programs and root-published paths
        [str(c) for c in cmd], check=check, capture_output=True, text=True
    )


def require(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def env_file(path: Path) -> dict[str, str]:
    rows = (line.partition("=") for line in path.read_text().splitlines())
    return {k: v for k, _, v in rows if k and not k.startswith("#") and v}


class Site:
    def __init__(
        self, config_dir: Path, operator: str, run: Run = run, state: Path = STATE
    ) -> None:
        import yaml

        self.run, self.operator, self.config_dir = run, operator, config_dir
        stack = env_file(config_dir / "stack.env")
        self.project = stack["LIB_COMPOSE_PROJECT"]
        self.data = Path(stack["LIB_DATA_DIR"])
        self.stack = Path(stack["RAGFLOW_STACK_DIR"])
        self.storage = json.loads((config_dir / "storage.json").read_text())
        self.dest = Path(env_file(config_dir / "backups.env")["ANRL_LOCAL_BACKUP"]) / "ragflow"
        config = yaml.safe_load((config_dir / "config.yaml").read_text())
        self.ledger = Path(config["library"]["home"]) / "acquisition-v2" / "ledger.sqlite"
        self.home = Path(pwd.getpwnam(operator).pw_dir)
        self.marker = state / "stopped"

    # -- commands ---------------------------------------------------------------------------
    def user(self, *cmd: str | Path, check: bool = True) -> subprocess.CompletedProcess:
        return self.run(
            "/usr/sbin/runuser", "-u", self.operator, "--", "/usr/bin/env", f"HOME={self.home}",
            *cmd, check=check,
        )  # fmt: skip

    def worker(self, verb: str, check: bool = True) -> subprocess.CompletedProcess:
        return self.run(
            "/usr/bin/systemctl", "--user", f"--machine={self.operator}@.host", verb,
            "anrl-worker.service", check=check,
        )  # fmt: skip

    def containers(self, *, running: bool) -> list[str]:
        flags = ["-q"] if running else ["-aq"]
        label = f"label=com.docker.compose.project={self.project}"
        return self.run("/usr/bin/docker", "ps", *flags, "--filter", label).stdout.split()

    def compose(self, verb: str, *args: str) -> None:
        self.run("/usr/bin/docker", "compose", "-p", self.project, verb, *args)

    # -- checks -----------------------------------------------------------------------------
    def check_disks(self) -> None:
        for path, uuid in ((self.data, "primary"), (self.dest.parent, "secondary")):
            found = self.run("/usr/bin/findmnt", "-no", "UUID", "--target", path).stdout.strip()
            require(found == self.storage[uuid], f"Wrong filesystem: {path}")
        for mark in MARKS:
            require((self.data / mark).exists(), f"No {mark} below {self.data}")

    def check_space(self) -> None:
        used = self.run("/usr/bin/du", "-scb", self.data, self.stack).stdout.split()[-2]
        free = shutil.disk_usage(self.dest.parent).free
        require(free > int(used) * 1.2, f"Not enough space below {self.dest.parent}")

    def wait_parses(self, timeout: float = 1800, pause: float = 15) -> None:
        mysql = f"{self.project}-mysql-1"
        deadline = time.monotonic() + timeout
        while True:
            busy = self.run("/usr/bin/docker", "exec", mysql, "sh", "-c", BUSY_PARSES)
            if busy.stdout.strip() == "0":
                return
            require(time.monotonic() < deadline, "Parses are still running; no backup this time")
            time.sleep(pause)

    # -- stop and start ---------------------------------------------------------------------
    def recover(self) -> None:
        """Start what a run stopped. Does nothing without its marker."""
        if not self.marker.exists():
            return
        was = json.loads(self.marker.read_text())
        if was["stack"]:
            self.compose("start")
        if was["worker"]:
            self.worker("start")
        self.marker.unlink()

    def health(self, timeout: float = 600, pause: float = 10) -> None:
        deadline = time.monotonic() + timeout
        while True:
            report = self.user("/usr/local/bin/anrl", "doctor", "--json", check=False)
            try:
                checks = {c["check"]: c for c in json.loads(report.stdout)["checks"]}
                if (
                    checks["ragflow"]["level"] == "ok"
                    and "golden=ok" in checks["embedding_runtime"]["detail"]
                ):
                    return
            except (ValueError, KeyError):
                pass
            require(time.monotonic() < deadline, "The stack did not become healthy again")
            time.sleep(pause)


def prune_previews(minio: Path) -> int:
    """Remove chunk preview images: a 16-hex object whose content starts as PNG or JPEG. The stack
    must be stopped."""
    removed = 0
    for bucket in minio.iterdir():
        if bucket.name.startswith(".") or not bucket.is_dir():
            continue
        for item in bucket.iterdir():
            if not re.fullmatch(r"[0-9a-f]{16}", item.name) or not item.is_dir():
                continue
            files = sorted(
                (p for p in item.rglob("*") if p.is_file()), key=lambda p: p.name != "xl.meta"
            )
            for path in files:
                with path.open("rb") as handle:
                    head = handle.read(4096)
                if any(magic in head for magic in IMAGES):
                    shutil.rmtree(item)
                    removed += 1
                    break
    return removed


def points(dest: Path) -> list[Path]:
    """Published points, newest first."""
    found = []
    for path in dest.iterdir():
        named = re.fullmatch(r"\d{8}T\d{6}Z", path.name) and not path.is_symlink()
        if named and (path / "verified.json").is_file():
            found.append(path)
    return sorted(found, reverse=True)


def copy(site: Site, stage: Path, previous: Path | None) -> None:
    """Copy into ``stage`` and compare the result with the sources."""
    for source, name in ((site.data, "ragflow"), (site.stack, "stack")):
        flags = ["-aHAX", "--numeric-ids", "--checksum"]
        link = [f"--link-dest={previous / name}"] if previous and (previous / name).is_dir() else []
        site.run("/usr/bin/rsync", *flags, *link, f"{source}/", stage / name)
        differ = site.run(
            "/usr/bin/rsync", *flags, "--delete", "--dry-run", "--itemize-changes",
            f"{source}/", f"{stage / name}/",
        )  # fmt: skip
        require(not differ.stdout.strip(), f"The copy of {source} differs:\n{differ.stdout[:2000]}")
    site.run("/usr/bin/rsync", "-aHAX", f"{site.config_dir}/", stage / "etc-anrl")

    secrets = site.user("/usr/bin/cat", site.home / ".config/research-library/secrets.env").stdout
    (stage / "secrets.env").touch(mode=0o600)
    (stage / "secrets.env").write_text(secrets)

    # As the operator: a reader run by root could leave root-owned WAL files beside the ledger.
    if site.ledger.exists():
        private = site.dest / ".ledger"
        private.mkdir(mode=0o700, exist_ok=True)
        info = pwd.getpwnam(site.operator)
        if os.getuid() == 0:
            os.chown(private, info.pw_uid, info.pw_gid)
        out = private / "ledger.sqlite"
        out.unlink(missing_ok=True)
        site.user("/usr/bin/python3", "-I", "-c", LEDGER_COPY, site.ledger, out)
        shutil.move(out, stage / "acquisition-ledger.sqlite")
        private.rmdir()


def backup(site: Site) -> Path:
    site.recover()  # an earlier run that never got that far
    site.check_disks()
    if not site.dest.is_dir():
        site.dest.mkdir(mode=0o700)
        if os.getuid() == 0:  # the operator writes the ledger copy below it
            info = pwd.getpwnam(site.operator)
            os.chown(site.dest, info.pw_uid, info.pw_gid)
    site.check_space()
    every, up = site.containers(running=False), site.containers(running=True)
    require(not up or sorted(up) == sorted(every), "The stack is partly stopped; not touching it")
    active = site.worker("is-active", check=False).stdout.strip() == "active"

    stage = site.dest / ".pending"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(mode=0o700)
    site.marker.write_text(json.dumps({"stack": bool(up), "worker": active}))
    try:
        if active:
            site.worker("stop")
        if up:
            site.wait_parses()
            site.compose("stop", "--timeout", "120")
        require(not site.containers(running=True), "The stack did not stop")
        removed = prune_previews(site.data / "minio")
        older = points(site.dest)
        copy(site, stage, older[0] if older else None)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    finally:
        site.recover()

    problem = None
    if up:
        try:
            site.health()
        except RuntimeError as e:
            problem = e  # the copy was taken stopped and compared: publish it, then fail
    stamp = datetime.now(UTC).strftime(STAMP)
    info = {"stamp": stamp, "compared": "ok", "previews_removed": removed, "restarted": bool(up)}
    (stage / "verified.json").write_text(json.dumps(info, indent=2))
    final = site.dest / stamp
    require(not final.exists(), "Backup timestamp collision")
    site.run("/usr/bin/sync", "-f", stage)
    stage.rename(final)
    site.run("/usr/bin/sync", "-f", site.dest)
    for old in points(site.dest)[KEEP:]:
        shutil.rmtree(old)
    print(json.dumps({"snapshot": str(final), **info}), flush=True)
    if problem:
        raise problem
    return final


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operator", required=True, help="user that runs the worker")
    parser.add_argument("--config-dir", type=Path, default=Path("/etc/anrl"))
    parser.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    # A stop from systemd unwinds, so that the stack and the worker come back.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        site = Site(args.config_dir, args.operator)
        if args.recover:
            site.recover()
        else:
            backup(site)
    return 0


if __name__ == "__main__":
    sys.exit(main())
