from pathlib import Path

import pytest

from agent_native_research_library import maintenance, search_index
from agent_native_research_library.library import Library, LibraryError


@pytest.mark.parametrize("move", [True, False])
def test_native_cache_survives_transfer(lib: Library, tmp_path: Path, move: bool) -> None:
    root = lib.cfg.native_dir
    target = tmp_path / "new home"
    publication = Path("pdfium/ab/digest/generation/manifest.json")
    (root / publication).parent.mkdir(parents=True)
    (root / publication).write_text("published")
    (root / "pdfium/.staging").mkdir()
    search_index.sync(lib, documents=False, vectors=False)
    if move:
        maintenance.relocate(lib, target)
    else:
        backup = maintenance.backup(lib, tmp_path / "bk", include_archive=True, include_native=True)
        assert backup["includes_native"]
        maintenance.restore(Path(backup["path"]), target)
    assert (target / "native" / publication).read_text() == "published"
    assert not (target / "native/pdfium/.staging").exists()
    assert not (target / "search").exists()  # derived: the next sync builds it


def test_native_backup_rejects_worker_and_index_respects_move(lib: Library, tmp_path: Path) -> None:
    lib.registry.enqueue_job("noop", "lease-test", {})
    assert lib.registry.lease_job("w1", 300, types=["noop"])
    with pytest.raises(LibraryError) as exc:
        maintenance.backup(lib, tmp_path / "bk", include_archive=True, include_native=True)
    assert exc.value.code == "worker_busy"
    lib.registry.set_meta("moving_to", str(tmp_path / "dest"))
    with pytest.raises(LibraryError) as exc, search_index._writer(lib):
        pytest.fail("index write allowed")
    assert exc.value.code == "library_moved"
