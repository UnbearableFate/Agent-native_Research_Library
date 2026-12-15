"""read_paper(outline=True): the headings and captions of a pinned version, to find what to read.
An outline is navigation, never a read: nothing is recorded and it carries no text to cite."""

from __future__ import annotations

import inspect
import json
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client

from agent_native_research_library import mcp_server, outline, retrieval
from agent_native_research_library.library import Library, LibraryError
from tests import native_fixtures as F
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


@pytest.fixture(scope="module")
def outline_pdf() -> bytes:
    return F.lines_pdf(PAGES)


def observations(lib: Library) -> int:
    with lib.registry.read() as c:
        return c.execute("SELECT COUNT(*) FROM observations").fetchone()[0]


# -- the heuristics -------------------------------------------------------------------------
def test_the_outline_of_the_fixture_text() -> None:
    texts = [(n, "\n".join(lines) or None) for n, lines in enumerate(PAGES, 1)]
    assert outline.pages(texts) == EXPECTED


def test_a_missed_heading_costs_half_a_step_and_never_hides_the_rest() -> None:
    texts = [(1, "2 Related work\n2.1 Optimizers\n3.1 Setup\n4 Results\n4 Layers\n4.1 Scaling")]
    [row] = outline.pages(texts)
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
    [row] = outline.pages([(1, page)])
    assert [c["text"] for c in row["captions"]] == [
        "Figure 1. Loss curves of all runs.",
        "Figure 2. Throughput of all runs.",
        "TABLE IV",
    ]


def test_a_page_lists_a_bounded_number_of_items() -> None:
    page = "\n".join(f"Table {k}: Settings of run {k}" for k in range(1, 21))
    [row] = outline.pages([(1, page)])
    assert len(row["captions"]) == outline.ITEM_CAP and row["more"] == 20 - outline.ITEM_CAP


def test_long_captions_are_cut_at_a_word() -> None:
    words = " ".join(f"word{k}" for k in range(60))
    [row] = outline.pages([(1, f"Figure 1: {words}")])
    text = row["captions"][0]["text"]
    assert len(text) <= outline.CAPTION_CHARS + 2 and text.endswith(" …")
    assert text[:-2].split()[-1] in words.split()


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
    assert cov["gaps"] == [{"page": 6, "reason": "sparse"}]
    assert observations(lib) == before  # never a read
    # the same pinned page is then read as usual, and that read is recorded
    read = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], page=3)
    assert "Table 1: Final loss" in read["text"] and observations(lib) == before + 1


def test_outline_pages_are_bounded_and_resume(lib: Library, outline_pdf: bytes) -> None:
    r = ingest(lib, outline_pdf)
    shown: list[dict[str, Any]] = []
    start: int | None = None
    calls = 0
    while True:
        out = retrieval.read_paper(
            lib, r["paper_id"], version_id=r["version_id"], outline=True, page=start, max_chars=200
        )
        calls += 1
        assert out["outline"], "every call makes progress"
        shown += out["outline"]
        start = out["coverage"]["next_page"]
        if start is None:
            break
        assert out["coverage"]["truncated"] and out["coverage"]["last_page"] == start - 1
    assert calls > 1
    # the numbering is judged over the whole document, so a window starting later agrees
    assert shown == EXPECTED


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
    ]:
        with pytest.raises(LibraryError, match=msg):
            retrieval.read_paper(lib, pid, outline=True, **kw)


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
    ]
    assert out["text_source"] == "text_snapshot_outline" and out["read_scope"] == "unknown"
    later = retrieval.read_paper(lib, pid, version_id=vid, outline=True, line_start=6)
    assert [e["line"] for e in later["outline"]] == [7, 14, 17]
    with pytest.raises(LibraryError, match="beyond the snapshot"):
        retrieval.read_paper(lib, pid, version_id=vid, outline=True, line_start=99)
    with pytest.raises(LibraryError, match="do not apply"):
        retrieval.read_paper(lib, pid, version_id=vid, outline=True, line_end=3)
    assert observations(lib) == before


def test_a_plain_snapshot_uses_numbered_headings() -> None:
    text = "1 Introduction\nSome text.\n2 Method\nTable 1: Settings\n2.1 Update\n"
    assert [(e["line"], e["headings"], [c["label"] for c in e["captions"]])
            for e in outline.lines(text, markdown=False)] == [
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
    lib: Library, outline_pdf: bytes, monkeypatch: pytest.MonkeyPatch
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
    assert lines[-1] == "[outline: navigation only, nothing recorded as read]"
    res = runner.invoke(cli.app, [*base, "--max-chars", "200", "--json"])
    data = json.loads(res.output)
    assert data["outline"] == EXPECTED[:1] and data["coverage"]["next_page"] == 2
    res = runner.invoke(cli.app, [*base, "--max-chars", "200"])
    assert res.output.strip().endswith("continue with --page 2]")


def test_the_skill_and_the_tool_agree_on_the_outline() -> None:
    guide = (ROOT / "skills/ordinary-research-survey/evidence.md").read_text()
    assert "outline=true" in guide and 'source="index"' in guide
    assert "outline" in inspect.signature(mcp_server.read_paper_tool).parameters
    assert "outline=true" in (mcp_server.read_paper_tool.__doc__ or "")
