"""Library-owned novelty check records (ADR 0010): claims, evidence + quote verification,
assessments, reviews, the query ledger, state and exports."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import respx
from fastmcp import Client
from fastmcp.exceptions import ToolError

from agent_native_research_library import annotations, mcp_server, novelty, service
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.schemas import (
    Namespace,
    PaperIdentifier,
    PaperRecord,
    SearchPage,
)
from agent_native_research_library.worker import Worker
from tests.conftest import PINNED, FakeRagflow, make_pdf
from tests.unit.test_ingest import drain, mock_arxiv

ABSTRACT = (
    "We introduce a confidence-gated early exit for retrieval-augmented decoding. "
    "The gate reads the retriever score and stops retrieval once it is high."
)
FULLTEXT = [
    (1, "Section 3.2 describes the gate. The decoder halts retrieval when the score"),
    (2, "exceeds a learned threshold, and otherwise continues with the next passage."),
    (3, "Table 4 reports the ﬁnal accuracy on three benchmarks."),
]


def claim(cid: str = "C1", **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "claim_id": cid,
        "kind": "mechanism",
        "text": "Retrieval depth is chosen by retriever confidence.",
        "conditions": ["a decision rule over retriever scores", "stops retrieval early"],
    }
    base.update(over)
    return base


def make_paper(
    lib: Library,
    ident: str = "2401.00001",
    *,
    archived: bool = True,
    abstract: str | None = ABSTRACT,
    title: str = "Confidence-gated retrieval",
    first_public: str | None = None,
) -> tuple[str, str]:
    reg = lib.registry
    rec = PaperRecord(
        identifiers=[PaperIdentifier(namespace=Namespace.ARXIV, value=ident)],
        source="arxiv",
        title=title,
        abstract=abstract,
        authors=["A. Author", "B. Author"],
    )
    pid = reg.upsert_paper(rec, "t").paper_id
    vid = reg.ensure_pending_version(pid, "arxiv", "v1", None, {})
    if archived:
        vid, _ = reg.attach_artifact(
            vid,
            digest=(ident.replace(".", "") + "b" * 64)[:64],
            path="x",
            size=1,
            final_url="u",
            retrieved_at="2026-01-01T00:00:00Z",
            warnings=[],
            license_=None,
        )
    if first_public:
        reg.record_dates(pid, "arxiv", [novelty_date(first_public)])
    return pid, vid


def novelty_date(value: str) -> Any:
    from agent_native_research_library.schemas import PaperDate

    return PaperDate(kind="preprint_v1", value=value)


def index_version(
    lib: Library,
    fake_rf: FakeRagflow,
    vid: str,
    pages: list[tuple[int, str]] | None = None,
    *,
    state: str = "indexed",
) -> None:
    """Give a version an indexed RAGFlow document with the given (page, text) chunks."""
    reg = lib.registry
    ds = fake_rf.create_dataset("papers-test", "ref")
    reg.put_dataset("papers-test", ds["id"], "fp", dict(PINNED))
    row = reg.ensure_index_document(vid, "papers-test", "fp", f"{vid}.pdf")
    doc_id = f"doc-{vid[:6]}"
    chunks = [
        {"id": f"{doc_id}-{i}", "content": text, "positions": [[page, 0, 1, 0, 1]]}
        for i, (page, text) in enumerate(pages if pages is not None else FULLTEXT)
    ]
    fake_rf.docs[doc_id] = {
        "name": f"{vid}.pdf",
        "dataset": ds["id"],
        "status": "COMPLETED",
        "polls": 0,
        "chunks": chunks,
    }
    reg.update_index_document(
        row["id"], ragflow_doc_id=doc_id, state=state, chunk_count=len(chunks)
    )


def ev(lib: Library, pid: str, **over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "project": "demo",
        "claim_id": "C1",
        "paper_id": pid,
        "excerpt": "The decoder halts retrieval when the score exceeds a learned threshold",
        "locator": {"section": "3.2", "page": 1},
        "basis": "fulltext",
        "form": "verbatim",
        "agent": "main",
        "model": "claude-opus-5-5",
    }
    args.update(over)
    return novelty.save_evidence(lib, **args)


@pytest.fixture
def project(lib: Library) -> str:
    novelty.save_claims(lib, "demo", [claim("C1"), claim("C2", kind="finding", hypothesis=True)])
    return "demo"


def code_of(exc: pytest.ExceptionInfo[LibraryError]) -> str:
    return exc.value.code


# -- claims -----------------------------------------------------------------------------------------
def test_claims_are_revisioned_and_unchanged_claims_stay(lib: Library) -> None:
    r1 = novelty.save_claims(lib, "demo", [claim("C1")], proposal="Use confidence to stop early.")
    assert r1["claims"] == [{"claim_id": "C1", "revision": 1, "status": "new"}]
    assert r1["proposal_revision"] == 1
    r2 = novelty.save_claims(lib, "demo", [claim("C1")], proposal="Use confidence to stop early.")
    assert r2["claims"][0] == {"claim_id": "C1", "revision": 1, "status": "unchanged"}
    assert r2["proposal_revision"] == 1
    r3 = novelty.save_claims(lib, "demo", [claim("C1", text="Another statement.")])
    assert r3["claims"][0] == {"claim_id": "C1", "revision": 2, "status": "revised"}
    r4 = novelty.save_claims(lib, "demo", [claim("C1", text="Another statement.", conditions=[])])
    assert r4["claims"][0]["revision"] == 3  # conditions are part of the claim
    r5 = novelty.save_claims(
        lib, "demo", [claim("C1", text="Another statement.", conditions=[], hypothesis=True)]
    )
    assert r5["claims"][0]["revision"] == 4  # so is the hypothesis flag
    r6 = novelty.save_claims(lib, "demo", [], proposal="A new proposal text.")
    assert r6["proposal_revision"] == 2


def test_claims_are_never_deleted(lib: Library, project: str) -> None:
    novelty.save_claims(lib, project, [claim("C3")])  # saving a different set leaves C1, C2
    ids = [c["claim_id"] for c in novelty.get_novelty_state(lib, project)["claims"]]
    assert ids == ["C1", "C2", "C3"]


@pytest.mark.parametrize(
    "bad,code",
    [
        ({"project": "../x"}, "invalid_argument"),
        ({"project": ""}, "invalid_argument"),
        ({"project": "a b"}, "invalid_argument"),
    ],
)
def test_project_label_is_a_plain_label(lib: Library, bad: dict[str, str], code: str) -> None:
    with pytest.raises(LibraryError) as e:
        novelty.save_claims(lib, bad["project"], [claim()])
    assert code_of(e) == code


@pytest.mark.parametrize(
    "claims",
    [
        [claim("C 1")],
        [claim("")],
        [claim("C1"), claim("C1")],
        [claim("C1", kind="idea")],
        [claim("C1", text="")],
        [claim("C1", text="x" * 1001)],
        [claim("C1", conditions=["c"] * 13)],
        [claim("C1", conditions="not a list")],
        [{**claim("C1"), "verdict": "prior_art"}],  # judgements do not belong to a claim
        ["not an object"],
    ],
)
def test_claim_validation(lib: Library, claims: list[Any]) -> None:
    with pytest.raises(LibraryError) as e:
        novelty.save_claims(lib, "demo", claims)
    assert code_of(e) == "invalid_argument"
    assert novelty.get_novelty_state(lib, "demo")["claims"] == []  # nothing half-saved


def test_claim_text_loses_control_characters(lib: Library) -> None:
    novelty.save_claims(lib, "demo", [claim(text="gate\x00 by\x1b score")])
    assert novelty.get_novelty_state(lib, "demo")["claims"][0]["text"] == "gate by score"


def test_projects_do_not_see_each_other(lib: Library, project: str) -> None:
    assert novelty.get_novelty_state(lib, "other")["claims"] == []


# -- evidence: basis, locator, links --------------------------------------------------------------
def test_fulltext_evidence_needs_an_archived_pdf(lib: Library, project: str) -> None:
    pid, _ = make_paper(lib, archived=False)
    with pytest.raises(LibraryError) as e:
        ev(lib, pid)
    assert code_of(e) == "basis_unsupported"
    out = ev(lib, pid, basis="abstract", locator={}, excerpt="stops retrieval once it is high")
    assert out["basis"] == "abstract" and out["version_id"] is None


def test_fulltext_evidence_for_an_unarchived_version_is_refused(lib: Library, project: str) -> None:
    pid, archived_vid = make_paper(lib)
    v2 = lib.registry.ensure_pending_version(
        pid, "arxiv", "v2", None, {}
    )  # a version never fetched
    with pytest.raises(LibraryError) as e:
        ev(lib, pid, version_id=v2)
    assert code_of(e) == "basis_unsupported"
    assert ev(lib, pid, version_id=archived_vid)["version_id"] == archived_vid


def test_fulltext_evidence_needs_a_location(lib: Library, project: str) -> None:
    pid, _ = make_paper(lib)
    for loc in ({}, None, {"note": "somewhere"}):
        with pytest.raises(LibraryError) as e:
            ev(lib, pid, locator=loc)
        assert code_of(e) == "locator_required"


@pytest.mark.parametrize(
    "locator", [{"chapter": "3"}, {"page": "three"}, {"page": 0}, {"section": "x" * 200}, "3.2"]
)
def test_locator_validation(lib: Library, project: str, locator: Any) -> None:
    pid, _ = make_paper(lib)
    with pytest.raises(LibraryError) as e:
        ev(lib, pid, locator=locator)
    assert code_of(e) == "invalid_argument"


def test_evidence_links_must_exist(lib: Library, project: str) -> None:
    pid, _ = make_paper(lib)
    other, other_vid = make_paper(lib, "2401.00002")
    with pytest.raises(LibraryError) as e:
        ev(lib, pid, claim_id="C9")
    assert code_of(e) == "not_found"
    with pytest.raises(LibraryError) as e:
        ev(lib, "arxiv:2402.99999")
    assert code_of(e) == "not_found"
    with pytest.raises(LibraryError) as e:
        ev(lib, pid, version_id=other_vid)  # a version of another paper
    assert code_of(e) == "not_found"


@pytest.mark.parametrize(
    "over",
    [
        {"basis": "memory"},
        {"form": "summary"},
        {"excerpt": ""},
        {"excerpt": "x" * 1501},
        {"verified_on": "yesterday"},
        {"verified_on": "2026-13-40"},
    ],
)
def test_evidence_field_validation(lib: Library, project: str, over: dict[str, Any]) -> None:
    pid, _ = make_paper(lib)
    with pytest.raises(LibraryError) as e:
        ev(lib, pid, **over)
    assert code_of(e) == "invalid_argument"


def test_evidence_records_the_claim_revision_and_flags_become_stale(
    lib: Library, project: str
) -> None:
    pid, _ = make_paper(lib)
    out = ev(lib, pid, form="paraphrase", excerpt="The gate stops retrieval early.")
    assert out["claim_revision"] == 1
    novelty.save_claims(lib, project, [claim("C1", text="Retrieval is stopped by confidence.")])
    flags = [e["flags"] for e in novelty.get_novelty_state(lib, project)["evidence"]]
    assert flags == [["claim_revised"]]


# -- evidence: quote verification ------------------------------------------------------------------
def test_paraphrase_is_never_machine_checked(lib: Library, project: str) -> None:
    pid, _ = make_paper(lib)
    out = ev(lib, pid, form="paraphrase", excerpt="Says something the paper never says verbatim.")
    assert out["quote_state"] == "not_applicable"


def test_abstract_quote_is_checked_against_the_stored_abstract(lib: Library, project: str) -> None:
    pid, _ = make_paper(lib)
    kw = {"basis": "abstract", "locator": {}}
    ok = ev(lib, pid, excerpt="CONFIDENCE-gated   early exit", **kw)
    assert ok["quote_state"] == "verified" and ok["quote_detail"]["against"] == "stored abstract"
    bad = ev(lib, pid, excerpt="the gate learns a threshold from validation data", **kw)
    assert bad["quote_state"] == "not_found"


def test_abstract_quote_without_stored_abstract_waits_for_one(lib: Library, project: str) -> None:
    """An abstract can arrive with a later metadata update: the row stays pending, then verifies."""
    pid, _ = make_paper(lib, abstract=None)
    excerpt = "The gate reads the retriever score and stops retrieval once it is high"
    out = ev(lib, pid, basis="abstract", locator={}, excerpt=excerpt)
    assert out["quote_state"] == "pending"
    assert out["quote_detail"] == {"reason": "no_stored_abstract"}
    rec = PaperRecord(
        identifiers=[PaperIdentifier(namespace=Namespace.ARXIV, value="2401.00001")],
        source="arxiv",
        abstract=f"We introduce X. {excerpt}.",
    )
    lib.registry.upsert_paper(rec, "fetch:arxiv")
    state = novelty.get_novelty_state(lib, "demo")["evidence"][0]
    assert state["quote_state"] == "verified"


def test_short_excerpt_cannot_be_verified(lib: Library, project: str) -> None:
    pid, _ = make_paper(lib)
    out = ev(lib, pid, basis="abstract", locator={}, excerpt="early exit")
    assert out["quote_state"] == "unverifiable"
    assert out["quote_detail"] == {"reason": "excerpt_too_short"}


def test_fulltext_quote_stays_pending_until_the_version_is_indexed(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    pid, vid = make_paper(lib)
    out = ev(lib, pid)
    assert out["quote_state"] == "pending"
    index_version(lib, fake_rf, vid)
    novelty.verify_pending_for_version(lib, vid)  # what the index job runs when it finishes
    state = novelty.get_novelty_state(lib, project)["evidence"][0]
    assert state["quote_state"] == "verified"


def test_fulltext_quote_found_in_parsed_text_reports_pages(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)
    out = ev(lib, pid)
    assert out["quote_state"] == "verified"
    assert out["quote_detail"]["pages_found"] == [1, 2]  # the quote crosses a chunk boundary
    assert out["quote_detail"]["locator_page_matches"] is True
    wrong = ev(lib, pid, locator={"page": 3})
    assert wrong["quote_state"] == "verified"
    assert wrong["quote_detail"]["locator_page_matches"] is False  # found, but not on that page


def test_fulltext_quote_missing_from_parsed_text(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)
    out = ev(lib, pid, excerpt="The decoder never stops retrieving in any setting")
    assert out["quote_state"] == "not_found"
    assert out["quote_detail"]["against"] == "parsed text"
    flags = novelty.get_novelty_state(lib, project)["evidence"][0]["flags"]
    assert "quote_not_found" in flags


def test_incomplete_chunk_list_never_condemns_a_quote(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    """RAGFlow returned fewer chunks than were indexed: a missing quote proves nothing."""
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)
    [row] = lib.registry.index_documents_for_version(vid)
    lib.registry.update_index_document(row["id"], chunk_count=9)
    gone = ev(lib, pid, excerpt="The decoder never stops retrieving in any setting")
    assert gone["quote_state"] == "pending"  # may become decidable once the list is complete
    assert gone["quote_detail"] == {"reason": "chunk_list_incomplete"}
    assert ev(lib, pid)["quote_state"] == "verified"  # a hit is still a hit


def test_quote_occurring_twice_reports_every_page(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    pid, vid = make_paper(lib)
    line = "The gate stops retrieval when confidence is high."
    index_version(lib, fake_rf, vid, [(1, line), (2, "other text here"), (5, line)])
    out = ev(lib, pid, excerpt=line, locator={"page": 5})
    assert out["quote_detail"]["pages_found"] == [1, 5]
    assert out["quote_detail"]["occurrences"] == 2
    assert out["quote_detail"]["locator_page_matches"] is True


def test_quote_spanning_a_chunk_boundary_is_found(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)
    out = ev(
        lib, pid, excerpt="when the score exceeds a learned threshold, and otherwise continues"
    )
    assert out["quote_state"] == "verified"


def test_quote_matching_ignores_case_ligatures_quotes_and_hyphenation(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid, [(1, "The “gate” is high-\nlighted: the ﬁnal accuracy.")])
    out = ev(lib, pid, excerpt='the "gate" is highlighted: the final accuracy')
    assert out["quote_state"] == "verified"


def test_ragflow_outage_leaves_quotes_pending_not_failed(
    lib: Library, fake_rf: FakeRagflow, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)

    def boom(*a: Any, **k: Any) -> Any:
        raise RagflowError("down", retryable=True)

    monkeypatch.setattr(fake_rf, "list_chunks", boom)
    out = ev(lib, pid)
    assert out["quote_state"] == "pending"
    assert out["quote_detail"]["reason"] == "ragflow_unavailable"


def test_failed_parse_leaves_the_quote_pending_until_a_reparse(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid, state="parse_failed")
    out = ev(lib, pid)
    assert out["quote_state"] == "pending"
    assert out["quote_detail"] == {"reason": "parse_failed"}
    [row] = lib.registry.index_documents_for_version(vid)
    lib.registry.update_index_document(row["id"], state="indexed")  # a successful retry
    assert novelty.verify_pending(lib)["states"] == {"verified": 1}


def test_verification_after_indexing_never_raises(
    lib: Library, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("anything")

    monkeypatch.setattr(novelty, "verify_pending", boom)
    novelty.verify_pending_for_version(lib, "no-such-version")  # must not propagate


def test_verify_pending_is_limited_to_its_project(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    pid, vid = make_paper(lib)
    novelty.save_claims(lib, "second", [claim("C1")])
    ev(lib, pid)
    ev(lib, pid, project="second")
    index_version(lib, fake_rf, vid)
    assert novelty.verify_pending(lib, project="demo") == {"checked": 1, "states": {"verified": 1}}
    assert novelty.verify_pending(lib) == {"checked": 1, "states": {"verified": 1}}


@respx.mock
def test_finishing_an_index_job_verifies_pending_quotes(lib: Library, fake_rf: FakeRagflow) -> None:
    """The real worker path: fetch, archive, quote recorded while indexing is still pending, then
    the index job finishes and the quote is checked against the parsed chunks."""
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    service.fetch_paper(lib, "arxiv:2402.12345", wait=False)
    w = Worker(lib)
    assert w.run_once()  # the fetch job: the PDF is archived, the index job is queued
    pid = lib.resolve_paper_id("arxiv:2402.12345")
    version = lib.registry.get_paper(pid)["versions"][0]
    assert version["digest"] and version["state"] != "indexed"
    novelty.save_claims(lib, "demo", [claim("C1")])
    out = ev(lib, pid, excerpt="chunk 1 text chunk 2 text", locator={"page": 2})
    assert out["quote_state"] == "pending"
    drain(lib)
    with lib.registry.read() as c:  # straight from the table: reading the state would recheck
        assert c.execute("SELECT quote_state FROM novelty_evidence").fetchone()[0] == "verified"
    row = novelty.get_novelty_state(lib, "demo")["evidence"][0]
    assert row["quote_state"] == "verified"
    missing = ev(lib, pid, excerpt="text the parser never produced")
    assert missing["quote_state"] == "not_found"


# -- assessments --------------------------------------------------------------------------------------
def assess(lib: Library, **over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "project": "demo",
        "claim_id": "C1",
        "verdict": "insufficient_evidence",
        "unknown": ["whether the gate is learned"],
        "cutoff_date": "2026-12-10",
    }
    args.update(over)
    return novelty.save_assessment(lib, **args)


@pytest.mark.parametrize(
    "over",
    [
        {"verdict": "novel"},
        {"claim_id": "C9"},
        {"claim_id": "bad id"},
        {"cutoff_date": "next week"},
        {"verdict": "prior_art"},  # needs closest_paper_id
        {"verdict": "partial_overlap"},
        {"covered": ["x"] * 21},
        {"covered": "not a list"},
        {"closest_paper_id": "arxiv:2402.99999", "verdict": "prior_art"},
    ],
)
def test_assessment_validation(lib: Library, project: str, over: dict[str, Any]) -> None:
    with pytest.raises(LibraryError):
        assess(lib, **over)


def test_assessment_revisions_and_staleness(lib: Library, project: str) -> None:
    a1 = assess(lib)
    a2 = assess(lib, verdict="no_equivalent_found")
    assert (a1["revision"], a2["revision"]) == (1, 2)
    st = novelty.get_novelty_state(lib, project)
    assert [(a["revision"], a["stale"]) for a in st["assessments"]] == [(2, False)]
    novelty.save_claims(lib, project, [claim("C1", text="A different claim now.")])
    assert novelty.get_novelty_state(lib, project)["assessments"][0]["stale"] is True


def test_assessment_warns_when_the_closest_paper_has_no_evidence(
    lib: Library, project: str
) -> None:
    pid, _ = make_paper(lib)
    out = assess(lib, verdict="prior_art", closest_paper_id=pid)
    assert "no recorded evidence for the closest paper on this claim revision" in out["warnings"]


def test_assessment_warns_about_abstract_only_and_missing_quotes(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    pid, vid = make_paper(lib)
    ev(lib, pid, basis="abstract", locator={}, excerpt="stops retrieval once it is high")
    out = assess(lib, verdict="partial_overlap", closest_paper_id=pid)
    assert "the evidence for the closest paper is abstract-only" in out["warnings"]
    index_version(lib, fake_rf, vid)
    ev(lib, pid, excerpt="The decoder never stops retrieving in any setting")
    out2 = assess(lib, verdict="partial_overlap", closest_paper_id=pid)
    assert any("not found in its parsed text" in w for w in out2["warnings"])


def test_assessment_with_good_evidence_has_no_warnings(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    pid, vid = make_paper(lib, first_public="2024-01-05")
    index_version(lib, fake_rf, vid)
    ev(lib, pid)
    out = assess(lib, verdict="prior_art", closest_paper_id=pid)
    assert out["warnings"] == []


def test_no_equivalent_found_warns_without_searches(lib: Library, project: str) -> None:
    out = assess(lib, verdict="no_equivalent_found")
    assert any(
        "no online search in which at least one source answered" in w for w in out["warnings"]
    )
    lib.registry.record_search_run(
        "q",
        "online",
        [{"source": "arxiv", "status": "ok"}],
        project="demo",
        claim_id="C1",
        purpose="window",
        window_from=2024,
        window_to=2026,
        cutoff_date="2026-12-10",
    )
    out = assess(lib, verdict="no_equivalent_found")
    assert any("unbounded" in w for w in out["warnings"])
    lib.registry.record_search_run(
        "q2",
        "online",
        [{"source": "arxiv", "status": "ok"}],
        project="demo",
        claim_id="C1",
        purpose="unbounded",
        cutoff_date="2026-12-10",
    )
    assert assess(lib, verdict="no_equivalent_found")["warnings"] == []


# -- reviews ----------------------------------------------------------------------------------------------
def test_same_family_review_cannot_be_completed(lib: Library, project: str) -> None:
    with pytest.raises(LibraryError) as e:
        novelty.save_review(
            lib,
            project=project,
            status="completed",
            session_family="claude",
            reviewer_family="claude",
            reviewer_model="claude-opus-5-5",
            reviewer_effort="high",
        )
    assert code_of(e) == "same_family_review"


@pytest.mark.parametrize(
    "over",
    [
        {"reviewer_family": None},
        {"reviewer_model": None},
        {"reviewer_effort": None},
        {"session_family": None},
        {"reviewer_family": "llama"},
        {"status": "done"},
    ],
)
def test_completed_review_records_who_reviewed(
    lib: Library, project: str, over: dict[str, Any]
) -> None:
    args: dict[str, Any] = {
        "project": project,
        "status": "completed",
        "session_family": "claude",
        "reviewer_family": "gpt",
        "reviewer_model": "gpt-6.2-sol",
        "reviewer_effort": "high",
    }
    args.update(over)
    with pytest.raises(LibraryError):
        novelty.save_review(lib, **args)


def test_review_states_and_unresolved(lib: Library, project: str) -> None:
    with pytest.raises(LibraryError):
        novelty.save_review(lib, project=project, status="not_completed")  # needs a reason
    novelty.save_review(lib, project=project, status="not_completed", reason="codex not installed")
    novelty.save_review(
        lib,
        project=project,
        status="completed",
        session_family="claude",
        reviewer_family="gpt",
        reviewer_model="gpt-6.2-sol",
        reviewer_effort="high",
        unresolved=["Paper X may anticipate C1"],
    )
    reviews = novelty.get_novelty_state(lib, project)["reviews"]
    assert [r["status"] for r in reviews] == ["completed", "not_completed"]  # newest first
    assert reviews[0]["reviewer_model"] == "gpt-6.2-sol"


# -- query ledger ------------------------------------------------------------------------------------------
def test_ledger_fields_validation(lib: Library, project: str) -> None:
    f = novelty.ledger_fields(lib, project=None, claim_id=None, purpose=None, cutoff_date=None)
    assert f == {}
    for kw in ({"claim_id": "C1"}, {"purpose": "window"}, {"cutoff_date": "2026-01-01"}):
        with pytest.raises(LibraryError):  # attribution needs a project
            novelty.ledger_fields(
                lib,
                **{"project": None, "claim_id": None, "purpose": None, "cutoff_date": None, **kw},
            )
    with pytest.raises(LibraryError) as e:
        novelty.ledger_fields(lib, project=project, claim_id="C9", purpose=None, cutoff_date=None)
    assert code_of(e) == "not_found"
    with pytest.raises(LibraryError):
        novelty.ledger_fields(lib, project=project, claim_id="C1", purpose="whim", cutoff_date=None)
    ok = novelty.ledger_fields(
        lib, project=project, claim_id="C1", purpose="window", cutoff_date=None
    )
    assert ok["project"] == "demo" and ok["cutoff_date"] == novelty.today()


def _arxiv_page(*ids: str) -> SearchPage:
    recs = [
        PaperRecord(
            identifiers=[PaperIdentifier(namespace=Namespace.ARXIV, value=i)],
            source="arxiv",
            title=f"Paper {i}",
            year=2025,
        )
        for i in ids
    ]
    return SearchPage(provider="arxiv", query="q", records=recs)


@pytest.fixture
def fake_arxiv(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from agent_native_research_library.search import arxiv

    state: dict[str, Any] = {"fail": False, "page": _arxiv_page("2501.00001", "2501.00002")}

    async def search(self: Any, query: str, flt: Any, limit: int, cursor: Any) -> SearchPage:
        from agent_native_research_library.search.base import ProviderError

        if state["fail"]:
            raise ProviderError("arxiv down", retryable=True)
        return state["page"]

    async def aclose(self: Any) -> None:
        return None

    monkeypatch.setattr(arxiv.ArxivProvider, "search", search)
    monkeypatch.setattr(arxiv.ArxivProvider, "aclose", aclose)
    return state


@pytest.mark.asyncio
async def test_search_online_joins_the_ledger_only_with_a_project(
    lib: Library, project: str, fake_arxiv: dict[str, Any]
) -> None:
    await service.search_online(lib, "plain query", sources=["arxiv"])
    assert novelty.get_novelty_state(lib, project)["queries"] == []
    out = await service.search_online(
        lib,
        "confidence gated retrieval",
        sources=["arxiv"],
        filters={"year_from": 2024, "year_to": 2026},
        project=project,
        claim_id="C1",
        purpose="window",
        cutoff_date="2026-12-10",
    )
    assert out["sources"][0]["status"] == "ok"
    [q] = novelty.get_novelty_state(lib, project)["queries"]
    assert (
        q["claim_id"],
        q["last_purpose"],
        q["window_from"],
        q["window_to"],
        q["cutoff_date"],
    ) == (
        "C1",
        "window",
        2024,
        2026,
        "2026-12-10",
    )
    assert q["sources_ok"] == ["arxiv"] and q["sources_failed"] == [] and q["runs"] == 1
    with lib.registry.read() as c:
        top = json.loads(
            c.execute("SELECT top_hits_json FROM search_runs WHERE project='demo'").fetchone()[0]
        )
    assert [h["id"] for h in top] == ["arxiv:2501.00001", "arxiv:2501.00002"]


@pytest.mark.asyncio
async def test_failed_source_is_recorded_as_not_searched(
    lib: Library, project: str, fake_arxiv: dict[str, Any]
) -> None:
    fake_arxiv["fail"] = True
    await service.search_online(
        lib, "gated retrieval", sources=["arxiv"], project=project, claim_id="C1", purpose="window"
    )
    [q] = novelty.get_novelty_state(lib, project)["queries"]
    assert q["sources_ok"] == [] and q["sources_failed"] == ["arxiv"]
    assert "NOT searched there" in novelty.export_novelty_report(lib, project)["text"]
    assert q["last_full_run"] is None  # nothing was ever searched completely
    fake_arxiv["fail"] = False  # the same query, later, succeeds: no longer reported as failed
    await service.search_online(
        lib, "Gated Retrieval ", sources=["arxiv"], project=project, claim_id="C1", purpose="window"
    )
    [q] = novelty.get_novelty_state(lib, project)["queries"]
    assert q["runs"] == 2 and q["sources_ok"] == ["arxiv"] and q["sources_failed"] == []
    assert q["last_full_run"] == q["last_run"]


def test_a_later_failure_is_not_hidden_by_an_earlier_success(lib: Library, project: str) -> None:
    """Resuming must start from the last run in which every source answered: a failed source on
    the latest run means that window was not searched there, whatever an older run achieved."""
    reg = lib.registry
    ok = [{"source": "arxiv", "status": "ok"}, {"source": "openalex", "status": "ok"}]
    bad = [{"source": "arxiv", "status": "ok"}, {"source": "openalex", "status": "failed"}]
    kw = {"project": "demo", "claim_id": "C1", "purpose": "window"}
    reg.record_search_run("gated retrieval", "online", ok, created_at="2026-10-01T10:00:00Z", **kw)
    reg.record_search_run("gated retrieval", "online", bad, created_at="2026-12-01T10:00:00Z", **kw)
    [q] = novelty.get_novelty_state(lib, project)["queries"]
    assert q["last_run"] == "2026-12-01" and q["last_full_run"] == "2026-10-01"
    assert q["sources_failed"] == ["openalex"]  # the October success does not cover December
    assert q["sources_ok"] == ["arxiv"]  # the latest attempt of each source decides
    assert q["sources"]["openalex"] == {
        "latest": "failed",
        "last_ok": "2026-10-01",
        "runs_ok": 1,
        "runs_failed": 1,
    }
    reg.record_search_run("gated retrieval", "online", ok, created_at="2026-12-09T10:00:00Z", **kw)
    [q] = novelty.get_novelty_state(lib, project)["queries"]
    assert q["last_full_run"] == "2026-12-09" and q["sources_failed"] == []


@pytest.mark.asyncio
async def test_search_online_rejects_bad_attribution_before_searching(
    lib: Library, project: str, fake_arxiv: dict[str, Any]
) -> None:
    with pytest.raises(LibraryError):
        await service.search_online(lib, "q", sources=["arxiv"], claim_id="C1")  # no project
    with pytest.raises(LibraryError):
        await service.search_online(lib, "q", sources=["arxiv"], project=project, claim_id="C7")
    assert novelty.get_novelty_state(lib, project)["queries"] == []


# -- state ----------------------------------------------------------------------------------------------------
def test_state_tells_a_new_run_what_exists(lib: Library, project: str) -> None:
    lib.cfg.agents.search_model = "sonnet"
    pid, vid = make_paper(lib, first_public="2024-01-05")
    ev(lib, pid, form="paraphrase", excerpt="The gate stops retrieval early.")
    st = novelty.get_novelty_state(lib, project)
    assert st["subagent"] == {
        "agent": "literature-search",
        "model": "sonnet",
        "effort": "medium",
        "max_parallel": 3,
    }
    c1 = next(c for c in st["claims"] if c["claim_id"] == "C1")
    assert c1["evidence_count"] == 1 and c1["queries_run"] == 0
    assert st["evidence"][0]["first_public_date"] == "2024-01-05"
    assert st["evidence"][0]["title"] == "Confidence-gated retrieval"


def test_state_flags_abstract_only_and_newer_versions(lib: Library, project: str) -> None:
    pid, vid = make_paper(lib)
    ev(lib, pid, form="paraphrase", excerpt="x covers it")
    ev(lib, pid, basis="abstract", locator={}, excerpt="stops retrieval once it is high")
    v2 = lib.registry.ensure_pending_version(pid, "arxiv", "v2", None, {})
    lib.registry.attach_artifact(
        v2,
        digest="c" * 64,
        path="y",
        size=1,
        final_url="u",
        retrieved_at="2026-02-01T00:00:00Z",
        warnings=[],
        license_=None,
    )
    flags = {e["basis"]: e["flags"] for e in novelty.get_novelty_state(lib, project)["evidence"]}
    assert "abstract_only" in flags["abstract"]
    assert "newer_version_archived" in flags["fulltext"]


# -- exports --------------------------------------------------------------------------------------------------------
def test_review_packet_has_claims_and_evidence_but_no_verdicts_or_notes(
    lib: Library, fake_rf: FakeRagflow, project: str
) -> None:
    pid, vid = make_paper(lib, first_public="2024-01-05")
    index_version(lib, fake_rf, vid)
    novelty.save_claims(
        lib, project, [], proposal="Stop retrieval when the retriever is confident."
    )
    ev(lib, pid)
    assess(lib, verdict="prior_art", closest_paper_id=pid, covered=["VERDICT-MARKER-COVERED"])
    annotations.save_annotation(
        lib,
        paper_id=pid,
        kind="summary",
        basis="fulltext",
        model="claude-haiku-5-5",
        agent="paper-note",
        content={
            "one_line": "NOTE-MARKER one line",
            "problem": "p",
            "main_method": "m",
            "key_claims": [],
            "datasets_metrics": [],
            "limitations": "",
            "language": "en",
        },
    )
    pk = novelty.export_review_packet(lib, project)
    text = pk["text"]
    assert "Stop retrieval when the retriever is confident." in text
    assert "**C1**" in text and "condition: a decision rule over retriever scores" in text
    assert "https://arxiv.org/abs/2401.00001" in text and "first public 2024-01-05" in text
    assert "The decoder halts retrieval" in text and "text check: verified" in text
    assert "prior_art" not in text and "VERDICT-MARKER" not in text and "NOTE-MARKER" not in text
    assert pk["excludes"] == "verdicts, session conclusions and model-written notes"
    assert (pk["claims"], pk["papers"], pk["evidence"]) == (2, 1, 1)


def test_review_packet_subset_and_errors(lib: Library, project: str) -> None:
    only = novelty.export_review_packet(lib, project, ["C2"])
    assert "**C2**" in only["text"] and "**C1**" not in only["text"]
    assert "(hypothesis)" in only["text"] and "(none recorded)" in only["text"]
    with pytest.raises(LibraryError):
        novelty.export_review_packet(lib, project, ["C9"])
    with pytest.raises(LibraryError):
        novelty.export_review_packet(lib, "empty")


def test_report_draft_covers_table_coverage_and_warnings(lib: Library, project: str) -> None:
    pid, _ = make_paper(lib, first_public="2024-01-05")
    assess(
        lib,
        verdict="partial_overlap",
        closest_paper_id=pid,
        covered=["a decision rule"],
        remaining=["learned threshold"],
        locator={"section": "3.2"},
    )
    lib.registry.record_search_run(
        "gated retrieval",
        "online",
        [{"source": "arxiv", "status": "ok"}, {"source": "openalex", "status": "failed"}],
        project="demo",
        claim_id="C1",
        purpose="window",
        window_from=2024,
        window_to=2026,
        cutoff_date="2026-12-10",
    )
    novelty.save_review(lib, project=project, status="not_completed", reason="codex missing")
    rep = novelty.export_novelty_report(lib, project)
    t = rep["text"]
    assert "| C1 | partial_overlap |" in t and "section 3.2" in t
    assert "| C2 | (not assessed) |" in t
    assert "Cut-off date(s): 2026-12-10" in t
    assert "2024–2026: 1 queries" in t and "arxiv answered 1/1" in t
    assert "openalex answered 0/1 — NOT searched there" in t  # failed sources are named
    assert "NOT COMPLETED — codex missing" in t
    assert any("no recorded evidence" in w for w in rep["warnings"])


def test_report_names_a_completed_review(lib: Library, project: str) -> None:
    novelty.save_review(
        lib,
        project=project,
        status="completed",
        session_family="claude",
        reviewer_family="gpt",
        reviewer_model="gpt-6.2-sol",
        reviewer_effort="high",
    )
    t = novelty.export_novelty_report(lib, project)["text"]
    assert "completed by gpt / gpt-6.2-sol (effort high); session family claude" in t


# -- the library's own exports never read novelty records ----------------------------------------------------
def test_passport_bibtex_and_pdf_exports_do_not_touch_novelty_tables() -> None:
    """Project records are not access control but they are private working material: the
    exporters (ARS passport, BibTeX, PDF bundle) must stay incapable of including them."""
    import pathlib

    from agent_native_research_library import export

    for f in pathlib.Path(export.__file__).parent.glob("*.py"):
        text = f.read_text().replace("from __future__ import annotations", "")
        for word in ("novelty", "annotation"):
            assert word not in text.lower(), f"{f.name} mentions {word}"


# -- MCP surface ------------------------------------------------------------------------------------------------------
@pytest.fixture
def mcp_lib(lib: Library, monkeypatch: pytest.MonkeyPatch) -> Library:
    monkeypatch.setattr(mcp_server, "_lib", lib)
    return lib


@pytest.mark.asyncio
async def test_mcp_roundtrip_and_error_codes(mcp_lib: Library) -> None:
    pid, _ = make_paper(mcp_lib)
    async with Client(mcp_server.mcp) as c:
        r = await c.call_tool(
            "save_claims", {"project": "demo", "claims": [claim("C1")], "proposal": "p"}
        )
        assert r.data["claims"][0]["status"] == "new"
        e = await c.call_tool(
            "save_evidence",
            {
                "project": "demo",
                "claim_id": "C1",
                "paper_id": pid,
                "excerpt": "stops retrieval once it is high",
                "locator": {},
                "basis": "abstract",
                "form": "verbatim",
            },
        )
        assert e.data["quote_state"] == "verified"
        st = await c.call_tool("get_novelty_state", {"project": "demo"})
        assert st.data["claims"][0]["evidence_count"] == 1
        a = await c.call_tool(
            "save_assessment",
            {"project": "demo", "claim_id": "C1", "verdict": "insufficient_evidence"},
        )
        assert a.data["verdict"] == "insufficient_evidence"
        pk = await c.call_tool("export_review_packet", {"project": "demo"})
        assert "Novelty review packet" in pk.data["text"]
        rv = await c.call_tool(
            "save_review", {"project": "demo", "status": "not_completed", "reason": "no codex"}
        )
        assert rv.data["status"] == "not_completed"
        rep = await c.call_tool("export_novelty_report", {"project": "demo"})
        assert "Novelty report draft" in rep.data["text"]
        with pytest.raises(ToolError, match="^same_family_review: "):
            await c.call_tool(
                "save_review",
                {
                    "project": "demo",
                    "status": "completed",
                    "session_family": "gpt",
                    "reviewer_family": "gpt",
                    "reviewer_model": "m",
                    "reviewer_effort": "high",
                },
            )
        with pytest.raises(ToolError, match="^not_found: "):
            await c.call_tool(
                "save_assessment", {"project": "demo", "claim_id": "C9", "verdict": "prior_art"}
            )


# -- migration 0007 ------------------------------------------------------------------------------------------------
def test_migration_0007_on_a_populated_registry(tmp_path: Any) -> None:
    from agent_native_research_library.registry import Registry

    path = tmp_path / "r.sqlite"
    reg = Registry(path)
    pid = reg.upsert_paper(
        PaperRecord(
            identifiers=[PaperIdentifier(namespace=Namespace.ARXIV, value="2402.00001")],
            source="arxiv",
            title="T",
            abstract="A",
        ),
        "t",
    ).paper_id
    old = reg.record_search_run("an old query", "online", [{"source": "arxiv", "status": "ok"}])
    with reg.write() as c:  # a registry as it was at version 6, with data in it
        undo_0008(c)
        for t in (
            "novelty_reviews",
            "novelty_assessments",
            "novelty_evidence",
            "novelty_claims",
            "novelty_proposals",
        ):
            c.execute(f"DROP TABLE {t}")
        c.execute("DROP INDEX search_runs_project")
        for col in (
            "project",
            "claim_id",
            "purpose",
            "window_from",
            "window_to",
            "cutoff_date",
            "top_hits_json",
        ):
            c.execute(f"ALTER TABLE search_runs DROP COLUMN {col}")
        c.execute("DELETE FROM schema_migrations WHERE version=7")
    again = Registry(path)
    assert again.get_paper(pid)["title"] == "T"
    with again.read() as c:
        row = c.execute(
            "SELECT query, project, claim_id FROM search_runs WHERE run_id=?", (old,)
        ).fetchone()
        assert (row["query"], row["project"], row["claim_id"]) == ("an old query", None, None)
        assert c.execute("SELECT COUNT(*) FROM novelty_claims").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 9
    again.record_search_run("new", "online", [], project="p", claim_id="C1", purpose="window")


def undo_0008(c: Any) -> None:
    """Turn a registry back into one at version 7 (what a backup taken before 0008 holds)."""
    for t in ("dossier_citations", "dossiers", "library_meta", "search_run_papers"):
        c.execute(f"DROP TABLE {t}")
    c.execute("DROP INDEX search_runs_task")
    c.execute("ALTER TABLE search_runs DROP COLUMN task_id")
    for t in ("novelty_claims", "novelty_reviews"):
        c.execute(f"DROP INDEX {t}_proposal")
        c.execute(f"ALTER TABLE {t} DROP COLUMN proposal_id")
    c.execute("DROP TABLE novelty_proposals")
    c.execute(
        "CREATE TABLE novelty_proposals (project TEXT NOT NULL, revision INTEGER NOT NULL, "
        "text TEXT NOT NULL, agent TEXT, model TEXT, created_at TEXT NOT NULL, "
        "PRIMARY KEY (project, revision))"
    )
    c.execute("DELETE FROM schema_migrations WHERE version=8")


def test_records_have_database_level_guards(lib: Library, project: str) -> None:
    """Enumerations are enforced by the schema as well as by the service layer."""
    import sqlite3

    with lib.registry.write() as c:
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "INSERT INTO novelty_claims (project,claim_id,revision,kind,text,conditions_json,created_at)"
                " VALUES ('p','C1',1,'idea','x','[]','t')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "INSERT INTO novelty_reviews (review_id,project,status,unresolved_json,created_at)"
                " VALUES ('r','p','pending','[]','t')"
            )
        with pytest.raises(sqlite3.IntegrityError):
            c.execute(
                "INSERT INTO novelty_assessments (assessment_id,project,claim_id,claim_revision,revision,"
                "verdict,covered_json,remaining_json,unknown_json,cutoff_date,warnings_json,created_at)"
                " VALUES ('a','p','C1',1,1,'novel','[]','[]','[]','2026-01-01','[]','t')"
            )


# -- shipped integration files ----------------------------------------------------------------------------------------
ROOT = Path(__file__).resolve().parents[2]


def test_literature_search_subagent_is_least_privilege_and_follows_the_config(
    tmp_path: Path,
) -> None:
    from agent_native_research_library import agents_install
    from agent_native_research_library.config import AgentsConfig, Config

    text = agents_install.render_literature_search(
        AgentsConfig(search_model="sonnet", search_effort="high")
    )
    front = text.split("---")[1]
    assert "model: sonnet\neffort: high\n" in front
    tools = next(line for line in front.splitlines() if line.startswith("tools:"))
    for forbidden in (
        "Bash",
        "Write",
        "Edit",
        "WebFetch",
        "WebSearch",
        "Agent",
        "save_evidence",
        "save_claims",
        "save_assessment",
        "save_review",
        "export_",
    ):
        assert forbidden not in tools, forbidden
    assert "mcp__research-library__search_online" in tools
    assert (ROOT / "integrations/claude/agents/literature-search.md").read_text() == (
        agents_install.render_literature_search(Config().agents)
    )
    out = agents_install.install(AgentsConfig(), tmp_path / "agents")
    assert [Path(o["file"]).name for o in out] == [
        "paper-note.md",
        "literature-search.md",
        "literature-scout.md",
    ]
    assert {o["action"] for o in out} == {"written"}


async def test_skill_is_named_apart_from_the_owners_novelty_check_and_matches_the_tools(
    mcp_lib: Library,
) -> None:
    import re

    skill_dir = ROOT / "skills" / "novelty-check-lib"
    text = (skill_dir / "SKILL.md").read_text()
    assert re.search(r"^name: novelty-check-lib$", text, re.M)  # never shadows novelty-check
    assert (skill_dir / "LICENSE").read_text().startswith("MIT License")
    async with Client(mcp_server.mcp) as c:
        registered = {t.name for t in await c.list_tools()}
    called = set(re.findall(r"`([a-z_]+)\(", text))
    assert {"get_novelty_state", "save_claims", "save_evidence", "save_assessment"} <= called
    assert called <= registered, sorted(called - registered)  # no tool the server lacks
    for name in ("export_review_packet", "export_novelty_report", "save_review"):
        assert name in text
    # the subagent definition only uses tools that exist
    sub = (ROOT / "integrations/claude/agents/literature-search.md").read_text()
    used = set(re.findall(r"mcp__research-library__([a-z_]+)", sub))
    assert used <= registered, sorted(used - registered)


def test_default_config_has_a_positive_parallel_limit() -> None:
    from agent_native_research_library.config import AgentsConfig

    assert AgentsConfig().max_parallel_search == 3
    with pytest.raises(ValueError):
        AgentsConfig(max_parallel_search=0)
