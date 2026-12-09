"""The parse clock runs while a document is being parsed, not while it waits in line.

Found in the 83-paper benchmark ingest: the parser handles one document at a time, so the tail of a
long batch waited more than ``max_parse_seconds`` in state SCHEDULED and six healthy documents were
failed with ``parse_timeout``."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import respx

from agent_native_research_library import service
from agent_native_research_library.ingest import Reschedule, handle_index
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.worker import Worker
from tests.conftest import FakeRagflow, make_pdf
from tests.unit.test_ingest import mock_arxiv


def ago(seconds: int) -> str:
    return (datetime.now(UTC) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%SZ")


def row_of(lib: Library, job: dict[str, Any]) -> dict[str, Any]:
    return lib.registry.index_documents_for_version(job["payload"]["version_id"])[0]


def park(lib: Library, fake_rf: FakeRagflow, status: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fetch one paper and leave its index document in ``parsing`` with the remote at ``status``."""
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    fake_rf.polls_until_done = 10**9  # the fake parser never finishes on its own
    service.fetch_paper(lib, "arxiv:2402.12345")
    w = Worker(lib)
    for _ in range(6):
        w.run_once()
    job = lib.registry.get_job(service.fetch_paper(lib, "arxiv:2402.12345")["index_job_id"])
    assert job is not None
    row = lib.registry.index_documents_for_version(job["payload"]["version_id"])[0]
    assert row["state"] == "parsing"
    fake_rf.docs[row["ragflow_doc_id"]]["status"] = status
    # the polls above already saw the fake parser RUNNING; start every test from "never seen running"
    lib.registry.update_index_document(row["id"], running_since=None)
    return job, row_of(lib, job)


@respx.mock
def test_a_document_waiting_in_line_is_not_timed_out_by_the_wait(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    # waited longer than max_parse_seconds (3600) but the queue limit (5400) is not reached
    lib.registry.update_index_document(row["id"], parse_started_at=ago(4000))
    with pytest.raises(Reschedule):
        handle_index(lib, job)
    assert row_of(lib, job)["state"] == "parsing"


@respx.mock
def test_a_queue_that_makes_no_progress_does_fail(lib: Library, fake_rf: FakeRagflow) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))
    Worker(lib).run_once()
    j = lib.registry.get_job(job["job_id"])
    assert (
        j is not None and j["state"] == "permanent_failure" and j["error_code"] == "parse_timeout"
    )
    assert "started and finished nothing" in j["error"]
    assert row_of(lib, job)["state"] == "parse_failed"


@respx.mock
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


@respx.mock
def test_our_own_timeout_verdicts_do_not_count_as_parser_progress(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """A dead parser used to keep itself alive: each stall verdict wrote ``updated_at``, which
    restarted the clock for every other waiting document (one failure per 5,400 s)."""
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))
    Worker(lib).run_once()
    assert row_of(lib, job)["state"] == "parse_failed"
    assert lib.registry.parse_activity_since() is None  # the verdict is not a parser event


@respx.mock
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
        j is not None and j["state"] == "permanent_failure" and j["error_code"] == "parse_timeout"
    )
    assert "retry --force" in j["error"]


@respx.mock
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
    assert row_of(lib, job)["state"] == "parse_failed"


@respx.mock
def test_running_since_restarts_when_the_document_goes_back_in_line(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], running_since=ago(3000))  # was RUNNING once
    with pytest.raises(Reschedule):
        handle_index(lib, job)  # remote is SCHEDULED again (task re-queued)
    assert row_of(lib, job)["running_since"] is None


@respx.mock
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


@respx.mock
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


@respx.mock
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


@respx.mock
def test_no_parse_activity_before_anything_was_parsed(lib: Library, fake_rf: FakeRagflow) -> None:
    assert lib.registry.parse_activity_since() is None
