"""Regression tests for the round-2 review findings: elided quotes, warnings that follow the
records, the query-log importer on the layouts of real projects, symbols in quotes, the read-path
back-off, one tokenisation per document, unbounded searches that end early."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agent_native_research_library import novelty, quotes, retrieval
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.schemas import PaperDate
from scripts import novelty_import
from tests.conftest import FakeRagflow
from tests.historical_search import record_search_run
from tests.unit.test_novelty import claim, ev, index_version, make_paper
from tests.unit.test_novelty_review import OK

QUOTE = "The decoder halts retrieval when the score exceeds a learned threshold"
LONG_PAPER = [
    (1, "In this paper we propose a simple gating rule for retrieval."),
    (2, "Background material about transformers and attention. " * 20),
    (9, "Limitations: the gate does not decide when to stop on long inputs."),
]


@pytest.fixture
def proj(lib: Library) -> str:
    novelty.save_claims(lib, "p", [claim("C1")])
    return "p"


def save(lib: Library, pid: str, excerpt: str, **over: Any) -> dict[str, Any]:
    return ev(lib, pid, project="p", excerpt=excerpt, **over)


# -- R2-M1: an ellipsis hides words, not a distance --------------------------------------------------
def test_elided_parts_pages_apart_are_not_found(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid, LONG_PAPER)
    r = save(lib, pid, "we propose a simple gating rule [...] decide when to stop on long inputs")
    assert r["quote_state"] == "not_found"


def test_elided_parts_close_together_verify_and_are_marked_elided(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid, LONG_PAPER)
    r = save(lib, pid, "Limitations: the gate does [...] decide when to stop on long inputs")
    assert r["quote_state"] == "verified" and r["quote_detail"]["elided_parts"] == 2
    st = novelty.get_novelty_state(lib, "p")["evidence"][0]
    assert "quote_elided" in st["flags"]
    packet = novelty.export_review_packet(lib, "p")["text"]
    assert "text check: verified (elided" in packet


def test_a_contiguous_quote_is_not_marked_elided(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)
    save(lib, pid, QUOTE)
    st = novelty.get_novelty_state(lib, "p")["evidence"][0]
    assert st["quote_state"] == "verified" and "quote_elided" not in st["flags"]
    assert "(elided" not in novelty.export_review_packet(lib, "p")["text"]


def test_only_elided_verified_excerpts_do_not_satisfy_the_verified_excerpt_warning(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    pid, vid = make_paper(lib, first_public="2024-01-01")
    index_version(lib, fake_rf, vid, LONG_PAPER)
    save(lib, pid, "Limitations: the gate does [...] decide when to stop on long inputs")
    a = novelty.save_assessment(
        lib,
        project="p",
        claim_id="C1",
        expected_claim_revision=1,
        verdict="prior_art",
        closest_paper_id=pid,
    )
    assert any("only verified excerpts" in w and "elided" in w for w in a["warnings"])
    save(lib, pid, "Limitations: the gate does not decide when to stop on long inputs")
    b = novelty.save_assessment(
        lib,
        project="p",
        claim_id="C1",
        expected_claim_revision=1,
        verdict="prior_art",
        closest_paper_id=pid,
    )
    assert not any("elided" in w or "no verbatim excerpt" in w for w in b["warnings"])


# -- R2-M2: warnings follow the records ---------------------------------------------------------------
def test_assessment_warnings_are_recomputed_after_a_quote_is_verified(
    lib: Library, fake_rf: FakeRagflow, proj: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, vid = make_paper(lib, first_public="2024-01-01")
    save(lib, pid, QUOTE)  # no parsed text yet: pending
    a = novelty.save_assessment(
        lib,
        expected_claim_revision=1,
        project="p",
        claim_id="C1",
        verdict="prior_art",
        closest_paper_id=pid,
        cutoff_date="2026-12-10",
    )
    assert any("no verbatim excerpt" in w for w in a["warnings"])
    index_version(lib, fake_rf, vid)
    novelty.verify_pending_for_version(lib, vid)
    st = novelty.get_novelty_state(lib, "p")["assessments"][0]
    assert not any("no verbatim excerpt" in w for w in st["warnings"])
    assert any("no verbatim excerpt" in w for w in st["warnings_at_save"])
    report = novelty.export_novelty_report(lib, "p")
    assert not any("no verbatim excerpt" in w for w in report["warnings"])


def test_a_quote_that_turns_out_not_to_be_in_the_text_reaches_the_warnings(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    pid, vid = make_paper(lib, first_public="2024-01-01")
    save(lib, pid, QUOTE)
    save(lib, pid, "a sentence that this paper does not contain at all")
    novelty.save_assessment(
        lib,
        expected_claim_revision=1,
        project="p",
        claim_id="C1",
        verdict="prior_art",
        closest_paper_id=pid,
        cutoff_date="2026-12-10",
    )
    index_version(lib, fake_rf, vid)
    novelty.verify_pending_for_version(lib, vid)
    report = novelty.export_novelty_report(lib, "p")
    assert any("not found" in w for w in report["warnings"])


def test_save_assessment_checks_pending_quotes_first(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    pid, vid = make_paper(lib, first_public="2024-01-01")
    save(lib, pid, QUOTE)  # pending
    index_version(lib, fake_rf, vid)  # indexed, but the hook has not run
    a = novelty.save_assessment(
        lib,
        expected_claim_revision=1,
        project="p",
        claim_id="C1",
        verdict="prior_art",
        closest_paper_id=pid,
        cutoff_date="2026-12-10",
    )
    assert not any("no verbatim excerpt" in w for w in a["warnings"])


def test_a_date_that_arrives_later_changes_the_warnings(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    pid, vid = make_paper(lib)  # no first public date yet
    index_version(lib, fake_rf, vid)
    save(lib, pid, QUOTE)
    a = novelty.save_assessment(
        lib,
        expected_claim_revision=1,
        project="p",
        claim_id="C1",
        verdict="prior_art",
        closest_paper_id=pid,
        cutoff_date="2026-12-10",
    )
    assert any("first public date is unknown" in w for w in a["warnings"])
    lib.registry.record_dates(pid, "openalex", [PaperDate(kind="publication", value="2027-03-01")])
    now = novelty.get_novelty_state(lib, "p")["assessments"][0]["warnings"]
    assert not any("is unknown" in w for w in now)
    assert any("after the cut-off" in w for w in now)


# -- R2-L1: signs and comparisons are part of a quote -------------------------------------------------
def test_flipped_signs_and_comparisons_do_not_verify(
    lib: Library, fake_rf: FakeRagflow, proj: str
) -> None:
    pid, vid = make_paper(lib)
    text = "The gain is significant (p < 0.05) and accuracy changes by −0.3 points on average."
    index_version(lib, fake_rf, vid, [(1, text)])
    assert save(lib, pid, text)["quote_state"] == "verified"
    flipped = text.replace("<", ">")
    assert save(lib, pid, flipped)["quote_state"] == "not_found"
    sign = text.replace("−0.3", "+0.3")
    assert save(lib, pid, sign)["quote_state"] == "not_found"
    ascii_minus = text.replace("−0.3", "-0.3")  # the same number written with a hyphen-minus
    assert save(lib, pid, ascii_minus)["quote_state"] == "verified"
    spaced = text.replace("p < 0.05", "p<0.05")
    assert save(lib, pid, spaced)["quote_state"] == "verified"


def test_a_compound_hyphen_is_not_a_sign(lib: Library, fake_rf: FakeRagflow, proj: str) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid, [(1, "COVID-19 and a 3-layer state-of-the-art encoder.")])
    r = save(lib, pid, "COVID 19 and a 3 layer state of the art encoder")
    assert r["quote_state"] == "verified"


# -- R2-L2: the read path backs off and does not rewrite what did not change -------------------------
def test_reads_do_not_ask_a_hung_ragflow_on_every_call(
    lib: Library, fake_rf: FakeRagflow, proj: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)
    calls = {"n": 0}

    def hung(*a: Any, **k: Any) -> Any:
        calls["n"] += 1
        raise RagflowError("GET chunks: ReadTimeout", retryable=True)

    monkeypatch.setattr(fake_rf, "list_chunks", hung)
    assert save(lib, pid, QUOTE)["quote_state"] == "pending"
    calls["n"] = 0
    for _ in range(3):
        novelty.get_novelty_state(lib, "p")
    novelty.export_novelty_report(lib, "p")
    novelty.export_review_packet(lib, "p")
    assert calls["n"] == 0  # within the back-off
    monkeypatch.setattr(novelty, "RECHECK_BACKOFF_S", 0)
    novelty.get_novelty_state(lib, "p")
    assert calls["n"] == 1  # one listing per read once the back-off is over
    # an explicit verification (CLI / index hook) never backs off
    monkeypatch.setattr(novelty, "RECHECK_BACKOFF_S", 30)
    novelty.verify_pending(lib, project="p")
    assert calls["n"] == 2


def test_an_unchanged_pending_row_is_not_rewritten_on_every_read(
    lib: Library, proj: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, _ = make_paper(lib)  # archived, never indexed: pending / not_indexed_yet
    first = save(lib, pid, QUOTE)
    assert first["quote_state"] == "pending"
    with lib.registry.read() as c:
        before = c.execute("SELECT quote_checked_at FROM novelty_evidence").fetchone()[0]
    monkeypatch.setattr(novelty, "utcnow", lambda: "2031-01-01T00:00:00Z")
    for _ in range(3):
        novelty.get_novelty_state(lib, "p")
    with lib.registry.read() as c:
        after = c.execute("SELECT quote_checked_at FROM novelty_evidence").fetchone()[0]
    assert after == before


def test_a_version_that_cannot_be_read_does_not_block_the_others(
    lib: Library, fake_rf: FakeRagflow, proj: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    p1, v1 = make_paper(lib, "2401.00001")
    p2, v2 = make_paper(lib, "2401.00002", title="Another paper")
    index_version(lib, fake_rf, v2)
    real = retrieval.fetch_chunks

    def picky(lib_: Library, doc: dict[str, Any], timeout: float | None = None) -> Any:
        if doc["version_id"] == v1:
            raise RagflowError("dataset is not registered", retryable=False)
        return real(lib_, doc, timeout)

    index_version(lib, fake_rf, v1)
    monkeypatch.setattr(retrieval, "fetch_chunks", picky)
    a = save(lib, p1, QUOTE)
    b = save(lib, p2, QUOTE)
    assert a["quote_state"] == "pending" and a["quote_detail"]["reason"] == "index_unavailable"
    assert b["quote_state"] == "verified"


# -- R2-L3: a document is tokenised once per verification run ----------------------------------------
def test_the_document_is_tokenised_once_for_many_rows(
    lib: Library, fake_rf: FakeRagflow, proj: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, vid = make_paper(lib)
    for i in range(12):
        save(lib, pid, f"a quote that is not in the text number {i}")
    pages = [(1 + i // 5, f"chunk {i} words alpha beta gamma {i}") for i in range(40)]
    index_version(lib, fake_rf, vid, pages)
    doc = next(iter(fake_rf.docs.values()))
    for i, ch in enumerate(doc["chunks"]):  # two columns, so both reading orders are tried
        col = i % 2
        ch["positions"] = [
            [1 + i // 5, 50 + 260 * col, 290 + 260 * col, (i % 5) * 40, (i % 5) * 40 + 30]
        ]
    wide = {"n": 0}
    real = quotes.hays

    def counting(texts: list[str], hard: bool = False) -> Any:
        if len(texts) > 10:
            wide["n"] += 1
        return real(texts, hard)

    monkeypatch.setattr(quotes, "hays", counting)
    novelty.verify_pending_for_version(lib, vid)
    assert wide["n"] == 2  # the two reading orders, once, for all 12 rows
    with lib.registry.read() as c:
        states = {r[0] for r in c.execute("SELECT quote_state FROM novelty_evidence")}
    assert states == {"not_found"}


# -- R2-L4: an unbounded search must reach the cut-off year -------------------------------------------


def test_a_recorded_unbounded_run_that_ended_early_does_not_support_no_equivalent_found(
    lib: Library, proj: str
) -> None:
    record_search_run(
        lib.registry,
        "q",
        "online",
        OK,
        project="p",
        claim_id="C1",
        purpose="unbounded",
        window_from=None,
        window_to=2015,
        cutoff_date="2026-12-10",
        created_at="2026-12-01T10:00:00Z",
    )
    from agent_native_research_library.search_receipts import SearchReceipt, record

    record(
        lib,
        "p",
        SearchReceipt(
            receipt_id="early",
            task_id="sample",
            query="q",
            source="arxiv",
            purpose="unbounded",
            cutoff_date="2026-12-10",
            window_to=2015,
            claim_id="C1",
            claim_revision=1,
            status="ok",
            count=0,
        ),
    )
    r = novelty.save_assessment(
        lib,
        project="p",
        claim_id="C1",
        expected_claim_revision=1,
        verdict="no_equivalent_found",
        cutoff_date="2026-12-10",
    )
    assert any("no unbounded search" in w for w in r["warnings"])

    record(
        lib,
        "p",
        SearchReceipt(
            receipt_id="current",
            task_id="sample",
            query="q2",
            source="arxiv",
            purpose="unbounded",
            cutoff_date="2026-12-10",
            claim_id="C1",
            claim_revision=1,
            status="ok",
            count=0,
        ),
    )
    r2 = novelty.save_assessment(
        lib,
        project="p",
        claim_id="C1",
        expected_claim_revision=1,
        verdict="no_equivalent_found",
        cutoff_date="2026-12-10",
    )
    assert not any("no unbounded search" in w for w in r2["warnings"])


# -- R2-M3: the query logs of the latent-* projects --------------------------------------------------
LBR = """# Queries

## 第 1–5 轮 · 执行日及截止日 2026-11-25 UTC

主窗口 2024-11-25 至 2026-11-25。近期预印本窗口 2026-05-25 至 2026-11-25。

| 主张 | 来源与窗口 | 查询式 | 主要命中 |
| --- | --- | --- | --- |
| C1 | Web，近两年 | gated retrieval early exit after:2024-11-25 | A, B |
| C2 | Web，不限起始年份 | confidence threshold decoding | C |

## 第 6–10 轮 · 执行日及截止日 2026-11-28 UTC

主窗口 2024-11-28 至 2026-11-28。

| 主张 | 来源与窗口 | 查询式 | 主要命中 |
| --- | --- | --- | --- |
| C3 | Web，近六个月 | answer path check | D |
"""

SMR = """# Queries

## 2026-11-28 proposal A

| 主张 | 来源及窗口 | 查询式 | 主要命中 |
| --- | --- | --- | --- |
| A-C1 | Web，近两年 | graph reasoning verifier | X |
| A-C1 | Web，不限起始年份 | KBQA query graph constraint join | Y |
| A-C2 | Web，近六个月 | answer path grounding check | Z |
| A-C3 | Web，历史 | staged semantic parsing | W |
"""


def parse(tmp_path: Path, text: str) -> tuple[list[dict[str, Any]], list[str]]:
    f = tmp_path / "queries.md"
    f.write_text(text)
    return novelty_import.parse_queries(f)


def test_a_window_start_is_not_the_run_date(tmp_path: Path) -> None:
    rows, warnings = parse(tmp_path, LBR)
    assert [r["date"] for r in rows] == ["2026-11-25", "2026-11-25", "2026-11-28"]
    assert [r["cutoff"] for r in rows] == ["2026-11-25", "2026-11-25", "2026-11-28"]
    assert not any("before their own cut-off" in w for w in warnings)


def test_only_a_run_date_sets_the_run_date(tmp_path: Path) -> None:
    text = """## 第 1 轮 · 执行日及截止日 2026-11-25 UTC

窗口起点 2024-11-25（仅供参考）

| 主张 | 来源与窗口 | 查询式 | 主要命中 |
| --- | --- | --- | --- |
| C1 | Web，近两年 | first window query text | A |

主窗口 2024-11-28 至 2026-12-01，执行日 2026-12-01

| 主张 | 来源与窗口 | 查询式 | 主要命中 |
| --- | --- | --- | --- |
| C2 | Web，近两年 | second window query text | B |
"""
    rows, _ = parse(tmp_path, text)
    # a single date without a word for "executed" is not the run date; a range is never one
    assert [r["date"] for r in rows] == ["2026-11-25", "2026-12-01"]


def test_unrestricted_wording_is_unbounded(tmp_path: Path) -> None:
    rows, _ = parse(tmp_path, LBR)
    assert [novelty_import._purpose(r["window"]) for r in rows] == ["window", "unbounded", "window"]


def test_a_data_row_that_mentions_query_is_not_a_header(tmp_path: Path) -> None:
    rows, warnings = parse(tmp_path, SMR)
    assert len(rows) == 4 and warnings == []
    assert [r["claim"] for r in rows] == ["A-C1", "A-C1", "A-C2", "A-C3"]
    assert all(r["window"] and r["hits"] for r in rows)
    assert {r["date"] for r in rows} == {"2026-11-28"}


def test_a_run_date_before_the_cutoff_is_reported(tmp_path: Path) -> None:
    text = """## Queries — cutoff 2026-12-01

2026-10-01 run

| date | query | window | hits |
| --- | --- | --- | --- |
| 2026-10-01 | some query text here | 2y | x |
"""
    rows, warnings = parse(tmp_path, text)
    assert len(rows) == 1
    assert any("run date before their own cut-off" in w for w in warnings)


def test_an_empty_claim_label_is_stored_as_unlabelled_and_cannot_be_adopted(
    lib: Library, proj: str, tmp_path: Path
) -> None:
    root = tmp_path / "repo" / ".novelty"
    (root / "papers").mkdir(parents=True)
    (root / "papers" / "a.md").write_text(
        "# Some Paper\n- Authors: A, B\n- Link: https://arxiv.org/abs/2401.00001\n"
        "- Verified on 2026-11-30 (abstract)\n- Sec. 3 states the rule.\n"
    )
    novelty_import.import_legacy(lib, root, project="p", apply=True)
    with lib.registry.read() as c:
        rows = c.execute("SELECT claim_label FROM novelty_evidence").fetchall()
    assert [r[0] for r in rows] == [None]
    state = novelty.get_novelty_state(lib, "p")
    assert state["imported_unattached"][0]["claim_labels"] == ["(unlabelled)"]
    with pytest.raises(LibraryError):
        novelty_import.adopt_imported_evidence(lib, "p", "", "C1")


# -- nit: known dates do not take the writer lock -------------------------------------------------------
def test_recording_known_dates_does_not_write(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, _ = make_paper(lib)
    dates = [PaperDate(kind="publication", value="2025-06-11")]
    assert lib.registry.record_dates(pid, "openalex", dates) == 1

    def no_write() -> Any:
        raise AssertionError("the writer lock was taken")

    monkeypatch.setattr(lib.registry, "write", no_write)
    assert lib.registry.record_dates(pid, "openalex", dates) == 1
    assert lib.registry.get_paper(pid)["first_public_date"] == "2025-06-11"
