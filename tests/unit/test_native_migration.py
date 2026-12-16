import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from agent_native_research_library import maintenance, native_search
from agent_native_research_library.library import Library, LibraryError


@pytest.mark.parametrize("move", [True, False])
def test_native_cache_survives_transfer(lib: Library, tmp_path: Path, move: bool) -> None:
    root = lib.cfg.native_dir
    target = tmp_path / "new home"
    publication = Path("pdfium/ab/digest/generation/manifest.json")
    (root / publication).parent.mkdir(parents=True)
    (root / publication).write_text("published")
    (root / "pdfium/.staging").mkdir()
    with closing(sqlite3.connect(root / "search.sqlite3")) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        db.execute("CREATE TABLE pages (body TEXT)")
        db.execute("INSERT INTO pages VALUES ('committed')")
        db.commit()
        assert (root / "search.sqlite3-wal").stat().st_size > 0
        if move:
            maintenance.relocate(lib, target)
        else:
            backup = maintenance.backup(
                lib, tmp_path / "bk", include_archive=True, include_native=True
            )
            assert backup["includes_native"]
            maintenance.restore(Path(backup["path"]), target)
    assert (target / "native" / publication).read_text() == "published"
    assert not (target / "native/pdfium/.staging").exists()
    with closing(sqlite3.connect(target / "native/search.sqlite3")) as db:
        assert db.execute("SELECT * FROM pages").fetchall() == [("committed",)]


def test_broken_native_snapshot_aborts_move(lib: Library, tmp_path: Path) -> None:
    lib.cfg.native_dir.mkdir(exist_ok=True)
    (lib.cfg.native_dir / "search.sqlite3").write_bytes(b"not a sqlite database")
    with pytest.raises(LibraryError, match="native search snapshot failed"):
        maintenance.relocate(lib, tmp_path / "new")
    assert lib.registry.relocation() is None
    assert not (tmp_path / "new").exists()


def test_native_backup_rejects_worker_and_index_respects_move(lib: Library, tmp_path: Path) -> None:
    lib.registry.enqueue_job("noop", "lease-test", {})
    assert lib.registry.lease_job("w1", 300, types=["noop"])
    with pytest.raises(LibraryError) as exc:
        maintenance.backup(lib, tmp_path / "bk", include_archive=True, include_native=True)
    assert exc.value.code == "worker_busy"
    lib.registry.set_meta("moving_to", str(tmp_path / "dest"))
    with pytest.raises(LibraryError) as exc, native_search._writer(lib):
        pytest.fail("index write allowed")
    assert exc.value.code == "library_moved"
