from __future__ import annotations

import httpx
import pytest
import respx

from agent_native_research_library import service
from agent_native_research_library.embedding.model import PASSAGE_INSTRUCTION
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.retrieval import dense_question, read_paper, rrf, search_local
from tests.conftest import FakeRagflow, make_pdf
from tests.unit.test_ingest import mock_arxiv


def test_rrf_fuses_ranks_not_scores() -> None:
    s = rrf({"dense": ["a", "b", "c"], "lexical": ["c", "b", "d"]})
    assert s["b"] > s["a"] and s["c"] > s["a"]  # b, c found by both legs
    assert set(s) == {"a", "b", "c", "d"}
    assert s["a"] == pytest.approx(1 / 61)


def test_dense_question_prefixes_exactly_once() -> None:
    q = dense_question("preconditioner refresh")
    assert q == f"Instruct: {PASSAGE_INSTRUCTION}\nQuery: preconditioner refresh"
    assert q.count("Instruct:") == 1


def _indexed_paper(lib: Library, fake_rf: FakeRagflow) -> tuple[str, str]:
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
    assert r["version_state"] == "indexed"
    doc_id = next(iter(fake_rf.docs))
    return r["paper_id"], doc_id


def test_search_local_uses_two_legs_and_reports_provenance(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    pid, doc = _indexed_paper(lib, fake_rf)
    calls: list[tuple[str, float]] = []

    def retrieve(question: str, dataset_ids: list[str], **kw: object) -> dict:
        calls.append((question, kw["keywords_similarity_weight"]))  # type: ignore[arg-type]
        order = ["c1", "c0"] if kw["keywords_similarity_weight"] == 0.0 else ["c0", "c2"]
        return {
            "chunks": [
                {
                    "id": f"{doc}-{i}",
                    "document_id": doc,
                    "content": f"text {i}",
                    "positions": [[3, 0, 1, 0, 1]],
                    "vector_similarity": 0.7,
                    "term_similarity": 0.1,
                }
                for i in order
            ]
        }

    fake_rf.retrieve = retrieve  # type: ignore[method-assign]
    out = search_local(lib, "refresh interval", top_k=5)
    q_dense = next(c for c in calls if c[1] == 0.0)[0]
    q_lex = next(c for c in calls if c[1] == 1.0)[0]
    assert q_dense.startswith("Instruct: ") and q_lex == "refresh interval"  # prefix only on dense
    top = out["results"][0]
    assert top["chunk_id"].endswith("c0") and set(top["legs"]) == {"dense", "lexical"}  # both legs
    assert top["page"] == 3 and top["section"] is None  # unknown stays unknown
    assert top["paper_id"] == pid and top["dataset"] == "papers-passages-specter3-v1"
    assert top["model"] == "allenai/specter3-base" and out["fingerprint_id"]


def test_one_failed_leg_is_reported_not_hidden(lib: Library, fake_rf: FakeRagflow) -> None:
    _, doc = _indexed_paper(lib, fake_rf)

    def retrieve(question: str, dataset_ids: list[str], **kw: object) -> dict:
        if kw["keywords_similarity_weight"] == 1.0:
            raise RagflowError("HTTP 503", retryable=True)
        return {
            "chunks": [{"id": f"{doc}-c0", "document_id": doc, "content": "t", "positions": []}]
        }

    fake_rf.retrieve = retrieve  # type: ignore[method-assign]
    out = search_local(lib, "q")
    assert out["legs"]["lexical"]["status"] == "error" and out["legs"]["dense"]["status"] == "ok"
    assert out["results"] and out["results"][0]["page"] is None  # no invented page number


def test_both_legs_failing_is_an_error(lib: Library, fake_rf: FakeRagflow) -> None:
    _indexed_paper(lib, fake_rf)

    def boom(*a: object, **k: object) -> dict:
        raise RagflowError("down", retryable=True)

    fake_rf.retrieve = boom  # type: ignore[method-assign]
    with pytest.raises(LibraryError) as ei:
        search_local(lib, "q")
    assert ei.value.code == "ragflow_unavailable"


def test_unknown_remote_documents_are_dropped_not_attributed(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    _indexed_paper(lib, fake_rf)
    fake_rf.retrieve_results = [{"id": "x", "document_id": "stray-doc", "content": "t"}]
    out = search_local(lib, "q")
    assert out["results"] == []


def test_per_paper_cap_and_paper_level_grouping(lib: Library, fake_rf: FakeRagflow) -> None:
    _, doc = _indexed_paper(lib, fake_rf)
    fake_rf.retrieve_results = [
        {
            "id": f"{doc}-{i}",
            "document_id": doc,
            "content": f"t{i}",
            "positions": [[i + 1, 0, 1, 0, 1]],
        }
        for i in range(8)
    ]
    assert len(search_local(lib, "q", top_k=10, per_paper_cap=3)["results"]) == 3
    paper_level = search_local(lib, "q", level="paper")
    assert len(paper_level["results"]) == 1 and len(paper_level["results"][0]["matches"]) == 3


def test_empty_query_and_bad_level_rejected(lib: Library) -> None:
    with pytest.raises(LibraryError):
        search_local(lib, "  ")
    with pytest.raises(LibraryError):
        search_local(lib, "q", level="sentence")


def test_read_scope_is_honest(lib: Library, fake_rf: FakeRagflow) -> None:
    pid, _ = _indexed_paper(lib, fake_rf)
    full = read_paper(lib, pid, max_chars=50_000, agent="t")
    assert full["read_scope"] == "full_text" and full["coverage"]["truncated"] is False
    window = read_paper(lib, pid, max_chars=200, offset=5)
    assert window["read_scope"] == "sections" and window["coverage"]["truncated"] is True
    page = read_paper(lib, pid, page=2)
    assert page["read_scope"] == "sections" and page["coverage"]["pages_in_selection"] == [2]
    sec = read_paper(lib, pid, section="Methods")
    assert "section_note" in sec  # unsupported selector is called out, not faked
    obs = [o for o in service.get_paper(lib, pid)["observations"] if o["action"] == "read"]
    assert {o["read_scope"] for o in obs} == {"full_text", "sections"}


def test_unindexed_paper_returns_pdf_path_and_no_fake_text(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    fake_rf.parse_outcome = "FAILED"
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
    out = read_paper(lib, r["paper_id"])
    assert out["text"] is None and out["pdf_path"] and out["read_scope"] == "unknown"
    assert "pending or unavailable" in out["note"]
    assert not [
        o for o in service.get_paper(lib, r["paper_id"])["observations"] if o["action"] == "read"
    ]  # nothing was read


@respx.mock
def test_metadata_only_paper_cannot_be_read(lib: Library) -> None:
    work = {
        "id": "https://openalex.org/W1",
        "doi": "https://doi.org/10.1234/abcd",
        "title": "Closed paper",
        "open_access": {"is_oa": False},
        "primary_location": {"landing_page_url": "https://pub.example/closed"},
    }
    respx.get("https://api.openalex.org/works/doi:10.1234/abcd").mock(
        return_value=httpx.Response(200, json=work)
    )
    r = service.fetch_paper(lib, "doi:10.1234/abcd", wait=True, wait_timeout_s=30)
    assert r["state"] == "succeeded"
    out = read_paper(lib, r["paper_id"])
    assert out["text"] is None and "metadata only" in out["note"]
    assert service.get_paper(lib, r["paper_id"])["title"] == "Closed paper"


@respx.mock
def test_doi_with_open_access_pdf_is_archived_from_provider_url(lib: Library) -> None:
    work = {
        "id": "https://openalex.org/W2",
        "doi": "https://doi.org/10.1234/open",
        "title": "Open paper",
        "open_access": {"is_oa": True},
        "best_oa_location": {"pdf_url": "https://repo.example/open.pdf", "license": "cc-by"},
        "primary_location": {"landing_page_url": "https://repo.example/open"},
    }
    respx.get("https://api.openalex.org/works/doi:10.1234/open").mock(
        return_value=httpx.Response(200, json=work)
    )
    respx.get("https://repo.example/open.pdf").mock(
        return_value=httpx.Response(
            200, content=make_pdf("open"), headers={"content-type": "application/pdf"}
        )
    )
    r = service.fetch_paper(lib, "doi:10.1234/open", wait=True, wait_timeout_s=30)
    assert (
        r["version_state"] == "indexed"
    )  # repo.example is not on approved_hosts, provider-trusted
    assert service.get_paper(lib, r["paper_id"])["versions"][0]["license"] == "cc-by"


@respx.mock
def test_doi_unknown_to_all_providers_is_not_found(lib: Library) -> None:
    respx.get("https://api.openalex.org/works/doi:10.9999/none").mock(
        return_value=httpx.Response(404)
    )
    respx.get("https://api.crossref.org/works/10.9999/none").mock(return_value=httpx.Response(404))
    r = service.fetch_paper(lib, "doi:10.9999/none", wait=True, wait_timeout_s=30)
    assert r["state"] == "permanent_failure" and r["error_code"] == "not_found"


@respx.mock
def test_doi_for_arxiv_deposit_redirects_to_canonical_arxiv(lib: Library) -> None:
    work = {
        "id": "https://openalex.org/W3",
        "doi": "https://doi.org/10.48550/arxiv.2402.12345",
        "title": "t",
    }
    respx.get("https://api.openalex.org/works/doi:10.48550/arxiv.2402.12345").mock(
        return_value=httpx.Response(200, json=work)
    )
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    r = service.fetch_paper(lib, "doi:10.48550/arXiv.2402.12345", wait=True, wait_timeout_s=30)
    p = service.get_paper(lib, r["paper_id"])
    assert "2402.12345" in p["identifiers"]["arxiv"] and p["versions"][-1]["source"] == "arxiv"


def test_record_access_is_idempotent_and_never_upgrades_scope(lib: Library) -> None:
    a = service.record_access(lib, event_id="e1", identifier="arxiv:2402.12345", action="cited")
    b = service.record_access(lib, event_id="e1", identifier="arxiv:2402.12345", action="cited")
    assert a["recorded"] and not b["recorded"] and b["duplicate"]
    assert a["resolved"] is False  # unknown paper: kept as unresolved observation
    c = service.record_access(lib, event_id="e2", identifier="arxiv:2402.12345", action="fetched")
    assert c["recorded"]
    with pytest.raises(LibraryError):
        service.record_access(lib, event_id="e3", identifier="x", action="skimmed")
    with pytest.raises(LibraryError):
        service.record_access(lib, event_id=" ", identifier="x", action="read")


@respx.mock
async def test_online_search_partial_failure_and_dedup(lib: Library) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    respx.get("https://api.openalex.org/works").mock(return_value=httpx.Response(402))
    out = await service.search_online(
        lib, "test paper", sources=["arxiv", "openalex", "nosuch"], limit=5
    )
    st = {s["source"]: s for s in out["sources"]}
    assert st["arxiv"]["status"] == "ok" and st["openalex"]["status"] == "failed"
    assert st["nosuch"]["status"] == "unavailable"
    assert out["results"][0]["identifiers"][0]["value"] == "2402.12345"
    assert out["results"][0]["in_library"] is False
    assert out["results"][0]["paper_id"]  # discovery cached as metadata
    # failing provider is reported as failed, never as searched
    respx.mock.get("https://export.arxiv.org/api/query").mock(return_value=httpx.Response(500))
    out2 = await service.search_online(lib, "other", sources=["arxiv"], limit=5)
    assert out2["sources"][0]["status"] == "failed" and out2["results"] == []


def test_deep_requests_raise_ragflows_rerank_window_to_the_depth_they_ask_for(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """Found by running the benchmark through the real stack: top_k=20 asked for 80 candidates per
    leg and RAGFlow answered code 102 (rerank_candidates_count 64 < page_size 80) on both legs.
    ``rerank_candidates_count`` is a per-request field (live-checked: 100 works, page_size > 100
    is refused), so the window follows the depth instead of capping it."""
    _indexed_paper(lib, fake_rf)
    calls: list[tuple[int, int | None]] = []

    def retrieve(question: str, dataset_ids: list[str], **kw: object) -> dict:
        size, window = kw["page_size"], kw.get("rerank_candidates_count")
        calls.append((size, window))  # type: ignore[arg-type]
        if size > (window or 64):  # type: ignore[operator]
            raise RagflowError("code=102 rerank_candidates_count must be >= page_size", code=102)
        if size > 100:  # type: ignore[operator]
            raise RagflowError("code=101 page_size must be between 1 and 100", code=101)
        return {"chunks": []}

    fake_rf.retrieve = retrieve  # type: ignore[method-assign]
    for top_k in (1, 10, 16, 20, 50):
        out = search_local(lib, "refresh interval", top_k=top_k)
        assert all(leg["status"] != "error" for leg in out["legs"].values()), (top_k, out["legs"])
    assert max(s for s, _ in calls) == 100 and min(s for s, _ in calls) == 30
    assert all(w is None for s, w in calls if s <= 64)  # the common case is unchanged
    assert all(w == s for s, w in calls if s > 64)


def test_default_caps_passage_level_five_per_paper_paper_level_three_matches(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """Defaults were chosen on the benchmark dev queries (reports/P3.md); pin them."""
    _, doc = _indexed_paper(lib, fake_rf)
    fake_rf.retrieve_results = [
        {
            "id": f"{doc}-{i}",
            "document_id": doc,
            "content": f"t{i}",
            "positions": [[i + 1, 0, 1, 0, 1]],
        }
        for i in range(8)
    ]
    assert len(search_local(lib, "q", top_k=10)["results"]) == 5
    paper = search_local(lib, "q", top_k=10, level="paper")["results"]
    assert len(paper) == 1 and len(paper[0]["matches"]) == 3
