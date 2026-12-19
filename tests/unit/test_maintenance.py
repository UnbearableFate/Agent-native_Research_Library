from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from agent_native_research_library import maintenance, service
from agent_native_research_library.config import Config
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.schemas import VersionState
from agent_native_research_library.worker import Worker
from tests.conftest import FakeRagflow, submit_pdf


@pytest.fixture
def indexed(lib: Library, fake_rf: FakeRagflow) -> tuple[Library, str]:
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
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


def test_restore_refuses_future_schema_before_copy(lib: Library, tmp_path: Path) -> None:
    source = Path(maintenance.backup(lib, tmp_path / "bk")["path"])
    with closing(sqlite3.connect(source / "registry.sqlite3")) as db:
        db.execute("INSERT INTO schema_migrations VALUES (999, 'future')")
        db.commit()
    target = tmp_path / "restored"
    with pytest.raises(LibraryError) as exc:
        maintenance.restore(source, target)
    assert exc.value.code == "schema_mismatch" and not target.exists()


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


def _import_with_parse_outcome(lib: Library, fake_rf: FakeRagflow, outcome: str) -> dict[str, Any]:
    fake_rf.parse_outcome = outcome
    return submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)


def test_reindex_retries_a_first_parse_failure_and_sidelines_the_second(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """A first parse failure may be the parser being down (outage victims were sidelined for good
    in an earlier version: review round 2). A second one is the PDF. ``--retry-failed`` overrides."""
    r = _import_with_parse_outcome(lib, fake_rf, "FAILED")
    assert r["index_state"] == "permanent_failure"
    vid = lib.registry.get_job(r["index_job_id"])["payload"]["version_id"]  # type: ignore[index]
    assert lib.registry.index_documents_for_version(vid)[0]["parse_failures"] == 1
    fake_rf.parse_outcome = "COMPLETED"  # the parser is back
    first = maintenance.reindex(lib)
    assert first["requeued"] == 1 and first["skipped_known_failures"] == 0
    fake_rf.parse_outcome = "FAILED"  # ... but it is the PDF after all
    Worker(lib).run_until([r["index_job_id"]], 60, poll_s=0.01)
    assert lib.registry.index_documents_for_version(vid)[0]["parse_failures"] == 2
    fake_rf.parse_outcome = "COMPLETED"
    quiet = maintenance.reindex(lib)  # twice is a verdict: it would eat the staging window
    assert (
        quiet["requeued"] == 0 and quiet["skipped_known_failures"] == 1 and quiet["candidates"] == 0
    )
    out = maintenance.reindex(lib, retry_failed=True)
    assert out["requeued"] == 1
    Worker(lib).run_until([r["index_job_id"]], 60, poll_s=0.01)
    assert service.get_paper(lib, r["paper_id"])["versions"][0]["state"] == "indexed"


def test_reindex_requeues_a_queue_verdict_failure_at_once(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """A stalled or never-started parse says nothing about the document."""
    from tests.unit.test_parse_queue import ago, park, row_of

    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))
    Worker(lib).run_once()
    j = lib.registry.get_job(job["job_id"])
    assert j is not None and j["error_code"] == "parse_queue_stalled"
    out = maintenance.reindex(lib)
    assert out["requeued"] == 1 and out["skipped_known_failures"] == 0
    assert row_of(lib, job)["state"] == "uploaded"


def _meanwhile(monkeypatch: pytest.MonkeyPatch, act: Any) -> None:
    """Run ``act`` right after ``reindex`` has judged the failed job, before it writes."""
    real = maintenance._known_failure

    def judged(*a: Any) -> bool:
        seen = real(*a)
        monkeypatch.setattr(maintenance, "_known_failure", real)
        act()
        return seen

    monkeypatch.setattr(maintenance, "_known_failure", judged)


def test_reindex_does_not_start_a_third_parse_on_a_stale_judgement(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = _import_with_parse_outcome(lib, fake_rf, "FAILED")
    job = r["index_job_id"]

    def second_failure() -> None:  # an agent retries it and the parser fails it again
        service.retry_index(lib, [r["version_id"]])
        Worker(lib).run_until([job], 60, poll_s=0.01)

    _meanwhile(monkeypatch, second_failure)
    out = maintenance.reindex(lib)
    assert out["requeued"] == 0 and out["skipped_known_failures"] == 1
    assert lib.registry.get_job(job)["state"] == "permanent_failure"  # type: ignore[index]
    row = lib.registry.index_documents_for_version(r["version_id"])[0]
    assert (row["state"], row["parse_failures"]) == ("parse_failed", 2)


def test_reindex_leaves_a_parse_a_worker_started_meanwhile(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = _import_with_parse_outcome(lib, fake_rf, "FAILED")
    job = r["index_job_id"]

    def a_worker_parses_it() -> None:
        service.retry_index(lib, [r["version_id"]])
        fake_rf.polls_until_done = 99
        Worker(lib).run_once()  # starts the parse
        with lib.registry.write() as c:
            c.execute("UPDATE jobs SET state='leased' WHERE job_id=?", (job,))

    _meanwhile(monkeypatch, a_worker_parses_it)
    out = maintenance.reindex(lib)
    assert out["requeued"] == 0 and out["already_in_flight"] == 1
    row = lib.registry.index_documents_for_version(r["version_id"])[0]
    assert row["state"] == "parsing" and row["parse_started_at"]  # the worker's clock is intact
    assert lib.registry.get_version(r["version_id"])["state"] == "parsing"  # type: ignore[index]


def test_reindex_leaves_the_version_state_of_in_flight_work_alone(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    r = _import_with_parse_outcome(lib, fake_rf, "FAILED")
    vid = lib.registry.get_job(r["index_job_id"])["payload"]["version_id"]  # type: ignore[index]
    fake_rf.parse_outcome = "COMPLETED"
    assert maintenance.reindex(lib)["requeued"] == 1  # the job is queued now
    lib.registry.set_version_state(vid, VersionState.PARSING)  # a worker has moved it along
    out = maintenance.reindex(lib)
    assert out["already_in_flight"] == 1 and out["requeued"] == 0
    assert lib.registry.get_version(vid)["state"] == "parsing"  # type: ignore[index]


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
