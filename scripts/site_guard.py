"""Host-bound worker preflight and verified online snapshots. No remote API or live restore."""

import argparse
import fcntl
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from agent_native_research_library import maintenance
from agent_native_research_library.acquisition import ledger
from agent_native_research_library.config import Config, load_config
from agent_native_research_library.library import Library
from agent_native_research_library.registry import require_current
from agent_native_research_library.storage import hash_file

SETTINGS = Path(os.environ.get("RESEARCH_LIBRARY_CONFIG", "/etc/anrl/config.yaml"))
LOCAL = "ANRL_LOCAL_BACKUP"
REMOTE = "ANRL_NFS_BACKUP"
HOST = os.environ.get("ANRL_HOST", "")
# A custom site must publish a full profile next to its root-owned configuration.
PROFILE = SETTINGS.with_name("storage.json")


def storage():
    path = PROFILE
    info = path.lstat()
    require(
        path.is_file()
        and path.resolve(strict=True) == path
        and info.st_uid == 0
        and not info.st_mode & 0o022,
        "Expected root-published storage profile",
    )
    return json.loads(path.read_text())


STAMP = "%Y%m%dT%H%M%SZ"
# Location, archive included, most recent snapshots to keep. Full tiers also keep calendar points.
TIERS = {
    "hourly": (LOCAL, False, 48),
    "daily": (LOCAL, True, 14),
    "nfs-daily": (REMOTE, False, 14),
    "nfs-weekly": (REMOTE, True, 8),
}


def require(ok: bool, message: str) -> None:
    if not ok:
        raise RuntimeError(message)


def mount(
    path: Path, target: str, identity: str, filesystem: str = "xfs", *, network: bool = False
) -> None:
    require(path.resolve(strict=True) == path, f"Unexpected redirect: {path}")
    raw = subprocess.check_output(  # noqa: S603 -- fixed binary and host paths
        ["/usr/bin/findmnt", "-J", "-T", str(path), "-o", "TARGET,SOURCE,FSTYPE,UUID"]
    )
    row = json.loads(raw)["filesystems"][-1]
    valid = (
        bool(identity)
        and row["fstype"] == filesystem
        and row["source" if network else "uuid"] == identity
    )
    require(row["target"] == target and valid, f"Wrong filesystem: {path}")


def private(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    st = path.stat()
    require(
        path.resolve(strict=True) == path and st.st_uid == os.getuid() and not st.st_mode & 0o077,
        f"Unsafe directory: {path}",
    )


def check_registry(db: Path, expected: str, *, integrity: bool = True) -> None:
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as c:
        meta = dict(c.execute("SELECT key,value FROM library_meta"))
        require(
            meta.get("library_id") == expected and not {"moving_to", "moved_to"} & meta.keys(),
            "Wrong or relocated registry",
        )
        if integrity:
            require(
                c.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                "Registry integrity check failed",
            )
            require(
                c.execute("PRAGMA foreign_key_check").fetchone() is None,
                "Registry foreign key check failed",
            )


def preflight(*, reader: bool = False) -> Config:
    require(bool(HOST), "Set ANRL_HOST for a guarded deployment")
    require(socket.gethostname().split(".")[0] == HOST, f"Not {HOST}")
    settings = SETTINGS
    info = settings.lstat()
    require(
        settings.is_file()
        and settings.resolve(strict=True) == settings
        and info.st_uid == 0
        and not info.st_mode & 0o022,
        "Expected root-published settings",
    )
    site = storage()
    cfg = load_config(settings)
    for path in (
        cfg.home,
        cfg.registry_file,
        cfg.archive_dir,
        cfg.metadata_dir,
        Path(site.get("imports", cfg.home.parent / "imports")),
    ):
        mount(path, site["primary_mount"], site["primary"], site["filesystem"])
    if not reader:
        require(cfg.home.stat().st_uid == os.getuid(), "Wrong operator")
    require(
        cfg.registry_file == cfg.home / "registry.sqlite3"
        and cfg.ragflow.primary_dataset == site["dataset"],
        "Unexpected config",
    )
    check_registry(cfg.registry_file, site["identity"], integrity=False)
    return cfg


def check_release(cfg: Config) -> None:
    """This release can open the registry and the acquisition ledger of this library. Each has an
    offline upgrade of its own. Read only."""
    with closing(sqlite3.connect(cfg.registry_file.as_uri() + "?mode=ro", uri=True)) as c:
        require_current(c)
        [(library,)] = c.execute("SELECT value FROM library_meta WHERE key='library_id'")
    db = cfg.home / "acquisition-v2" / "ledger.sqlite"
    if not db.exists():
        return
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as c:
        installed = c.execute("SELECT library,format FROM installation").fetchall()
    require(
        [x for x, _ in installed] == [library],
        f"The acquisition ledger is not the one of library {library}: restore the matching one",
    )
    require(
        installed[0][1] == ledger.FORMAT,
        f"The acquisition ledger has format {installed[0][1]} and this release needs {ledger.FORMAT}. "
        "An older one takes `research-library-host upgrade-ledger` of this release (docs/acquisition.md)",
    )


def registry_snapshot(lib: Library, dest: Path) -> Path:
    # Do not copy metadata or hash the entire live archive every hour.
    stamp = datetime.now(UTC).strftime(STAMP)
    snap = dest / stamp
    snap.mkdir(mode=0o700)
    lib.registry.backup_to(snap / "registry.sqlite3")
    (snap / maintenance.MANIFEST).write_text(
        json.dumps(
            {
                "created_at": stamp,
                "format": 1,
                "includes_archive": False,
                "private_host_state_included": False,
                "includes_native": False,
                "note": "Registry only; not a standalone library.",
            }
        )
    )
    return snap


def rehearse(lib: Library, snap: Path, scratch: Path, full: bool) -> dict:
    expected = lib.registry.library_id()
    check_registry(snap / "registry.sqlite3", expected)
    maintenance.restore(snap, scratch)
    check_registry(scratch / "registry.sqlite3", expected)
    result: dict[str, object] = {
        "registry": "ok",
        "library_id": expected,
        "archive": "not included",
    }
    if not full:
        return result
    cfg = lib.cfg.model_copy(deep=True)
    cfg.library.home = scratch
    cfg.library.registry_path = None
    copy = Library(cfg)
    report = maintenance.verify_archive(copy)  # with the accepted files not imported yet
    require(report["ok"], "Restored archive failed verification")
    result.update(archive="ok", artifacts=report["artifacts"], pending=report["pending"])
    return result


def expire(root: Path, tier: str, identity: str, newest: Path) -> None:
    _, full, count = TIERS[tier]
    weeks: set[tuple[int, int]] = set()
    months: set[tuple[int, int]] = set()
    seen = 0
    for p in sorted(root.iterdir(), reverse=True):
        if not p.is_dir() or p.is_symlink() or len(p.name) != 16:
            continue
        try:
            date = datetime.strptime(p.name, STAMP)
            mark = p / "verified.json"
            if mark.is_symlink():
                continue
            info = json.loads(mark.read_text())
        except (ValueError, OSError):
            continue
        if not isinstance(info, dict) or any(
            info.get(k) != v
            for k, v in {
                "tier": tier,
                "stamp": p.name,
                "library_id": identity,
                "registry": "ok",
                "archive": "ok" if full else "not included",
            }.items()
        ):
            continue
        seen += 1
        week, month = date.isocalendar()[:2], (date.year, date.month)
        keep = seen <= count or p >= newest
        if full:
            keep |= (week not in weeks and len(weeks) < 8) or (
                month not in months and len(months) < 12
            )
            weeks.add(week)
            months.add(month)
        if not keep:
            shutil.rmtree(p)


@contextmanager
def staging(root: Path, tier: str, identity: str) -> Iterator[Path]:
    """Called under the per-tier lock. Recover interrupted work, never published points."""
    stage = root / ".pending-anrl"
    marker = stage / ".owner"
    owner = f"{tier}:{identity}"

    def clear() -> None:
        # Keep the marker until the last potentially slow removal completes.
        for child in stage.iterdir():
            if child == marker:
                continue
            if child.is_symlink() or not child.is_dir():
                child.unlink()
            else:
                shutil.rmtree(child)

    private(stage)
    if any(stage.iterdir()):
        require(
            marker.is_file() and not marker.is_symlink() and marker.read_text() == owner,
            f"Unrecognized staging directory: {stage}",
        )
        clear()
    else:
        marker.write_text(owner)
    try:
        yield stage
    finally:
        clear()
        marker.unlink()
        stage.rmdir()


def snapshot(lib: Library, tier: str, root: Path, imports: Path | None = None) -> Path:
    full = TIERS[tier][1]
    private(root)
    with staging(root, tier, lib.registry.library_id()) as stage:
        if full:
            result = maintenance.backup(lib, stage, include_archive=True)
            require(result["archive_ok_at_backup"], "Live archive failed verification")
            snap = Path(result["path"])
        else:
            snap = registry_snapshot(lib, stage)
        extra: dict[str, str] = {}
        if tier == "daily":
            # Imports are ancillary staging, never a substitute for the consistent survey inbox:
            # a member's private directory (23) or a file removed meanwhile (24) is left out.
            code = subprocess.run(  # noqa: S603 -- fixed binary and host paths
                [
                    "/usr/bin/rsync",
                    "-rt",
                    "--chmod=u+rwX",
                    "--no-links",
                    "--no-specials",
                    "--no-devices",
                    str(imports or lib.cfg.home.parent / "imports") + "/",
                    str(snap / "imports") + "/",
                ],
                check=False,
            ).returncode
            require(code in (0, 23, 24), f"Copying the imports failed: rsync exit {code}")
            extra["imports"] = "partial" if code else "ok"
        # A WAL source can leave the snapshot in WAL mode. Publish a portable single file.
        with closing(sqlite3.connect(snap / "registry.sqlite3")) as db:
            require(
                db.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",),
                "Snapshot journal mode",
            )
        info = rehearse(lib, snap, stage / "restore-test", full)
        info.update(
            tier=tier, stamp=snap.name, digest=hash_file(snap / "registry.sqlite3"), **extra
        )
        (snap / "verified.json").write_text(json.dumps(info, indent=2))
        final = root / snap.name
        require(not final.exists(), "Backup timestamp collision")
        subprocess.run(["/usr/bin/sync", "-f", str(stage)], check=True)  # noqa: S603
        snap.rename(final)
        subprocess.run(["/usr/bin/sync", "-f", str(root)], check=True)  # noqa: S603
    print(json.dumps({"snapshot": str(final), **info}), flush=True)
    expire(root, tier, lib.registry.library_id(), final)
    return final


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=["reader", "worker", "release", *TIERS])
    role = parser.parse_args().role
    os.umask(0o077)
    cfg = preflight(reader=role == "reader")
    if role == "release":  # before a release is switched to
        check_release(cfg)
    if role in ("reader", "worker", "release"):
        return
    key = TIERS[role][0]
    dest = Path(os.environ[key])
    require(dest.is_absolute(), "Expected absolute backup destination")
    site = storage()

    def check(path: Path) -> None:
        if key == LOCAL:
            mount(path, site["secondary_mount"], site["secondary"], site["filesystem"])
        else:
            mount(path, site["nfs_mount"], site["nfs"], site["nfs_type"], network=True)

    check(dest.parent)
    private(dest)
    check(dest)
    private(dest / role)
    check(dest / role)
    with (dest / f".{role}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def terminate(signum: int, _frame: object) -> None:
            raise SystemExit(128 + signum)

        signal.signal(signal.SIGTERM, terminate)
        snapshot(
            Library(cfg), role, dest / role, Path(site.get("imports", cfg.home.parent / "imports"))
        )


if __name__ == "__main__":
    main()
