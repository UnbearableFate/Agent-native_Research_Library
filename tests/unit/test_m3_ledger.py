from __future__ import annotations

from typing import Any

import pytest

from agent_native_research_library import novelty, service
from agent_native_research_library.library import Library, LibraryError
from tests.historical_search import record_search_run
from tests.unit.test_novelty import claim

OK = [{"source": "arxiv", "status": "ok"}, {"source": "openalex", "status": "ok"}]
HALF = [{"source": "arxiv", "status": "ok"}, {"source": "openalex", "status": "failed"}]


def run(lib: Library, query: str, sources: list[dict[str, Any]], day: str, **kw: Any) -> None:
    kw.setdefault("project", "lib.R261210")
    kw.setdefault("purpose", "window")
    record_search_run(
        lib.registry,
        query,
        "online",
        sources,
        created_at=f"{day}T10:00:00Z",
        window_from=2023,
        window_to=2026,
        cutoff_date="2026-12-10",
        **kw,
    )


# -- D4: the literature-scout subagent ------------------------------------------------------------


def test_caller_rephrasings_are_listed_in_the_coverage_block(lib: Library) -> None:
    """ADR 0011 D6: the B-canonical phrasings a caller adds run as purpose=rephrase."""
    novelty.save_claims(lib, "repo", [claim("R261210-H01.C1")], proposal_id="R261210-H01")
    kw = {"project": "repo", "claim_id": "R261210-H01.C1"}
    run(lib, "confidence gated retrieval", OK, "2026-12-01", **kw)
    run(lib, "adaptive retrieval depth", OK, "2026-12-01", purpose="rephrase", **kw)
    text = novelty.export_novelty_report(lib, "repo", "R261210-H01")["text"]
    assert 'rephrasings (1): "adaptive retrieval depth"' in text
    assert "R261210-H01.C1: 2 distinct queries" in text


def test_every_tool_checks_a_task_id_with_the_ledger_rule(lib: Library) -> None:
    """Reading and attribution validate the shared task label consistently."""
    from agent_native_research_library import retrieval
    from tests.unit.test_novelty import make_paper

    pid, _ = make_paper(lib)
    bad = "R261210/survey b"
    calls = {
        "read_paper": lambda: retrieval.read_paper(lib, pid, task_id=bad),
        "record_access": lambda: service.record_access(
            lib, event_id="e1", identifier="arXiv:2401.00001", action="cited", task_id=bad
        ),
    }
    for name, call in calls.items():
        with pytest.raises(LibraryError) as e:
            call()
        assert e.value.code == "invalid_argument", name
    out = retrieval.read_paper(lib, pid, task_id="  ")  # blank means no task
    assert "read_scope" in out
