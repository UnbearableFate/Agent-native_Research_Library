from __future__ import annotations

import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, nullcontext
from copy import copy
from functools import partial
from importlib import resources
from pathlib import Path

import pytest

from agent_native_research_library.acquisition import ledger
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.registry import Registry, copy_registry, filesystem_type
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
        assert c.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 18


def test_failed_migration_rolls_back(reg: Registry, tmp_path: Path, monkeypatch) -> None:
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    for path in resources.files("agent_native_research_library").joinpath("migrations").iterdir():
        if path.name.endswith(".sql"):
            (migrations / path.name).write_text(path.read_text())
    (migrations / "0999_broken.sql").write_text("CREATE TABLE partial(x); INVALID SQL;")
    monkeypatch.setattr(resources, "files", lambda package: tmp_path)
    with pytest.raises(sqlite3.OperationalError, match="syntax error"):
        Registry(reg.path, upgrade=nullcontext)
    with reg.read() as c:
        assert not c.execute("SELECT 1 FROM sqlite_master WHERE name='partial'").fetchone()
        assert not c.execute("SELECT 1 FROM schema_migrations WHERE version=999").fetchone()


def schema(path: Path) -> tuple[list[int], set[str]]:
    with closing(sqlite3.connect(path)) as c:
        versions = [r[0] for r in c.execute("SELECT version FROM schema_migrations ORDER BY 1")]
        return versions, {r[0] for r in c.execute("SELECT name FROM sqlite_master")}


def test_opening_an_older_registry_changes_nothing(tmp_path: Path, older_release) -> None:
    """Not even one that only lacks the last migration: an experimental build that is pointed at a
    library in use must not change it."""
    path, copy = tmp_path / "r.sqlite3", tmp_path / "before.sqlite3"
    with older_release(17):
        old = Registry(path, "DELETE")
        old.record_observation("kept", action="read")
    before = schema(path)
    for _ in range(2):
        with pytest.raises(LibraryError, match=r"\(18\).*upgrade-registry") as exc:
            Registry(path, "WAL")
        assert exc.value.code == "migration_required" and schema(path) == before
        with closing(sqlite3.connect(path)) as c:
            assert c.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
    old.record_observation("still written by the release in use", action="read")

    def kept(db: sqlite3.Connection) -> nullcontext[None]:
        copy_registry(db, copy)
        return nullcontext()

    upgraded = Registry(path, "WAL", upgrade=kept)
    assert schema(copy) == before and "withdrawals" not in before[1]
    assert schema(path)[0] == [*before[0], 18] and "withdrawals" in schema(path)[1]
    for db in (path, copy):
        with closing(sqlite3.connect(db)) as c:
            assert c.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 2
    assert copy.stat().st_mode & 0o777 == 0o600
    with pytest.raises(LibraryError, match="schema changed"):
        old.record_observation("late", action="read")
    Registry(path).record_observation("new", action="read")
    assert upgraded.library_id() == old.library_id()


@pytest.mark.parametrize("journal", ["wal", "delete"])
@pytest.mark.parametrize("holding", ["CREATE TABLE inventory(x)", ledger.SCHEMA])
def test_no_other_database_becomes_a_registry(tmp_path: Path, holding: str, journal: str) -> None:
    """One that ``library.registry_path`` names by mistake, such as the ledger of the tasks."""
    path = tmp_path / "other.sqlite3"
    with closing(sqlite3.connect(path)) as c:
        c.execute(f"PRAGMA journal_mode={journal}")
        c.executescript(holding)
    path.chmod(0o640)
    before = path.read_bytes()
    for use in (Registry, partial(Registry, upgrade=nullcontext)):
        with pytest.raises(LibraryError, match=r"other\.sqlite3 is a database of something") as exc:
            use(path)
        assert exc.value.code == "not_a_registry"
        assert path.read_bytes() == before and path.stat().st_mode & 0o777 == 0o640


def test_an_upgrade_that_breaks_a_reference_is_undone(
    tmp_path: Path, older_release, monkeypatch
) -> None:
    path = tmp_path / "r.sqlite3"
    with older_release(17):
        Registry(path)
    with sqlite3.connect(path) as c:  # as a migration with a mistake would leave it
        c.execute(
            "INSERT INTO identifiers(paper_id,namespace,value,provenance,created_at) "
            "VALUES('nobody','doi','10.1/x','test','')"
        )
    before = schema(path)
    with pytest.raises(LibraryError, match="Broken reference in identifiers"):
        Registry(path, upgrade=nullcontext)
    assert schema(path) == before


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


def test_kept_connections_serve_one_read_at_a_time_and_show_new_commits(reg: Registry) -> None:
    def seen(c: sqlite3.Connection) -> int:
        return int(c.execute("SELECT COUNT(*) FROM papers").fetchone()[0])

    with reg.keep():
        with reg.read() as first, reg.read() as second:
            assert first is not second
            first.execute("BEGIN")
            assert seen(first) == 0
            reg.upsert_paper(rec((Namespace.ARXIV, "2401.00001")), "test")
            assert (seen(first), seen(second)) == (0, 1)
        with reg.read() as again, reg.keep(), reg.read() as other:
            assert {again, other} == {first, second}
            assert seen(again) == seen(other) == 1  # the snapshot ended with its read
            unread = again.execute("SELECT version FROM schema_migrations")
            unread.fetchone()
        with reg.read() as c, reg.read() as d:
            assert again not in (c, d)  # it would still show the time of the unread query
        with ThreadPoolExecutor(1) as pool:

            def elsewhere() -> bool:
                with reg.read() as c:
                    return c in (first, second)

            assert not pool.submit(elsewhere).result()
    for c in (first, second):
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            c.execute("SELECT 1")


def test_a_read_that_outlasts_the_keep_closes_its_connection(reg: Registry) -> None:
    with ExitStack() as late:
        with reg.keep():
            c = late.enter_context(reg.read())
        assert c.execute("SELECT 1").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError, match="closed"):
        c.execute("SELECT 1")


def test_a_kept_connection_is_not_used_after_the_file_was_replaced(
    reg: Registry, tmp_path: Path
) -> None:
    older = tmp_path / "older.sqlite3"
    reg.backup_to(older)
    reg.upsert_paper(rec((Namespace.ARXIV, "2401.00001")), "test")
    with reg.keep():
        assert reg.resolve_paper("arxiv", "2401.00001")
        for tail in ("-wal", "-shm"):
            Path(f"{reg.path}{tail}").unlink(missing_ok=True)
        older.replace(reg.path)
        assert reg.resolve_paper("arxiv", "2401.00001") is None


def test_a_registry_that_acts_for_another_user_never_borrows_a_connection(reg: Registry) -> None:
    def uid(registry: Registry, owner: int | None = None) -> int:
        with registry.read(owner) as c:
            return int(c.execute("SELECT anrl_uid()").fetchone()[0])

    other = copy(reg)
    other.actor_uid = reg.actor_uid + 1
    for outer, inner in ((reg, other), (other, reg)):
        with outer.keep():
            assert (uid(outer), uid(inner)) == (outer.actor_uid, inner.actor_uid)
            with inner.keep():
                assert (uid(outer), uid(inner)) == (outer.actor_uid, inner.actor_uid)
            assert uid(outer) == outer.actor_uid
    with reg.keep():
        assert (uid(reg, other.actor_uid), uid(reg)) == (other.actor_uid, reg.actor_uid)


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


def test_a_failed_transaction_reports_its_own_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """SQLite ends the transaction itself on a full disk and never starts one behind a lock:
    a rollback that then fails would hide why."""
    path = tmp_path / "r.sqlite3"
    reg = Registry(path)
    with (
        pytest.raises(sqlite3.OperationalError, match="database or disk is full"),
        reg.write() as c,
    ):
        c.execute(f"PRAGMA max_page_count={c.execute('PRAGMA page_count').fetchone()[0]}")
        c.execute(
            "INSERT INTO library_meta(key,value,updated_at) VALUES('big',?,'')", ("x" * 10**6,)
        )
    monkeypatch.setattr("agent_native_research_library.registry.BUSY_TIMEOUT_MS", 100)
    with reg.write(), pytest.raises(sqlite3.OperationalError, match="locked"):
        Registry(path)
