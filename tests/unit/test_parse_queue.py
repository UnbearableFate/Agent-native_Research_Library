"""The parse clock runs while a document is being parsed, not while it waits in line.

Found in the 83-paper benchmark ingest: the parser handles one document at a time, so the tail of a
long batch waited more than ``max_parse_seconds`` in state SCHEDULED and six healthy documents were
failed with ``parse_timeout``."""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from agent_native_research_library import service
from agent_native_research_library.ingest import Reschedule, handle_index
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.worker import Worker
from tests.conftest import FakeRagflow, submit_pdf


def ago(seconds: int) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def row_of(lib: Library, job: dict[str, Any]) -> dict[str, Any]:
    return lib.registry.index_documents_for_version(job["payload"]["version_id"])[0]


def park(lib: Library, fake_rf: FakeRagflow, status: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Import one PDF and leave its index document in ``parsing`` with the remote at ``status``."""
    fake_rf.polls_until_done = 10**9  # the fake parser never finishes on its own
    receipt = submit_pdf(lib, "arxiv:2402.12345")
    w = Worker(lib)
    for _ in range(6):
        w.run_once()
    imported = lib.registry.get_job(receipt["job_id"])
    assert imported is not None and imported["state"] == "succeeded"
    job = lib.registry.get_job(imported["result"]["index_job_id"])
    assert job is not None
    row = lib.registry.index_documents_for_version(job["payload"]["version_id"])[0]
    assert row["state"] == "parsing"
    fake_rf.docs[row["ragflow_doc_id"]]["status"] = status
    # the polls above already saw the fake parser RUNNING; start every test from "never seen running"
    lib.registry.update_index_document(row["id"], running_since=None)
    return job, row_of(lib, job)


def test_a_document_waiting_in_line_is_not_timed_out_by_the_wait(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    # waited longer than max_parse_seconds (3600) but the queue limit (5400) is not reached
    lib.registry.update_index_document(row["id"], parse_started_at=ago(4000))
    with pytest.raises(Reschedule):
        handle_index(lib, job)
    assert row_of(lib, job)["state"] == "parsing"


def test_a_queue_that_makes_no_progress_does_fail(lib: Library, fake_rf: FakeRagflow) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))
    Worker(lib).run_once()
    j = lib.registry.get_job(job["job_id"])
    assert (
        j is not None
        and j["state"] == "permanent_failure"
        and j["error_code"] == "parse_queue_stalled"
    )
    assert "started and finished nothing" in j["error"]
    after = row_of(lib, job)
    # a verdict about the queue, not the document: back to "uploaded", and no strike against it
    assert after["state"] == "uploaded" and after["parse_failures"] == 0


def test_other_documents_finishing_keeps_a_long_wait_alive(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))
    # the parser reported another document finished a moment ago (a parser event)
    lib.registry.put_dataset("other-dataset", "rid-other", "fp", {})
    with lib.registry.write() as c:
        c.execute(
            "INSERT INTO index_documents (version_id,dataset_name,fingerprint_id,doc_filename,"
            "state,attempt,updated_at,parse_finished_at) VALUES (?,?,?,?,?,?,?,?)",
            (row["version_id"], "other-dataset", "fp", "o.pdf", "indexed", 0, ago(30), ago(30)),
        )
    assert lib.registry.parse_activity_since() is not None  # any dataset counts: one shared parser
    with pytest.raises(Reschedule):
        handle_index(lib, job)


def test_our_own_timeout_verdicts_do_not_count_as_parser_progress(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """A dead parser used to keep itself alive: each stall verdict wrote ``updated_at``, which
    restarted the clock for every other waiting document (one failure per 5,400 s)."""
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))
    Worker(lib).run_once()
    assert row_of(lib, job)["state"] == "uploaded"
    assert lib.registry.parse_activity_since() is None  # the verdict is not a parser event


def test_a_lost_task_fails_at_the_absolute_bound_even_in_a_busy_queue(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(
        row["id"], parse_started_at=ago(lib.cfg.ragflow.max_queue_wait_seconds + 60)
    )
    lib.registry.put_dataset("other-dataset", "rid-other", "fp", {})
    with lib.registry.write() as c:  # other documents keep finishing: the queue is busy
        c.execute(
            "INSERT INTO index_documents (version_id,dataset_name,fingerprint_id,doc_filename,"
            "state,attempt,updated_at,parse_finished_at) VALUES (?,?,?,?,?,?,?,?)",
            (row["version_id"], "other-dataset", "fp", "o.pdf", "indexed", 0, ago(5), ago(5)),
        )
    Worker(lib).run_once()
    j = lib.registry.get_job(job["job_id"])
    assert (
        j is not None
        and j["state"] == "permanent_failure"
        and j["error_code"] == "parse_never_started"
    )
    assert "only if it still waits there" in j["error"]


@pytest.mark.parametrize("status, started", [("UNSTART", 1), ("SCHEDULED", 0)])
def test_a_retry_comes_before_deleting_what_never_started(
    lib: Library, fake_rf: FakeRagflow, status: str, started: int
) -> None:
    """The deadline is a verdict of the clock: the parser may still take the document. A retry
    starts the parse only when RAGFlow does not hold it any more."""
    job, row = park(lib, fake_rf, status)
    vid, waited = row["version_id"], lib.cfg.ragflow.max_queue_wait_seconds + 60
    lib.registry.update_index_document(row["id"], parse_started_at=ago(waited))
    Worker(lib).run_once()
    shown = service.status(lib, vid)["index_job"]
    assert (shown["stage"], shown["error_code"]) == ("failed", "parse_never_started")
    assert shown["next_action"].startswith(f'retry_index(["{vid}"])')
    assert "starts the parse if RAGFlow has dropped it" in shown["next_action"]
    assert "still shows the document as waiting, an operator deletes it" in shown["next_action"]
    uploads, parses = fake_rf.upload_calls, fake_rf.parse_calls
    assert service.retry_index(lib, [vid])["requeued"] == 1
    Worker(lib).run_once()
    assert (fake_rf.upload_calls, fake_rf.parse_calls) == (uploads, parses + started)
    assert row_of(lib, job)["state"] == "parsing"


def test_a_retry_takes_what_was_finished_since(lib: Library, fake_rf: FakeRagflow) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    waited = lib.cfg.ragflow.max_queue_wait_seconds + 60
    lib.registry.update_index_document(row["id"], parse_started_at=ago(waited))
    Worker(lib).run_once()
    remote = fake_rf.docs[row["ragflow_doc_id"]]
    remote["status"], fake_rf.polls_until_done = "RUNNING", 1
    fake_rf.get_document(remote["dataset"], row["ragflow_doc_id"])  # it is taken after all
    calls = fake_rf.upload_calls, fake_rf.parse_calls
    service.retry_index(lib, [row["version_id"]])
    for _ in range(2):
        Worker(lib).run_once()
    assert row_of(lib, job)["state"] == "indexed"
    assert (fake_rf.upload_calls, fake_rf.parse_calls) == calls


def test_a_busy_parser_elsewhere_keeps_a_waiting_document_alive(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """Another dataset (or another library home) is using the shared parser right now."""
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))
    fake_rf.docs["someone-elses"] = {"name": "x.pdf", "dataset": "other", "status": "RUNNING",
                                     "polls": 0, "chunks": []}  # fmt: skip
    with pytest.raises(Reschedule):
        handle_index(lib, job)
    assert row_of(lib, job)["state"] == "parsing"
    del fake_rf.docs["someone-elses"]
    Worker(lib).run_once()  # nothing is running anywhere any more: now it is a dead queue
    assert row_of(lib, job)["state"] == "uploaded"
    j = lib.registry.get_job(job["job_id"])
    assert j is not None and j["error_code"] == "parse_queue_stalled"


def test_a_task_hand_over_in_a_busy_parser_does_not_look_idle(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """RAGFlow runs one task at a time: between two tasks nothing is RUNNING. A sample taken in
    that gap must not fail a waiting document; a task that finished seconds ago proves the parser
    is alive (found in review round 2: the old snapshot check failed it)."""
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))
    fake_rf.parser_activity = time.time() - 3  # someone else's task finished 3 s ago, none RUNNING
    with pytest.raises(Reschedule):
        handle_index(lib, job)
    assert row_of(lib, job)["state"] == "parsing"
    fake_rf.parser_activity = (
        time.time() - 6000
    )  # ... but not if that was longer ago than the limit
    Worker(lib).run_once()
    assert row_of(lib, job)["state"] == "uploaded"


def test_an_unreachable_ragflow_is_not_evidence_of_an_idle_parser(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))

    def down(*_a: Any, **_k: Any) -> float | None:
        raise RagflowError("connection refused", retryable=True)

    monkeypatch.setattr(fake_rf, "latest_parser_activity", down)
    with pytest.raises(Reschedule):
        handle_index(lib, job)  # cannot tell: keep waiting, do not fail on a guess
    assert row_of(lib, job)["state"] == "parsing"


def test_a_hung_task_we_already_timed_out_does_not_keep_the_queue_alive(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """A task executor that died mid-task leaves its document RUNNING. Once this library timed that
    document out, RAGFlow still listing it RUNNING must not count as the parser working."""
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))
    hung = "hung-doc"
    fake_rf.docs[hung] = {"name": "h.pdf", "dataset": "d", "status": "RUNNING", "polls": 0,
                          "chunks": []}  # fmt: skip
    with pytest.raises(Reschedule):
        handle_index(lib, job)  # still RUNNING and not known to be hung: busy
    lib.registry.put_dataset("other-dataset", "rid-other", "fp", {})
    with lib.registry.write() as c:
        c.execute(
            "INSERT INTO index_documents (version_id,dataset_name,fingerprint_id,doc_filename,"
            "state,attempt,updated_at,ragflow_doc_id,error) VALUES (?,?,?,?,?,?,?,?,?)",
            (row["version_id"], "other-dataset", "fp", "h.pdf", "parse_failed", 0, ago(9),
             hung, "parse exceeded 3600s"),
        )  # fmt: skip
    assert lib.registry.timed_out_remote_ids() == {hung}
    Worker(lib).run_once()  # the only RUNNING task is the one we gave up on: a dead parser
    j = lib.registry.get_job(job["job_id"])
    assert j is not None and j["error_code"] == "parse_queue_stalled"


def test_running_since_restarts_when_the_document_goes_back_in_line(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], running_since=ago(3000))  # was RUNNING once
    with pytest.raises(Reschedule):
        handle_index(lib, job)  # remote is SCHEDULED again (task re-queued)
    assert row_of(lib, job)["running_since"] is None


def test_retry_force_unsticks_a_waiting_index_job(lib: Library, fake_rf: FakeRagflow) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    with pytest.raises(Reschedule):
        handle_index(lib, job)
    Worker(lib).run_once()  # leaves the job in retry_wait
    j = lib.registry.get_job(job["job_id"])
    assert j is not None and j["state"] == "retry_wait"
    with pytest.raises(LibraryError) as e:
        service.retry_job(lib, job["job_id"])
    assert "--force" in e.value.message
    service.retry_job(lib, job["job_id"], force=True)
    j = lib.registry.get_job(job["job_id"])
    assert j is not None and j["state"] == "queued"
    after = row_of(lib, job)
    assert after["state"] == "uploaded" and after["parse_started_at"] is None


def test_retry_force_stays_in_its_dataset_and_a_refusal_resets_nothing(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.put_dataset("other-ds", "rid2", "fp", {})
    with lib.registry.write() as c:  # another dataset's in-flight parse of the same version
        c.execute(
            "INSERT INTO index_documents (version_id,dataset_name,fingerprint_id,doc_filename,"
            "state,attempt,updated_at) VALUES (?,?,?,?,?,?,?)",
            (row["version_id"], "other-ds", "fp", "o.pdf", "parsing", 0, ago(5)),
        )
    Worker(lib).run_once()  # leaves the job waiting (retry_wait)
    service.retry_job(lib, job["job_id"], force=True)
    docs = {
        d["dataset_name"]: d for d in lib.registry.index_documents_for_version(row["version_id"])
    }
    assert docs[row["dataset_name"]]["state"] == "uploaded"
    assert docs["other-ds"]["state"] == "parsing"  # not this job's dataset: untouched
    # the job is queued now. A second --force is refused, and must not reset anything on its way out
    lib.registry.update_index_document(docs[row["dataset_name"]]["id"], state="parsing")
    with pytest.raises(LibraryError):
        service.retry_job(lib, job["job_id"], force=True)
    assert row_of(lib, job)["state"] == "parsing"


def test_the_parse_clock_starts_when_the_parser_takes_the_document(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    job, row = park(lib, fake_rf, "RUNNING")
    assert row["running_since"] is None
    lib.registry.update_index_document(row["id"], parse_started_at=ago(5000))  # submitted long ago
    with pytest.raises(Reschedule):
        handle_index(lib, job)
    after = row_of(lib, job)
    assert after["running_since"] is not None and after["state"] == "parsing"


def test_a_document_that_runs_too_long_fails_and_retry_resets_the_clock(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    job, row = park(lib, fake_rf, "RUNNING")
    lib.registry.update_index_document(row["id"], running_since=ago(4000))
    Worker(lib).run_once()
    j = lib.registry.get_job(job["job_id"])
    assert j is not None and j["error_code"] == "parse_timeout"
    assert row_of(lib, job)["state"] == "parse_failed"
    service.retry_job(lib, job["job_id"])
    after = row_of(lib, job)
    assert after["state"] == "uploaded" and after["running_since"] is None
    assert after["parse_started_at"] is None
    assert after["parse_failures"] == 1  # a parse that ran too long counts as a failure


def test_no_parse_activity_before_anything_was_parsed(lib: Library, fake_rf: FakeRagflow) -> None:
    assert lib.registry.parse_activity_since() is None


def test_retry_never_touches_a_job_a_worker_holds(lib: Library, fake_rf: FakeRagflow) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    with lib.registry.write() as c:
        c.execute("UPDATE jobs SET state='leased' WHERE job_id=?", (job["job_id"],))
    with pytest.raises(LibraryError) as e:
        service.retry_job(lib, job["job_id"], force=True)
    assert e.value.code == "not_retryable" and "worker holds" in e.value.message
    assert row_of(lib, job)["state"] == "parsing"  # nothing was reset under the worker's feet


@pytest.mark.parametrize("outcome", ["COMPLETED", "FAILED", "EMPTY"])
def test_every_finished_parse_is_a_parser_event(
    lib: Library, fake_rf: FakeRagflow, outcome: str
) -> None:
    """Completion and failure are the main evidence that the parser is alive (stall detection)."""
    fake_rf.parse_outcome = outcome
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    assert r["index_job_id"]
    assert lib.registry.parse_activity_since() is not None
    job = lib.registry.get_job(r["index_job_id"])
    assert job is not None
    row = row_of(lib, job)
    assert row["parse_finished_at"] is not None
    assert row["parse_failures"] == (0 if outcome == "COMPLETED" else 1)
