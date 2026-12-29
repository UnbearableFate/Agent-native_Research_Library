from __future__ import annotations

import pytest

from agent_native_research_library import search_index, service
from agent_native_research_library.embedding.model import PASSAGE_INSTRUCTION
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.retrieval import dense_question, read_paper, rrf, search_local
from tests.conftest import FakeRagflow, submit_pdf
from tests.unit.test_search_index import add_paper


def test_rrf_fuses_ranks_not_scores() -> None:
    s = rrf({"dense": {"a": 1, "b": 2, "c": 3}, "lexical": {"c": 1, "b": 2, "d": 3}})
    assert s["b"] > s["a"] and s["c"] > s["a"]  # b, c found by both legs
    assert set(s) == {"a", "b", "c", "d"}
    assert s["a"] == pytest.approx(1 / 11)


def test_dense_question_prefixes_exactly_once() -> None:
    q = dense_question("preconditioner refresh")
    assert q == f"Instruct: {PASSAGE_INSTRUCTION}\nQuery: preconditioner refresh"
    assert q.count("Instruct:") == 1


def _indexed_paper(lib: Library, fake_rf: FakeRagflow) -> tuple[str, str]:
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    assert r["version_state"] == "indexed"
    doc_id = next(iter(fake_rf.docs))
    return r["paper_id"], doc_id


def test_search_local_fuses_vector_and_lexical_ranks_with_provenance(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    pid, doc = _indexed_paper(lib, fake_rf)
    calls: list[tuple[str, float]] = []

    def retrieve(question: str, dataset_ids: list[str], **kw: object) -> dict:
        calls.append((question, kw["keywords_similarity_weight"]))  # type: ignore[arg-type]
        return {
            "chunks": [
                {
                    "id": f"{doc}-c{i}",
                    "document_id": doc,
                    "content": f"chunk {i} text",
                    "positions": [[3, 0, 1, 0, 1]],
                    "vector_similarity": 0.7,
                }
                for i in (1, 0)
            ]
        }

    fake_rf.retrieve = retrieve  # type: ignore[method-assign]
    out = search_local(lib, "0", top_k=5)
    assert calls == [(dense_question("0"), 0.0)]  # one remote leg: vector rank only
    top = out["results"][0]
    assert top["chunk_id"] == f"{doc}-c0" and set(top["legs"]) == {"dense", "lexical"}
    assert top["page"] == 3 and top["section"] is None  # unknown stays unknown
    assert top["paper_id"] == pid and top["dataset"] == "papers-passages-specter3-v1"
    assert top["model"] == "allenai/specter3-base" and out["fingerprint_id"]


def test_a_failed_vector_leg_is_reported_not_hidden(lib: Library, fake_rf: FakeRagflow) -> None:
    _indexed_paper(lib, fake_rf)

    def boom(*a: object, **k: object) -> dict:
        raise RagflowError("HTTP 503", retryable=True)

    fake_rf.retrieve = boom  # type: ignore[method-assign]
    out = search_local(lib, "chunk")
    assert out["legs"]["dense"]["status"] == "error" and out["legs"]["lexical"]["status"] == "ok"
    assert out["results"] and "absence" in out["note"]


def test_empty_library_reports_why_no_pdf_search_ran(lib: Library, fake_rf: FakeRagflow) -> None:
    result = search_local(lib, "8-bit Adam")
    assert result["results"] == []
    assert result["legs"]["dense"]["status"] == "skipped"
    assert result["legs"]["text"]["status"] == "ok"
    assert not fake_rf.datasets


def test_an_outage_without_a_local_index_is_an_error(lib: Library, fake_rf: FakeRagflow) -> None:
    _indexed_paper(lib, fake_rf)
    search_index.path(lib).unlink()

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
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    out = read_paper(lib, r["paper_id"])
    assert out["text"] is None and out["pdf_path"] and out["read_scope"] == "unknown"
    assert "read the archived PDF" in out["note"] and out["readiness"]["index"] == "parse_failed"
    assert not [
        o for o in service.get_paper(lib, r["paper_id"])["observations"] if o["action"] == "read"
    ]  # nothing was read


def test_metadata_only_paper_cannot_be_read(lib: Library) -> None:
    from tests.unit.test_novelty import make_paper

    pid, _ = make_paper(lib, archived=False, title="Closed paper")
    out = read_paper(lib, pid)
    assert out["text"] is None and "metadata only" in out["note"]
    assert service.get_paper(lib, pid)["title"] == "Closed paper"


def test_record_access_is_idempotent_and_never_upgrades_scope(lib: Library) -> None:
    a = service.record_access(lib, event_id="e1", identifier="arxiv:2402.12345", action="cited")
    b = service.record_access(lib, event_id="e1", identifier="arxiv:2402.12345", action="cited")
    assert a["recorded"] and not b["recorded"] and b["duplicate"]
    assert a["resolved"] is False  # unknown paper: kept as unresolved observation
    with pytest.raises(LibraryError) as conflict:
        service.record_access(lib, event_id="e1", identifier="arxiv:2402.12345", action="fetched")
    assert conflict.value.code == "idempotency_conflict"
    c = service.record_access(lib, event_id="e2", identifier="arxiv:2402.12345", action="fetched")
    assert c["recorded"]
    with pytest.raises(LibraryError):
        service.record_access(lib, event_id="e3", identifier="x", action="skimmed")
    with pytest.raises(LibraryError):
        service.record_access(lib, event_id=" ", identifier="x", action="read")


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


@pytest.mark.parametrize("code", ["missing_secret", "ragflow_unavailable", "schema_mismatch"])
def test_an_indexed_paper_is_read_from_its_pdf_when_the_parser_is_out_of_reach(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch, code: str
) -> None:
    pid, _ = _indexed_paper(lib, fake_rf)

    def refused(self: Library) -> None:
        raise LibraryError(code, "RAGFLOW_API_KEY is not set")

    monkeypatch.setattr(Library, "ragflow", property(refused))
    if code == "schema_mismatch":
        with pytest.raises(LibraryError):
            read_paper(lib, pid)
        return
    out = read_paper(lib, pid)
    assert out["text"] is None and out["pdf_path"]
    assert "RAGFLOW_API_KEY is not set" in out["note"]


def test_paper_level_says_when_more_papers_matched(lib: Library) -> None:
    for n in range(4):
        add_paper(lib, n, f"Gated retrieval {n}", "A gate decides when retrieval stops.")
    search_index.sync(lib)
    for top_k, truncated in ((3, True), (4, False)):
        out = search_local(lib, "gated retrieval", level="paper", top_k=top_k, local_only=True)
        assert (len(out["results"]), out["truncated"]) == (top_k, truncated)


def test_record_access_files_the_event_under_the_paper(lib: Library, fake_rf: FakeRagflow) -> None:
    pid, _ = _indexed_paper(lib, fake_rf)
    for given in (pid, "arxiv:2402.12345", "https://arxiv.org/abs/2402.12345v2"):
        out = service.record_access(lib, event_id=given, identifier=given, action="cited")
        assert out["resolved"], given
    cited = [o for o in service.get_paper(lib, pid)["observations"] if o["action"] == "cited"]
    assert len(cited) == 3
    with pytest.raises(LibraryError, match="actions: .*cited"):
        service.record_access(lib, event_id="x", identifier=pid, action="stared at")
