from __future__ import annotations

import json
from pathlib import Path

import pytest
import respx

from agent_native_research_library import maintenance, service
from agent_native_research_library.config import Config
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.worker import Worker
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


def test_reindex_is_noop_when_remote_is_intact(indexed: tuple[Library, str]) -> None:
    lib, _ = indexed
    r = maintenance.reindex(lib)
    assert r["remote_verified"] and r["candidates"] == 0 and r["newly_queued"] == 0


def test_reindex_rebuilds_after_ragflow_data_loss(
    indexed: tuple[Library, str], fake_rf: FakeRagflow
) -> None:
    lib, pid = indexed
    fake_rf.docs.clear()  # RAGFlow lost its documents, the registry still says "indexed"
    r = maintenance.reindex(lib)
    assert r["candidates"] == 1 and r["requeued"] == 1 and r["stale_index_rows"] == 1
    Worker(lib).run_until(
        [
            j["job_id"]
            for j in [
                lib.registry.find_job_by_key(
                    f"index:{service.get_paper(lib, pid)['versions'][0]['version_id']}:"
                    f"{lib.cfg.ragflow.primary_dataset}"
                )
            ]
            if j
        ],
        60,
        poll_s=0.01,
    )
    v = service.get_paper(lib, pid)["versions"][0]
    assert v["state"] == "indexed" and v["index"][0]["state"] == "indexed"
    assert len(fake_rf.docs) == 1  # re-uploaded exactly once


def test_reindex_rebuilds_after_whole_dataset_loss(
    indexed: tuple[Library, str], fake_rf: FakeRagflow
) -> None:
    lib, pid = indexed
    old = lib.registry.get_dataset(lib.cfg.ragflow.primary_dataset)["ragflow_id"]
    fake_rf.datasets.clear()
    fake_rf.docs.clear()
    r = maintenance.reindex(lib)
    assert r["dataset_lost"] and r["requeued"] == 1
    vid = service.get_paper(lib, pid)["versions"][0]["version_id"]
    job = lib.registry.find_job_by_key(f"index:{vid}:{lib.cfg.ragflow.primary_dataset}")
    Worker(lib).run_until([job["job_id"]], 60, poll_s=0.01)
    new = lib.registry.get_dataset(lib.cfg.ragflow.primary_dataset)["ragflow_id"]
    assert new != old and service.get_paper(lib, pid)["versions"][0]["state"] == "indexed"


def test_reindex_requeues_a_permanently_failed_index_job(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    fake_rf.parse_outcome = "FAILED"
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
    assert r["index_state"] == "permanent_failure"
    fake_rf.parse_outcome = "COMPLETED"
    # a deterministic failure is not re-parsed on every call (it would eat the staging window)
    quiet = maintenance.reindex(lib)
    assert quiet["requeued"] == 0 and quiet["skipped_known_failures"] == 1
    assert quiet["candidates"] == 0
    out = maintenance.reindex(lib, retry_failed=True)
    assert out["requeued"] == 1
    Worker(lib).run_until([r["index_job_id"]], 60, poll_s=0.01)
    assert service.get_paper(lib, r["paper_id"])["versions"][0]["state"] == "indexed"


def test_reindex_refuses_unconfigured_secondary_dataset(indexed: tuple[Library, str]) -> None:
    lib, _ = indexed
    with pytest.raises(LibraryError) as e:
        maintenance.reindex(lib, "papers-passages-qwen3-v1")
    assert e.value.code == "dataset_not_configured"  # would mix vector spaces under another name


def test_reindex_skips_corrupt_artifacts(
    indexed: tuple[Library, str], fake_rf: FakeRagflow
) -> None:
    lib, pid = indexed
    fake_rf.docs.clear()
    v = lib.registry.get_paper(pid)["versions"][0]
    f = lib.archive.pdf_path(v["digest"])
    f.chmod(0o644)
    f.write_bytes(b"%PDF-1.4 bad")
    assert maintenance.reindex(lib)["skipped_missing_or_corrupt"] == 1


def test_reindex_limit_stages_the_work(indexed: tuple[Library, str], fake_rf: FakeRagflow) -> None:
    lib, pid = indexed
    fake_rf.datasets.clear()
    fake_rf.docs.clear()
    assert maintenance.reindex(lib, limit=0)["requeued"] == 0  # nothing queued yet
    vid = service.get_paper(lib, pid)["versions"][0]["version_id"]
    key = f"index:{vid}:{lib.cfg.ragflow.primary_dataset}"
    job = lib.registry.find_job_by_key(key)
    assert job is not None and job["state"] == "succeeded"  # untouched by the empty stage
    assert maintenance.reindex(lib, limit=5)["requeued"] == 1
    job = lib.registry.find_job_by_key(key)
    assert job is not None and job["state"] == "queued"


def test_backup_keep_prunes_only_this_tools_old_backups(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, _ = indexed
    root = tmp_path / "bk"
    for stamp in ("20250101T000000Z", "20250102T000000Z", "20250103T000000Z"):
        d = root / stamp
        d.mkdir(parents=True)
        (d / maintenance.MANIFEST).write_text("{}")
        (d / "registry.sqlite3").write_bytes(b"x")
    (root / "20240101T000000Z").mkdir()  # timestamp name but not ours (no manifest): untouched
    (root / "notes").mkdir()
    out = maintenance.backup(lib, root, keep=2)
    names = sorted(p.name for p in root.iterdir())
    assert out["pruned"] == ["20250101T000000Z", "20250102T000000Z"]
    assert "20250103T000000Z" in names and Path(out["path"]).name in names
    assert "20240101T000000Z" in names and "notes" in names
    before = sorted(p.name for p in root.iterdir())
    with pytest.raises(LibraryError) as e:
        maintenance.backup(lib, root, keep=0)
    assert e.value.code == "invalid_argument"
    assert sorted(p.name for p in root.iterdir()) == before  # rejected before doing anything
    assert "pruned" not in maintenance.backup(lib, tmp_path / "bk2")  # no --keep: nothing deleted


def test_backup_keep_rotates_full_and_registry_only_backups_separately(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, _ = indexed
    root = tmp_path / "bk"

    def fake(stamp: str, full: bool) -> None:
        d = root / stamp
        d.mkdir(parents=True)
        (d / maintenance.MANIFEST).write_text(json.dumps({"includes_archive": full}))
        (d / "registry.sqlite3").write_bytes(b"x")

    fake("20250101T000000Z", True)  # the only full backup, oldest of all
    for n in range(2, 6):
        fake(f"2025010{n}T000000Z", False)  # four small nightly backups after it
    out = maintenance.backup(lib, root, keep=2)  # a fifth registry-only one
    assert "20250101T000000Z" not in out["pruned"]  # the full backup survives the nightlies
    left = sorted(p.name for p in root.iterdir())
    assert "20250101T000000Z" in left
    assert sum(1 for n in left if n != "20250101T000000Z") == 2  # two registry-only kept


def test_backup_keep_never_deletes_the_backup_it_just_made(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, _ = indexed
    root = tmp_path / "bk"
    for stamp in ("20990101T000000Z", "20990102T000000Z", "20990103T000000Z"):  # clock skew
        d = root / stamp
        d.mkdir(parents=True)
        (d / maintenance.MANIFEST).write_text(json.dumps({"includes_archive": False}))
        (d / "registry.sqlite3").write_bytes(b"x")
    out = maintenance.backup(lib, root, keep=2)
    assert Path(out["path"]).is_dir() and Path(out["path"]).name not in out["pruned"]
