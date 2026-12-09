"""The real ``RagflowClient`` against mocked HTTP: the parser-activity signal and the retrieval
payload were only ever tested through the fake's own copy of the logic (review rounds 2 and 3)."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import respx

from agent_native_research_library.ragflow import RagflowClient, RagflowError

BASE = "http://rf.test"


@pytest.fixture
def api() -> Iterator[tuple[respx.MockRouter, RagflowClient]]:
    with respx.mock(base_url=BASE) as m:
        yield m, RagflowClient(BASE, "k", client=httpx.Client(base_url=BASE))


def docs(*items: tuple[str, int]) -> httpx.Response:
    body = {"code": 0, "data": {"docs": [{"id": i, "update_time": t} for i, t in items]}}
    return httpx.Response(200, json=body)


def datasets(*ids: str) -> httpx.Response:
    return httpx.Response(200, json={"code": 0, "data": [{"id": i, "name": i} for i in ids]})


def serve(m: respx.MockRouter, per_dataset: dict[str, dict[str, httpx.Response]]) -> None:
    m.get("/api/v1/datasets").mock(return_value=datasets(*per_dataset))
    for ds, by_run in per_dataset.items():
        for run in ("RUNNING", "COMPLETED", "FAILED"):
            m.get(f"/api/v1/datasets/{ds}/documents", params={"run": run}).mock(
                return_value=by_run.get(run, docs())
            )


def test_latest_activity_is_the_newest_finished_document_in_any_dataset(
    api: tuple[respx.MockRouter, RagflowClient],
) -> None:
    m, rf = api
    serve(
        m,
        {
            "d1": {"COMPLETED": docs(("a", 1_700_000_000_000))},
            "d2": {"FAILED": docs(("b", 1_700_000_500_000)), "COMPLETED": docs(("c", 1_000))},
        },
    )
    assert rf.latest_parser_activity() == 1_700_000_500.0


def test_a_running_document_means_now_unless_it_is_a_known_hung_one(
    api: tuple[respx.MockRouter, RagflowClient],
) -> None:
    m, rf = api
    serve(m, {"d1": {"RUNNING": docs(("hung", 5_000)), "COMPLETED": docs(("a", 9_000))}})
    assert abs((rf.latest_parser_activity() or 0) - time.time()) < 5
    # judged by its own update_time instead: the hung task does not keep the parser "alive"
    assert rf.latest_parser_activity(frozenset({"hung"}), max_age_s=0) == 9.0


def test_no_parsed_document_anywhere_is_no_activity(
    api: tuple[respx.MockRouter, RagflowClient],
) -> None:
    m, rf = api
    serve(m, {"d1": {}})
    assert rf.latest_parser_activity() is None


def test_a_no_match_answer_is_not_an_error_but_other_errors_are(
    api: tuple[respx.MockRouter, RagflowClient],
) -> None:
    m, rf = api
    m.get("/api/v1/datasets").mock(return_value=datasets("d1"))
    miss = httpx.Response(200, json={"code": 102, "message": "You don't own the document."})
    for run in ("RUNNING", "COMPLETED", "FAILED"):
        m.get("/api/v1/datasets/d1/documents", params={"run": run}).mock(return_value=miss)
    assert rf.latest_parser_activity() is None  # v1.1.0 answers "no match" with code 102
    boom = httpx.Response(200, json={"code": 500, "message": "internal error"})
    m.get("/api/v1/datasets/d1/documents", params={"run": "RUNNING"}).mock(return_value=boom)
    with pytest.raises(RagflowError):
        rf.latest_parser_activity(max_age_s=0)


def test_the_answer_is_shared_between_polls_for_a_moment(
    api: tuple[respx.MockRouter, RagflowClient],
) -> None:
    m, rf = api
    serve(m, {"d1": {"COMPLETED": docs(("a", 7_000))}})
    route = m.routes[0]
    rf.latest_parser_activity()
    calls = route.call_count
    for _ in range(5):  # every waiting document asks on every poll: one set of HTTP calls
        assert rf.latest_parser_activity() == 7.0
    assert route.call_count == calls


def test_dataset_listing_is_paged(api: tuple[respx.MockRouter, RagflowClient]) -> None:
    m, rf = api
    page1 = [{"id": f"d{i}", "name": f"d{i}"} for i in range(100)]
    m.get("/api/v1/datasets", params={"page": 1}).mock(
        return_value=httpx.Response(200, json={"code": 0, "data": page1})
    )
    m.get("/api/v1/datasets", params={"page": 2}).mock(return_value=datasets("last"))
    assert rf._all_dataset_ids()[-1] == "last"


def posted(route: respx.Route) -> dict[str, Any]:
    return json.loads(route.calls.last.request.content)


def test_retrieval_sends_the_rerank_window_only_when_asked(
    api: tuple[respx.MockRouter, RagflowClient],
) -> None:
    m, rf = api
    route = m.post("/api/v1/retrieval").mock(
        return_value=httpx.Response(200, json={"code": 0, "data": {"chunks": []}})
    )
    rf.retrieve("q", ["d1"], page_size=30)
    assert "rerank_candidates_count" not in posted(route)  # the measured default request
    rf.retrieve("q", ["d1"], page_size=100, rerank_candidates_count=100)
    body = posted(route)
    assert body["rerank_candidates_count"] == 100 and body["page_size"] == 100
