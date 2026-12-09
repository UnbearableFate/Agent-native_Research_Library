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
from agent_native_research_library.library import Library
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
    assert "no document" in j["error"]
    assert row_of(lib, job)["state"] == "parse_failed"


@respx.mock
def test_other_documents_finishing_keeps_a_long_wait_alive(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))
    with lib.registry.write() as c:  # another document of the same dataset just finished parsing
        c.execute(
            "INSERT INTO index_documents (version_id,dataset_name,fingerprint_id,doc_filename,"
            "state,attempt,updated_at) VALUES (?,?,?,?,?,?,?)",
            (
                row["version_id"],
                row["dataset_name"],
                "other-fp",
                "other.pdf",
                "indexed",
                0,
                ago(30),
            ),
        )
    assert lib.registry.parse_activity_since(row["dataset_name"]) is not None
    with pytest.raises(Reschedule):
        handle_index(lib, job)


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
    assert lib.registry.parse_activity_since("papers-none") is None
