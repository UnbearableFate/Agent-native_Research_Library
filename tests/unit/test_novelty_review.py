"""Regression tests for the code-review findings on the novelty records (ledger windows, warnings
from recorded facts, version choice, verification state machine, quote matching, importer)."""

from __future__ import annotations

import re
import sqlite3
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest

from agent_native_research_library import audit, novelty, quotes, retrieval
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.schemas import PaperDate
from scripts import novelty_import
from tests.conftest import FakeRagflow
from tests.historical_search import record_search_run
from tests.unit.test_novelty import (
    claim,
    ev,
    index_version,
    make_paper,
)

OK = [{"source": "arxiv", "status": "ok"}, {"source": "openalex", "status": "ok"}]
ARXIV_FAIL = [{"source": "arxiv", "status": "failed"}, {"source": "openalex", "status": "ok"}]
ALL_FAIL = [{"source": "arxiv", "status": "failed"}, {"source": "openalex", "status": "failed"}]


def run(
    lib: Library,
    query: str,
    sources: list[dict[str, Any]],
    day: str,
    *,
    purpose: str = "window",
    year_from: int | None = 2025,
    claim_id: str = "C1",
) -> None:
    record_search_run(
        lib.registry,
        query,
        "online",
        sources,
        project="p",
        claim_id=claim_id,
        purpose=purpose,
        window_from=year_from,
        window_to=2026,
        cutoff_date="2026-12-10",
        created_at=f"{day}T10:00:00Z",
    )


@pytest.fixture
def proj(lib: Library) -> str:
    novelty.save_claims(lib, "p", [claim("C1")])
    return "p"


# -- H1: the ledger is per (claim, query, window) -----------------------------------------------------
def test_a_failed_unbounded_window_is_not_hidden_by_a_later_windowed_run(
    lib: Library, proj: str
) -> None:
    run(lib, "gated retrieval", ARXIV_FAIL, "2026-12-01", purpose="unbounded", year_from=None)
    run(lib, "gated retrieval", OK, "2026-12-02")
    qs = {q["window"]: q for q in novelty.get_novelty_state(lib, proj)["queries"]}
    assert set(qs) == {"unbounded (to 2026)", "2025–2026"}
    unb, win = qs["unbounded (to 2026)"], qs["2025–2026"]
    assert unb["sources_failed"] == ["arxiv"] and unb["last_full_run"] is None
    assert win["sources_failed"] == [] and win["last_full_run"] == "2026-12-02"
    t = novelty.export_novelty_report(lib, proj)["text"]
    assert "unbounded (to 2026): 1 queries; arxiv answered 0/1 — NOT searched there" in t
    assert "2025–2026: 1 queries; arxiv answered 1/1; openalex answered 1/1" in t
    assert "search failed, not searched there: C1 unbounded (to 2026) arxiv: gated retrieval" in t


def test_a_run_that_asked_fewer_sources_is_not_a_full_run(lib: Library, proj: str) -> None:
    run(lib, "q one", OK, "2026-12-01")
    run(lib, "q one", [{"source": "openalex", "status": "ok"}], "2026-12-05")
    [q] = novelty.get_novelty_state(lib, proj)["queries"]
    assert q["last_run"] == "2026-12-05"
    assert q["last_full_run"] == "2026-12-01"  # arXiv was last answered on the 1st
    assert q["sources"]["arxiv"] == {
        "latest": "ok",
        "last_ok": "2026-12-01",
        "runs_ok": 1,
        "runs_failed": 0,
    }


def test_query_text_is_normalised_for_the_ledger_key(lib: Library, proj: str) -> None:
    run(lib, "Gated   Retrieval", OK, "2026-12-01")
    run(lib, "gated retrieval ", OK, "2026-12-02")
    [q] = novelty.get_novelty_state(lib, proj)["queries"]
    assert q["runs"] == 2


def test_distinct_queries_count_once_per_text_across_windows(lib: Library, proj: str) -> None:
    run(lib, "same text", OK, "2026-12-01", purpose="unbounded", year_from=None)
    run(lib, "same text", OK, "2026-12-01")
    [c1] = [c for c in novelty.get_novelty_state(lib, proj)["claims"] if c["claim_id"] == "C1"]
    assert c1["queries_run"] == 1


# -- M1: warnings come from recorded facts ------------------------------------------------------------------
def test_unbounded_label_with_a_window_does_not_satisfy_the_check(lib: Library, proj: str) -> None:
    run(lib, "q", OK, "2026-12-01", purpose="unbounded", year_from=2025)  # label lies
    r = novelty.save_assessment(
        lib, project=proj, claim_id="C1", expected_claim_revision=1, verdict="no_equivalent_found"
    )
    assert any("no online search" in w for w in r["warnings"])


def test_a_search_where_every_source_failed_counts_for_nothing(lib: Library, proj: str) -> None:
    run(lib, "q", ALL_FAIL, "2026-12-01", purpose="unbounded", year_from=None)
    r = novelty.save_assessment(
        lib, project=proj, claim_id="C1", expected_claim_revision=1, verdict="no_equivalent_found"
    )
    assert any("no online search in which at least one source answered" in w for w in r["warnings"])


def test_an_answered_historical_search_never_satisfies_the_check(lib: Library, proj: str) -> None:
    run(lib, "q", ARXIV_FAIL, "2026-12-01", purpose="unbounded", year_from=None)
    r = novelty.save_assessment(
        lib, project=proj, claim_id="C1", expected_claim_revision=1, verdict="no_equivalent_found"
    )
    assert any("no online search" in w for w in r["warnings"])


def test_evidence_for_an_older_claim_revision_does_not_count(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    pid, vid = make_paper(lib, first_public="2024-01-05")
    index_version(lib, fake_rf, vid)
    ev(lib, pid, project="p")
    novelty.save_claims(lib, "p", [claim("C1", text="A different claim now")])  # revision 2
    r = novelty.save_assessment(
        lib,
        project="p",
        claim_id="C1",
        expected_claim_revision=2,
        verdict="prior_art",
        closest_paper_id=pid,
    )
    assert any("revised and has no evidence" in w for w in r["warnings"])
    assert any("only imported rows or rows of an earlier revision" in w for w in r["warnings"])


def test_adopted_imported_rows_do_not_silence_the_warnings(lib: Library, tmp_path: Path) -> None:
    root = tmp_path / "repo" / ".novelty"
    (root / "papers").mkdir(parents=True)
    (root / "papers" / "a.md").write_text(
        "# Old\n- Link: https://arxiv.org/abs/2401.00001\n- First public: 2024-01-05\n"
        "## C1\n- the old note\n"
    )
    novelty.save_claims(lib, "p", [claim("C1")])
    novelty_import.import_legacy(lib, root, project="p", apply=True)
    novelty_import.adopt_imported_evidence(lib, "p", "C1", "C1")
    pid = lib.resolve_paper_id("arxiv:2401.00001")
    r = novelty.save_assessment(
        lib,
        project="p",
        claim_id="C1",
        expected_claim_revision=1,
        verdict="prior_art",
        closest_paper_id=pid,
    )
    assert any("no recorded evidence for the closest paper" in w for w in r["warnings"])


def test_cutoff_warnings_use_the_first_public_date(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    pid, vid = make_paper(lib)  # no date at all
    index_version(lib, fake_rf, vid)
    ev(lib, pid, project="p")

    def warnings(cutoff: str) -> list[str]:
        return novelty.save_assessment(
            lib,
            expected_claim_revision=1,
            project="p",
            claim_id="C1",
            verdict="prior_art",
            closest_paper_id=pid,
            cutoff_date=cutoff,
        )["warnings"]

    assert any("first public date is unknown" in w for w in warnings("2026-12-10"))
    lib.registry.record_dates(pid, "openalex", [PaperDate(kind="publication", value="2026-12")])
    assert any("is after the cut-off" in w for w in warnings("2026-11-30"))
    assert any("may fall after the cut-off" in w for w in warnings("2026-12-15"))
    assert not any("cut-off" in w for w in warnings("2027-01-01"))


def test_no_verified_excerpt_is_warned(lib: Library, proj: str) -> None:
    pid, _ = make_paper(lib, first_public="2024-01-05")
    ev(lib, pid, project="p", form="paraphrase", basis="abstract", locator={})
    r = novelty.save_assessment(
        lib,
        project="p",
        claim_id="C1",
        expected_claim_revision=1,
        verdict="partial_overlap",
        closest_paper_id=pid,
    )
    assert any(
        "no verbatim excerpt of the closest paper has been verified" in w for w in r["warnings"]
    )


# -- M2: one version choice for read_paper, save_evidence and notes --------------------------------------
def test_what_names_no_version_means_the_newest_edition(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    """arXiv editions by number, whichever was archived last (v2, for an earlier cut-off) and
    whichever has an index already (v1)."""
    from agent_native_research_library.annotations import save_annotation

    pid, v1 = make_paper(lib)
    index_version(lib, fake_rf, v1)
    ids = {}
    for label, digest in (("v10", "c"), ("v2", "d")):
        pending = lib.registry.ensure_pending_version(pid, "arxiv", label, None, {})
        ids[label], _ = lib.registry.attach_artifact(
            pending,
            digest=digest * 64,
            path="y",
            size=1,
            final_url="u",
            retrieved_at="2026-02-01T00:00:00Z",
            warnings=[],
            license_=None,
        )
    read = retrieval.read_paper(lib, pid, record=False)
    assert (read["version_id"], read["selection_reason"]) == (ids["v10"], "latest_archived")
    assert read["version_unpinned"] and read["text"] is None and read["pdf_path"]
    with pytest.raises(LibraryError, match="pin the version"):
        retrieval.read_paper(lib, pid, source="native", record=False)
    out = ev(lib, pid, project="p")
    assert (out["version_id"], out["quote_state"]) == (ids["v10"], "pending")
    assert "newest archived edition" in out["warnings"][0]
    summary = {"one_line": "A", "problem": "p", "main_method": "m"}
    note = save_annotation(
        lib, paper_id=pid, kind="summary", content=summary, basis="fulltext", model="m"
    )
    assert note["version_id"] == ids["v10"]
    pinned = ev(lib, pid, project="p", version_id=v1)
    assert pinned["quote_state"] == "verified" and "warnings" not in pinned
    with pytest.raises(LibraryError):  # an explicit version without an archive is still refused
        ev(lib, pid, project="p", version_id="nope")


@pytest.mark.parametrize("overtaken", [False, True])
def test_the_edition_whose_file_came_last_is_the_newest(
    lib: Library,
    fake_rf: FakeRagflow,
    proj: str,
    monkeypatch: pytest.MonkeyPatch,
    overtaken: bool,
) -> None:
    """Not the one that was registered last: a file may follow the metadata much later. Nor the one
    whose writer began last, as another may have waited longer for its turn."""
    from agent_native_research_library import registry
    from agent_native_research_library.annotations import save_annotation

    reg = lib.registry
    pid, _ = make_paper(lib, archived=False)
    revised, early = (reg.ensure_pending_version(pid, "doi", x, None, {}) for x in ("b", "a"))

    def attach(vid: str, digest: str) -> None:
        reg.attach_artifact(
            vid,
            digest=digest * 64,
            path="y",
            size=1,
            final_url="u",
            retrieved_at="2026-02-01T00:00:00Z",
            warnings=[],
            license_=None,
        )

    if overtaken:
        write, seconds = reg.write, iter(range(10, 60))

        def waiting(**kw: Any) -> Any:
            monkeypatch.setattr(reg, "write", write)
            attach(early, "a")
            return write(**kw)

        with monkeypatch.context() as patch:
            patch.setattr(registry, "utcnow", lambda: f"2030-01-01T00:00:{next(seconds)}Z")
            monkeypatch.setattr(reg, "write", waiting)
            attach(revised, "b")
    else:  # within the same second
        attach(early, "a")
        attach(revised, "b")
    index_version(lib, fake_rf, early)  # an index does not make it newer
    assert [v["version_id"] for v in reg.versions_of(pid) if v["digest"]] == [early, revised]
    assert retrieval.read_paper(lib, pid, record=False)["version_id"] == revised
    assert ev(lib, pid, project="p")["version_id"] == revised
    summary = {"one_line": "A", "problem": "p", "main_method": "m"}
    note = save_annotation(
        lib, paper_id=pid, kind="summary", content=summary, basis="fulltext", model="m"
    )
    assert note["version_id"] == revised
    assert audit._paper_facts(lib, lib.registry.get_paper(pid))["latest_version_id"] == revised


# -- M3 + L1 + L2: the verification state machine ------------------------------------------------------------
def test_a_concurrent_hook_result_is_not_overwritten_by_a_stale_pending(
    lib: Library, fake_rf: FakeRagflow, proj: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, vid = make_paper(lib)
    real = quotes.IndexCache.lookup
    fired = {"n": 0}

    def racing(self: Any, version_id: str) -> Any:
        got = real(self, version_id)  # the agent's check sees: not indexed yet
        if fired["n"] == 0:
            fired["n"] = 1
            index_version(lib, fake_rf, vid)  # the worker finishes indexing ...
            novelty.verify_pending_for_version(lib, vid)  # ... and its hook verifies the row
        return got

    monkeypatch.setattr(quotes.IndexCache, "lookup", racing)
    r = ev(lib, pid, project="p")
    assert r["quote_state"] == "verified"  # the agent's stale 'pending' did not win


def test_pending_after_an_outage_is_rechecked_when_the_state_is_read(
    lib: Library, fake_rf: FakeRagflow, proj: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)
    real = fake_rf.list_chunks

    def down(*a: Any, **k: Any) -> Any:
        raise RagflowError("GET chunks: ConnectError", retryable=True)

    monkeypatch.setattr(fake_rf, "list_chunks", down)
    r = ev(lib, pid, project="p")
    assert r["quote_state"] == "pending" and r["quote_detail"]["reason"] == "ragflow_unavailable"
    monkeypatch.setattr(fake_rf, "list_chunks", real)  # RAGFlow is back
    monkeypatch.setattr(novelty, "RECHECK_BACKOFF_S", 0)  # (the back-off has its own test)
    st = novelty.get_novelty_state(lib, "p")
    assert st["evidence"][0]["quote_state"] == "verified"


def test_a_pending_result_never_replaces_a_final_state(
    lib: Library, fake_rf: FakeRagflow, proj: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)
    r = ev(lib, pid, project="p")
    assert r["quote_state"] == "verified"

    def down(*a: Any, **k: Any) -> Any:
        raise RagflowError("down", retryable=True)

    monkeypatch.setattr(fake_rf, "list_chunks", down)
    assert novelty.verify_evidence_row(lib, r["evidence_id"]) == "verified"


def test_an_unexpected_error_leaves_the_row_pending_and_a_retry_does_not_duplicate(
    lib: Library, fake_rf: FakeRagflow, proj: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)

    def broken(*a: Any, **k: Any) -> Any:
        raise ValueError("chunk shape changed")

    monkeypatch.setattr(retrieval, "fetch_chunks", broken)
    first = ev(lib, pid, project="p")
    assert first["quote_state"] == "pending"
    assert first["quote_detail"]["reason"] == "verification_error"
    again = ev(lib, pid, project="p")  # the agent retries
    assert again["evidence_id"] == first["evidence_id"] and again["duplicate"] is True
    with lib.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM novelty_evidence").fetchone()[0] == 1


def test_a_missing_secret_is_a_pending_check_not_an_error(
    lib: Library, fake_rf: FakeRagflow, proj: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)

    def no_key(self: Library) -> Any:
        raise LibraryError("missing_secret", "RAGFLOW_API_KEY is not set")

    monkeypatch.setattr(Library, "ragflow", no_key)
    r = ev(lib, pid, project="p")
    assert r["quote_state"] == "pending" and r["quote_detail"]["reason"] == "ragflow_unavailable"


def test_each_version_is_listed_once_per_run_and_an_outage_stops_the_run(
    lib: Library, fake_rf: FakeRagflow, proj: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, vid = make_paper(lib)
    for i in range(5):
        ev(lib, pid, project="p", excerpt=f"describes the gate. The decoder halts retrieval {i}")
    index_version(lib, fake_rf, vid, [(1, f"chunk {i} text") for i in range(250)])
    calls = {"n": 0}
    real = fake_rf.list_chunks

    def counting(*a: Any, **k: Any) -> Any:
        calls["n"] += 1
        return real(*a, **k)

    monkeypatch.setattr(fake_rf, "list_chunks", counting)
    novelty.verify_pending_for_version(lib, vid)
    assert calls["n"] == 3  # 3 pages of <=100 chunks, once for all 5 rows

    # reset the rows and take RAGFlow down: only the first listing is attempted
    with lib.registry.write() as c:
        c.execute("UPDATE novelty_evidence SET quote_state='pending', quote_checked_at=NULL")
    calls["n"] = 0

    def down(*a: Any, **k: Any) -> Any:
        calls["n"] += 1
        raise RagflowError("down", retryable=True)

    monkeypatch.setattr(fake_rf, "list_chunks", down)
    assert novelty.verify_pending(lib)["states"] == {"pending": 5}
    assert calls["n"] == 1


def test_saving_the_same_excerpt_twice_returns_the_stored_row(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)
    a, b = ev(lib, pid, project="p"), ev(lib, pid, project="p")
    assert (a["duplicate"], b["duplicate"], a["evidence_id"] == b["evidence_id"]) == (
        False,
        True,
        True,
    )
    c = ev(lib, pid, project="p", locator={"section": "4"})  # another place is another row
    assert c["evidence_id"] != a["evidence_id"]


def test_locator_page_must_be_a_real_page_number(lib: Library, proj: str) -> None:
    pid, _ = make_paper(lib)
    for bad in (True, 1.5, 0, "x"):
        with pytest.raises(LibraryError):
            ev(lib, pid, project="p", locator={"page": bad})


# -- M4: quote matching ----------------------------------------------------------------------------------------
def quote(lib: Library, fake_rf: FakeRagflow, text: str, excerpt: str) -> dict[str, Any]:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid, [(1, text)])
    novelty.save_claims(lib, "p", [claim("C1")])
    return ev(lib, pid, project="p", excerpt=excerpt, locator={"page": 1})


def test_a_quote_must_end_on_a_word_or_number_boundary(lib: Library, fake_rf: FakeRagflow) -> None:
    text = "Our method reduces optimizer memory by 37% on all models."
    assert quote(lib, fake_rf, text, "Our method reduces optimizer memory by 3")["quote_state"] == (
        "not_found"
    )


def test_a_decimal_number_is_one_token(lib: Library, fake_rf: FakeRagflow) -> None:
    text = "The loss drops by 3.5 points on the held-out split."
    assert quote(lib, fake_rf, text, "The loss drops by 3")["quote_state"] == "not_found"


def test_a_quote_cannot_start_mid_word(lib: Library, fake_rf: FakeRagflow) -> None:
    text = "The decoder halts retrieval early whenever the confidence is high."
    assert quote(lib, fake_rf, text, "ecoder halts retrieval early whenever")["quote_state"] == (
        "not_found"
    )


def test_compound_hyphen_at_a_line_end_is_still_found(lib: Library, fake_rf: FakeRagflow) -> None:
    text = "We compare against state-of-the-\nart retrieval baselines on three sets."
    out = quote(lib, fake_rf, text, "We compare against state-of-the-art retrieval baselines")
    assert out["quote_state"] == "verified"


def test_a_word_split_by_a_line_end_hyphen_is_joined(lib: Library, fake_rf: FakeRagflow) -> None:
    text = "Better optimi-\nzation of the gate improves the final accuracy."
    out = quote(lib, fake_rf, text, "Better optimization of the gate improves the final accuracy")
    assert out["quote_state"] == "verified"


def test_hyphenation_across_a_chunk_boundary_is_joined(lib: Library, fake_rf: FakeRagflow) -> None:
    pid, vid = make_paper(lib)
    index_version(
        lib,
        fake_rf,
        vid,
        [(1, "Better optimi-"), (1, "zation of the gate improves the final accuracy.")],
    )
    novelty.save_claims(lib, "p", [claim("C1")])
    out = ev(
        lib,
        pid,
        project="p",
        excerpt="Better optimization of the gate improves",
        locator={"page": 1},
    )
    assert out["quote_state"] == "verified"


def test_two_column_reading_order_is_tried(lib: Library, fake_rf: FakeRagflow) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid, [(1, "x")])
    doc = next(iter(fake_rf.docs.values()))
    doc["chunks"] = [  # the right column starts between the two left-column chunks
        {
            "id": "a",
            "content": "The decoder halts retrieval when the",
            "positions": [[1, 50, 290, 100, 480]],
        },
        {
            "id": "r",
            "content": "Unrelated right column text.",
            "positions": [[1, 310, 560, 300, 700]],
        },
        {
            "id": "b",
            "content": "score exceeds a learned threshold.",
            "positions": [[1, 50, 290, 500, 700]],
        },
    ]
    row = lib.registry.index_documents_for_version(vid)[0]
    lib.registry.update_index_document(row["id"], chunk_count=3)
    novelty.save_claims(lib, "p", [claim("C1")])
    out = ev(
        lib,
        pid,
        project="p",
        excerpt="halts retrieval when the score exceeds a learned threshold",
        locator={"page": 1},
    )
    assert out["quote_state"] == "verified"


def test_an_elided_quote_needs_every_part_in_order(lib: Library, fake_rf: FakeRagflow) -> None:
    text = (
        "The gate reads the retriever score. It is computed once per query. "
        "Retrieval stops when the score exceeds a learned threshold."
    )
    ok = quote(
        lib, fake_rf, text, "The gate reads the retriever score [...] exceeds a learned threshold"
    )
    assert ok["quote_state"] == "verified" and ok["quote_detail"]["elided_parts"] == 2


def test_elided_parts_out_of_order_or_too_short_do_not_verify(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    text = "The gate reads the retriever score. Retrieval stops when the score exceeds a threshold."
    swapped = quote(
        lib,
        fake_rf,
        text,
        "Retrieval stops when the score exceeds ... The gate reads the retriever score",
    )
    assert swapped["quote_state"] == "not_found"
    short = quote(lib, fake_rf, text, "The gate reads the retriever score ... is")
    assert short["quote_state"] == "unverifiable"


def test_matching_ignores_case_whitespace_ligatures_and_quote_marks() -> None:
    state, _ = quotes.find_in_text("the gate final acc", "Here The  “Gate”\n ﬁnal  Acc. ends.")
    assert state == "verified"


# -- M7/M8/L6: privacy and exports ----------------------------------------------------------------------------
def test_the_review_packet_can_leave_the_proposal_out(lib: Library) -> None:
    novelty.save_claims(lib, "p", [claim("C1")], proposal="SECRET-PROPOSAL-TEXT about the plan")
    full = novelty.export_review_packet(lib, "p")
    bare = novelty.export_review_packet(lib, "p", include_proposal=False)
    assert "SECRET-PROPOSAL-TEXT" in full["text"] and full["contains_proposal"] is True
    assert "SECRET-PROPOSAL-TEXT" not in bare["text"] and bare["contains_proposal"] is False
    assert "Retrieval depth is chosen" in bare["text"]  # the claims stay


def test_library_exports_never_contain_novelty_or_annotation_text(
    lib: Library, tmp_path: Path
) -> None:
    from agent_native_research_library import annotations
    from agent_native_research_library.export.model import SelectionParams
    from agent_native_research_library.export.passport import export_passport

    sentinel = "ZZ-PRIVATE-SENTINEL-ZZ"
    pid, _ = make_paper(lib, first_public="2024-01-05")
    novelty.save_claims(lib, "p", [claim("C1", text=f"claim {sentinel}")], proposal=sentinel)
    ev(lib, pid, project="p", basis="abstract", locator={}, form="paraphrase", excerpt=sentinel)
    novelty.save_assessment(
        lib,
        expected_claim_revision=1,
        project="p",
        claim_id="C1",
        verdict="prior_art",
        closest_paper_id=pid,
        coverage_gaps=sentinel,
    )
    record_search_run(
        lib.registry,
        f"query {sentinel}",
        "online",
        OK,
        project="p",
        claim_id="C1",
        purpose="window",
    )
    annotations.save_annotation(
        lib,
        paper_id=pid,
        kind="summary",
        content={"one_line": sentinel, "problem": "p", "main_method": "m"},
        basis="abstract",
        model="haiku",
    )
    res = export_passport(
        lib, SelectionParams(paper_ids=[pid]), tmp_path / "exports", validate=False, bibtex=True
    )
    texts = [p.read_text(errors="ignore") for p in res.files.values() if Path(p).is_file()] + [
        p.read_text(errors="ignore") for p in (tmp_path / "exports").rglob("*") if p.is_file()
    ]
    assert texts and all(sentinel not in t for t in texts)


# -- M5/M6/M7: importer ----------------------------------------------------------------------------------------
def legacy_dir(tmp_path: Path, files: dict[str, str], queries: str = "") -> Path:
    root = tmp_path / "repo" / ".novelty"
    (root / "papers").mkdir(parents=True)
    for name, body in files.items():
        (root / "papers" / name).write_text(body, encoding="utf-8")
    if queries:
        (root / "queries.md").write_text(queries, encoding="utf-8")
    return root


MD_LINK = """# Routers Learn the Geometry of Their Experts

- 作者或实现者：Sagi Ahrac、Noya Hochwald
- 最早核实公开：2026-05-12
- 稳定链接：[论文或项目](https://arxiv.org/abs/2605.12476)
- 全文或源码核对：是
- 核实日期：2026-12-01 UTC

- **C4b，v1/v2 §§3–4**。对同一个已路由 token，匹配的 router 权重行收到沿相同输入方向的梯度。 [原文位置](https://arxiv.org/html/2605.12476v2#S3)
"""
INLINE = """# Optimal passage
- Authors: A B, C D
- Link: https://openaccess.thecvf.com/content/CVPR2025/html/X_Some_Paper_CVPR_2025_paper.html
- Access: abstract + introduction
- Verified on: 2026-11-30
## Evidence by claim
- [C3.1] Abstract: "minimise the number of defects" - a precedent.
- [C8.2] Same result: slowing the control parameter reduces defects.
"""
NO_DATE = """# Another
- Link: https://arxiv.org/abs/2401.00002
- Authors: E F
## C1
- note
"""


def test_importer_reads_markdown_links_chinese_meta_and_unheaded_bullets(tmp_path: Path) -> None:
    root = legacy_dir(tmp_path, {"a.md": MD_LINK})
    p = novelty_import.parse_paper_file(root / "papers" / "a.md")
    assert "skip" not in p
    assert (p["identifier"].namespace.value, p["identifier"].value) == ("arxiv", "2605.12476")
    assert p["authors"] == ["Sagi Ahrac", "Noya Hochwald"]
    assert (p["first_public"], p["verified_on"], p["basis"]) == (
        "2026-05-12",
        "2026-12-01",
        "fulltext",
    )
    [sec] = p["sections"]
    assert sec["label"] is None and len(sec["bullets"]) == 1


def test_importer_takes_labels_basis_and_dates_from_what_the_file_says(tmp_path: Path) -> None:
    root = legacy_dir(tmp_path, {"b.md": INLINE, "c.md": NO_DATE})
    b = novelty_import.parse_paper_file(root / "papers" / "b.md")
    assert b["verified_on"] == "2026-11-30"  # "Verified on: DATE"
    assert b["basis"] == "abstract"  # the 'html' in the link is not a marker
    assert [
        novelty_import._bullet_label(x, b["sections"][0]["label"])
        for x in b["sections"][0]["bullets"]
    ] == [
        "C3.1",
        "C8.2",
    ]
    c = novelty_import.parse_paper_file(root / "papers" / "c.md")
    assert c["verified_on"] is None  # unknown stays unknown


def test_unknown_check_date_is_stored_empty_and_shown_as_unknown(
    lib: Library, tmp_path: Path
) -> None:
    root = legacy_dir(tmp_path, {"c.md": NO_DATE})
    rep = novelty_import.import_legacy(lib, root, project="p", apply=True)
    assert rep["check_date_unknown"] == ["c.md"]
    with lib.registry.read() as c:
        assert c.execute("SELECT verified_on FROM novelty_evidence").fetchone()[0] is None
    novelty.save_claims(lib, "p", [claim("C1")])
    novelty_import.adopt_imported_evidence(lib, "p", "C1", "C1")
    assert "date unknown" in novelty.export_review_packet(lib, "p")["text"]


def test_importing_into_a_second_project_imports_its_evidence_too(
    lib: Library, tmp_path: Path
) -> None:
    root = legacy_dir(tmp_path, {"b.md": INLINE})
    a = novelty_import.import_legacy(lib, root, project="first", apply=True)
    b = novelty_import.import_legacy(lib, root, project="renamed", apply=True)
    assert a["evidence_added"] == b["evidence_added"] == 2
    again = novelty_import.import_legacy(lib, root, project="renamed", apply=True)
    assert (again["evidence_added"], again["evidence_already_imported"]) == (0, 2)


def test_inserting_a_bullet_adds_only_that_row(lib: Library, tmp_path: Path) -> None:
    root = legacy_dir(tmp_path, {"b.md": INLINE})
    novelty_import.import_legacy(lib, root, project="p", apply=True)
    f = root / "papers" / "b.md"
    f.write_text(
        f.read_text().replace(
            "## Evidence by claim\n", "## Evidence by claim\n- [C1] a new first bullet\n"
        )
    )
    assert novelty_import.import_legacy(lib, root, project="p", apply=True)["evidence_added"] == 1


QUERY_TABLES = """# 检索记录
本轮执行日和检索截止日均为 2026-12-01 UTC。

| 来源及窗口 | 查询式 | 主要命中 |
| --- | --- | --- |
| Web，W2 | `mixture of experts optimizer` | Khona |
| Web，H | `mixture of experts optimizer` | Khona |

## 第二轮 · 执行日 2026-12-02
| 主张 | 来源与窗口 | 查询式 | 主要命中 |
| --- | --- | --- | --- |
| C1 | Web，主窗口 | router geometry | Ahrac |

# Queries (executed 2026-11-25)
- Ouro loop language models -> Ouro 2510.25741
- Universal Transformer halting (unrestricted) -> 1807.03819
- a free text note without an arrow
"""
DATE_LINES = """# 查新检索记录（queries）
2026-11-30 | WebSearch | no limit | mean of averaged SGD iterates | 2301.02312, 2302.09376
2026-11-30 | WebSearch | 2y | mean of averaged SGD iterates | 2301.02312
2026-11-30 | WebSearch | broken
"""


def test_query_tables_with_other_headers_date_lines_and_bullets(tmp_path: Path) -> None:
    f = tmp_path / "q.md"
    f.write_text(QUERY_TABLES)
    rows, warnings = novelty_import.parse_queries(f)
    got = [(r["date"], r["query"], r["window"], r.get("claim") or "") for r in rows]
    assert got == [
        ("2026-12-01", "mixture of experts optimizer", "W2", ""),
        ("2026-12-01", "mixture of experts optimizer", "H", ""),
        ("2026-12-02", "router geometry", "主窗口", "C1"),
        ("2026-11-25", "Ouro loop language models", "", ""),
        ("2026-11-25", "Universal Transformer halting (unrestricted)", "unbounded", ""),
    ]
    assert any("1 bullet lines in queries.md are free text" in w for w in warnings)
    g = tmp_path / "d.md"
    g.write_text(DATE_LINES)
    rows, warnings = novelty_import.parse_queries(g)
    assert [r["window"] for r in rows] == ["no limit", "2y"]
    assert any("expected 5" in w for w in warnings)


def test_same_day_queries_with_different_windows_are_both_imported(
    lib: Library, tmp_path: Path
) -> None:
    root = legacy_dir(tmp_path, {}, QUERY_TABLES)
    rep = novelty_import.import_legacy(lib, root, project="p", apply=True)
    assert rep["query_rows"] == 5 and rep["queries_added"] == 5 and rep["warnings"]
    st = novelty.get_novelty_state(lib, "p")
    windows = {q["window"] for q in st["queries"] if q["query"] == "mixture of experts optimizer"}
    assert windows == {"imported: W2", "imported: H"}  # not merged into one entry
    again = novelty_import.import_legacy(lib, root, project="p", apply=True)
    assert (again["queries_added"], again["queries_already_imported"]) == (0, 5)


def test_a_paper_without_recognised_evidence_is_reported(lib: Library, tmp_path: Path) -> None:
    prose = "# T\n- 作者 X\n- [IEEE](https://doi.org/10.1109/X.2026.1)\n\nF-C1 · prose only.\n"
    root = legacy_dir(tmp_path, {"p.md": prose})
    rep = novelty_import.import_legacy(lib, root, project="p")
    assert rep["papers_usable"] == 1 and rep["papers_without_evidence"] == ["p.md"]


def test_imported_title_and_date_never_become_the_papers_metadata(
    lib: Library, tmp_path: Path
) -> None:
    from agent_native_research_library.schemas import (
        Namespace,
        PaperIdentifier,
        PaperRecord,
    )

    root = legacy_dir(
        tmp_path,
        {
            "x.md": "# Shampoo (Gupta et al. 2018) — notes\n- Authors: V G\n"
            "- Link: https://arxiv.org/abs/1802.09568\n- First public: 2019-01-01\n## C1\n- b\n"
        },
    )
    novelty_import.import_legacy(lib, root, project="p", apply=True)
    pid = lib.resolve_paper_id("arxiv:1802.09568")
    p = lib.registry.get_paper(pid)
    assert p["title"] is None and p["authors"] == [] and p["first_public_date"] is None
    st = novelty.get_novelty_state(lib, "p")
    assert st["imported_unattached"][0]["title"] == "Shampoo (Gupta et al. 2018) — notes"
    rec = PaperRecord(
        identifiers=[PaperIdentifier(namespace=Namespace.ARXIV, value="1802.09568")],
        source="arxiv",
        title="Shampoo: Preconditioned Stochastic Tensor Optimization",
        authors=["Vineet Gupta"],
    )
    lib.registry.upsert_paper(rec, "fetch:arxiv")
    assert lib.registry.get_paper(pid)["title"].startswith("Shampoo: Preconditioned")


# -- real migration path -----------------------------------------------------------------------------------------
def test_a_registry_built_by_migrations_1_to_5_upgrades_to_the_current_schema(
    tmp_path: Path,
) -> None:
    from agent_native_research_library import registry as R

    mig = Path(R.__file__).parent / "migrations"
    db = tmp_path / "r.sqlite3"
    conn = sqlite3.connect(db, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("BEGIN")
    conn.execute(
        "CREATE TABLE schema_migrations (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    for f in sorted(mig.glob("000[1-5]_*.sql")):
        for stmt in R._split_sql(f.read_text()):
            conn.execute(stmt)
        v = int(f.name[:4])
        if v == 4:
            R._backfill_ident_keys(conn)
        conn.execute("INSERT INTO schema_migrations VALUES (?, '2026-01-01T00:00:00Z')", (v,))
    conn.execute("COMMIT")
    conn.execute(
        "INSERT INTO papers (paper_id,title,authors_json,abstract,year,venue,created_at,updated_at)"
        " VALUES ('p1','T','[]','A',2020,NULL,'x','x')"
    )
    conn.execute(
        "INSERT INTO search_runs (run_id,query,mode,sources_json,created_at) "
        "VALUES ('r1','q','online','[]','x')"
    )
    conn.close()
    reg = R.Registry(db, upgrade=nullcontext, previous_uid=1234)
    with reg.read() as c:
        assert [
            r[0] for r in c.execute("SELECT version FROM schema_migrations ORDER BY 1")
        ] == list(range(1, 19))
        run = dict(c.execute("SELECT * FROM search_runs").fetchone())
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert run["project"] is None and run["window_from"] is None and run["claim_id"] is None
    assert run["task_id"] is None
    assert {"novelty_claims", "novelty_evidence", "novelty_assessments", "annotations"} <= tables
    assert reg.get_paper("p1")["title"] == "T"  # data intact


# -- L4: annotation idempotency corner cases -------------------------------------------------------------------
NOTE = {"one_line": "A", "problem": "p", "main_method": "m"}


def test_reverting_a_note_stores_a_new_revision_and_a_retry_is_idempotent(lib: Library) -> None:
    from agent_native_research_library import annotations

    pid, _ = make_paper(lib)
    kw: dict[str, Any] = {
        "paper_id": pid,
        "kind": "summary",
        "basis": "fulltext",
        "model": "haiku",
    }
    a1 = annotations.save_annotation(lib, content=NOTE, **kw)
    annotations.save_annotation(lib, content={**NOTE, "one_line": "B"}, **kw)
    a3 = annotations.save_annotation(lib, content=NOTE, **kw)  # A -> B -> A
    assert a3["duplicate"] is False and a3["revision"] == 3
    assert a3["annotation_id"] != a1["annotation_id"]
    cur = annotations.notes_for_paper(lib, pid)["items"]
    assert [i["content"]["one_line"] for i in cur] == ["A"]
    again = annotations.save_annotation(lib, content=NOTE, **kw)  # the same revert, retried
    assert again["duplicate"] is True and again["annotation_id"] == a3["annotation_id"]


def test_an_external_key_stays_idempotent_and_conflicts_inside_the_transaction(
    lib: Library,
) -> None:
    from agent_native_research_library import annotations

    pid, _ = make_paper(lib)
    kw: dict[str, Any] = {
        "paper_id": pid,
        "kind": "summary",
        "basis": "fulltext",
        "model": "haiku",
        "idempotency_key": "req-1",
    }
    a = annotations.save_annotation(lib, content=NOTE, **kw)
    assert annotations.save_annotation(lib, content=NOTE, **kw)["duplicate"] is True
    with pytest.raises(LibraryError) as e:
        annotations.save_annotation(lib, content={**NOTE, "one_line": "other"}, **kw)
    assert e.value.code == "idempotency_conflict"
    assert annotations.notes_for_paper(lib, pid)["items"][0]["annotation_id"] == a["annotation_id"]


def test_dates_already_known_cause_no_write(lib: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    from agent_native_research_library import registry as registry_mod

    pid, _ = make_paper(lib, first_public="2024-01-05")
    before = lib.registry.get_paper(pid)
    monkeypatch.setattr(registry_mod, "utcnow", lambda: "2099-01-01T00:00:00Z")  # any write shows
    lib.registry.record_dates(pid, "arxiv", [PaperDate(kind="preprint_v1", value="2024-01-05")])
    after = lib.registry.get_paper(pid)
    assert after["updated_at"] == before["updated_at"]
    assert after["dates"] == before["dates"]
    lib.registry.record_dates(pid, "arxiv", [PaperDate(kind="preprint_v1", value="2024-01-04")])
    assert lib.registry.get_paper(pid)["first_public_date"] == "2024-01-04"  # a change still lands


def test_a_known_date_is_not_rewritten_when_another_one_is_new(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_native_research_library import registry as registry_mod

    pid, _ = make_paper(lib, first_public="2024-01-05")
    known = PaperDate(kind="preprint_v1", value="2024-01-05")
    before = [d for d in lib.registry.get_paper(pid)["dates"] if d["kind"] == "preprint_v1"]
    monkeypatch.setattr(registry_mod, "utcnow", lambda: "2099-01-01T00:00:00Z")
    new = PaperDate(kind="publication", value="2025-02-02")
    lib.registry.record_dates(pid, "arxiv", [known, new])
    dates = lib.registry.get_paper(pid)["dates"]
    assert [d for d in dates if d["kind"] == "preprint_v1"] == before  # observed_at untouched
    assert any(d["kind"] == "publication" for d in dates)


def test_abstract_only_wording_wins_over_a_html_word_in_the_metadata(tmp_path: Path) -> None:
    root = legacy_dir(
        tmp_path,
        {
            "a.md": "# T\n- Link: https://arxiv.org/abs/2401.00003\n"
            "- Access: abstract only (ar5iv HTML page was blocked)\n## C1\n- b\n"
        },
    )
    p = novelty_import.parse_paper_file(root / "papers" / "a.md")
    assert p["basis"] == "abstract" and "basis_guessed" not in p


def test_a_hyphen_wrapped_quote_matches_text_wrapped_elsewhere(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    text = "Better optimi-\nzation of the gate improves the final accuracy."
    out = quote(
        lib, fake_rf, text, "Better opti-\nmization of the gate improves the final accuracy"
    )
    assert out["quote_state"] == "verified"


def test_a_completed_review_stands_beside_a_later_attempt(lib: Library, proj: str) -> None:
    def record(status: str, **over: Any) -> None:
        args = dict(
            session_family="claude",
            reviewer_family="gpt",
            reviewer_model="gpt-6.3-astra",
            reviewer_effort="xhigh",
            claim_revisions={"C1": 1},
            proposal_revision=0,
        )
        novelty.save_review(lib, project=proj, status=status, **args | over)

    def attempts(first: int) -> None:
        for n in range(first, first + 5):
            record("not_completed", reason=f"quota {n}", unresolved=[f"check claim {n}"])

    def left_open() -> list[str]:
        report = novelty.export_novelty_report(lib, proj)["text"]
        return re.findall(r"Unresolved review issue: check claim (\d+)", report)

    attempts(0)
    assert left_open() == ["4", "3", "2", "1", "0"]  # nothing has settled any of them
    record("completed", unresolved=["check claim 5"])
    assert left_open() == ["5"]
    attempts(6)
    assert left_open() == ["10", "9", "8", "7", "6", "5"]
    state = novelty.get_novelty_state(lib, proj)
    assert state["proposals"][0]["review"] == "completed"
    assert [r["stands"] for r in state["reviews"]] == [False, False, False, True]
    assert (
        "Cross-family review: completed by gpt" in novelty.export_novelty_report(lib, proj)["text"]
    )


def test_a_withdrawn_closest_paper_is_warned(lib: Library, proj: str) -> None:
    pid, _ = make_paper(lib, "2401.00001", first_public="2024-01-02")
    lib.registry.mark_withdrawn("arxiv", "2401.00001", "retracted: fabricated results")
    saved = novelty.save_assessment(
        lib,
        project=proj,
        claim_id="C1",
        expected_claim_revision=1,
        verdict="partial_overlap",
        closest_paper_id=pid,
        cutoff_date="2026-12-10",
    )
    assert any("withdrawn: retracted" in w for w in saved["warnings"])


@pytest.mark.parametrize(
    "printed, quoted, same",
    [
        ("are orthogonal for k \u0338= p, we have", "are orthogonal for k \u2260 p, we have", True),
        ("are orthogonal for k \u0338= p, we have", "are orthogonal for k = p, we have", False),
        (
            "a learning rate of 1e\u22124 for every run",
            "a learning rate of 1e-4 for every run",
            True,
        ),
        (
            "a learning rate of 1e\u22124 for every run",
            "a learning rate of 1e+4 for every run",
            False,
        ),
        ("a learning rate of 1e+4 for every run", "a learning rate of 1e-4 for every run", False),
        ("holds for each x \u2208 S of the set", "holds for each x \u2209 S of the set", False),
        ("whenever a \u2a7d b for the bound", "whenever a \u2264 b for the bound", True),
        ("whenever p \u0338< 0.05 in the test", "whenever p \u0338> 0.05 in the test", False),
        ("whenever p \u0338< 0.05 in the test", "whenever p \u226e 0.05 in the test", True),
        ("the elements of A \u222a B are kept", "the elements of A \u2229 B are kept", False),
        ("a step size of 10\u22124 for every run", "a step size of 10^4 for every run", False),
        ("a step size of 10\u22124 for every run", "a step size of 10^{-4} for every run", True),
        ("the variance over n \u2212 1 samples", "the variance over n-1 samples", True),
        ("the variance over n \u2212 1 samples", "the variance over n 1 samples", False),
        ("an accuracy of .87 on this split", "an accuracy of 87 on this split", False),
        ("found on pages 1571\u2013\n1578 of it", "found on pages 1571-1578 of it", True),
        ("in most runs \u2014 3 of 5 \u2014 it fails", "in most runs, 3 of 5, it fails", True),
        ("both GPT-4 and n \u2212 1 samples", "both GPT 4 and n-1 samples", True),
        (
            "the effect was small\u20140.3 on average",
            "the effect was small: \u22120.3 on average",
            False,
        ),
        (
            "the effect was small--0.3 on average",
            "the effect was small: \u22120.3 on average",
            False,
        ),
        (
            "the effect was small \u2013 0.3 on average",
            "the effect was small: -0.3 on average",
            False,
        ),
        ("after the COVID-19 waves had ended", "after the COVID \u221219 waves had ended", False),
        ("a change of \u22120.3 points on average", "a change of -0.3 points on average", True),
        ("a change of \u22120.3 points on average", "0.3 points on average", True),
        ("a change of \u22120.3 points on average", "- 0.3 points on average", True),
        ("with the inverse H \u22121 of the matrix", "with the inverse H^{-1} of the matrix", True),
        ("the range 5%\u201310% of the budget", "the range 5% - 10% of the budget", True),
        ("the range 5%\u201310% of the budget", "the range 5% \u221210% of the budget", False),
        ("the range 5%-10% of the budget", "the range 5% \u221210% of the budget", False),
        ("the range 5%-10% of the budget", "the range 5% 10% of the budget", False),
        ("the odds were (A)-0.2 and (B)-0.8", "the odds were (A) 0.2 and (B) 0.8", False),
        ("the odds were (A)\u20130.2 and (B)\u20130.8", "the odds were (A) 0.2 and (B) 0.8", False),
        ("we obtain f(x)-1 at every step", "we obtain f(x)\u22121 at every step", True),
        ("the term (a+b)-1 appears at each step", "-1 appears at each step", True),
        ("we obtain f(x) - 1 at every step", "we obtain f(x) 1 at every step", False),
        ("the variance over n - 1 samples", "the variance over n 1 samples", False),
        ("with a head of size 2\n- 3 dense layers", "with a head of size 2 3 dense layers", True),
        ("a learning rate of 1e \u22124 for all", "a learning rate of 1e-4 for all", True),
        ("a learning rate of 1e-4 for all runs", "a learning rate of 1e 4 for all runs", False),
        ("the variance over n \u22121 samples", "the variance over n-1 samples", True),
        ("the variance over n \u22121 samples", "the variance over n - 1 samples", True),
        ("the variance over n-1 samples", "the variance over n \u2212 1 samples", True),
        ("the variance over n-1 samples", "the variance over n \u22121 samples", False),
        ("the variance over n \u22121 samples", "the variance over n 1 samples", False),
        ("the momentum m2t \u22121 of the odd steps", "the momentum m2t-1 of the odd steps", True),
        ("a yield of 3 mol \u22121 per batch", "a yield of 3 mol^{-1} per batch", True),
        ("holds for x = \u22120.3 on average", "holds for x = - 0.3 on average", True),
        ("holds for x = \u2212 0.3 on average", "holds for x = -0.3 on average", True),
        (
            "the effect was small \u2013 0.3 on average",
            "the effect was small: \u2212 0.3 on average",
            False,
        ),
        (
            "the effect was small--0.3 on average",
            "the effect was small: \u2212 0.3 on average",
            False,
        ),
        (
            "the effect was small: \u2212 0.3 on average",
            "the effect was small \u2013 0.3 on average",
            False,
        ),
        ("with these stages:\n- 3 dense layers", "with these stages: 3 dense layers", True),
        (
            "the change in group A \u2013 0.3 points",
            "the change in group A \u22120.3 points",
            False,
        ),
        ("the change in group A \u2013 0.3 points", "the change in group A - 0.3 points", True),
        (
            "the change in group A \u22120.3 points",
            "the change in group A \u2013 0.3 points",
            False,
        ),
        ("the change in cohort 2 \u2013 0.3 points", "the change in cohort 2 -0.3 points", False),
        ("the change (n=40) \u2013 0.3 points", "the change (n=40) \u22120.3 points", False),
        ("a change of \u22120.3 points on average", "a change of - 0.3 points on average", True),
        ("a change of 0.3 points on average", "a change of - 0.3 points on average", False),
        ("it rose in all \u2014 3 of 5 only twice", "it rose in all - 3 of 5 only twice", True),
        ("it rose in all \u2014 3 of 5 only twice", "it rose in all: 3 of 5 only twice", True),
        ("we compare Qwen2.5-7B with T5-3B here", "we compare Qwen2.5 7B with T5 3B here", True),
        ("we compare Qwen2.5 7B with T5 3B here", "we compare Qwen2.5-7B with T5-3B here", True),
        ("it holds for x2-1 of the terms", "it holds for x2\u22121 of the terms", True),
        (
            "two levels of vitamin B-12 were tested",
            "two levels of vitamin B \u221212 were tested",
            False,
        ),
        (
            "in most runs, \u2013 3 of 5 \u2013 it fails",
            "in most runs, \u22123 of 5 \u2013 it fails",
            False,
        ),
        ("starting at (1, \u2212 2, 3) every time", "starting at (1, - 2, 3) every time", True),
        ("starting at (1, - 2, 3) every time", "starting at (1, 2, 3) every time", False),
        ("starting at (1 , - 2, 3) every time", "starting at (1, - 2, 3) every time", True),
        ("starting at (1, - 2, 3) every time", "starting at (1 , - 2, 3) every time", True),
        ("starting at (1 , - 2, 3) every time", "starting at (1, 2, 3) every time", False),
        ("starting at (x, - 2, 3) every time", "starting at (x, \u2212 2, 3) every time", True),
        ("starting at (x, - 2, 3) every time", "starting at (x, 2, 3) every time", False),
        ("in all (of them, - 3 of 5) it fails", "in all (of them, \u22123 of 5) it fails", False),
        ("the interval was: \u2212 0.3 to 0.1", "the interval was: - 0.3 to 0.1", True),
        ("we obtain x = - 3 units from the last step", "- 3 units from the last step", True),
        ("the change (n=40) \u2014 0.3 points", "the change (n=40)\u22120.3 points", False),
        ("the change (n=40)\u20140.3 points", "the change (n=40)\u22120.3 points", False),
        ("the change in group A\u20130.3 points", "the change in group A: \u22120.3 points", False),
        ("the change in group A\u20130.3 points", "the change in group A \u22120.3 points", False),
        (
            "two levels of vitamin B-12 were tested",
            "two levels of vitamin B: \u221212 were tested",
            False,
        ),
        (
            "the effect was small \u2013 0.3 on average",
            "the effect was small \u2212 0.3 on average",
            False,
        ),
        ("it decreased by \u2212 0.3 points", "it decreased by \u2014 0.3 points", False),
        ("a change of 0.3 points on average", "a change of \u2013 0.3 points on average", False),
        (
            "a step size of 10\u20134 for every run",
            "a step size of 10\u207b\u2074 for every run",
            True,
        ),
        (
            "we obtain x =\n- 3 units from the last step",
            "we obtain x = - 3 units from the last step",
            True,
        ),
        (
            "we obtain x =\n- 3 units from the last step",
            "we obtain x = 3 units from the last step",
            False,
        ),
        ("starting at (1,\n- 2, 3) every time", "starting at (1, - 2, 3) every time", True),
        ("starting at (1,\n- 2, 3) every time", "starting at (1, 2, 3) every time", False),
        ("a learning rate of 1e-\n4 in each run", "a learning rate of 1e\u22124 in each run", True),
        ("a learning rate of 1e-\n4 in each run", "a learning rate of 1e4 in each run", False),
        ("a step size of 10-\n4 in each run", "a step size of 104 in each run", False),
        ("the update is x-\ny in each of them", "the update is xy in each of them", False),
        ("the optimi-\nzation of x in each run", "the optimization of x in each run", True),
        ("we find that x = \u2212y in each run", "we find that x = -y in each run", True),
        ("we find that x = \u2212y in each run", "we find that x = y in each run", False),
        ("we find that x = y in each run", "we find that x = \u2212y in each run", False),
        ("we find that $x = - y$ in each run", "we find that x = \u2212y in each run", True),
        ("we find that $x = - y$ in each run", "we find that x = y in each run", False),
        ("the difference x \u2212 y in each run", "the difference x - y in each run", True),
        ("the difference x - y in each run", "the difference x \u2212 y in each run", True),
        ("the difference x - y in each run", "the difference x y in each run", False),
        ("a change of \u2212(0.15) in each run", "a change of -(0.15) in each run", True),
        ("a change of \u2212(0.15) in each run", "a change of (0.15) in each run", False),
        ("a change of -(0.15) in each run", "a change of (0.15) in each run", False),
        ("the sum of \u2212(a + b) in each run", "the sum of (a + b) in each run", False),
        ("the loss \u2212log p(x) of each run", "the loss -log p(x) of each run", True),
        ("the loss \u2212log p(x) of each run", "the loss log p(x) of each run", False),
        ("the loss $- \\log p$ of each run", "the loss \u2212log p of each run", True),
        ("the loss $- \\log p$ of each run", "the loss log p of each run", False),
        ("each step adds \u2212\u2207L to them", "each step adds \u2207L to them", False),
        (
            "the limit of each run as x \u2192 \u2212\u221e",
            "limit of each run as x \u2192 -\u221e",
            True,
        ),
        (
            "the limit of each run as x \u2192 \u2212\u221e",
            "limit of each run as x \u2192 \u221e",
            False,
        ),
        ("a gap of 1 \u2212 (\u22120.3) points", "a gap of 1 - (-0.3) points", True),
        ("a gap of 1-(-0.3) points in all", "a gap of 1 \u2212 (\u22120.3) points in all", True),
        ("a gap of 1 \u2212 (\u22120.3) points", "a gap of 1 \u2212 (0.3) points", False),
        ("a gap of 1-(-0.3) points in all", "a gap of 1-(0.3) points in all", False),
        ("a gap of 1 \u2212 (0.3) points", "a gap of 1 \u2212 (\u22120.3) points", False),
        ("a gap of 1 \u2212 (\u2212x) points in all runs", "\u2212x) points in all runs", True),
        ("a gap of 1 \u2212 (\u2212x) points in all runs", "x) points in all runs", True),
        ("a gap in all \u2013 (\u22120.3) points", "a gap in all: (\u22120.3) points", True),
        ("a gap of 1 \u2013 \u22120.3 points", "a gap of 1 \u2212 \u22120.3 points", True),
        ("a gap of 5 \u2212 \u22123 points in all", "a gap of 5--3 points in all", True),
        (
            "(rmin,+ \u2212 1)(rmin,\u2212 \u2212 1) = 1 \u2212 amin for all runs",
            "+ - 1)(rmin,- - 1) = 1 - amin for all runs",
            True,
        ),
        ("Group profile \u2013 \u2013 24.19 in all", "Group profile - - 24.19 in all", True),
        ("Group profile 5 \u2013 \u2013 24.19 in all", "Group profile 5 - - 24.19 in all", True),
        ("Group profile 5 \u2013 \u221224.19 in all", "Group profile 5 - -24.19 in all", True),
        (
            "Group profile \u2013 \u2013 24.19 in all",
            "Group profile \u2013 \u221224.19 in all",
            False,
        ),
        (
            "Group profile \u2013 \u2013 24.19 in all",
            "Group profile 5 \u2212 \u221224.19 in all",
            False,
        ),
        ("at the end of all\u20148\u00d7 as much", "at the end of all -- 8\u00d7 as much", True),
        ("at the end of all -- 8\u00d7 as much", "at the end of all\u20148\u00d7 as much", True),
        ("the gate -- (x + y) in each run", "the gate, (x + y) in each run", True),
        ("the gate \u2014 (x + y) in each run", "the gate -- (x + y) in each run", True),
        ("a state-of-the-art gate in all", "a state of the art gate in all", True),
        ("a state\u2212of\u2212the\u2212art gate in all", "a state-of-the-art gate in all", True),
        ("a state\u2212of\u2212the\u2212art gate in all", "a state of the art gate in all", True),
        ("the gate - which opens - in all", "the gate, which opens, in all", True),
        ("the gate, which opens, in all", "the gate \u2013 which opens \u2013 in all", True),
        ("with $k$-means and $k$-NN in all", "with k-means and k-NN in all", True),
        ("Table 2 - Results for all runs", "Table 2: Results for all runs", True),
        ("Table 2 - A summary for all runs", "Table 2: A summary for all runs", True),
        ("Figure 2 - (a) The loss of all", "Figure 2: (a) The loss of all", True),
        ("with the option -v for each run", "with the option v for each run", True),
        ("with these terms:\n- x is the input", "with these terms: x is the input", True),
    ],
)
def test_the_signs_of_a_formula_are_compared(printed: str, quoted: str, same: bool) -> None:
    found = quotes.find_in_text(quoted, printed)[0]
    assert found == ("verified" if same else "not_found")


def test_a_pipe_or_a_line_break_stays_inside_its_table_cell(lib: Library) -> None:
    novelty.save_claims(lib, "p", [claim("C1")])
    novelty.save_assessment(
        lib,
        project="p",
        claim_id="C1",
        expected_claim_revision=1,
        verdict="insufficient_evidence",
        unknown=["whether the rate is\nbounded by |g| \\| 2 for every step"],
        cutoff_date="2026-12-10",
    )
    report = novelty.export_novelty_report(lib, "p")["text"]
    header, row = (x for x in report.splitlines() if x.startswith(("| Claim", "| C1")))
    unescaped = re.compile(r"(?<!\\)(?:\\\\)*\|")
    assert len(unescaped.findall(row)) == len(unescaped.findall(header))
