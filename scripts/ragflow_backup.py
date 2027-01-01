"""Weekly cold copy of the search stack to the second disk. Root, because the data belongs to the
container users. The stack and the worker are stopped for the copy and started again on every exit
path; ``--recover`` does that after a run that was killed or cut by a reboot.

``backups.env`` names the destination (ANRL_LOCAL_BACKUP) and may name the operator's secrets file
(RESEARCH_LIBRARY_SECRETS) and the folder for the note of what was stopped (ANRL_BACKUP_STATE).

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
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

STAMP = "%Y%m%dT%H%M%SZ"
KEEP = 4
STATE = "/var/lib/anrl-backup"
IMAGES = (b"\x89PNG", b"\xff\xd8\xff")
STORES = {"es": "es01", "mysql": "mysql", "minio": "minio", "kvrocks": "kvrocks", "nats": "nats"}
SERVICES = (*STORES.values(), "ragflow-cpu", "embedding", "mineru")
STOPPED = ("exited", "created", "dead")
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
# Arguments: the ledger, the library it must belong to, its format, and where to copy it.
LEDGER = """import pathlib, sqlite3, sys
def ours(c):
    rows = c.execute('select library, format from installation').fetchall()
    assert rows == [(sys.argv[2], int(sys.argv[3]))], 'not the ledger of this library'
src = sqlite3.connect(pathlib.Path(sys.argv[1]).as_uri() + '?mode=ro', uri=True)
ours(src)
if sys.argv[4:]:
    dst = sqlite3.connect(sys.argv[4])
    src.backup(dst)
    assert dst.execute('pragma integrity_check').fetchone() == ('ok',)
    ours(dst)
    dst.close()
"""

Run = Callable[..., subprocess.CompletedProcess]


def run(*cmd: str | Path, check: bool = True, timeout: float = 3600) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 - fixed programs and root-published paths
        [str(c) for c in cmd], check=check, capture_output=True, text=True, timeout=timeout
    )


def require(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def env_file(path: Path) -> dict[str, str]:
    rows = (line.partition("=") for line in path.read_text().splitlines())
    return {k: v for k, _, v in rows if k and not k.startswith("#") and v}


def absolute(settings: dict[str, str], name: str, default: str | Path) -> Path:
    path = Path(settings.get(name, default))
    require(path.is_absolute(), f"{name} is not an absolute path: {path}")
    return path


def state_dir(settings: dict[str, str]) -> Path:
    return absolute(settings, "ANRL_BACKUP_STATE", STATE)


def said(e: subprocess.CalledProcessError | subprocess.TimeoutExpired) -> str:
    return e.stderr if isinstance(e.stderr, str) and e.stderr else str(e)


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Services:
    """The stack and the worker. All that starting them again takes."""

    def __init__(
        self,
        config: Path,
        settings: dict[str, str],
        operator: str,
        run: Run = run,
        pause: float = 10,
    ) -> None:
        self.run, self.operator, self.config_dir = run, operator, config.parent
        self.pause = pause  # seconds between two looks at a service
        self.settings = env_file(self.config_dir / "stack.env")
        self.project = self.settings["LIB_COMPOSE_PROJECT"]
        self.marker = state_dir(settings) / "stopped"

    def worker(
        self, verb: str, check: bool = True, timeout: float = 600
    ) -> subprocess.CompletedProcess:
        return self.run(
            "/usr/bin/systemctl", "--user", f"--machine={self.operator}@.host", verb,
            "anrl-worker.service", check=check, timeout=timeout,
        )  # fmt: skip

    def containers(self) -> dict[str, tuple[str, str]]:
        """Name to service and state. A name outlives a container that is recreated."""
        shape = '{{.Names}} {{.Label "com.docker.compose.service"}} {{.State}}'
        label = f"label=com.docker.compose.project={self.project}"
        found = self.run("/usr/bin/docker", "ps", "-a", "--filter", label, "--format", shape)
        rows = (line.split() for line in found.stdout.splitlines())
        return {name: (service, state) for name, service, state in rows}

    def compose(self, verb: str, *args: str, timeout: float = 600) -> None:
        self.run("/usr/bin/docker", "compose", "-p", self.project, verb, *args, timeout=timeout)

    def worker_state(self) -> str:
        """A settled state of the worker: a transition is waited out, anything unknown refused."""
        for _ in range(12):
            state = self.worker("is-active", check=False).stdout.strip()
            if state in ("active", "inactive", "failed"):
                return state
            require(
                state in ("activating", "deactivating", "reloading"),
                f"Cannot tell the state of the worker: {state!r}",
            )
            time.sleep(self.pause)
        raise RuntimeError("The worker did not settle")

    def mark(self, stopped: dict) -> None:
        """Durably record what is about to be stopped: the only note a boot has to go by."""
        new = self.marker.with_name("stopped.new")
        with new.open("w") as handle:
            handle.write(json.dumps(stopped))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(new, self.marker)
        sync_directory(self.marker.parent)

    def recover(self) -> None:
        """Start what a run stopped. The note is kept until all of it is seen running again."""
        if not self.marker.exists():
            return
        was = json.loads(self.marker.read_text())
        problems = []
        if was["containers"]:
            try:
                self.compose("start")
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                problems.append(f"stack start: {said(e)}")
        if was["worker"]:  # whatever became of the stack
            try:
                self.worker("start", timeout=120)
            except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
                problems.append(f"worker start: {said(e)}")
        time.sleep(self.pause)  # a start that returned is not yet a service that stays up
        found = self.containers()
        down = [n for n in was["containers"] if found.get(n, ("", ""))[1] != "running"]
        if down:
            problems.append(f"containers not running: {sorted(down)}")
        if was["worker"] and self.worker_state() != "active":
            problems.append("worker not active")
        require(not problems, "; ".join(problems))
        self.marker.unlink()
        sync_directory(self.marker.parent)


class Site(Services):
    def __init__(
        self,
        config: Path,
        settings: dict[str, str],
        operator: str,
        run: Run = run,
        pause: float = 10,
    ) -> None:
        import yaml

        from agent_native_research_library.acquisition.ledger import FORMAT

        super().__init__(config, settings, operator, run, pause)
        self.config, self.format = config, FORMAT
        self.data = Path(self.settings["LIB_DATA_DIR"])
        self.stack = Path(self.settings["RAGFLOW_STACK_DIR"])
        self.storage = json.loads((self.config_dir / "storage.json").read_text())
        self.dest = Path(settings["ANRL_LOCAL_BACKUP"]) / "ragflow"
        home = Path(yaml.safe_load(config.read_text())["library"]["home"])
        require(home.is_absolute(), f"library.home is not an absolute path: {home}")
        self.ledger = home / "acquisition-v2" / "ledger.sqlite"
        self.home = Path(pwd.getpwnam(operator).pw_dir)
        self.secrets = absolute(
            settings, "RESEARCH_LIBRARY_SECRETS", self.home / ".config/research-library/secrets.env"
        )

    # -- commands ---------------------------------------------------------------------------
    def user(self, *cmd: str | Path, check: bool = True) -> subprocess.CompletedProcess:
        """As the operator, in an environment that nothing of the caller reaches."""
        return self.run(
            "/usr/sbin/runuser", "-u", self.operator, "--", "/usr/bin/env", "-i",
            f"HOME={self.home}", "PATH=/usr/local/bin:/usr/bin:/bin", "LANG=C.UTF-8",
            f"RESEARCH_LIBRARY_CONFIG={self.config}", f"RESEARCH_LIBRARY_SECRETS={self.secrets}",
            *cmd, check=check,
        )  # fmt: skip

    def volume_users(self, store: str) -> list[str]:
        """Every container that may still write the store: running, restarting or paused."""
        volume = f"volume={self.project}_{store}_dir"
        found = self.run("/usr/bin/docker", "ps", "--filter", volume, "--format", "{{.Names}}")
        return found.stdout.split()

    # -- checks -----------------------------------------------------------------------------
    def check_disks(self) -> None:
        require(not self.dest.is_symlink(), f"Redirected: {self.dest}")
        target = self.dest if self.dest.is_dir() else self.dest.parent
        for path, uuid in ((self.data, "primary"), (target, "secondary")):
            found = self.run("/usr/bin/findmnt", "-no", "UUID", "--target", path).stdout.strip()
            require(found == self.storage[uuid], f"Wrong filesystem: {path}")
        for store in STORES:
            require(not (self.data / store).is_symlink(), f"Redirected: {self.data / store}")
        for mark in MARKS:
            require((self.data / mark).exists(), f"No {mark} below {self.data}")
        readable = self.user(
            "/usr/bin/test", "-f", self.secrets, "-a", "-r", self.secrets, check=False
        )
        require(readable.returncode == 0, f"{self.operator} cannot read {self.secrets}")
        require(self.ledger.is_file(), f"No acquisition ledger at {self.ledger}")
        self.read_ledger()

    def read_ledger(self, copy_to: Path | None = None) -> None:
        """As the operator: a reader run by root could leave root-owned WAL files beside it."""
        self.user(
            "/usr/bin/python3", "-I", "-c", LEDGER, self.ledger, self.storage["identity"],
            str(self.format), *([copy_to] if copy_to else []),
        )  # fmt: skip

    def check_stack(self) -> list[str]:
        """The running containers, once they are surely the ones that use the data directory."""
        found = self.containers()
        services = {service: name for name, (service, state) in found.items() if state == "running"}
        require(
            set(SERVICES) <= set(services) and len(services) == len(found),
            f"The stack is not fully running: {sorted(found.values())}",
        )
        for store, service in STORES.items():
            volume = f"{self.project}_{store}_dir"
            device = self.run(
                "/usr/bin/docker", "volume", "inspect", volume, "--format", "{{.Options.device}}"
            ).stdout.strip()
            require(device == str(self.data / store), f"{volume} is not {self.data / store}")
            require(
                services[service] in self.volume_users(store), f"{service} does not use {volume}"
            )
        return sorted(found)

    def check_space(self) -> None:
        used = self.run("/usr/bin/du", "-scb", self.data, self.stack).stdout.split()[-2]
        free = shutil.disk_usage(self.dest.parent).free
        require(free > int(used) * 1.2, f"Not enough space below {self.dest.parent}")

    def wait_parses(self, timeout: float = 1800) -> None:
        mysql = f"{self.project}-mysql-1"
        deadline = time.monotonic() + timeout
        while True:
            busy = self.run("/usr/bin/docker", "exec", mysql, "sh", "-c", BUSY_PARSES)
            if busy.stdout.strip() == "0":
                return
            require(time.monotonic() < deadline, "Parses are still running; no backup this time")
            time.sleep(self.pause)

    def health(self, timeout: float = 600) -> None:
        deadline = time.monotonic() + timeout
        while True:
            # This release's own program on this configuration: the installed `anrl` follows the
            # operator's client settings and may ask another library.
            bin_dir = Path(sys.executable).parent
            report = self.user(
                sys.executable, "-I", bin_dir / "research-library", "doctor", "--json", check=False
            )
            try:
                checks = {c["check"]: c for c in json.loads(report.stdout)["checks"]}
                if (
                    report.returncode == 0
                    and checks["ragflow"]["level"] == "ok"
                    and "golden=ok" in checks["embedding_runtime"]["detail"]
                ):
                    return
            except (ValueError, KeyError):
                pass
            require(time.monotonic() < deadline, "doctor does not pass after the restart")
            time.sleep(self.pause)


def is_preview(item: Path) -> bool:
    """A 16-hex object holding one PNG or JPEG, in either layout the server writes: in ``part.1``
    after its 32-byte checksum, or inside ``xl.meta``. Anything else is kept."""
    if item.is_symlink() or not item.is_dir() or not re.fullmatch(r"[0-9a-f]{16}", item.name):
        return False
    files = sorted(
        p.relative_to(item).as_posix() for p in item.rglob("*") if p.is_symlink() or not p.is_dir()
    )
    if files == ["xl.meta"]:
        data = (item / "xl.meta").read_bytes()
        at = data.find(b"\xa4null") + 5  # the key of the inline data, then a msgpack bin header
        head = {0xC4: 2, 0xC5: 3, 0xC6: 5}.get(data[at]) if 5 <= at < len(data) else None
        return head is not None and data[at + head + 32 :].startswith(IMAGES)
    if (
        len(files) == 2
        and files[1] == "xl.meta"
        and re.fullmatch(r"[0-9a-f-]{36}/part\.1", files[0])
    ):
        part = item / files[0]
        if part.is_symlink():
            return False
        with part.open("rb") as handle:
            return handle.read(40)[32:].startswith(IMAGES)
    return False


def prune_previews(minio: Path) -> tuple[int, int]:
    """Remove chunk preview images; return how many, and how many 16-hex objects were kept. The
    stack must be stopped."""
    removed = kept = 0
    for bucket in minio.iterdir():
        if bucket.name.startswith(".") or bucket.is_symlink() or not bucket.is_dir():
            continue
        for item in bucket.iterdir():
            if is_preview(item):
                shutil.rmtree(item)
                removed += 1
            elif re.fullmatch(r"[0-9a-f]{16}", item.name):
                kept += 1
    return removed, kept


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

    secrets = site.user("/usr/bin/cat", site.secrets).stdout
    (stage / "secrets.env").touch(mode=0o600)
    (stage / "secrets.env").write_text(secrets)

    # The operator writes into a folder made for this run; nothing existing changes owner.
    scratch = Path(tempfile.mkdtemp(prefix=".ledger-", dir=site.dest))
    try:
        if os.getuid() == 0:
            info = pwd.getpwnam(site.operator)
            os.chown(scratch, info.pw_uid, info.pw_gid, follow_symlinks=False)
        out = scratch / "ledger.sqlite"
        site.read_ledger(copy_to=out)
        require(out.is_file() and not out.is_symlink(), "No copy of the acquisition ledger")
        shutil.move(out, stage / "acquisition-ledger.sqlite")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def backup(site: Site) -> Path:
    site.recover()  # an earlier run that never got that far
    site.check_disks()
    if not site.dest.is_dir():
        site.dest.mkdir()
        site.dest.chmod(0o711)  # the operator passes through to the ledger scratch folder
    site.check_space()
    up = site.check_stack()
    active = site.worker_state() == "active"

    stage = site.dest / ".pending"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(mode=0o700)
    site.mark({"containers": up, "worker": active})
    try:
        if active:
            site.worker("stop")
            require(site.worker_state() != "active", "The worker did not stop")
        site.wait_parses()
        site.compose("stop", "--timeout", "120", timeout=1200)
        require(
            all(state in STOPPED for _, state in site.containers().values())
            and not any(site.volume_users(store) for store in STORES),
            "The stack did not stop",
        )
        removed, kept = prune_previews(site.data / "minio")
        older = points(site.dest)
        copy(site, stage, older[0] if older else None)
    except BaseException:
        shutil.rmtree(stage, ignore_errors=True)
        raise
    finally:
        site.recover()

    # A stack that does not work afterwards leaves the copy unpublished and every older point.
    site.health()
    stamp = datetime.now(UTC).strftime(STAMP)
    info = {"stamp": stamp, "compared": "ok", "previews_removed": removed, "hex_objects_kept": kept}
    (stage / "verified.json").write_text(json.dumps(info, indent=2))
    final = site.dest / stamp
    require(not final.exists(), "Backup timestamp collision")
    site.run("/usr/bin/sync", "-f", stage)
    stage.rename(final)
    site.run("/usr/bin/sync", "-f", site.dest)
    for old in points(site.dest)[KEEP:]:
        shutil.rmtree(old)
    print(json.dumps({"snapshot": str(final), **info}), flush=True)
    return final


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--operator", required=True, help="user that runs the worker")
    parser.add_argument("--config", type=Path, default=Path("/etc/anrl/config.yaml"))
    parser.add_argument("--backups-env", type=Path, default=Path("/etc/anrl/backups.env"))
    parser.add_argument("--recover", action="store_true")
    args = parser.parse_args()
    # A stop from systemd unwinds, so that the stack and the worker come back.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    os.umask(0o077)
    settings = env_file(args.backups_env)
    state = state_dir(settings)
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = state.lstat()
    require(
        stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o022,
        f"Others can write to {state}",
    )
    with (state / "lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not args.recover:
            backup(Site(args.config, settings, args.operator))
        elif (state / "stopped").exists():
            Services(args.config, settings, args.operator).recover()
    return 0


if __name__ == "__main__":
    sys.exit(main())
