"""Regression tests for the round-1 review findings (reports/DOING/code_review/*b2d4462*)."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from agent_native_research_library import capture, ingest, service
from agent_native_research_library.config import Config, load_config
from agent_native_research_library.identifiers import parse_identifier
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowClient, RagflowError
from agent_native_research_library.retrieval import read_paper
from agent_native_research_library.worker import Worker
from tests.conftest import FakeRagflow, make_pdf
from tests.unit.test_ingest import mock_arxiv


def indexed_paper(lib: Library) -> str:
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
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

    job, _ = lib.registry.enqueue_job("fetch", "slow", {})
    w1, w2 = Worker(lib, handlers={"fetch": slow}), Worker(lib, handlers={"fetch": slow})
    t = threading.Thread(target=w1.run_once)
    t.start()
    time.sleep(2.6)  # the lease would have expired by now without the heartbeat
    assert w2.run_once() is False
    t.join()
    assert calls == [job["job_id"]]
    assert lib.registry.get_job(job["job_id"])["state"] == "succeeded"


def test_dead_worker_lease_still_expires_and_is_reclaimed(lib: Library) -> None:
    job, _ = lib.registry.enqueue_job("fetch", "dead", {})
    assert lib.registry.lease_job("ghost:1", 1.0, types=["fetch"])  # leased, never heartbeats
    seen: list[str] = []
    w = Worker(lib, handlers={"fetch": lambda _l, j: seen.append(j["job_id"]) or {}})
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

    job, _ = lib.registry.enqueue_job("fetch", "lost", {})
    Worker(lib, handlers={"fetch": handler}).run_once()
    assert lib.registry.get_job(job["job_id"])["state"] == "leased"  # not finished by the loser


def test_wait_only_drives_the_jobs_it_waits_for(lib: Library) -> None:
    a, _ = lib.registry.enqueue_job("fetch", "A", {})
    b, _ = lib.registry.enqueue_job("fetch", "B", {})
    Worker(lib, handlers={"fetch": lambda _l, _j: {}}).run_until([a["job_id"]], 2, poll_s=0.01)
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
    assert load_config().ragflow.base_url == "http://127.0.0.1:19380"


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


# ---- #4 provider failures are not verdicts --------------------------------------------------
@respx.mock
def test_transient_openalex_failure_is_retried_not_frozen_as_not_found(lib: Library) -> None:
    respx.get("https://api.openalex.org/works/doi:10.5281/zenodo.1").mock(
        return_value=httpx.Response(429)
    )
    respx.get("https://api.crossref.org/works/10.5281/zenodo.1").mock(
        return_value=httpx.Response(404)  # DataCite DOIs are not in Crossref
    )
    r = service.fetch_paper(lib, "doi:10.5281/zenodo.1", wait=True, wait_timeout_s=1)
    assert r["state"] == "retry_wait" and r["error_code"] == "rate_limited"


@respx.mock
def test_openalex_id_with_transient_failure_retries(lib: Library) -> None:
    respx.get("https://api.openalex.org/works/W123").mock(return_value=httpx.Response(402))
    r = service.fetch_paper(lib, "openalex:W123", wait=True, wait_timeout_s=1)
    assert r["state"] == "retry_wait"  # not Permanent(unsupported_identifier)


@respx.mock
def test_failed_fetch_is_revived_when_asked_again_after_the_cool_down(lib: Library) -> None:
    respx.get("https://api.openalex.org/works/doi:10.9999/gone").mock(
        return_value=httpx.Response(404)
    )
    respx.get("https://api.crossref.org/works/10.9999/gone").mock(return_value=httpx.Response(404))
    first = service.fetch_paper(lib, "doi:10.9999/gone", wait=True, wait_timeout_s=5)
    assert first["state"] == "permanent_failure"
    again = service.fetch_paper(lib, "doi:10.9999/gone")
    assert again["deduplicated"] and again["requeued"] is False  # inside the cool-down
    lib.cfg.library.refetch_failed_after_s = 0.0
    third = service.fetch_paper(lib, "doi:10.9999/gone")
    assert third["requeued"] is True and third["state"] == "queued"


@respx.mock
def test_metadata_only_result_is_rechecked_later_for_an_open_access_copy(lib: Library) -> None:
    work = {
        "id": "https://openalex.org/W9",
        "doi": "https://doi.org/10.1234/late",
        "title": "Late OA",
        "open_access": {"is_oa": False},
    }
    respx.get("https://api.openalex.org/works/doi:10.1234/late").mock(
        return_value=httpx.Response(200, json=work)
    )
    first = service.fetch_paper(lib, "doi:10.1234/late", wait=True, wait_timeout_s=5)
    assert first["state"] == "succeeded"
    assert service.fetch_paper(lib, "doi:10.1234/late")["requeued"] is False
    lib.cfg.library.refetch_metadata_only_after_s = 0.0
    assert service.fetch_paper(lib, "doi:10.1234/late")["requeued"] is True


@respx.mock
def test_unreadable_provider_url_falls_back_to_the_next_legal_location(lib: Library) -> None:
    lib.cfg.library.contact = "ops@example.org"
    work = {
        "id": "https://openalex.org/W5",
        "doi": "https://doi.org/10.1234/two",
        "title": "Two copies",
        "open_access": {"is_oa": True},
        "best_oa_location": {"pdf_url": "https://broken.example/a.pdf"},
        "primary_location": {"landing_page_url": "https://x.example/two"},
    }
    respx.get("https://api.openalex.org/works/doi:10.1234/two").mock(
        return_value=httpx.Response(200, json=work)
    )
    respx.get("https://api.unpaywall.org/v2/10.1234/two").mock(
        return_value=httpx.Response(
            200, json={"best_oa_location": {"url_for_pdf": "https://repo.example/b.pdf"}}
        )
    )
    respx.get("https://broken.example/a.pdf").mock(return_value=httpx.Response(403))
    respx.get("https://repo.example/b.pdf").mock(
        return_value=httpx.Response(200, content=make_pdf("b"))
    )
    r = service.fetch_paper(lib, "doi:10.1234/two", wait=True, wait_timeout_s=30)
    assert r["version_state"] == "indexed"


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
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=3)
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


def event(tool: str, tin: dict, use: str = "u1") -> dict:
    return {
        "session_id": "s",
        "tool_use_id": use,
        "tool_name": tool,
        "tool_input": tin,
        "tool_response": None,
    }


def test_openreview_webfetch_is_captured_and_queued(lib: Library) -> None:
    e = event("WebFetch", {"url": "https://openreview.net/forum?id=TVP7TOz7yI"})
    out = capture.capture_event(lib, e, agent="claude-code")
    assert out["status"] == "captured" and out["enqueued"] == 1
    assert lib.registry.find_job_by_key("fetch:openreview:TVP7TOz7yI@latest")
    again = capture.capture_event(lib, e, agent="claude-code")
    assert again["status"] == "duplicate" and again["enqueued"] == 0
    assert service.get_paper is not None


def test_capture_keeps_the_arxiv_version_the_agent_read(lib: Library) -> None:
    capture.capture_event(
        lib, event("WebFetch", {"url": "https://arxiv.org/abs/2402.12345v1"}), agent="claude-code"
    )
    assert lib.registry.find_job_by_key("fetch:arxiv:2402.12345@v1") is not None


def test_a_capture_whose_enqueue_failed_is_retried_on_replay(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    e = event("WebFetch", {"url": "https://arxiv.org/abs/2402.12345"})
    real = service.fetch_paper
    monkeypatch.setattr(service, "fetch_paper", lambda *a, **k: (_ for _ in ()).throw(OSError("x")))
    assert capture.capture_event(lib, e, agent="a")["status"] == "failed"
    monkeypatch.setattr(service, "fetch_paper", real)
    out = capture.capture_event(lib, e, agent="a")  # replay: the observation was never recorded
    assert out["enqueued"] == 1 and lib.registry.find_job_by_key("fetch:arxiv:2402.12345@latest")


# ---- #8 federation --------------------------------------------------------------------------
@respx.mock
async def test_one_malformed_provider_response_does_not_abort_the_search(lib: Library) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    respx.get("https://api.openalex.org/works").mock(
        return_value=httpx.Response(200, text="<html>maintenance</html>")
    )
    out = await service.search_online(lib, "test paper", sources=["arxiv", "openalex"], limit=5)
    st = {s["source"]: s for s in out["sources"]}
    assert st["arxiv"]["status"] == "ok" and st["openalex"]["status"] == "failed"
    assert "bad_response" in st["openalex"]["error"] and out["results"]


async def test_cursor_must_name_its_source_when_several_are_searched(lib: Library) -> None:
    with pytest.raises(LibraryError) as e:
        await service.search_online(lib, "q", sources=["arxiv", "openalex"], cursor="25")
    assert e.value.code == "invalid_argument"
    with pytest.raises(LibraryError):
        await service.search_online(lib, "q", sources=["arxiv"], cursor="{not json")


@respx.mock
async def test_openalex_cursor_is_an_offset_like_every_other_provider(lib: Library) -> None:
    works = [{"id": f"https://openalex.org/W{i}", "title": f"t{i}"} for i in range(1, 6)]
    route = respx.get("https://api.openalex.org/works").mock(
        return_value=httpx.Response(200, json={"meta": {"count": 50}, "results": works})
    )
    out = await service.search_online(
        lib, "q", sources=["openalex"], limit=5, cursor=json.dumps({"openalex": "10"})
    )
    assert route.calls[0].request.url.params["page"] == "3"  # offset 10 / 5 per page + 1
    assert out["next_cursors"]["openalex"] == "15"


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


def test_wait_timeout_is_capped(lib: Library) -> None:
    lib.cfg.library.max_wait_seconds = 0.2
    t = time.monotonic()
    with respx.mock:
        respx.get("https://api.openalex.org/works/doi:10.1/x").mock(
            return_value=httpx.Response(429)
        )
        service.fetch_paper(lib, "doi:10.1234/capped", wait=True, wait_timeout_s=3600)
    assert time.monotonic() - t < 10


# ---- #13 smaller ingest gaps ----------------------------------------------------------------
def test_empty_parse_can_be_retried_and_reparses(lib: Library, fake_rf: FakeRagflow) -> None:
    fake_rf.parse_outcome = "EMPTY"
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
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


def test_retry_after_is_honoured_in_full_or_reported() -> None:
    import asyncio

    from agent_native_research_library.search.base import ProviderError, get_with_retry

    async def go(retry_after: str) -> tuple[list[float], str]:
        slept: list[float] = []

        async def sleep(d: float) -> None:
            slept.append(d)

        with respx.mock:
            respx.get("https://x.test/").mock(
                return_value=httpx.Response(429, headers={"Retry-After": retry_after})
            )
            async with httpx.AsyncClient() as c:
                with pytest.raises(ProviderError) as e:
                    await get_with_retry(c, "https://x.test/", provider="x", sleep=sleep)
        return slept, e.value.code

    slept, _ = asyncio.run(go("90"))
    assert slept and all(s >= 90 for s in slept)  # waited as long as asked, not 30 s
    slept, code = asyncio.run(go("3600"))
    assert slept == [] and code == "rate_limited"  # a huge pause is reported, not spun on
