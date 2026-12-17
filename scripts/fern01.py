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
from agent_native_research_library.config import Config, load_config
from agent_native_research_library.library import Library
from agent_native_research_library.storage import hash_file

SETTINGS = Path("/etc/anrl/config.yaml")
LOCAL = "ANRL_LOCAL_BACKUP"
REMOTE = "ANRL_NFS_BACKUP"
PRIMARY = "f8c66d1d-6186-4c96-ac5f-d9335e8efc15"
SECONDARY = "143f0fa5-92bb-45a3-9c0f-5018750b9111"
NFS = "fish.internal.omni.hpcc.jp:/data/home"
IDENTITY = "c160051cdf0498ceee6b6de2479beb25"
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


def mount(path: Path, target: str, identity: str) -> None:
    require(path.resolve(strict=True) == path, f"Unexpected redirect: {path}")
    raw = subprocess.check_output(  # noqa: S603 -- fixed binary and host paths
        ["/usr/bin/findmnt", "-J", "-T", str(path), "-o", "TARGET,SOURCE,FSTYPE,UUID"]
    )
    row = json.loads(raw)["filesystems"][-1]
    if identity == NFS:
        valid = row["fstype"] == "nfs4" and row["source"] == NFS
    else:
        valid = row["fstype"] == "xfs" and row["uuid"] == identity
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
    require(socket.gethostname().split(".")[0] == "fern01", "Not fern01")
    settings = SETTINGS
    info = settings.lstat()
    require(
        settings.is_file()
        and settings.resolve(strict=True) == settings
        and info.st_uid == 0
        and not info.st_mode & 0o022,
        "Expected root-published settings",
    )
    cfg = load_config(settings)
    for path in (
        cfg.home,
        cfg.registry_file,
        cfg.archive_dir,
        cfg.metadata_dir,
        cfg.home.parent / "imports",
    ):
        mount(path, "/mnt/sda", PRIMARY)
    if not reader:
        require(cfg.home.stat().st_uid == os.getuid(), "Wrong operator")
    require(
        cfg.registry_file == cfg.home / "registry.sqlite3"
        and cfg.ragflow.primary_dataset == "papers-passages-specter3-v1",
        "Unexpected config",
    )
    check_registry(cfg.registry_file, IDENTITY, integrity=False)
    return cfg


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
    report = maintenance.verify_archive(copy)
    require(report["ok"], "Restored archive failed verification")
    # Accepted items may still be in the inbox, or already archived before binding a version.
    with copy.registry.read() as c:
        pending = c.execute("""SELECT DISTINCT s.digest FROM survey_items s WHERE s.digest IS NOT NULL
            AND NOT EXISTS (SELECT 1 FROM versions v WHERE v.digest=s.digest)""").fetchall()
    for (digest,) in pending:
        paths = [
            cfg.archive_dir / "survey-inbox" / digest,
            copy.archive.artifact_path(digest, "application/pdf"),
            copy.archive.artifact_path(digest, "text/plain"),
        ]
        require(
            any(p.is_file() and hash_file(p) == digest for p in paths),
            "Missing or corrupt survey item",
        )
    result.update(archive="ok", artifacts=report["artifacts"], pending=len(pending))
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


def snapshot(lib: Library, tier: str, root: Path) -> Path:
    full = TIERS[tier][1]
    private(root)
    with staging(root, tier, lib.registry.library_id()) as stage:
        if full:
            result = maintenance.backup(lib, stage, include_archive=True)
            require(result["archive_ok_at_backup"], "Live archive failed verification")
            snap = Path(result["path"])
        else:
            snap = registry_snapshot(lib, stage)
        if tier == "daily":
            # Imports are ancillary staging, never a substitute for the consistent survey inbox.
            subprocess.run(  # noqa: S603 -- fixed binary and host paths
                [
                    "/usr/bin/rsync",
                    "-rt",
                    "--no-links",
                    "--no-specials",
                    "--no-devices",
                    str(lib.cfg.home.parent / "imports") + "/",
                    str(snap / "imports") + "/",
                ],
                check=True,
            )
        # A WAL source can leave the snapshot in WAL mode. Publish a portable single file.
        with closing(sqlite3.connect(snap / "registry.sqlite3")) as db:
            require(
                db.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",),
                "Snapshot journal mode",
            )
        info = rehearse(lib, snap, stage / "restore-test", full)
        info.update(tier=tier, stamp=snap.name, digest=hash_file(snap / "registry.sqlite3"))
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
    parser.add_argument("role", choices=["reader", "worker", *TIERS])
    role = parser.parse_args().role
    os.umask(0o077)
    cfg = preflight(reader=role == "reader")
    if role in ("reader", "worker"):
        return  # systemd ExecStartPre only
    key = TIERS[role][0]
    dest = Path(os.environ[key])
    require(dest.is_absolute(), "Expected absolute backup destination")
    target, device = ("/mnt/sdb", SECONDARY) if key == LOCAL else ("/home", NFS)
    mount(dest.parent, target, device)
    private(dest)
    mount(dest, target, device)
    private(dest / role)
    mount(dest / role, target, device)
    with (dest / f".{role}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)

        def terminate(signum: int, _frame: object) -> None:
            raise SystemExit(128 + signum)

        signal.signal(signal.SIGTERM, terminate)
        snapshot(Library(cfg), role, dest / role)


if __name__ == "__main__":
    main()
