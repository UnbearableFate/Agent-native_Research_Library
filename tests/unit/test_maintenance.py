from __future__ import annotations

import json
from pathlib import Path

import pytest
import respx

from agent_native_research_library import maintenance, service
from agent_native_research_library.config import Config
from agent_native_research_library.library import Library, LibraryError
from tests.conftest import FakeRagflow, make_pdf
from tests.unit.test_ingest import mock_arxiv


@pytest.fixture
def indexed(lib: Library, fake_rf: FakeRagflow) -> tuple[Library, str]:
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
    assert r["version_state"] == "indexed"
    return lib, r["paper_id"]


def test_verify_archive_detects_corruption_and_missing(indexed: tuple[Library, str]) -> None:
    lib, pid = indexed
    assert maintenance.verify_archive(lib)["ok"]
    v = service.get_paper(lib, pid)["versions"][0]
    f = lib.archive.pdf_path(v["digest"])
    f.chmod(0o644)
    f.write_bytes(b"%PDF-1.4 tampered")
    assert maintenance.verify_archive(lib)["corrupt"] == [v["digest"]]
    f.unlink()
    assert maintenance.verify_archive(lib)["missing"] == [v["digest"]]


def test_backup_restore_roundtrip_preserves_registry_and_archive(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, pid = indexed
    b = maintenance.backup(lib, tmp_path / "bk", include_archive=True)
    assert b["archive_ok_at_backup"] and b["includes_archive"]
    assert "RAGFLOW" not in json.dumps(b)  # no secrets
    new_home = tmp_path / "restored"
    maintenance.restore(Path(b["path"]), new_home)
    lib2 = Library(Config(library={"home": new_home, "journal_mode": "delete"}))  # type: ignore[arg-type]
    p2 = service.get_paper(lib2, pid)
    assert p2["title"] == service.get_paper(lib, pid)["title"]
    assert maintenance.verify_archive(lib2)["ok"]
    assert Path(p2["versions"][0]["path"]).is_relative_to(new_home)  # paths repointed


def test_restore_and_backup_never_overwrite(indexed: tuple[Library, str], tmp_path: Path) -> None:
    lib, _ = indexed
    b = maintenance.backup(lib, tmp_path / "bk")
    with pytest.raises(LibraryError) as e:
        maintenance.restore(Path(b["path"]), lib.cfg.home)  # live home is not empty
    assert e.value.code == "not_empty"
    with pytest.raises(LibraryError):
        maintenance.restore(tmp_path, tmp_path / "x")  # not a backup


def test_reindex_rebuilds_missing_dataset_idempotently(indexed: tuple[Library, str]) -> None:
    lib, _ = indexed
    assert maintenance.reindex(lib)["candidates"] == 0  # already indexed in primary
    r1 = maintenance.reindex(lib, "papers-fallback-test")
    r2 = maintenance.reindex(lib, "papers-fallback-test")
    assert r1["candidates"] == 1 and r1["newly_queued"] == 1
    assert r2["newly_queued"] == 0  # same idempotency key
    # a corrupt artifact is skipped, never indexed
    v = next(iter(lib.registry.get_paper(indexed[1])["versions"]))
    f = lib.archive.pdf_path(v["digest"])
    f.chmod(0o644)
    f.write_bytes(b"%PDF-1.4 bad")
    assert maintenance.reindex(lib, "another-dataset")["skipped_missing_or_corrupt"] == 1
