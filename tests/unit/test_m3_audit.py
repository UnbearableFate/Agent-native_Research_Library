"""ADR 0011 D3: `research-library audit` reports facts about the citations and quotes of a document."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agent_native_research_library import audit, cli, service
from agent_native_research_library.library import Library
from agent_native_research_library.schemas import Namespace, PaperIdentifier, PaperRecord
from agent_native_research_library.search.arxiv import ArxivProvider
from tests.conftest import FakeRagflow
from tests.unit.test_novelty import index_version, make_paper

runner = CliRunner()

DOC = """# Survey

The gate is learned: "The decoder halts retrieval when the score exceeds a learned threshold"
[arxiv:2401.00001, p. 1]. A misquote: "The decoder never halts retrieval under any circumstance"
[arXiv:2401.00001, p. 2]. A numbered citation "is not a quote citation here" [3].

## References

[1] A. Author, B. Author, "Confidence-gated retrieval," arXiv preprint, 2024. arXiv:2401.00001
[2] Z. Nobody, "A completely different paper about cooking pasta," 2023. arXiv:2401.00001
[3] Some Blog, "A post," https://example.org/blog/post
[4] C. Someone, "Lost in the references," NeurIPS, 2022.
[5] D. Person, "Not in the library," arXiv:2412.99999
"""


@pytest.fixture
def paper(lib: Library, fake_rf: FakeRagflow) -> str:
    pid, vid = make_paper(lib, "2401.00001", first_public="2024-01-02")
    index_version(lib, fake_rf, vid)
    return pid


def by_kind(out: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    kinds: dict[str, list[dict[str, Any]]] = {}
    for p in out["problems"]:
        kinds.setdefault(p["kind"], []).append(p)
    return kinds


def test_references_and_quotes_are_reported_as_facts(lib: Library, paper: str) -> None:
    out = audit.audit_text(lib, DOC)
    refs = {r["marker"]: r for r in out["references"]}
    assert (refs["[1]"]["title"], refs["[1]"]["first_author"], refs["[1]"]["year_diff"]) == (
        "exact",
        "match",
        0,
    )
    assert (refs["[2]"]["title"], refs["[2]"]["first_author"]) == ("different", "mismatch")
    assert refs["[3]"]["kind"] == "web" and refs["[4]"]["kind"] == "no_identifier"
    quotes = {q["line"]: q for q in out["quotes"]}
    assert [q["state"] for q in quotes.values()] == ["verified", "not_found"]
    first = next(iter(quotes.values()))
    assert first["detail"]["locator_page_matches"] is True  # found across pages 1-2, cited p. 1
    k = by_kind(out)
    assert {p["ref"] for p in k["unresolved_identifier"]} == {"arxiv:2412.99999"}
    assert [p["line"] for p in k["reference_without_identifier"]] == [12]  # [4]
    assert len(k["title_different"]) == 1 and len(k["quote_not_found"]) == 1
    assert "author_mismatch" in k and all(not p["strict"] for p in k["author_mismatch"])
    assert out["summary"]["strict_problems"] == 4
    assert out["web_links"] == ["https://example.org/blog/post"]


def test_a_quote_of_a_paper_without_full_text_is_checked_against_its_abstract(
    lib: Library,
) -> None:
    make_paper(lib, "2401.00002", archived=False)
    text = (
        '"The gate reads the retriever score and stops retrieval once it is high" '
        "[arxiv:2401.00002]\n"
        '"Our method wins every benchmark by a wide margin" [arxiv:2401.00002]\n'
    )
    out = audit.audit_text(lib, text)
    assert [q["state"] for q in out["quotes"]] == ["verified", "not_in_abstract"]
    assert out["summary"]["strict_problems"] == 0  # "fetch it", not "the quote is wrong"


def test_the_listing_says_when_a_quote_was_checked_only_against_the_abstract(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page citation verified in the abstract is not page-verified: the skill grades it MINOR,
    so the human-readable listing must say which text the quote was checked against."""
    make_paper(lib, "2401.00002", archived=False)
    f = tmp_path / "s.md"
    f.write_text(
        '"The gate reads the retriever score and stops retrieval once it is high" '
        "[arxiv:2401.00002, p. 3]\n"
    )
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    res = runner.invoke(cli.app, ["audit", "--all", str(f)])
    assert res.exit_code == 0 and "p.3: verified (stored abstract)" in res.output


def test_an_archived_paper_waiting_for_its_index_is_pending_not_wrong(lib: Library) -> None:
    make_paper(lib, "2401.00003")  # archived, not indexed
    out = audit.audit_text(
        lib, '"Our method wins every benchmark by a wide margin" [arxiv:2401.00003]'
    )
    [q] = out["quotes"]
    assert q["state"] == "pending" and q["detail"]["reason"] == "not_indexed_yet"
    assert out["summary"]["strict_problems"] == 0


def test_a_paper_whose_parse_failed_is_pending_for_that_reason(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    _, vid = make_paper(lib, "2401.00004")
    index_version(lib, fake_rf, vid, state="parse_failed")
    out = audit.audit_text(
        lib, '"Our method wins every benchmark by a wide margin" [arxiv:2401.00004]'
    )
    [q] = out["quotes"]
    assert q["state"] == "pending" and q["detail"]["reason"] == "parse_failed"


def test_the_read_scope_counts_only_reads_through_read_paper(lib: Library, paper: str) -> None:
    reg = lib.registry
    vid = reg.get_paper(paper)["versions"][0]["version_id"]
    reg.record_observation(  # as read_paper records it: read:<uuid>, with the version read
        "read:1", action="read", read_scope="sections", paper_id=paper, version_id=vid, project="p"
    )
    reg.record_observation(  # a self-reported read (record_access) is not a read_paper read
        "claude:x", action="read", read_scope="full_text", paper_id=paper, project="p"
    )
    service.record_access(  # ... not even when its event id imitates read_paper's
        lib,
        event_id="read:2401.00001",
        identifier="arXiv:2401.00001",
        action="read",
        scope="full_text",
        project="p",
    )
    reg.record_observation(
        "read:2", action="read", read_scope="full_text", paper_id=paper, version_id=vid, project="q"
    )
    out = audit.audit_text(
        lib, '[1] A. Author, "Confidence-gated retrieval," arXiv:2401.00001', project="p"
    )
    assert out["papers"][paper]["read_scope"] == "sections"
    assert out["summary"]["read_scopes"]["sections"] == 1


def test_online_resolution_uses_metadata_and_caches_it(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def resolve(self: Any, ident: PaperIdentifier) -> PaperRecord:
        calls.append(ident.value)
        return PaperRecord(
            identifiers=[PaperIdentifier(namespace=Namespace.ARXIV, value=ident.value)],
            source="arxiv",
            title="Not in the library",
            authors=["Dana Person"],
            year=2024,
        )

    monkeypatch.setattr(ArxivProvider, "resolve", resolve)
    line = '[1] D. Person, "Not in the library," 2024. arXiv:2412.99999'
    assert audit.audit_text(lib, line)["summary"]["unresolved"] == 1  # offline: unresolved
    out = audit.audit_text(lib, line, online=True)
    [ref] = out["references"]
    assert (ref["title"], ref["first_author"]) == ("exact", "match")
    assert out["summary"]["strict_problems"] == 0 and calls == ["2412.99999"]
    assert lib.registry.resolve_paper("arxiv", "2412.99999") is not None  # discovery cache
    audit.audit_text(lib, line, online=True)
    assert calls == ["2412.99999"]  # known now: no second request


def test_reference_parsing() -> None:
    p = audit.parse_reference(
        'Vaswani, A., Shazeer, N., "Attention is all you need," NeurIPS 2017. '
        "https://doi.org/10.5555/3295222.3295349"
    )
    assert p["title"] == "Attention is all you need" and p["year"] == 2017
    assert "vaswani" in p["author_tokens"] and p["identifiers"] == ["doi:10.5555/3295222.3295349"]
    assert audit.parse_reference("Liu, “双语标题,” 2025")["title"] == "双语标题"
    assert audit.title_match("Attention Is All You Need", "Attention is all you need.") == "exact"
    assert audit.title_match("Attention is all you need", "Attention is all we need") == "close"
    # list items count as references only under a references heading
    text = "- not a reference\n\n## 参考文献\n- Liu, “x,” 2025\n\n## Next\n- not either\n"
    assert [r["line"] for r in audit.reference_lines(text)] == [4]


def test_reference_detection_does_not_fail_on_prose_and_joins_wrapped_entries() -> None:
    text = (
        "As shown by the two surveys cited above, see\n"
        "[4] and [5], is not a reference.\n"  # hard-wrapped prose outside a references section
        "\n## Sources of training instability\n"  # a heading that only starts with "Sources"
        "- loss spikes in long runs\n"
        "\n## 11. References\n"
        '[1] A. Author, B. Author, "A wrapped reference whose identifier is on the next line,"\n'
        "    Venue, 2024. arXiv:2401.00001\n"
        '[2] C. Author, "Read on the HTML page," 2025. https://arxiv.org/html/2509.02046v1\n'
        '[3] D. Author, "Published in a proceedings," KDD, 2019.\n'
        "https://dl.acm.org/doi/10.1145/3292500.3330701\n"
        "\nBody text after the list ends the last entry.\n"
    )
    refs = audit.reference_lines(text)
    assert [r["marker"] for r in refs] == ["[1]", "[2]", "[3]"]
    parsed = [audit.parse_reference(r["text"]) for r in refs]
    assert [p["identifiers"] for p in parsed] == [
        ["arxiv:2401.00001"],
        ["arxiv:2509.02046"],
        ["doi:10.1145/3292500.3330701"],
    ]
    assert parsed[0]["year"] == 2024 and parsed[0]["title"].startswith("A wrapped reference")
    # outside a references section, a [n] line that looks like a reference still counts
    assert len(audit.reference_lines('[7] E. Author, "Title," 2023. arXiv:2301.00007\n')) == 1


def test_identifiers_split_across_lines_or_in_publisher_paths_are_resolved(lib: Library) -> None:
    text = (
        "## References\n"
        '[1] A. Smith, "Some title," arXiv:\n'
        "    2412.99999, 2025.\n"
        '[2] B. Jones, "A journal paper," MLJ, 2020. '
        "https://link.springer.com/article/10.1007/s10994-020-05900-1\n"
        '[3] C. Lee, "Emphasised," 2021. **10.1234/abcd**\n'
    )
    out = audit.audit_text(lib, text)
    unresolved = {p["ref"] for p in out["problems"] if p["kind"] == "unresolved_identifier"}
    assert unresolved == {"arxiv:2412.99999", "doi:10.1007/s10994-020-05900-1", "doi:10.1234/abcd"}
    assert [r["kind"] for r in out["references"]] == ["paper", "paper", "paper"]
    assert out["summary"]["strict_problems"] == 3  # unknown to an offline registry: strict


@pytest.mark.parametrize(
    "heading", ["**References**", "References\n==========", "References\n----------"]
)
def test_bold_and_setext_reference_headings_open_a_references_section(heading: str) -> None:
    text = f"Intro.\n\n{heading}\n[1] OpenAI, GPT-4 technical report, 2023.\n---\n\nAfter.\n"
    refs = audit.reference_lines(text)
    assert [r["text"] for r in refs] == ["OpenAI, GPT-4 technical report, 2023."]


def test_cli_strict_exit_code(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    bad, good = tmp_path / "bad.md", tmp_path / "good.md"
    bad.write_text('## References\n[1] C. Someone, "Lost," NeurIPS, 2022.\n')
    good.write_text("No citations at all.\n")
    assert runner.invoke(cli.app, ["audit", str(bad)]).exit_code == 0
    res = runner.invoke(cli.app, ["audit", "--strict", str(bad)])
    assert res.exit_code == 1 and "reference_without_identifier" in res.output
    assert runner.invoke(cli.app, ["audit", "--strict", str(good)]).exit_code == 0
