from __future__ import annotations

import sqlite3
import threading
import time
from importlib import resources
from pathlib import Path

import pytest

from agent_native_research_library.errors import LibraryError
from agent_native_research_library.registry import Registry, filesystem_type
from agent_native_research_library.schemas import (
    JobState,
    Namespace,
    PaperIdentifier,
    PaperRecord,
)


def rec(*idents: tuple[Namespace, str], title: str | None = "T") -> PaperRecord:
    return PaperRecord(
        identifiers=[PaperIdentifier(namespace=n, value=v) for n, v in idents],
        title=title,
        authors=["A"],
        source="test",
    )


@pytest.fixture
def reg(tmp_path: Path) -> Registry:
    return Registry(tmp_path / "r.sqlite3", journal_mode="WAL")


def test_migrations_idempotent(tmp_path: Path) -> None:
    p = tmp_path / "r.sqlite3"
    Registry(p)
    r = Registry(p)
    with r.read() as c:
        assert c.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 17


def test_failed_migration_rolls_back(reg: Registry, tmp_path: Path, monkeypatch) -> None:
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    for path in resources.files("agent_native_research_library").joinpath("migrations").iterdir():
        if path.name.endswith(".sql"):
            (migrations / path.name).write_text(path.read_text())
    (migrations / "0999_broken.sql").write_text("CREATE TABLE partial(x); INVALID SQL;")
    monkeypatch.setattr(resources, "files", lambda package: tmp_path)
    with pytest.raises(sqlite3.OperationalError, match="syntax error"):
        Registry(reg.path)
    with reg.read() as c:
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='partial'").fetchone()
        assert not c.execute("SELECT 1 FROM schema_migrations WHERE version=999").fetchone()


def test_unknown_migration_fences_existing_and_new_writers(reg: Registry) -> None:
    with reg.write() as c:
        c.execute("INSERT INTO schema_migrations VALUES (999, 'future')")
    with pytest.raises(LibraryError) as exc:
        Registry(reg.path)
    assert exc.value.code == "schema_mismatch"
    with pytest.raises(LibraryError) as exc:
        reg.record_observation("late", action="read")
    assert exc.value.code == "schema_mismatch"
    with reg.read() as c:
        assert not c.execute("SELECT 1 FROM observations").fetchone()


def test_event_retry_after_paper_resolution(reg: Registry) -> None:
    key = "arxiv:2402.12345"
    assert reg.record_observation("e", action="discovered", identifier=key)
    reg.upsert_paper(rec((Namespace.ARXIV, "2402.12345")), "test")
    assert not reg.record_observation("e", action="discovered", identifier=key)
    for change in (
        {"action": "cited"},
        {"identifier": "arxiv:2402.12346"},
        {"read_scope": "sections"},
    ):
        with pytest.raises(LibraryError) as exc:
            reg.record_observation("e", **{"action": "discovered", "identifier": key, **change})
        assert exc.value.code == "idempotency_conflict"


def test_upsert_dedupes_on_strong_id(reg: Registry) -> None:
    a = reg.upsert_paper(rec((Namespace.ARXIV, "2402.12345")), "t")
    b = reg.upsert_paper(rec((Namespace.ARXIV, "2402.12345"), (Namespace.DOI, "10.1/x")), "t")
    assert a.created and not b.created and a.paper_id == b.paper_id
    # alias learned from the second record
    assert reg.resolve_paper("doi", "10.1/x") == a.paper_id


def test_identity_conflict_is_quarantined_not_merged(reg: Registry) -> None:
    p1 = reg.upsert_paper(rec((Namespace.ARXIV, "2402.00001")), "t").paper_id
    p2 = reg.upsert_paper(rec((Namespace.ARXIV, "2402.00002")), "t").paper_id
    out = reg.upsert_paper(
        rec((Namespace.ARXIV, "2402.00001"), (Namespace.ARXIV, "2402.00002")), "t"
    )
    assert out.paper_id == p1 and out.conflicts == [("arxiv", "2402.00002")]
    assert reg.resolve_paper("arxiv", "2402.00002") == p2
    with reg.read() as c:
        assert c.execute("SELECT COUNT(*) FROM identity_conflicts").fetchone()[0] == 1


def test_title_alone_never_merges(reg: Registry) -> None:
    a = reg.upsert_paper(rec((Namespace.ARXIV, "2402.00001"), title="Same Title"), "t")
    b = reg.upsert_paper(rec((Namespace.ARXIV, "2402.00002"), title="Same Title"), "t")
    assert a.paper_id != b.paper_id


def test_known_metadata_is_not_overwritten(reg: Registry) -> None:
    a = reg.upsert_paper(rec((Namespace.ARXIV, "2402.00001"), title="Original"), "t")
    reg.upsert_paper(rec((Namespace.ARXIV, "2402.00001"), title="Changed"), "t")
    assert reg.get_paper(a.paper_id)["title"] == "Original"


def test_concurrent_enqueue_same_key_creates_one_job(reg: Registry) -> None:
    results: list[bool] = []
    ids: set[str] = set()

    def go() -> None:
        job, created = reg.enqueue_job("index", "index:arxiv:2402.12345", {"x": 1})
        results.append(created)
        ids.add(job["job_id"])

    ts = [threading.Thread(target=go) for _ in range(10)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count(True) == 1 and len(ids) == 1


def test_lease_expiry_and_stale_worker(reg: Registry) -> None:
    reg.enqueue_job("index", "k", {})
    j = reg.lease_job("w1", lease_s=0.0)  # lease expires immediately
    assert j and j["attempts"] == 1
    time.sleep(1.1)  # timestamps have 1 s resolution
    j2 = reg.lease_job("w2", lease_s=60)
    assert j2 and j2["job_id"] == j["job_id"] and j2["attempts"] == 2
    # the stale worker cannot complete the job any more
    assert reg.finish_job(j["job_id"], "w1", JobState.SUCCEEDED) is False
    assert reg.finish_job(j["job_id"], "w2", JobState.SUCCEEDED, result={"ok": 1}) is True
    assert reg.get_job(j["job_id"])["result"] == {"ok": 1}
    assert reg.lease_job("w3", 60) is None


def test_retry_wait_respects_next_run(reg: Registry) -> None:
    reg.enqueue_job("index", "k", {})
    j = reg.lease_job("w", 60)
    reg.finish_job(j["job_id"], "w", JobState.RETRY_WAIT, delay_s=3600, error_code="x")
    assert reg.lease_job("w", 60) is None


def test_requeue_only_permanent_failures(reg: Registry) -> None:
    j, _ = reg.enqueue_job("index", "k", {})
    leased = reg.lease_job("w", 60)
    reg.finish_job(leased["job_id"], "w", JobState.PERMANENT_FAILURE, error_code="bad")
    assert reg.requeue_job(j["job_id"]) is True
    assert reg.requeue_job(j["job_id"]) is False


def test_artifact_conflict_keeps_both(reg: Registry) -> None:
    pid = reg.upsert_paper(rec((Namespace.ARXIV, "2402.00001")), "t").paper_id
    v1 = reg.ensure_pending_version(pid, "arxiv", "v1", "u", {})
    assert reg.ensure_pending_version(pid, "arxiv", "v1", "u", {}) == v1  # idempotent
    kw = {
        "path": "/x",
        "size": 1,
        "final_url": "u",
        "retrieved_at": "t",
        "warnings": [],
        "license_": None,
    }
    vid, integ = reg.attach_artifact(v1, digest="a" * 64, **kw)
    assert (vid, integ) == (v1, "ok")
    # same bytes again: reused
    p2 = reg.ensure_pending_version(pid, "arxiv", "v1", "u", {})
    assert reg.attach_artifact(p2, digest="a" * 64, **kw) == (v1, "ok")
    # different bytes under the same source version: new flagged row, old untouched
    p3 = reg.ensure_pending_version(pid, "arxiv", "v1", "u", {})
    vid3, integ3 = reg.attach_artifact(p3, digest="b" * 64, **kw)
    assert integ3 == "byte_conflict" and vid3 != v1
    assert reg.get_version(v1)["digest"] == "a" * 64
    # an explicit new source version is a separate row
    v2 = reg.ensure_pending_version(pid, "arxiv", "v2", "u", {})
    assert v2 not in (v1, vid3)


def test_observation_dedup_and_no_read_implied(reg: Registry) -> None:
    assert reg.record_observation("e1", action="fetched") is True
    assert reg.record_observation("e1", action="fetched") is False
    assert reg.record_observation("e2", action="read", read_scope="sections") is True


def test_index_document_unique_per_version_dataset_fingerprint(reg: Registry) -> None:
    pid = reg.upsert_paper(rec((Namespace.ARXIV, "2402.00001")), "t").paper_id
    v = reg.ensure_pending_version(pid, "arxiv", "v1", "u", {})
    reg.put_dataset("ds", "rid", "fp1", {"a": 1})
    a = reg.ensure_index_document(v, "ds", "fp1", "f.pdf")
    b = reg.ensure_index_document(v, "ds", "fp1", "f.pdf")
    assert a["id"] == b["id"]
    reg.put_dataset("ds2", "rid2", "fp2", {"a": 2})
    c = reg.ensure_index_document(v, "ds2", "fp2", "f.pdf")
    assert c["id"] != a["id"]


def test_filesystem_type_detects_something(tmp_path: Path) -> None:
    assert filesystem_type(tmp_path) != ""


def test_backup_is_consistent(reg: Registry, tmp_path: Path) -> None:
    reg.upsert_paper(rec((Namespace.ARXIV, "2402.00001")), "t")
    reg.backup_to(tmp_path / "b" / "copy.sqlite3")
    r2 = Registry(tmp_path / "b" / "copy.sqlite3")
    assert r2.counts()["papers"] == 1


def test_opening_a_new_registry_waits_for_a_concurrent_first_open(tmp_path: Path) -> None:
    """Two agents starting together on a fresh home: the loser used to fail at once with
    'database is locked' while the winner was switching the file to WAL."""
    import threading
    import time

    p = tmp_path / "r.sqlite3"
    holder = sqlite3.connect(p, isolation_level=None, check_same_thread=False)
    holder.execute("PRAGMA journal_mode=DELETE")
    holder.execute("BEGIN IMMEDIATE")  # the winner's migration transaction (a reserved lock)

    def release() -> None:
        time.sleep(0.6)
        holder.execute("COMMIT")

    t = threading.Thread(target=release)
    t.start()
    t0 = time.monotonic()
    Registry(p, journal_mode="WAL")  # must wait, not raise
    t.join()
    assert time.monotonic() - t0 >= 0.4
    with Registry(p, journal_mode="WAL").read() as c:
        assert c.execute("PRAGMA journal_mode").fetchone()[0] == "wal"


def test_index_window_admits_polls_and_local_jobs(reg: Registry) -> None:
    first, _ = reg.enqueue_job("index", "idx-a", {})
    second, _ = reg.enqueue_job("index", "idx-b", {})
    assert reg.lease_job("worker", 30, index_window=1, job_ids=[first["job_id"]])
    assert reg.lease_job("other", 30, index_window=1) is None
    local, _ = reg.enqueue_job("native_extract", "local", {})
    assert reg.lease_job("other", 30, index_window=1)["job_id"] == local["job_id"]
    reg.finish_job(first["job_id"], "worker", JobState.RETRY_WAIT)
    assert reg.lease_job("other", 30, index_window=1)["job_id"] == first["job_id"]
    reg.finish_job(first["job_id"], "other", JobState.SUCCEEDED)
    assert reg.lease_job("worker", 30, index_window=1)["job_id"] == second["job_id"]
