"""Import of a legacy ``.novelty/`` directory (file records of the old novelty-check skill)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from agent_native_research_library import novelty
from agent_native_research_library.cli import app
from agent_native_research_library.library import Library, LibraryError
from scripts import novelty_import
from scripts.novelty_migrate import novelty_app

FULL = """# Revisiting Replay and Gradient Alignment
- Authors: Ada A, Bob B, Cy C
- Link: https://arxiv.org/abs/2508.01908 (HTML v1, only version)
- First public: 2025-08-03. Venue not stated. Verified: 2026-12-09 (full text)
## C1 / C4-related
- Gradient alignment via Reptile (Sec. 3.2, Eq. 1, Alg. 2); all parameters.
- Replay is "sampled uniformly" (Alg. 1) and the sentence
  continues on a wrapped line.
## H05-C2
- A second claim label with its own bullet.
"""
ABSTRACT_ONLY = """# Calibrated Multi-Task Learning
- Authors: Lin C et al.
- Link: https://openaccess.thecvf.com/content/CVPR2026F/html/Cao_paper.html ; CVPR pp. 1-9
- Version checked: search-result snippets only (HTTP 403). 仅检索摘要. Verified: 2026-12-09
## H05-C1 / C5
- Snippets claim a first study of gradient variance.
"""
NO_LINK = """# An Old Paper
- Authors: Someone
- Representative sources: Walther et al., NeuroImage 2016
## C1
- Something that is known.
"""
QUERIES = """# Query log

Topic: H04 releasable prediction constraints.
Cutoff: 2026-12-09. Primary window: 2024-12-09 → 2026-12-09.

| # | Date run | Query | Window | Main hits |
|---|---|---|---|---|
| 1 | 2026-12-09 | continual learning forget outdated knowledge | 2y | SFAO 2603.26671 |
| 2 | 2026-12-09 | active forgetting negative transfer AFEC | unbounded | AFEC 2110.12187 |
| 18 | 2026-12-09 | stubbornness cognitive dissonance | — | 2502.04390 |
| 3 | not a date | broken row | 2y | x |
| 4 | 2026-12-09 | only four cells | 2y |

## H05 (reproducible context disagreement) — 2026-12-09, cutoff 2026-12-09

| # | Date | Query | Window | Main hits |
|---|---|---|---|---|
| H1 | 2026-12-09 | MGDA bias double sampling | unbounded | MoDo 2305.20057 |

## Cross-family review
- Lead reviewer: Claude family. Reviewer: GPT family.
"""


@pytest.fixture
def legacy(tmp_path: Path) -> Path:
    repo = tmp_path / "my-research-repo"
    root = repo / ".novelty"
    (root / "papers").mkdir(parents=True)
    (repo / ".git").mkdir()
    (root / "papers" / "abbes2025.md").write_text(FULL, encoding="utf-8")
    (root / "papers" / "cao2026.md").write_text(ABSTRACT_ONLY, encoding="utf-8")
    (root / "papers" / "old2016.md").write_text(NO_LINK, encoding="utf-8")
    (root / "queries.md").write_text(QUERIES, encoding="utf-8")
    return root


def snapshot(root: Path) -> dict[str, bytes]:
    return {
        str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()
    }


# -- parsing --------------------------------------------------------------------------------------
def test_paper_file_parsing(legacy: Path) -> None:
    p = novelty_import.parse_paper_file(legacy / "papers" / "abbes2025.md")
    assert p["title"] == "Revisiting Replay and Gradient Alignment"
    assert p["authors"] == ["Ada A", "Bob B", "Cy C"]
    assert (p["identifier"].namespace.value, p["identifier"].value) == ("arxiv", "2508.01908")
    assert (p["first_public"], p["verified_on"], p["basis"]) == (
        "2025-08-03",
        "2026-12-09",
        "fulltext",
    )
    assert [s["label"] for s in p["sections"]] == ["C1 / C4-related", "H05-C2"]
    assert len(p["sections"][0]["bullets"]) == 2
    assert p["sections"][0]["bullets"][1].endswith("sentence continues on a wrapped line.")


def test_abstract_only_markers_win_over_full_text_words(legacy: Path) -> None:
    p = novelty_import.parse_paper_file(legacy / "papers" / "cao2026.md")
    assert (
        p["basis"] == "abstract"
    )  # "仅检索摘要" / "snippets only"; the HTTP text must not flip it
    assert p["identifier"].namespace.value == "url"


def test_record_without_a_link_is_skipped_with_a_reason(legacy: Path) -> None:
    p = novelty_import.parse_paper_file(legacy / "papers" / "old2016.md")
    assert "no link" in p["skip"]


def test_unclear_basis_is_read_conservatively(tmp_path: Path) -> None:
    f = tmp_path / "x.md"
    f.write_text(
        "# T\n- Link: https://arxiv.org/abs/2401.00001\n## C1\n- a bullet\n", encoding="utf-8"
    )
    p = novelty_import.parse_paper_file(f)
    assert p["basis"] == "abstract" and p["basis_guessed"] is True


def test_query_tables_with_topics_and_odd_rows(legacy: Path) -> None:
    rows, warnings = novelty_import.parse_queries(legacy / "queries.md")
    assert [r["n"] for r in rows] == ["1", "2", "18", "H1"]
    assert {r["n"]: r["topic"] for r in rows} == {"1": "H04", "2": "H04", "18": "H04", "H1": "H05"}
    assert {r["cutoff"] for r in rows} == {"2026-12-09"}
    assert any("4 cells, the header has 5" in w for w in warnings)
    assert any("not a date" in w for w in warnings)


# -- dry run, apply, idempotence ---------------------------------------------------------------------
def test_dry_run_describes_and_writes_nothing(lib: Library, legacy: Path) -> None:
    before = snapshot(legacy)
    rep = novelty_import.import_legacy(lib, legacy, project="demo")
    assert rep["applied"] is False
    assert (rep["paper_files"], rep["papers_usable"]) == (3, 2)
    assert rep["evidence_rows"] == 4 and rep["evidence_by_basis"] == {"fulltext": 3, "abstract": 1}
    assert rep["query_rows"] == 4
    assert [s["file"] for s in rep["skipped"]] == ["old2016.md"]
    assert novelty.get_novelty_state(lib, "demo")["evidence"] == []
    assert snapshot(legacy) == before


def test_apply_imports_papers_evidence_queries_and_leaves_the_source_alone(
    lib: Library, legacy: Path
) -> None:
    before = snapshot(legacy)
    rep = novelty_import.import_legacy(lib, legacy, project="demo", apply=True)
    assert (rep["papers_added"], rep["evidence_added"], rep["queries_added"]) == (2, 4, 4)
    assert snapshot(legacy) == before
    st = novelty.get_novelty_state(lib, "demo")
    assert st["claims"] == []  # old labels are not turned into claims
    assert st["evidence"] == []  # unattached legacy rows are summarised, not listed
    summary = {u["title"]: u for u in st["imported_unattached"]}
    first = summary["Revisiting Replay and Gradient Alignment"]
    assert first["rows"] == 3 and first["first_public_date"] is None  # a claim is not a date
    assert first["claimed_first_public"] == "2025-08-03"
    assert first["claim_labels"] == ["C1 / C4-related", "H05-C2"]
    assert summary["Calibrated Multi-Task Learning"]["basis"] == "abstract"
    q = {x["query"]: x for x in st["queries"]}
    one = q["continual learning forget outdated knowledge"]
    assert (
        one["imported"] is True
        and one["last_purpose"] == "window"
        and one["cutoff_date"] == "2026-12-09"
    )
    assert one["sources_failed"] == [] and one["sources_ok"] == []  # imported is not 'failed'
    assert q["active forgetting negative transfer AFEC"]["last_purpose"] == "unbounded"
    assert q["stubbornness cognitive dissonance"]["last_purpose"] is None


def test_imported_evidence_is_paraphrase_unverified_and_flagged(lib: Library, legacy: Path) -> None:
    novelty_import.import_legacy(lib, legacy, project="demo", apply=True)
    with lib.registry.read() as c:
        rows = [dict(r) for r in c.execute("SELECT * FROM novelty_evidence ORDER BY legacy_key")]
    assert {r["form"] for r in rows} == {"paraphrase"} and {r["quote_state"] for r in rows} == {
        "not_applicable"
    }
    assert all(r["claim_id"] is None and r["version_id"] is None and r["legacy_key"] for r in rows)
    sec32 = next(r for r in rows if "Reptile" in r["excerpt"])
    assert json.loads(sec32["locator_json"]) == {"note": "Sec. 3.2, Eq. 1, Alg. 2"}
    assert sec32["verified_on"] == "2026-12-09" and sec32["claim_label"] == "C1 / C4-related"


def test_apply_twice_adds_nothing(lib: Library, legacy: Path) -> None:
    novelty_import.import_legacy(lib, legacy, project="demo", apply=True)
    again = novelty_import.import_legacy(lib, legacy, project="demo", apply=True)
    assert (again["papers_added"], again["evidence_added"], again["queries_added"]) == (0, 0, 0)


def test_changed_bullet_is_a_new_row_and_an_unchanged_one_is_not(
    lib: Library, legacy: Path
) -> None:
    novelty_import.import_legacy(lib, legacy, project="demo", apply=True)
    f = legacy / "papers" / "abbes2025.md"
    f.write_text(f.read_text().replace("all parameters", "only some parameters"), encoding="utf-8")
    again = novelty_import.import_legacy(lib, legacy, project="demo", apply=True)
    assert again["evidence_added"] == 1


def test_claimed_first_public_date_is_shown_but_never_picked(lib: Library, legacy: Path) -> None:
    from agent_native_research_library.schemas import PaperDate

    novelty_import.import_legacy(lib, legacy, project="demo", apply=True)
    pid = lib.resolve_paper_id("arxiv:2508.01908")
    paper = lib.registry.get_paper(pid)
    assert paper["first_public_date"] is None
    assert any(
        d["source"] == "novelty-import" and d["kind"] == "claimed_first_public"
        for d in paper["dates"]
    )
    # a wrong, earlier claim cannot beat what a provider reports
    reg = lib.registry
    reg.record_dates(pid, "openalex", [PaperDate(kind="publication", value="2025-06-11")])
    reg.record_dates(
        pid, "novelty-import", [PaperDate(kind="claimed_first_public", value="2019-01-01")]
    )
    p = reg.get_paper(pid)
    assert (p["first_public_date"], p["first_public_source"]) == (
        "2025-06-11",
        "openalex:publication",
    )


def test_import_into_an_existing_paper_does_not_duplicate_it(lib: Library, legacy: Path) -> None:
    from tests.unit.test_novelty import make_paper

    pid, _ = make_paper(lib, "2508.01908", title="Already fetched")
    rep = novelty_import.import_legacy(lib, legacy, project="demo", apply=True)
    assert rep["papers_added"] == 1  # only the CVF one is new
    assert lib.registry.get_paper(pid)["title"] == "Already fetched"
    ids = {u["paper_id"] for u in novelty.get_novelty_state(lib, "demo")["imported_unattached"]}
    assert pid in ids  # the evidence attached to the paper that was already there


def test_directory_without_records_is_an_error(lib: Library, tmp_path: Path) -> None:
    with pytest.raises(LibraryError) as e:
        novelty_import.import_legacy(lib, tmp_path, project="demo")
    assert e.value.code == "not_found"


def test_bad_project_label_is_rejected(lib: Library, legacy: Path) -> None:
    with pytest.raises(LibraryError):
        novelty_import.import_legacy(lib, legacy, project="../x", apply=True)


# -- adopting imported rows into a claim ---------------------------------------------------------------
def test_adopt_attaches_rows_by_exact_label_and_keeps_the_label(lib: Library, legacy: Path) -> None:
    novelty_import.import_legacy(lib, legacy, project="demo", apply=True)
    with pytest.raises(LibraryError):  # the claim must exist first
        novelty_import.adopt_imported_evidence(lib, "demo", "H05-C2", "C1")
    novelty.save_claims(
        lib, "demo", [{"claim_id": "C1", "kind": "mechanism", "text": "x", "conditions": []}]
    )
    assert novelty_import.adopt_imported_evidence(lib, "demo", "H05-C2", "C1")["attached"] == 1
    assert (
        novelty_import.adopt_imported_evidence(lib, "demo", "H05-C2", "C1")["attached"] == 0
    )  # once
    assert (
        novelty_import.adopt_imported_evidence(lib, "demo", "C1", "C1")["attached"] == 0
    )  # no partial match
    st = novelty.get_novelty_state(lib, "demo")
    [row] = st["evidence"]
    assert row["claim_id"] == "C1" and row["claim_label"] == "H05-C2" and row["imported"] is True
    assert "imported_unverified" in row["flags"]
    assert sum(u["rows"] for u in st["imported_unattached"]) == 3


# -- default project label ------------------------------------------------------------------------------------
def test_default_project_is_the_repository_directory_name(legacy: Path, tmp_path: Path) -> None:
    sub = legacy.parent / "src" / "pkg"
    sub.mkdir(parents=True)
    assert novelty.default_project(sub) == "my-research-repo"
    assert novelty.default_project(legacy.parent) == "my-research-repo"
    odd = tmp_path / "My Repo (v2)!"
    odd.mkdir()
    assert novelty.default_project(odd) == "My-Repo-v2"


# -- CLI ---------------------------------------------------------------------------------------------------------------
def test_cli_import_is_a_dry_run_unless_applied(
    lib: Library, legacy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_native_research_library import cli

    monkeypatch.setattr(cli, "_lib", lambda: lib)
    runner = CliRunner()
    dry = runner.invoke(novelty_app, ["import", str(legacy), "--json"])
    assert dry.exit_code == 0, dry.output
    d = json.loads(dry.output)
    assert d["applied"] is False and d["project"] == "my-research-repo"  # the repository's name
    assert novelty.get_novelty_state(lib, "my-research-repo")["imported_unattached"] == []
    done = runner.invoke(
        novelty_app, ["import", str(legacy), "--apply", "--project", "demo", "--json"]
    )
    assert done.exit_code == 0, done.output
    assert json.loads(done.output)["evidence_added"] == 4
    st = runner.invoke(app, ["novelty", "state", "--project", "demo", "--json"])
    assert len(json.loads(st.output)["imported_unattached"]) == 2
