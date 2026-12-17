"""Fixture-only SQL for old database rows; never a current receipt."""

import json
from typing import Any

from agent_native_research_library.registry import new_id
from agent_native_research_library.schemas import utcnow


# -- search runs ---------------------------------------------------------------------
def record_search_run(
    self,
    query: str,
    mode: str,
    sources: list[dict[str, Any]],
    *,
    project: str | None = None,
    claim_id: str | None = None,
    purpose: str | None = None,
    window_from: int | None = None,
    window_to: int | None = None,
    cutoff_date: str | None = None,
    top_hits: list[dict[str, Any]] | None = None,
    created_at: str | None = None,
    task_id: str | None = None,
) -> str:
    """One search. ``project``/``claim_id``/``task_id``/``purpose``/window/cut-off make it part
    of a query ledger (ADR 0010 for claims, ADR 0011 D2 for tasks); plain searches leave them
    empty."""
    rid = new_id()
    with self.write() as c:
        c.execute(
            "INSERT INTO search_runs (run_id,query,mode,sources_json,created_at,project,"
            "claim_id,task_id,purpose,window_from,window_to,cutoff_date,top_hits_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid,
                query,
                mode,
                json.dumps(sources, default=str),
                created_at or utcnow(),
                project,
                claim_id,
                task_id,
                purpose,
                window_from,
                window_to,
                cutoff_date,
                json.dumps(top_hits, default=str) if top_hits is not None else None,
            ),
        )
    return rid


def record_search_papers(self, run_id: str, paper_ids: list[str]) -> None:
    """The papers a search returned, in rank order (ADR 0011 D8 staleness)."""
    rows = [(run_id, pid, rank) for rank, pid in enumerate(dict.fromkeys(paper_ids), 1)]
    if rows:
        with self.write() as c:
            c.executemany(
                "INSERT OR IGNORE INTO search_run_papers (run_id,paper_id,rank) VALUES (?,?,?)",
                rows,
            )
