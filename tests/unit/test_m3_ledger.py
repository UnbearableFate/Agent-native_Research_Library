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
