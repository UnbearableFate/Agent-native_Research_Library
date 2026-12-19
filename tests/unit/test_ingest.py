from __future__ import annotations

import threading
from pathlib import Path

import pytest

from agent_native_research_library import service, survey_intake
from agent_native_research_library.library import FingerprintMismatch, Library
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.worker import Worker
from tests.conftest import PINNED, FakeRagflow, make_pdf, submit_pdf


def drain(lib: Library, limit: int = 50) -> None:
    w = Worker(lib)
    for _ in range(limit):
        if not w.run_once():
            return


def test_survey_archives_and_indexes_with_a_versioned_url_and_unversioned_identifier(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    r = submit_pdf(lib, "arXiv:2402.12345", project="p", wait=True, timeout=30)
    assert r["state"] == "succeeded" and r["index_state"] == "succeeded"
    assert r["version_state"] == "indexed" and r["integrity"] == "ok"
    assert Path(r["local_path"]).read_bytes() == make_pdf("v2")
    assert fake_rf.upload_calls == 1 and fake_rf.parse_calls == 1
    paper = service.get_paper(lib, "arxiv:2402.12345")
    assert paper["title"] == "A Test Paper" and paper["versions"][0]["version_label"] == "v2"
    assert paper["identifiers"] == {"arxiv": ["2402.12345"]}
    # Archiving the submitted file records no read claim.
    assert [o["action"] for o in paper["observations"]] == ["fetched"]


def test_same_request_ten_times_concurrently_gives_one_job_version_and_document(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    receipts: list[dict] = []

    def go() -> None:
        receipts.append(submit_pdf(lib, "https://arxiv.org/abs/2402.12345"))

    ts = [threading.Thread(target=go) for _ in range(10)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len({r["job_id"] for r in receipts}) == 1
    assert len(receipts) == 10
    drain(lib)
    assert fake_rf.upload_calls == 1
    with lib.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM index_documents").fetchone()[0] == 1


def test_explicit_new_version_retains_both(lib: Library) -> None:
    submit_pdf(lib, "arxiv:2402.12345v1", wait=True, timeout=30)
    submit_pdf(lib, "arxiv:2402.12345v2", wait=True, timeout=30)
    p = service.get_paper(lib, "arxiv:2402.12345")
    assert sorted(v["version_label"] for v in p["versions"]) == ["v1", "v2"]
    assert all(v["state"] == "indexed" for v in p["versions"])
    assert len({v["digest"] for v in p["versions"]}) == 2


def test_same_version_different_bytes_is_flagged_not_overwritten(lib: Library) -> None:
    submit_pdf(lib, "arxiv:2402.12345v2", wait=True, timeout=30)

    r = submit_pdf(lib, "arxiv:2402.12345v2", data=make_pdf("CHANGED"), wait=True, timeout=30)
    assert r["integrity"] == "byte_conflict"
    p = service.get_paper(lib, "arxiv:2402.12345")
    assert len(p["versions"]) == 2
    assert {v["integrity"] for v in p["versions"]} == {"ok", "byte_conflict"}
    assert (lib.archive.pdf_path(p["versions"][0]["digest"])).read_bytes() == make_pdf("v2")


def test_parse_failure_preserves_pdf_and_retry_converges(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    fake_rf.parse_outcome = "FAILED"
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    assert r["index_state"] == "permanent_failure" and "boom" in r["index_error"]
    p = service.get_paper(lib, "arxiv:2402.12345")
    assert p["versions"][0]["state"] == "parse_failed"
    assert Path(p["versions"][0]["path"]).is_file()  # original is never lost
    # operator fixes the cause and retries
    fake_rf.parse_outcome = "COMPLETED"
    service.retry_job(lib, r["index_job_id"])
    drain(lib)
    p = service.get_paper(lib, "arxiv:2402.12345")
    assert p["versions"][0]["state"] == "indexed"
    assert fake_rf.upload_calls == 1  # the remote document was reused, not re-uploaded


def test_status_names_the_failed_index_and_retry_index_requeues_it(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    fake_rf.parse_outcome = "FAILED"
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    vid, job = r["version_id"], r["index_job_id"]
    # the import job's receipt still says "queued": its version as it is now says what happened
    shown = service.status(lib, r["job_id"])
    assert shown["result"]["index_state"] == "queued" and shown["next_run"] is None
    failed = shown["version"]["index_job"]
    assert (failed["job_id"], failed["job_state"]) == (job, "permanent_failure")
    assert (failed["error_code"], failed["strikes"]) == ("parse_failed", 1)
    assert failed["next_action"] == f'retry_index(["{vid}"]) requeues it'
    assert service.status(lib, job)["version"]["index_job"] == failed

    out = service.retry_index(lib, [vid, "no-such-version", vid])
    assert (out["requeued"], out["skipped"]) == (1, {"unknown_version": 1})
    assert out["items"][0] == {"version_id": vid, "job_id": job, "outcome": "requeued"}
    assert service.status(lib, job)["next_run"] is not None  # queued: it runs by itself
    assert service.retry_index(lib, [vid])["skipped"] == {"in_progress": 1}

    drain(lib)  # fails again: twice is a verdict about the document
    assert service.retry_index(lib, [vid])["skipped"] == {"known_failure": 1}
    assert "known_failures=true" in service.status(lib, vid)["index_job"]["next_action"]
    fake_rf.parse_outcome = "COMPLETED"  # the operator fixed the cause
    assert service.retry_index(lib, [vid], known_failures=True)["requeued"] == 1
    drain(lib)
    shown = service.status(lib, vid)
    assert shown["state"] == "indexed" and "next_action" not in shown["index_job"]
    assert service.retry_index(lib, [vid])["skipped"] == {"indexed": 1}

    item = {"item_id": "m", "source_kind": "paper", "title": "Only metadata"}
    item |= {
        "source_url": "https://arxiv.org/abs/2403.00001v1",
        "identifiers": ["arxiv:2403.00001"],
    }
    receipt = survey_intake.submit_survey(lib, "meta", "p", [item | {"version_label": "v1"}])
    drain(lib)
    bare = lib.registry.get_job(receipt["items"][0]["job_id"])["result"]["version_id"]  # type: ignore[index]
    assert service.retry_index(lib, [bare])["skipped"] == {"not_applicable": 1}
    assert "index_job" not in service.status(lib, bare)


def test_retry_index_decides_on_the_job_as_it_is_when_it_writes(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two agents share a version: what the slower one saw is stale by the time it writes."""
    fake_rf.parse_outcome = "FAILED"
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    vid, job = r["version_id"], r["index_job_id"]
    real = service.index_facts

    def stale(meanwhile):  # the snapshot is taken, then the other agent and the worker act
        def facts(*a):  # type: ignore[no-untyped-def]
            seen = real(*a)
            monkeypatch.setattr(service, "index_facts", real)
            meanwhile()
            return seen

        monkeypatch.setattr(service, "index_facts", facts)

    def second_failure() -> None:
        service.retry_index(lib, [vid])
        drain(lib)

    stale(second_failure)
    assert service.retry_index(lib, [vid])["skipped"] == {"known_failure": 1}  # no third parse
    failed = lib.registry.get_job(job)
    assert failed is not None and failed["state"] == "permanent_failure"
    row = lib.registry.index_documents_for_version(vid)[0]
    assert (row["state"], row["parse_failures"]) == ("parse_failed", 2)

    def a_worker_parses_it() -> None:
        service.retry_index(lib, [vid], known_failures=True)
        fake_rf.polls_until_done = 99
        w = Worker(lib)
        w.run_once()  # starts the parse
        with lib.registry.write() as c:
            c.execute("UPDATE jobs SET state='leased' WHERE job_id=?", (job,))

    stale(a_worker_parses_it)
    out = service.retry_index(lib, [vid], known_failures=True)
    assert out["skipped"] == {"not_retryable": 1}
    row = lib.registry.index_documents_for_version(vid)[0]
    assert row["state"] == "parsing" and row["parse_started_at"]  # the worker's parse is intact


def test_a_lost_index_is_not_reported_as_indexed(lib: Library, fake_rf: FakeRagflow) -> None:
    from agent_native_research_library import maintenance

    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    vid = r["version_id"]
    assert service.index_facts(lib, [vid])[vid]["stage"] == "indexed"
    fake_rf.datasets.clear()
    fake_rf.docs.clear()
    maintenance.reindex(lib, limit=0)  # RAGFlow lost the dataset; nothing is requeued yet
    assert service.get_paper(lib, r["paper_id"])["versions"][0]["state"] == "indexed"  # stale
    assert service.index_facts(lib, [vid])[vid]["stage"] == "not_queued"
    assert "reindex" in service.status(lib, vid)["index_job"]["next_action"]
    assert service.retry_index(lib, [vid])["skipped"] == {"not_queued": 1}


def test_a_lost_index_does_not_turn_two_failures_into_a_first(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    from agent_native_research_library import maintenance

    fake_rf.parse_outcome = "FAILED"
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    vid = r["version_id"]
    service.retry_index(lib, [vid])
    drain(lib)
    assert service.status(lib, vid)["index_job"]["strikes"] == 2
    fake_rf.datasets.clear()
    fake_rf.docs.clear()
    out = maintenance.reindex(lib, limit=0)  # the strikes went with the lost documents
    assert out["dataset_lost"] and out["skipped_known_failures"] == 1
    shown = service.status(lib, vid)["index_job"]
    assert (shown["stage"], shown["strikes"]) == ("failed", 0) and "known_failures" in shown[
        "next_action"
    ]
    assert service.retry_index(lib, [vid])["skipped"] == {"known_failure": 1}
    assert maintenance.reindex(lib)["requeued"] == 0
    assert service.retry_index(lib, [vid], known_failures=True)["requeued"] == 1


def test_a_retry_never_uploads_other_bytes_under_the_version(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    fake_rf.parse_outcome = "FAILED"
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    vid = r["version_id"]
    row = lib.registry.index_documents_for_version(vid)[0]
    lib.registry.update_index_document(row["id"], ragflow_doc_id=None)
    fake_rf.docs.clear()  # RAGFlow lost the document: the retry has to upload again
    version = lib.registry.get_version(vid)
    assert version is not None and fake_rf.upload_calls == 1
    f = lib.archive.pdf_path(version["digest"])
    f.chmod(0o644)
    f.write_bytes(make_pdf("Another paper altogether."))
    assert service.retry_index(lib, [vid])["requeued"] == 1
    drain(lib)
    shown = service.status(lib, vid)["index_job"]
    assert (shown["stage"], shown["error_code"]) == ("failed", "artifact_corrupt")
    assert fake_rf.upload_calls == 1 and "known_failures" in shown["next_action"]
    f.unlink()
    service.retry_index(lib, [vid], known_failures=True)
    drain(lib)
    assert service.status(lib, vid)["index_job"]["error_code"] == "artifact_missing"
    assert fake_rf.upload_calls == 1


def test_empty_parse_is_a_failure_not_an_index(lib: Library, fake_rf: FakeRagflow) -> None:
    fake_rf.parse_outcome = "EMPTY"
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    assert r["index_state"] == "permanent_failure"
    assert service.get_paper(lib, "arxiv:2402.12345")["versions"][0]["state"] == "parse_failed"


def test_ambiguous_upload_failure_does_not_duplicate_remote_document(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    fake_rf.crash_after_upload = True  # server stores the file, client sees a transport error
    r = submit_pdf(lib, "arxiv:2402.12345")
    w = Worker(lib)
    w.run_once()  # survey import
    w.run_once()  # native text (local, before the index job)
    w.run_once()  # index: upload ambiguous -> retry_wait
    job = lib.registry.get_job(r["job_id"])
    idx = lib.registry.get_job(job["result"]["index_job_id"])
    assert idx["state"] == "retry_wait" and len(fake_rf.docs) == 1
    with lib.registry.write() as c:  # fast-forward the backoff
        c.execute("UPDATE jobs SET next_run='2000-01-01T00:00:00Z' WHERE state='retry_wait'")
    drain(lib)
    assert len(fake_rf.docs) == 1  # reconciled by deterministic name, never uploaded twice
    assert service.get_paper(lib, "arxiv:2402.12345")["versions"][0]["state"] == "indexed"


def test_worker_killed_mid_index_resumes_without_duplicate(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    submit_pdf(lib, "arxiv:2402.12345")
    w1 = Worker(lib, owner="w1", types=["survey_import", "index"])
    w1.run_once()  # import done, index queued (native text is another lane here)
    real_start = fake_rf.start_parse

    def die(ds: str, doc: str) -> None:
        raise KeyboardInterrupt  # simulates SIGINT/kill between upload and parse start

    fake_rf.start_parse = die  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        w1.run_once()
    assert fake_rf.upload_calls == 1
    fake_rf.start_parse = real_start  # type: ignore[method-assign]
    # the dead worker's lease expires; a new worker picks the job up
    with lib.registry.write() as c:
        c.execute("UPDATE jobs SET lease_expires='2000-01-01T00:00:00Z' WHERE state='leased'")
    drain(lib)
    assert fake_rf.upload_calls == 1 and len(fake_rf.docs) == 1
    assert service.get_paper(lib, "arxiv:2402.12345")["versions"][0]["state"] == "indexed"


def test_embedding_fingerprint_mismatch_stops_indexing(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    bad = {**PINNED, "revision": "deadbeef"}
    monkeypatch.setattr(
        Library, "embedding_health", lambda self, **kw: {"status": "ok", "fingerprint": bad}
    )
    with pytest.raises(FingerprintMismatch):
        lib.ensure_dataset(lib.cfg.ragflow.primary_dataset)
    # a rebuilt-but-compatible model with changed dtype is also a different vector space
    monkeypatch.setattr(
        Library,
        "embedding_health",
        lambda self, **kw: {"status": "ok", "fingerprint": {**PINNED, "dtype": "float32"}},
    )
    with pytest.raises(FingerprintMismatch):
        lib.ensure_dataset(lib.cfg.ragflow.primary_dataset)


def test_transient_ragflow_errors_retry_then_succeed(lib: Library, fake_rf: FakeRagflow) -> None:
    fake_rf.fail_next = [RagflowError("HTTP 503", status=503, retryable=True)]
    r = submit_pdf(lib, "arxiv:2402.12345")
    w = Worker(lib, types=["survey_import", "index"])
    w.run_once()
    w.run_once()
    idx = lib.registry.get_job(lib.registry.get_job(r["job_id"])["result"]["index_job_id"])
    assert idx["state"] == "retry_wait" and idx["error_code"] == "ragflow_error"
    with lib.registry.write() as c:
        c.execute("UPDATE jobs SET next_run='2000-01-01T00:00:00Z' WHERE state='retry_wait'")
    drain(lib)
    assert service.get_paper(lib, "arxiv:2402.12345")["versions"][0]["state"] == "indexed"


# -- security at the service boundary ------------------------------------------------------


def test_repeat_import_preserves_each_task_once(lib: Library, tmp_path: Path) -> None:
    path = tmp_path / "inbox" / "a.pdf"
    path.parent.mkdir()
    path.write_bytes(make_pdf("a"))
    result = service.import_pdf(lib, str(path), project="p", task_id="one")
    with lib.registry.write() as c:
        c.execute("UPDATE observations SET event_id=?", (f"fetched:import:{result['digest']}:p",))
    for task in ("one", "two", "two"):
        result = service.import_pdf(lib, str(path), project="p", task_id=task)
    rows = lib.registry.observations_for(result["paper_id"])
    assert sorted(row["task_id"] for row in rows) == ["one", "two"]


def test_import_is_confined_to_approved_directories(lib: Library, tmp_path: Path) -> None:
    ok = tmp_path / "inbox"
    ok.mkdir()
    (ok / "a.pdf").write_bytes(make_pdf("a"))
    secret = tmp_path / "secret.pdf"
    secret.write_bytes(make_pdf("s"))
    (ok / "link.pdf").symlink_to(secret)
    lib.cfg.library.import_dirs = [ok]
    r = service.import_pdf(lib, str(ok / "a.pdf"), project="p")
    assert r["integrity"] == "ok" and Path(r["local_path"]).is_file()
    for bad in (str(secret), str(ok / ".." / "secret.pdf"), str(ok / "link.pdf"), "/etc/passwd"):
        with pytest.raises(Exception) as ei:
            service.import_pdf(lib, bad)
        assert getattr(ei.value, "code", "") in ("path_not_allowed", "not_pdf")
    (ok / "fake.pdf").write_bytes(b"<html>not a pdf</html>")
    with pytest.raises(Exception) as ei:
        service.import_pdf(lib, str(ok / "fake.pdf"))
    assert getattr(ei.value, "code", "") == "not_pdf"
