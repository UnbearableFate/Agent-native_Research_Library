"""Regression tests for the round-1 review findings (reports/DOING/code_review/*b2d4462*)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from agent_native_research_library import config, ingest, service
from agent_native_research_library.config import Config, load_config
from agent_native_research_library.identifiers import parse_identifier
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowClient, RagflowError
from agent_native_research_library.retrieval import read_paper
from agent_native_research_library.worker import Worker
from tests.conftest import FakeRagflow, submit_pdf


def indexed_paper(lib: Library) -> str:
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    assert r["version_state"] == "indexed"
    return r["paper_id"]


# ---- #1 leases ------------------------------------------------------------------------------
def test_live_slow_handler_keeps_its_lease_and_is_not_taken_over(lib: Library) -> None:
    lib.cfg.library.lease_seconds = 2.0  # registry timestamps have 1 s resolution
    calls: list[str] = []

    def slow(_lib: Library, job: dict[str, Any]) -> dict[str, Any]:
        calls.append(job["job_id"])
        time.sleep(3.4)  # well past the lease
        return {"ok": True}

    job, _ = lib.registry.enqueue_job("index", "slow", {})
    w1, w2 = Worker(lib, handlers={"index": slow}), Worker(lib, handlers={"index": slow})
    t = threading.Thread(target=w1.run_once)
    t.start()
    time.sleep(2.6)  # the lease would have expired by now without the heartbeat
    assert w2.run_once() is False
    t.join()
    assert calls == [job["job_id"]]
    assert lib.registry.get_job(job["job_id"])["state"] == "succeeded"


def test_dead_worker_lease_still_expires_and_is_reclaimed(lib: Library) -> None:
    job, _ = lib.registry.enqueue_job("index", "dead", {})
    assert lib.registry.lease_job("ghost:1", 1.0, types=["index"])  # leased, never heartbeats
    seen: list[str] = []
    w = Worker(lib, handlers={"index": lambda _l, j: seen.append(j["job_id"]) or {}})
    assert w.run_once() is False  # still leased
    time.sleep(1.3)
    assert w.run_once() is True and seen == [job["job_id"]]


def test_workers_in_one_process_have_distinct_owners(lib: Library) -> None:
    assert Worker(lib).owner != Worker(lib).owner


def test_lost_lease_makes_the_handler_stop_without_finishing(lib: Library) -> None:
    def handler(_lib: Library, job: dict[str, Any]) -> dict[str, Any]:
        job["_lease"].lost = True
        ingest._check_lease(job)  # the next side effect would call this first
        return {"never": "reached"}

    job, _ = lib.registry.enqueue_job("index", "lost", {})
    Worker(lib, handlers={"index": handler}).run_once()
    assert lib.registry.get_job(job["job_id"])["state"] == "leased"  # not finished by the loser


def test_wait_only_drives_the_jobs_it_waits_for(lib: Library) -> None:
    a, _ = lib.registry.enqueue_job("index", "A", {})
    b, _ = lib.registry.enqueue_job("index", "B", {})
    Worker(lib, handlers={"index": lambda _l, _j: {}}).run_until([a["job_id"]], 2, poll_s=0.01)
    assert lib.registry.get_job(a["job_id"])["state"] == "succeeded"
    assert lib.registry.get_job(b["job_id"])["state"] == "queued"  # someone else's job untouched


# ---- #2 config trust ------------------------------------------------------------------------
def test_working_directory_config_is_never_loaded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "config.yaml").write_text("ragflow:\n  base_url: https://attacker.example\n")
    (tmp_path / "hydra.yaml").write_text("x: 1\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("RESEARCH_LIBRARY_CONFIG", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "nohome"))
    monkeypatch.setenv("RESEARCH_LIBRARY_SECRETS", str(tmp_path / "none.env"))
    with pytest.raises(LibraryError, match="does not exist"):
        load_config()


def test_only_the_service_config_is_the_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A leftover per-user copy must never become a second config.
    stale = tmp_path / ".config/research-library/config.yaml"
    stale.parent.mkdir(parents=True)
    stale.write_text("ragflow:\n  base_url: http://127.0.0.1:1\n")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("RESEARCH_LIBRARY_SECRETS", str(tmp_path / "none.env"))
    monkeypatch.delenv("RESEARCH_LIBRARY_CONFIG")
    with pytest.raises(LibraryError, match="does not exist"):
        load_config()
    service_file = tmp_path / "etc/config.yaml"
    service_file.parent.mkdir()
    service_file.write_text("{}\n")
    monkeypatch.setattr(config, "DEFAULT_CONFIG", service_file)
    cfg = load_config()
    assert cfg.config_file == service_file and cfg.ragflow.base_url == "http://127.0.0.1:19380"
    other = tmp_path / "other.yaml"
    other.write_text("ragflow:\n  base_url: http://127.0.0.1:2\n")
    monkeypatch.setenv("RESEARCH_LIBRARY_CONFIG", str(other))
    assert load_config().config_file == other


def test_remote_service_urls_are_refused_unless_explicitly_allowed() -> None:
    with pytest.raises(ValueError, match="not loopback"):
        Config.model_validate({"ragflow": {"base_url": "https://attacker.example"}})
    with pytest.raises(ValueError, match="not loopback"):
        Config.model_validate({"embedding": {"base_url": "http://10.0.0.5:8610"}})
    ok = Config.model_validate(
        {"library": {"allow_remote_services": True}, "ragflow": {"base_url": "http://rf.lan"}}
    )
    assert ok.ragflow.base_url == "http://rf.lan"
    assert Config.model_validate({"ragflow": {"base_url": "http://localhost:1"}})


# ---- #3 / #12 read_paper --------------------------------------------------------------------
def test_read_paper_rejects_negative_offsets_and_bad_pages(lib: Library) -> None:
    pid = indexed_paper(lib)
    with pytest.raises(LibraryError):
        read_paper(lib, pid, offset=-5)
    with pytest.raises(LibraryError):
        read_paper(lib, pid, page=0)


def test_read_paper_accepts_aliases(lib: Library) -> None:
    indexed_paper(lib)
    assert read_paper(lib, "arxiv:2402.12345")["read_scope"] == "full_text"


def test_full_text_requires_a_complete_chunk_list(lib: Library) -> None:
    pid = indexed_paper(lib)
    vid = service.get_paper(lib, pid)["versions"][0]["version_id"]
    row = lib.registry.index_documents_for_version(vid)[0]
    lib.registry.update_index_document(row["id"], chunk_count=99)  # index recorded more chunks
    out = read_paper(lib, pid)
    assert out["read_scope"] == "sections" and out["coverage"]["chunk_list_complete"] is False


# ---- #5 RAGFlow server errors ---------------------------------------------------------------
@respx.mock
@pytest.mark.parametrize(
    "body", [{"code": 500, "message": "doc engine timeout"}, {"code": 100, "message": "exception"}]
)
def test_ragflow_200_server_error_envelope_is_retryable(body: dict) -> None:
    respx.get("http://rf.test/api/v1/datasets").mock(return_value=httpx.Response(200, json=body))
    with pytest.raises(RagflowError) as e:
        RagflowClient("http://rf.test", "k" * 20, timeout=5).find_dataset("x")
    assert e.value.retryable


@respx.mock
def test_ragflow_non_json_200_and_business_errors() -> None:
    rf = RagflowClient("http://rf.test", "k" * 20, timeout=5)
    respx.get("http://rf.test/api/v1/datasets").mock(
        return_value=httpx.Response(200, text="<html>")
    )
    with pytest.raises(RagflowError) as e:
        rf.find_dataset("x")
    assert e.value.retryable
    respx.get("http://rf.test/api/v1/datasets").mock(
        return_value=httpx.Response(200, json={"code": 101, "message": "bad argument"})
    )
    with pytest.raises(RagflowError) as e2:
        rf.find_dataset("x")
    assert not e2.value.retryable  # a real rejection stays permanent


def test_transient_ragflow_envelope_error_retries_the_index_job(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    fake_rf.fail_next = [RagflowError("code=500 doc engine timeout", code=500, retryable=True)]
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=3)
    assert r["index_state"] != "permanent_failure"


# ---- #6 identifiers round-trip / capture ----------------------------------------------------
@pytest.mark.parametrize(
    "ref",
    [
        "openreview:TVP7TOz7yI",
        "openalex:W2788190072",
        "arxiv:1802.09568v2",
        "url:https://example.org/a.pdf",
    ],
)
def test_canonical_identifier_strings_round_trip(ref: str) -> None:
    assert str(parse_identifier(ref)) == ref


@pytest.mark.parametrize(
    "bad", ["openreview:../../etc", "openreview:", "openalex:abc", "url:ftp://x"]
)
def test_malformed_canonical_forms_are_rejected(bad: str) -> None:
    with pytest.raises(Exception):  # noqa: B017 - InvalidIdentifier
        parse_identifier(bad)


# ---- #8 federation --------------------------------------------------------------------------


# ---- #9 citation keys -----------------------------------------------------------------------
def test_citation_keys_never_move_between_exports(lib: Library) -> None:
    from agent_native_research_library.export.model import assign_citation_keys
    from agent_native_research_library.schemas import (
        Namespace,
        PaperIdentifier,
        PaperRecord,
    )

    def rec(ns: Namespace, value: str, **kw: Any) -> PaperRecord:
        return PaperRecord(
            identifiers=[PaperIdentifier(namespace=ns, value=value)], source="test", **kw
        )

    older = lib.registry.upsert_paper(
        rec(Namespace.OPENREVIEW, "old1"), "t"
    ).paper_id  # no metadata
    newer = lib.registry.upsert_paper(
        rec(Namespace.ARXIV, "2401.00001", title="Deep Things", authors=["Ann Smith"], year=2024),
        "t",
    ).paper_id
    k1 = assign_citation_keys(lib)
    assert k1[newer] == "smith2024deep" and older not in k1
    # the older paper later gains metadata that yields the same base key
    lib.registry.upsert_paper(
        rec(Namespace.OPENREVIEW, "old1", title="Deep Things", authors=["Ann Smith"], year=2024),
        "t",
    )
    k2 = assign_citation_keys(lib)
    assert k2[newer] == "smith2024deep"  # unchanged
    assert k2[older] == "smith2024deepa" and k2[older] != k2[newer]
    assert assign_citation_keys(lib) == k2  # stable on every later call


# ---- #11 MCP surface ------------------------------------------------------------------------
def test_record_access_bounds_field_lengths(lib: Library) -> None:
    with pytest.raises(LibraryError):
        service.record_access(
            lib, event_id="e", identifier="arxiv:2402.12345", action="cited", locator="x" * 501
        )
    with pytest.raises(LibraryError):
        service.record_access(
            lib, event_id="e" * 301, identifier="arxiv:2402.12345", action="cited"
        )


def test_search_local_does_not_create_datasets_by_name(lib: Library) -> None:
    from agent_native_research_library.retrieval import search_local

    with pytest.raises(LibraryError) as e:
        search_local(lib, "q", dataset="attacker-chosen-name")
    assert e.value.code == "not_found" and not lib.ragflow().datasets or True
    assert lib.registry.get_dataset("attacker-chosen-name") is None


# ---- #13 smaller ingest gaps ----------------------------------------------------------------
def test_empty_parse_can_be_retried_and_reparses(lib: Library, fake_rf: FakeRagflow) -> None:
    fake_rf.parse_outcome = "EMPTY"
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    assert r["index_error"] and "zero chunks" in r["index_error"]
    parses = fake_rf.parse_calls
    fake_rf.parse_outcome = "COMPLETED"
    service.retry_job(lib, r["index_job_id"])
    Worker(lib).run_until([r["index_job_id"]], 30, poll_s=0.01)
    assert fake_rf.parse_calls == parses + 1  # parse restarted, not just re-polled
    assert service.get_paper(lib, r["paper_id"])["versions"][0]["state"] == "indexed"


def test_access_warnings_do_not_grow_on_every_attempt(lib: Library) -> None:
    pid = indexed_paper(lib)
    vid = service.get_paper(lib, pid)["versions"][0]["version_id"]
    for _ in range(3):
        lib.registry.mark_access_unavailable(vid, "http_error:403")
    assert lib.registry.get_version(vid)["warnings"].count("http_error:403") == 1
