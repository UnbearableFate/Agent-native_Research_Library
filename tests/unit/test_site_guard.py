import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from agent_native_research_library.acquisition import ledger
from agent_native_research_library.library import Library, LibraryError
from scripts import site_guard as ops
from tests.conftest import submit_pdf
from tests.unit.test_acquisition import grant  # noqa: F401


@pytest.mark.parametrize("tier", ["hourly", "nfs-daily", "daily", "nfs-weekly"])
def test_verified_snapshot(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tier: str
) -> None:
    (tmp_path / "imports").mkdir()
    (tmp_path / "imports/paper").write_text("staging")
    submit_pdf(lib, wait=True, timeout=30)
    submit_pdf(lib, "arxiv:2402.22222v3", wait=False)
    root = tmp_path / tier
    backup = ops.snapshot(lib, tier, root)
    info = json.loads((backup / "verified.json").read_text())
    assert info["library_id"] == lib.registry.library_id()
    assert info["digest"] == ops.hash_file(backup / "registry.sqlite3")
    assert (backup / "imports/paper").exists() == (tier == "daily")
    if ops.TIERS[tier][1]:
        assert info["archive"] == "ok" and info["artifacts"] == 1 and info["pending"] == 1
    else:
        assert not (backup / "archive").exists()
    with closing(sqlite3.connect(backup / "registry.sqlite3")) as c:
        assert c.execute("PRAGMA journal_mode").fetchone() == ("delete",)
    assert not list(root.glob(".pending-*"))
    assert lib.registry.relocation() is None


def test_failed_restore_never_publishes_or_rotates(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "tier"
    root.mkdir(mode=0o700)
    sentinel = root / "previous"
    sentinel.touch()

    def broken(snap: Path, scratch: Path) -> None:
        raise OSError("restore failed")

    monkeypatch.setattr(ops.maintenance, "restore", broken)
    monkeypatch.setattr(ops, "expire", lambda *args: pytest.fail("rotation after failure"))
    with pytest.raises(OSError, match="restore failed"):
        ops.snapshot(lib, "hourly", root)
    assert list(root.iterdir()) == [sentinel]


def test_corrupt_inbox_rejected(lib: Library, tmp_path: Path) -> None:
    submit_pdf(lib, wait=False)
    snap = Path(ops.maintenance.backup(lib, tmp_path / "bk", include_archive=True)["path"])
    next((snap / "archive/survey-inbox").glob("[0-9a-f]*")).unlink()
    with pytest.raises(RuntimeError, match="Restored archive failed"):
        ops.rehearse(lib, snap, tmp_path / "scratch", True)


def test_fences_and_private_destination(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ops, "HOST", "archive")
    monkeypatch.setattr(ops.socket, "gethostname", lambda: "other-node")
    with pytest.raises(RuntimeError, match="Not archive"):
        ops.preflight()
    with pytest.raises(RuntimeError, match="Wrong filesystem"):
        ops.mount(tmp_path, "/mnt/sdb", "wrong-device")
    target = tmp_path / "unsafe"
    target.mkdir()
    target.chmod(0o755)
    with pytest.raises(RuntimeError, match="Unsafe"):
        ops.private(target)
    target.chmod(0o700)
    link = tmp_path / "redirect"
    link.symlink_to(target)
    with pytest.raises(RuntimeError, match="Unsafe"):
        ops.private(link)
    with pytest.raises(RuntimeError, match="Wrong or relocated"):
        ops.check_registry(lib.cfg.registry_file, "other-id")
    lib.registry.set_meta("moving_to", "elsewhere")
    with pytest.raises(RuntimeError, match="Wrong or relocated"):
        ops.check_registry(lib.cfg.registry_file, lib.registry.library_id())


def test_interruption_recovery_only_cleans_owned_staging(tmp_path: Path) -> None:
    stage = tmp_path / ".pending-anrl"
    stage.mkdir(mode=0o700)
    (stage / "restore-test").mkdir()
    (stage / ".owner").write_text("daily:other")
    with pytest.raises(RuntimeError, match="Unrecognized"), ops.staging(tmp_path, "daily", "id"):
        pytest.fail("foreign staging reclaimed")
    assert (stage / "restore-test").exists()
    (stage / ".owner").write_text("daily:id")
    with pytest.raises(SystemExit), ops.staging(tmp_path, "daily", "id") as work:
        assert not (work / "restore-test").exists()
        (work / "partial").mkdir()
        raise SystemExit(143)
    assert not stage.exists()


def test_retention_ignores_unverified_foreign_and_symlinks(tmp_path: Path) -> None:
    dates = []
    for n in range(62):
        p = tmp_path / (datetime(2026, 10, 1, tzinfo=UTC) - timedelta(days=n)).strftime(ops.STAMP)
        p.mkdir()
        (p / "verified.json").write_text(
            json.dumps(
                dict(
                    tier="daily",
                    stamp=p.name,
                    library_id="id" if n != 60 else "other",
                    registry="ok",
                    archive="ok",
                )
            )
        )
        dates.append(p)
    unknown = tmp_path / "20220101T000000Z"
    unknown.mkdir()
    link = tmp_path / "20220102T000000Z"
    link.symlink_to(dates[0])
    ops.expire(tmp_path, "daily", "id", dates[0])
    assert all(p.exists() for p in dates[:14])
    assert dates[31].exists() and dates[1].exists()  # August and September month ends
    assert dates[60].exists() and unknown.exists() and link.is_symlink()
    assert not dates[59].exists()


def test_a_release_that_cannot_open_the_library_is_refused(
    lib: Library,
    grant: Path,  # noqa: F811 - imported fixture
) -> None:
    ops.check_release(lib.cfg)  # no ledger yet
    ledger.install(lib, lib.registry.library_id())
    ops.check_release(lib.cfg)
    db, own = lib.cfg.home / "acquisition-v2/ledger.sqlite", lib.registry.library_id()

    def refused(path: Path, change: str, values: tuple[object, ...], why: str) -> None:
        with closing(sqlite3.connect(path)) as c:
            c.execute(change, values)
            c.commit()
        with pytest.raises((RuntimeError, LibraryError), match=why):
            ops.check_release(lib.cfg)

    setting = "UPDATE installation SET library=?,format=?"
    refused(db, setting, (own, ledger.FORMAT - 1), "upgrade-ledger")
    refused(db, setting, ("another", ledger.FORMAT), "not the one of library")
    refused(db, "DELETE FROM installation", (), "not the one of library")
    registry = lib.registry.path
    refused(registry, "INSERT INTO schema_migrations VALUES(?,?)", (99, "x"), "unknown to this")
    refused(registry, "DELETE FROM schema_migrations WHERE version>=?", (18,), "upgrade-registry")
    refused(registry, "DELETE FROM schema_migrations WHERE version>=?", (17,), "unix-upgrade")


def test_a_private_import_directory_does_not_stop_the_backup(lib: Library, tmp_path: Path) -> None:
    private = tmp_path / "imports/private"
    private.mkdir(parents=True)
    (tmp_path / "imports/paper").write_text("staging")
    private.chmod(0)
    try:
        backup = ops.snapshot(lib, "daily", tmp_path / "daily")
    finally:
        private.chmod(0o700)
    assert json.loads((backup / "verified.json").read_text())["imports"] == "partial"
    assert (backup / "imports/paper").exists()
