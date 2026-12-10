"""ADR 0011 D2: searches attributed to a task (a survey perspective, a screen) and read back with
get_search_ledger."""

from __future__ import annotations

from typing import Any

import pytest

from agent_native_research_library import novelty, service
from agent_native_research_library.library import Library, LibraryError
from tests.unit.test_novelty import claim, fake_arxiv  # noqa: F401 - fixture

OK = [{"source": "arxiv", "status": "ok"}, {"source": "openalex", "status": "ok"}]
HALF = [{"source": "arxiv", "status": "ok"}, {"source": "openalex", "status": "failed"}]


def run(lib: Library, query: str, sources: list[dict[str, Any]], day: str, **kw: Any) -> None:
    kw.setdefault("project", "lib.R261210")
    kw.setdefault("purpose", "window")
    lib.registry.record_search_run(
        query,
        "online",
        sources,
        created_at=f"{day}T10:00:00Z",
        window_from=2023,
        window_to=2026,
        cutoff_date="2026-12-10",
        **kw,
    )


@pytest.mark.asyncio
async def test_a_task_search_is_recorded_and_read_back_by_prefix(
    lib: Library,
    fake_arxiv: dict[str, Any],  # noqa: F811
) -> None:
    await service.search_online(
        lib,
        "world model optimizer instability",
        sources=["arxiv"],
        filters={"year_from": 2023, "year_to": 2026},
        project="lib.R261210",
        task_id="R261210/survey-b/critics",
        purpose="window",
        cutoff_date="2026-12-10",
    )
    await service.search_online(
        lib,
        "muon optimizer",
        sources=["arxiv"],
        project="lib.R261210",
        task_id="R261210/survey-a/mainstream",
    )
    out = service.get_search_ledger(lib, "lib.R261210", task_prefix="R261210/survey-b/")
    [e] = out["entries"]
    assert (e["task_id"], e["claim_id"], e["window_from"], e["window_to"]) == (
        "R261210/survey-b/critics",
        None,
        2023,
        2026,
    )
    assert e["sources_ok"] == ["arxiv"] and e["last_full_run"] == e["last_run"]
    assert service.get_search_ledger(lib, "lib.R261210")["entries_total"] == 2


def test_task_entries_stay_apart_and_out_of_the_novelty_state(lib: Library) -> None:
    novelty.save_claims(lib, "lib.R261210", [claim("C1")])
    run(lib, "same words", OK, "2026-12-01", task_id="R261210/survey-b/critics")
    run(lib, "same words", OK, "2026-12-01", task_id="R261210/survey-b/mainstream")
    run(lib, "same words", OK, "2026-12-01", claim_id="C1")
    entries = service.get_search_ledger(lib, "lib.R261210")["entries"]
    assert sorted((e["task_id"] or "", e["claim_id"] or "") for e in entries) == [
        ("", "C1"),
        ("R261210/survey-b/critics", ""),
        ("R261210/survey-b/mainstream", ""),
    ]
    # the novelty check of the default proposal sees its claim's searches, not the survey's
    [q] = novelty.get_novelty_state(lib, "lib.R261210")["queries"]
    assert q["claim_id"] == "C1"


def test_the_summary_counts_per_task_and_source_and_keeps_failures_visible(lib: Library) -> None:
    run(lib, "q1", OK, "2026-12-01", task_id="R261210/survey-b/critics")
    run(lib, "q1", HALF, "2026-12-02", task_id="R261210/survey-b/critics")
    run(lib, "q2", OK, "2026-12-02", task_id="R261210/survey-b/critics")
    run(lib, "q3", OK, "2026-12-03", task_id="R261210/survey-b/history")
    s = service.get_search_ledger(lib, "lib.R261210", task_prefix="R261210/survey-b/", summary=True)
    assert "entries" not in s
    tasks = {g["task"]: g for g in s["summary"]["tasks"]}
    critics = tasks["R261210/survey-b/critics"]
    assert (critics["entries"], critics["runs"]) == (2, 3)
    # q1's latest attempt failed on openalex: that window was not fully searched there
    assert critics["last_full_run"] == "2026-12-01"
    assert critics["sources"]["openalex"] == {
        "entries_answered": 1,
        "entries_failed": 1,
        "runs_ok": 2,
        "runs_failed": 1,
    }
    assert s["summary"]["sources"]["arxiv"]["runs_ok"] == 4
    assert tasks["R261210/survey-b/history"]["last_full_run"] == "2026-12-03"


def test_a_task_needs_a_project_and_a_plain_label(lib: Library) -> None:
    kw: dict[str, Any] = {"claim_id": None, "purpose": None, "cutoff_date": None}
    with pytest.raises(LibraryError) as e:
        novelty.ledger_fields(lib, project=None, task_id="R1/x", **kw)
    assert e.value.code == "invalid_argument"
    for bad in ("R1 x", "/R1", "R1/x;drop", "x" * 129):
        with pytest.raises(LibraryError) as e:
            novelty.ledger_fields(lib, project="p", task_id=bad, **kw)
        assert e.value.code == "invalid_argument", bad
    ok = novelty.ledger_fields(lib, project="p", task_id="R261210/survey-b/critics", **kw)
    assert ok["task_id"] == "R261210/survey-b/critics" and ok["claim_id"] is None


def test_a_prefix_is_literal_not_a_pattern(lib: Library) -> None:
    run(lib, "q", OK, "2026-12-01", task_id="R261210_b/critics")
    run(lib, "q", OK, "2026-12-01", task_id="R261210xb/critics")  # "_" is no wildcard here
    out = service.get_search_ledger(lib, "lib.R261210", task_prefix="R261210_b/")
    assert [e["task_id"] for e in out["entries"]] == ["R261210_b/critics"]


# -- D4: the literature-scout subagent ------------------------------------------------------------
async def test_the_scout_is_least_privilege_and_uses_only_registered_tools() -> None:
    import re

    from fastmcp import Client

    from agent_native_research_library import agents_install, mcp_server
    from agent_native_research_library.config import AgentsConfig

    text = agents_install.render_literature_scout(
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
        "record_access",
    ):
        assert forbidden not in tools, forbidden
    async with Client(mcp_server.mcp) as c:
        registered = {t.name for t in await c.list_tools()}
    used = set(re.findall(r"mcp__research-library__([a-z_]+)", tools))
    assert {"search_online", "get_search_ledger", "fetch_paper"} <= used <= registered


def test_the_shipped_scout_matches_the_renderer() -> None:
    from pathlib import Path

    from agent_native_research_library import agents_install
    from agent_native_research_library.config import Config

    shipped = Path(__file__).resolve().parents[2] / "integrations/claude/agents/literature-scout.md"
    assert shipped.read_text() == agents_install.render_literature_scout(Config().agents)


def test_caller_rephrasings_are_listed_in_the_coverage_block(lib: Library) -> None:
    """ADR 0011 D6: the B-canonical phrasings a caller adds run as purpose=rephrase."""
    novelty.save_claims(lib, "repo", [claim("R261210-H01.C1")], proposal_id="R261210-H01")
    kw = {"project": "repo", "claim_id": "R261210-H01.C1"}
    run(lib, "confidence gated retrieval", OK, "2026-12-01", **kw)
    run(lib, "adaptive retrieval depth", OK, "2026-12-01", purpose="rephrase", **kw)
    text = novelty.export_novelty_report(lib, "repo", "R261210-H01")["text"]
    assert 'rephrasings (1): "adaptive retrieval depth"' in text
    assert "R261210-H01.C1: 2 distinct queries" in text


@pytest.mark.asyncio
async def test_an_attributed_search_records_its_hits_without_making_them_project_members(
    lib: Library,
    fake_arxiv: dict[str, Any],  # noqa: F811
) -> None:
    """Project membership (exports, the search_local filter) keeps its pre-M3 meaning: a search
    hit is not a member. The hits are stored with the run for the dossier staleness facts."""
    from agent_native_research_library.export.model import SelectionParams, select_candidates

    out = await service.search_online(
        lib, "world model optimizer", sources=["arxiv"], project="repo", task_id="R261210/f1/I01"
    )
    pids = [r["paper_id"] for r in out["results"]]
    assert len(pids) == 2 and all(pids)
    assert select_candidates(lib, SelectionParams(project="repo")).candidates == []
    with lib.registry.read() as c:
        assert (
            c.execute("SELECT COUNT(*) FROM observations WHERE project='repo'").fetchone()[0] == 0
        )
        hits = c.execute(
            "SELECT paper_id FROM search_run_papers WHERE run_id=? ORDER BY rank", (out["run_id"],)
        ).fetchall()
    assert [h[0] for h in hits] == pids
    await service.search_online(lib, "world model optimizer", sources=["arxiv"])  # no project
    with lib.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM search_run_papers").fetchone()[0] == 2


def test_every_tool_checks_a_task_id_with_the_ledger_rule(lib: Library) -> None:
    """A task id one tool accepts must not be refused by another (the scout passes the same id to
    search_online, fetch_paper and read_paper)."""
    from agent_native_research_library import retrieval
    from tests.unit.test_novelty import make_paper

    pid, _ = make_paper(lib)
    bad = "R261210/survey b"  # a space: search_online refuses it
    calls = {
        "fetch_paper": lambda: service.fetch_paper(lib, "arXiv:2401.09999", task_id=bad),
        "read_paper": lambda: retrieval.read_paper(lib, pid, task_id=bad),
        "record_access": lambda: service.record_access(
            lib, event_id="e1", identifier="arXiv:2401.00001", action="cited", task_id=bad
        ),
    }
    for name, call in calls.items():
        with pytest.raises(LibraryError) as e:
            call()
        assert e.value.code == "invalid_argument", name
    out = retrieval.read_paper(lib, pid, task_id="  ")  # blank means no task, as in search_online
    assert "read_scope" in out
