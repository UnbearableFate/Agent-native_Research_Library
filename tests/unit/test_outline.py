"""read_paper(outline=True): the headings and captions of a pinned version, to find what to read.
An outline is navigation, never a read: nothing is recorded and it carries no text to cite."""

from __future__ import annotations

import inspect
import json
import os
import shutil
import time
import tracemalloc
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client

from agent_native_research_library import mcp_server, native_text, outline, retrieval
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.worker import Worker
from tests import native_fixtures as F
from tests.conftest import FakeRagflow
from tests.unit.test_native_extraction import ingest
from tests.unit.test_text_snapshots import import_snapshot

ROOT = Path(__file__).resolve().parents[2]

# Each page holds the lines a real paper produced and the heuristics must tell apart (see the
# comments); page 6 is empty (a gap).
PAGES: list[list[str]] = [
    [
        "Abstract",
        "We study an optimizer for hidden layers and report its gains.",
        "1 Introduction",
        "Orthogonalized updates were proposed for matrix parameters and",
        "Figure 3 shows the loss curves of every run in this study.",  # a mention, not a caption
        "1 Baseline 2.734 2.812",  # a table row, not a heading
    ],
    [
        "2 Method",
        "2.1 Update rule",
        "The update is orthogonalized by a Newton-Schulz iteration with",
        "five steps and a fixed set of coefficients for all matrices.",
        "Figure 1: Validation loss of the optimizer and the baseline at",  # wraps: runs on
        "one billion parameters.",
        "Algorithm 1 Orthogonalized momentum",
        "Algorithm 2 presents the distributed variant of the update.",  # a mention
        "4 Layers",  # a table cell that would hide sections 3 and 4 if it were kept
    ],
    [
        "3 Experiments",
        "3.1 Setup",
        "We train every model on the same data with the same budget and",
        "1. Compute the norm of each row",  # a numbered list, not section 1
        "2. Scale each element",
        "A Transformer encoder",  # a letter line before the references: not appendix A
        "Table 1: Final loss after one thousand steps for each optimizer",
        "Table 1. We use this setup for every later comparison as well.",  # a wrapped mention
    ],
    [
        "3 Experiments",  # a running header
        "4 Results",
        "4.1 Main results",
        "Table 2: Hyperparameters of every run",
        "Fig. 2 | Loss against wall-clock time for all runs",
        "The gain holds at every scale we tried and for both batch sizes.",
        "5 Conclusion",
        "References",
        "J. Kaplan, S. McCandlish, T. Henighan",  # an author line, not appendix J
    ],
    [
        "A Proofs",
        "A.1 Convergence",
        "H Number of attention heads",  # a notation table, not appendices H and D
        "D Model dimension",
        "B Additional experiments",
        "Appendix E for more details.",  # prose, not a heading
        "2 Method 3",  # a contents entry with its page number
    ],
    [],
]
EXPECTED = [
    {"page": 1, "headings": ["Abstract", "1 Introduction"], "captions": []},
    {
        "page": 2,
        "headings": ["2 Method", "2.1 Update rule"],
        "captions": [
            {
                "label": "Figure 1",
                "kind": "figure",
                "text": "Figure 1: Validation loss of the optimizer and the baseline at one "
                "billion parameters.",
            },
            {
                "label": "Algorithm 1",
                "kind": "algorithm",
                "text": "Algorithm 1 Orthogonalized momentum",
            },
        ],
    },
    {
        "page": 3,
        "headings": ["3 Experiments", "3.1 Setup"],
        "captions": [
            {
                "label": "Table 1",
                "kind": "table",
                "text": "Table 1: Final loss after one thousand steps for each optimizer",
            }
        ],
    },
    {
        "page": 4,
        "headings": ["4 Results", "4.1 Main results", "5 Conclusion", "References"],
        "captions": [
            {"label": "Table 2", "kind": "table", "text": "Table 2: Hyperparameters of every run"},
            {
                "label": "Figure 2",
                "kind": "figure",
                "text": "Fig. 2 | Loss against wall-clock time for all runs",
            },
        ],
    },
    {
        "page": 5,
        "headings": ["A Proofs", "A.1 Convergence", "B Additional experiments"],
        "captions": [],
    },
]


# thirty pages of one heading and two captions: an outline of several windows
LONG = [
    [
        f"{k} Results on the {'abcdefghij'[k % 10]}{'klmnopqrst'[k // 10]} benchmark",
        f"Figure {k}: Loss of run {k} against the tokens seen at every scale",
        f"Table {k}: Settings of run {k} and its baseline at every scale",
    ]
    for k in range(1, 31)
]


@pytest.fixture(scope="module")
def outline_pdf() -> bytes:
    return F.lines_pdf(PAGES)


@pytest.fixture(scope="module")
def long_pdf() -> bytes:
    return F.lines_pdf(LONG)


def observations(lib: Library) -> int:
    with lib.registry.read() as c:
        return c.execute("SELECT COUNT(*) FROM observations").fetchone()[0]


# -- the heuristics -------------------------------------------------------------------------
def test_the_outline_of_the_fixture_text() -> None:
    texts = [(n, "\n".join(lines) or None) for n, lines in enumerate(PAGES, 1)]
    assert outline.pages(texts) == (EXPECTED, None, None)


def test_a_missed_heading_costs_half_a_step_and_never_hides_the_rest() -> None:
    texts = [(1, "2 Related work\n2.1 Optimizers\n3.1 Setup\n4 Results\n4 Layers\n4.1 Scaling")]
    [row] = outline.pages(texts).entries
    # "1" and "3" were missed; "4 Layers" repeats the current number and costs nothing else
    assert row["headings"] == [
        "2 Related work",
        "2.1 Optimizers",
        "3.1 Setup",
        "4 Results",
        "4 Layers",
        "4.1 Scaling",
    ]


def test_captions_keep_the_document_style() -> None:
    page = "\n".join(
        [
            "Figure 1. Loss curves of all runs.",
            "Figure 2. Throughput of all runs.",
            "Figure 2: a stray line in another style",  # the minority style is dropped
            "TABLE IV",  # a caption whose title is on the next line
            "Tables 1 and 2 list the settings.",
            "Figure 3 shows the gap.",
        ]
    )
    [row] = outline.pages([(1, page)]).entries
    assert [c["text"] for c in row["captions"]] == [
        "Figure 1. Loss curves of all runs.",
        "Figure 2. Throughput of all runs.",
        "TABLE IV",
    ]


def test_an_entry_is_bounded_and_counts_the_rest() -> None:
    page = "\n".join(
        f"Table {k}: Settings of run {k}, " + "described at length " * 6 for k in range(1, 41)
    )
    [row] = outline.pages([(1, page)]).entries
    listed = [c["label"] for c in row["captions"]]
    assert listed == [f"Table {k}" for k in range(1, len(listed) + 1)]  # in document order
    assert row["more"] == 40 - len(listed) > 0
    assert len(json.dumps(row, ensure_ascii=False)) <= outline.ENTRY_CHARS


def sized(n: int, size: int) -> dict[str, Any]:
    """A page entry whose JSON is exactly ``size`` characters."""
    e: dict[str, Any] = {"page": n, "headings": [""], "captions": []}
    e["headings"][0] = "x" * (size - len(json.dumps(e)))
    return e


def test_a_window_counts_its_whole_json() -> None:
    entries = [sized(n, 399) for n in range(1, 9)]
    shown, nxt = outline.window(entries, "page", 1, 2000)
    # five entries are 1,995 characters, but 2,005 with the brackets and separators
    assert [e["page"] for e in shown] == [1, 2, 3, 4] and nxt == 5
    assert len(json.dumps(shown, ensure_ascii=False)) <= 2000
    with pytest.raises(ValueError, match="max_chars >= 2000"):
        outline.window(entries, "page", 1, outline.WINDOW_MIN - 1)
    biggest = [sized(1, outline.ENTRY_CHARS), sized(2, 50)]
    shown, nxt = outline.window(biggest, "page", 1, 2000)  # the largest entry always fits
    assert len(shown) == 1 and nxt == 2 and len(json.dumps(shown)) == outline.WINDOW_MIN
    shown, nxt = outline.window([sized(1, 1000), sized(2, 997)], "page", 1, 2000)
    assert len(shown) == 1 and nxt == 2  # 2,001 characters with the brackets
    shown, nxt = outline.window(entries, "page", 7, 2000)
    assert [e["page"] for e in shown] == [7, 8] and nxt is None


def test_long_captions_are_cut_at_a_word() -> None:
    words = " ".join(f"word{k}" for k in range(60))
    [row] = outline.pages([(1, f"Figure 1: {words}")]).entries
    text = row["captions"][0]["text"]
    assert len(text) <= outline.ITEM_CHARS + 2 and text.endswith(" …")
    assert text[:-2].split()[-1] in words.split()


def test_markdown_lines_take_linear_time_and_long_headings_are_clipped() -> None:
    n = 200_000  # the earlier patterns took minutes on lines like these
    started = time.perf_counter()
    for text, heading in [
        ("# X" + " " * n + "Y", "# X …"),
        ("X" + " " * n + "Y\n---", "X …"),
        ("## R" + " " * n + "[#](#r)", "## R"),
        ("# " + "x" * n, "# " + "x" * (outline.ITEM_CHARS - 2) + " …"),
    ]:
        [row] = outline.lines(text, markdown=True).entries
        assert row["headings"] == [heading]
    assert time.perf_counter() - started < 1.0


def test_the_examination_stops_before_a_candidate_beyond_the_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(outline, "CANDIDATES_MAX", 5)
    found = outline.lines("\n".join(f"# h{k}" for k in range(1, 9)), markdown=True)
    assert [e["line"] for e in found.entries] == [1, 2, 3, 4, 5]
    assert (found.stop, found.limit) == (6, "candidates")
    exact = outline.lines(
        "\n".join([*(f"# h{k}" for k in range(1, 6)), "Prose.", "More."]), markdown=True
    )
    assert len(exact.entries) == 5 and exact.stop is None  # exactly the limit, then prose
    found = outline.pages(
        [(1, "1 Intro\n2 Method"), (2, "3 Results\n4 Scaling\n5 Ablation\n6 Limits")]
    )
    page_1 = {"page": 1, "headings": ["1 Intro", "2 Method"], "captions": []}
    assert found == ([page_1], 2, "candidates")  # a page is examined whole or not at all
    found = outline.pages(
        [(1, "1 Intro\n2 Method"), (2, "3 Results\n4 Scaling\nFive."), (3, "Prose.")]
    )
    assert len(found.entries) == 2 and found.stop is None


def test_the_examination_stops_after_too_many_lines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outline, "LINES_MAX", 10)
    found = outline.lines("# A\n" + "\n" * 20 + "# B", markdown=True)
    assert [e["line"] for e in found.entries] == [1] and (found.stop, found.limit) == (11, "lines")
    assert outline.lines("# A" + "\n" * 9 + "# B", markdown=True).stop is None  # exactly ten
    found = outline.pages([(1, "1 Intro\n" + "x\n" * 5), (2, "2 Method\n" + "y\n" * 5)])
    assert [e["page"] for e in found.entries] == [1] and (found.stop, found.limit) == (2, "lines")


def test_a_sparse_snapshot_costs_bounded_time_and_memory() -> None:
    texts = ["# A\n" + "\n" * 4_000_000 + "# B", "# A\n" + "  \n" * 1_000_000 + "# B"]
    for text in texts:
        started = time.perf_counter()
        tracemalloc.start()
        try:
            found = outline.lines(text, markdown=True)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        assert [e["line"] for e in found.entries] == [1] and found.limit == "lines"
        # no list of millions of lines; a suffix beyond the limit is never even sliced
        assert peak < 1_000_000 and time.perf_counter() - started < 2.0


def test_a_unicode_lookalike_is_no_caption_and_breaks_nothing() -> None:
    text = "FİGURE 1: Example summary of all the results\nfıgure 2: Another\nFigure 3: Fine"
    for found in (outline.pages([(1, text)]), outline.lines(text, markdown=True)):
        assert [c["label"] for e in found.entries for c in e["captions"]] == ["Figure 3"]


def test_snapshot_lines_keep_repeated_titles_and_nested_fences() -> None:
    text = "# Baseline\n## Results[#](#results)\n# Variant\n## Results[#](#results-1)"
    assert [(e["line"], e["headings"]) for e in outline.lines(text, markdown=True).entries] == [
        (1, ["# Baseline"]),
        (2, ["## Results"]),
        (3, ["# Variant"]),
        (4, ["## Results"]),
    ]
    text = "\n".join(
        [
            "~~~text",
            "```",  # a backtick line inside a tilde fence closes nothing
            "# False",
            "~~~",
            "# Real",  # 5
            "Figure 1: Real figure",  # 6
            "````md",
            "# Also false",
            "```",  # shorter than its opening fence
            "````",
            "## Last",  # 11
        ]
    )
    assert [e["line"] for e in outline.lines(text, markdown=True).entries] == [5, 6, 11]
    plain = outline.lines("```\n1 Introduction\n```", markdown=False)  # no fences in plain text
    assert plain.entries == [{"line": 2, "headings": ["1 Introduction"], "captions": []}]


def test_gap_ranges_are_bounded() -> None:
    gaps = [(n, "image_only") for n in range(1, 2000, 2)]  # every other page of a scanned part
    gaps += [(n, "truncated") for n in range(2001, 100_001)]  # beyond the page limit
    runs, more = retrieval._gap_ranges(gaps)
    assert len(runs) == retrieval.GAP_RANGES and more == 1001 - retrieval.GAP_RANGES
    assert runs[0] == {"first": 1, "last": 1, "reason": "image_only"}
    runs, more = retrieval._gap_ranges(gaps[1000:])
    assert runs == [{"first": 2001, "last": 100_000, "reason": "truncated"}] and more == 0


# -- read_paper -----------------------------------------------------------------------------
def test_read_paper_outline_lists_pages_and_records_nothing(
    lib: Library, outline_pdf: bytes
) -> None:
    r = ingest(lib, outline_pdf)
    before = observations(lib)
    out = retrieval.read_paper(
        lib, r["paper_id"], version_id=r["version_id"], outline=True, project="p", task_id="t/1"
    )
    assert out["outline"] == EXPECTED
    assert "text" not in out and out["read_scope"] == "unknown"
    assert out["text_source"] == "native_outline" and out["selection_reason"] == "pinned"
    assert out["pdf_path"] and out["note"].startswith("navigation only")
    cov = out["coverage"]
    assert (cov["page_count"], cov["first_page"], cov["last_page"]) == (6, 1, 6)
    assert cov["next_page"] is None and cov["truncated"] is False
    assert cov["gaps"] == [{"first": 6, "last": 6, "reason": "sparse"}]
    assert "gap_pages" not in out["native"] and "extraction" not in out  # never the whole list
    assert out["native"]["state"] == "ready" and out["readiness"]["native"] == "ready"
    assert observations(lib) == before  # never a read
    # the same pinned page is then read as usual, and that read is recorded
    read = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], page=3)
    assert "Table 1: Final loss" in read["text"] and observations(lib) == before + 1


def test_outline_windows_fit_their_budget_and_resume(lib: Library, long_pdf: bytes) -> None:
    r = ingest(lib, long_pdf)
    whole = outline.pages([(n, "\n".join(rows)) for n, rows in enumerate(LONG, 1)]).entries
    assert len(whole) == 30 and all(e["headings"] and len(e["captions"]) == 2 for e in whole)
    shown: list[dict[str, Any]] = []
    start: int | None = None
    calls = 0
    while True:
        out = retrieval.read_paper(
            lib, r["paper_id"], version_id=r["version_id"], outline=True, page=start, max_chars=2000
        )
        calls += 1
        assert out["outline"], "every call makes progress"
        assert len(json.dumps(out["outline"], ensure_ascii=False)) <= 2000  # the caller's budget
        shown += out["outline"]
        start = out["coverage"]["next_page"]
        if start is None:
            break
        assert out["coverage"]["truncated"] and out["coverage"]["last_page"] == start - 1
    assert calls > 2
    # the numbering is judged over the whole document, so a window starting later agrees
    assert shown == whole


def test_outline_arguments(lib: Library, outline_pdf: bytes) -> None:
    r = ingest(lib, outline_pdf)
    pid, vid = r["paper_id"], r["version_id"]
    for kw, msg in [
        ({}, "needs version_id"),
        ({"version_id": vid, "offset": 10}, "offset, section and line_end do not apply"),
        ({"version_id": vid, "section": "3"}, "do not apply"),
        ({"version_id": vid, "source": "index"}, "reads the native text"),
        ({"version_id": vid, "page": 7}, "beyond the document"),
        ({"version_id": vid, "line_start": 2}, "line ranges apply to text snapshots"),
        ({"version_id": vid, "max_chars": 200}, "max_chars of at least 2000"),
        ({"version_id": vid, "max_chars": 1999}, "max_chars of at least 2000"),
    ]:
        with pytest.raises(LibraryError, match=msg):
            retrieval.read_paper(lib, pid, outline=True, **kw)


def forge(text: native_text.NativeText) -> None:
    """Replace the first page file of an entry with bytes of the same size."""
    page = text.root / text.pages[0]["file"]
    os.chmod(page, 0o600)
    page.write_bytes(b"x" * page.stat().st_size)


def test_a_corrupt_entry_falls_back_to_an_intact_build(lib: Library, outline_pdf: bytes) -> None:
    r = ingest(lib, outline_pdf)
    pid, vid = r["paper_id"], r["version_id"]
    v = lib.registry.get_version(vid)
    assert v is not None
    old = native_text.load(lib, v["digest"])
    lib.cfg.native.max_page_chars = 150_000  # an output-affecting setting: a new build
    native_text.extract(lib, v)
    new = native_text.load(lib, v["digest"])
    assert old is not None and new is not None and new.generation != old.generation
    forge(new)
    out = retrieval.read_paper(lib, pid, version_id=vid, outline=True)
    assert out["outline"] == EXPECTED and out["native"]["generation"] == old.generation
    assert out["native"]["build_current"] is False and "backfill" in out["native"]["next_action"]
    shutil.rmtree(new.root)  # only the earlier build is left, and it fails its check too
    forge(old)
    before = observations(lib)
    out = retrieval.read_paper(lib, pid, version_id=vid, outline=True)
    assert out["outline"] is None and out["native"]["state"] == "corrupt"
    assert out["readiness"]["native"] == "corrupt" and out["reason"] == "native_cache_corrupt"
    # job diagnostics and a recovery step; no gap list and no claim that a build was served
    assert set(out["native"]) <= {"job_id", "job_state", "state", "reason", "next_action"}
    assert "backfill" in out["next_action"] and "earlier build" not in json.dumps(out)
    assert observations(lib) == before
    # a read verifies only the pages it serves: page 3 of that build is intact
    read = retrieval.read_paper(lib, pid, version_id=vid, page=3, source="native")
    assert "Table 1: Final loss" in read["text"] and read["native"]["state"] == "ready"
    assert observations(lib) == before + 1


def test_an_entry_withdrawn_during_the_call_is_not_reported_ready(
    lib: Library, outline_pdf: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, outline_pdf)
    real = native_text.candidates
    for kw in ({"outline": True}, {"source": "native"}):
        calls: list[str] = []

        def withdrawn(lib_: Library, digest: str, calls: list[str] = calls) -> Any:
            calls.append(digest)  # the status lookup sees the entry, the read does not
            return real(lib_, digest) if len(calls) == 1 else iter(())

        monkeypatch.setattr(native_text, "candidates", withdrawn)
        out = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], **kw)
        assert out.get("outline") is None and out.get("text") is None
        assert out["readiness"]["native"] == out["native"]["state"] == "missing"
        assert out["reason"] == "native_cache_missing" and "generation" not in out["native"]

        def again(lib_: Library, digest: str, calls: list[str] = calls) -> Any:
            calls.append(digest)  # gone for the read, back for the second status lookup
            return iter(()) if len(calls) % 3 == 2 else real(lib_, digest)

        calls.clear()
        monkeypatch.setattr(native_text, "candidates", again)
        out = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], **kw)
        assert out["native"]["state"] == "missing" and out["reason"] == "native_cache_changed"
        assert "generation" not in out["native"] and "read again" in out["next_action"]


def test_an_indexed_version_keeps_each_lead_in_its_own_coordinates(
    lib: Library, fake_rf: FakeRagflow, outline_pdf: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from agent_native_research_library import cli

    r = ingest(lib, outline_pdf)
    pid, vid = r["paper_id"], r["version_id"]
    Worker(lib, types=["index"]).run_until([r["index_job_id"]], 10, poll_s=0.01)
    doc = next(iter(fake_rf.docs))
    # the parser put the table (physical page 3) on its page 9, other text on its pages 2 and 3,
    # and one chunk nowhere
    fake_rf.docs[doc]["chunks"] = [
        {"id": "t", "content": "Table 1: Final loss | 2.73", "positions": [[9, 0, 1, 0, 1]]},
        {"id": "o", "content": "other text here", "positions": [[2, 0, 1, 0, 1], [3, 0, 1, 0, 1]]},
        {"id": "u", "content": "unplaced text", "positions": []},
    ]

    def no_ragflow(*a: Any, **kw: Any) -> Any:
        raise AssertionError("an outline never contacts RAGFlow")

    before = observations(lib)
    with monkeypatch.context() as guard:
        guard.setattr(fake_rf, "list_chunks", no_ragflow)
        out = retrieval.read_paper(lib, pid, version_id=vid, outline=True)
    assert out["outline"] == EXPECTED and out["readiness"]["index"] == "indexed"
    assert observations(lib) == before

    # a search answers from both corpora, each hit in its own coordinates
    fake_rf.retrieve_results = [
        {"id": "t", "document_id": doc, "content": "Table 1: Final loss | 2.73",
         "positions": [[9, 0, 0, 0, 0]]}
    ]  # fmt: skip
    hits = retrieval.search_local(lib, "Final loss")["results"]
    native = next(h for h in hits if h.get("text_source") == "native")
    parsed = next(h for h in hits if h.get("text_source") != "native")
    assert (native["page"], parsed["page"]) == (3, 9)
    read = retrieval.read_paper(
        lib, pid, version_id=vid, source="native", page=3, offset=native["offset"]
    )
    assert "Table 1: Final loss" in read["text"]  # the hit's region of physical page 3
    assert read["coverage"]["page_mapping"] == "physical PDF pages (1-based)"
    indexed = retrieval.read_paper(lib, pid, version_id=vid, source="index", page=9)
    assert "Table 1: Final loss | 2.73" in indexed["text"]
    with pytest.raises(LibraryError, match="beyond the document"):  # a parser page is not physical
        retrieval.read_paper(lib, pid, version_id=vid, source="native", page=9)
    # the parser's pages 2 and 3 both give the whole spanning chunk, and the unplaced chunk only
    # an unpaged read finds
    for n in (2, 3):
        parser_page = retrieval.read_paper(lib, pid, version_id=vid, source="index", page=n)
        assert parser_page["text"] == "other text here"
    whole = retrieval.read_paper(lib, pid, version_id=vid, source="index")
    assert "unplaced text" in whole["text"]

    # the CLI outline says how to reopen its physical pages, and that read finds the table
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    runner = CliRunner()
    res = runner.invoke(cli.app, ["read", pid, "--version", vid, "--outline"])
    assert res.output.strip().splitlines()[-1] == (
        "[outline: navigation only, nothing recorded as read; pages are physical: read one with "
        "--source native --page <n>]"
    )
    reads = observations(lib)
    base = ["read", pid, "--version", vid, "--page", "3", "--json"]
    data = json.loads(runner.invoke(cli.app, [*base, "--source", "native"]).output)
    assert "Table 1: Final loss" in data["text"] and observations(lib) == reads + 1
    data = json.loads(runner.invoke(cli.app, base).output)  # auto reads the index: parser page 3
    assert data["text_source"] == "index" and "Table 1" not in data["text"]


def test_without_native_text_there_is_no_outline(lib: Library, outline_pdf: bytes) -> None:
    r = ingest(lib, outline_pdf, extract=False)
    before = observations(lib)
    out = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], outline=True)
    assert out["outline"] is None and out["reason"] == "native_text_not_ready"
    assert out["pdf_path"] and out["read_scope"] == "unknown"
    assert observations(lib) == before


SNAPSHOT = "\n".join(
    [
        "# Muon: an optimizer[#](#muon)",  # 1
        "",
        "Intro text.",
        "",
        "## Results[#](#results)",  # 5
        "",
        "Figure 1. Optimizer comparison by sample efficiency.",  # 7
        "",
        "```python",
        "# not a heading",
        "Figure 9: not a caption either",
        "```",
        "",
        "Design notes",  # 14: a setext heading
        "------------",
        "",
        "### Why orthogonalize?",  # 17
        "~~~text",  # a tilde fence holding a backtick line
        "```",
        "# not a heading either",
        "~~~",
        "## Results[#](#results-1)",  # 22: the same title again, in another place
        "",
    ]
)


def test_a_snapshot_outline_lists_lines(lib: Library, tmp_path: Path) -> None:
    pid, vid = import_snapshot(lib, tmp_path / "inbox", SNAPSHOT, "rev1")
    before = observations(lib)
    out = retrieval.read_paper(lib, pid, version_id=vid, outline=True)
    assert out["outline"] == [
        {"line": 1, "headings": ["# Muon: an optimizer"], "captions": []},
        {"line": 5, "headings": ["## Results"], "captions": []},
        {
            "line": 7,
            "headings": [],
            "captions": [
                {
                    "label": "Figure 1",
                    "kind": "figure",
                    "text": "Figure 1. Optimizer comparison by sample efficiency.",
                }
            ],
        },
        {"line": 14, "headings": ["Design notes"], "captions": []},
        {"line": 17, "headings": ["### Why orthogonalize?"], "captions": []},
        {"line": 22, "headings": ["## Results"], "captions": []},
    ]
    assert out["text_source"] == "text_snapshot_outline" and out["read_scope"] == "unknown"
    assert out["coverage"]["line_count"] == 23 and "unexamined_from" not in out["coverage"]
    later = retrieval.read_paper(lib, pid, version_id=vid, outline=True, line_start=6)
    assert [e["line"] for e in later["outline"]] == [7, 14, 17, 22]
    last = retrieval.read_paper(lib, pid, version_id=vid, outline=True, line_start=22)
    assert [e["line"] for e in last["outline"]] == [22]
    with pytest.raises(LibraryError, match="beyond the snapshot"):
        retrieval.read_paper(lib, pid, version_id=vid, outline=True, line_start=99)
    with pytest.raises(LibraryError, match="do not apply"):
        retrieval.read_paper(lib, pid, version_id=vid, outline=True, line_end=3)
    assert observations(lib) == before


def test_a_snapshot_outline_says_where_its_examination_stopped(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, vid = import_snapshot(lib, tmp_path / "inbox", SNAPSHOT, "rev1")
    monkeypatch.setattr(outline, "CANDIDATES_MAX", 3)
    out = retrieval.read_paper(lib, pid, version_id=vid, outline=True)
    assert [e["line"] for e in out["outline"]] == [1, 5, 7]
    cov = out["coverage"]
    assert (cov["unexamined_from"], cov["limit"], cov["next_line"]) == (14, "candidates", None)
    assert "before line 14 only" in out["note"] and "at most 3 heading" in out["note"]
    later = retrieval.read_paper(lib, pid, version_id=vid, outline=True, line_start=20)
    assert later["outline"] == [] and later["coverage"]["unexamined_from"] == 14
    with pytest.raises(LibraryError, match="max_chars of at least 2000"):
        retrieval.read_paper(lib, pid, version_id=vid, outline=True, max_chars=1999)
    assert retrieval.read_paper(lib, pid, version_id=vid, outline=True, max_chars=2000)["outline"]


def test_a_pdf_outline_past_its_examined_pages_is_empty_and_says_so(
    lib: Library, outline_pdf: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, outline_pdf)
    monkeypatch.setattr(outline, "CANDIDATES_MAX", 3)
    out = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], outline=True)
    assert out["outline"] == EXPECTED[:1]
    cov = out["coverage"]
    assert (cov["last_page"], cov["unexamined_from"], cov["limit"]) == (1, 2, "candidates")
    out = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], outline=True, page=4)
    cov = out["coverage"]
    assert out["outline"] == [] and (cov["first_page"], cov["last_page"]) == (4, None)
    assert cov["gaps"] == [] and cov["next_page"] is None and "before page 2 only" in out["note"]


def test_a_plain_snapshot_uses_numbered_headings() -> None:
    text = "1 Introduction\nSome text.\n2 Method\nTable 1: Settings\n2.1 Update\n"
    assert [(e["line"], e["headings"], [c["label"] for c in e["captions"]])
            for e in outline.lines(text, markdown=False).entries] == [
        (1, ["1 Introduction"], []),
        (3, ["2 Method"], []),
        (4, [], ["Table 1"]),
        (5, ["2.1 Update"], []),
    ]  # fmt: skip


# -- the tool surfaces and the skill ----------------------------------------------------------
async def test_mcp_read_paper_outline(
    lib: Library, outline_pdf: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(mcp_server, "_lib", lib)
    r = ingest(lib, outline_pdf)
    async with Client(mcp_server.mcp) as c:
        out = await c.call_tool(
            "read_paper",
            {"paper_id": r["paper_id"], "version_id": r["version_id"], "outline": True},
        )
    assert out.data["outline"] == EXPECTED


def test_cli_read_outline(
    lib: Library, outline_pdf: bytes, long_pdf: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from agent_native_research_library import cli

    monkeypatch.setattr(cli, "_lib", lambda: lib)
    r = ingest(lib, outline_pdf)
    runner = CliRunner()
    base = ["read", r["paper_id"], "--version", r["version_id"], "--outline"]
    res = runner.invoke(cli.app, base)
    assert res.exit_code == 0, res.output
    lines = res.output.strip().splitlines()
    assert lines[:3] == ["p.1  Abstract", "p.1  1 Introduction", "p.2  2 Method"]
    assert lines[-1] == (
        "[outline: navigation only, nothing recorded as read; pages are physical: read one with "
        "--source native --page <n>]"
    )
    res = runner.invoke(cli.app, [*base, "--max-chars", "1999"])
    assert res.exit_code != 0 and "max_chars of at least 2000" in res.output
    long = ingest(lib, long_pdf, "arxiv:2402.54321v1")
    base = ["read", long["paper_id"], "--version", long["version_id"], "--outline"]
    res = runner.invoke(cli.app, [*base, "--max-chars", "2000", "--json"])
    data = json.loads(res.output)
    nxt = data["coverage"]["next_page"]
    assert nxt > 1 and [e["page"] for e in data["outline"]] == list(range(1, nxt))
    res = runner.invoke(cli.app, [*base, "--max-chars", "2000"])
    assert res.output.strip().endswith(f"; continue the outline with --page {nxt}]")


def test_cli_snapshot_outline_then_its_lines(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from agent_native_research_library import cli

    monkeypatch.setattr(cli, "_lib", lambda: lib)
    pid, vid = import_snapshot(lib, tmp_path / "inbox", SNAPSHOT, "rev1")
    runner = CliRunner()
    res = runner.invoke(cli.app, ["read", pid, "--version", vid, "--outline"])
    assert res.exit_code == 0, res.output
    rows = res.output.strip().splitlines()
    assert rows[0] == "L1  # Muon: an optimizer" and rows[-2] == "L22  ## Results"
    assert rows[-1].endswith("read lines with --line-start <n> --line-end <m>]")
    before = observations(lib)
    read = ["read", pid, "--version", vid, "--line-start", "22", "--line-end", "22", "--json"]
    data = json.loads(runner.invoke(cli.app, read).output)
    assert data["text"] == "## Results[#](#results-1)\n" and data["locator"] == "L22-L22"
    assert observations(lib) == before + 1


def test_the_skill_and_the_tool_agree_on_the_outline() -> None:
    guide = (ROOT / "skills/ordinary-research-survey/evidence.md").read_text()
    doc = mcp_server.read_paper_tool.__doc__ or ""
    assert "outline=true" in guide and 'source="index"' in guide
    assert "outline" in inspect.signature(mcp_server.read_paper_tool).parameters
    assert "outline=true" in doc
    # both say that outline pages are physical pages and that the index has its own positions
    for text in (guide, doc, retrieval.LAYOUT_NOTE):
        assert "physical" in text and "parser" in text
