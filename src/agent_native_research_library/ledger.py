"""The search ledger: what was searched, where, in which window, and whether each source answered.

Every online search that names a ``project`` is recorded in ``search_runs`` with its claim
(novelty checks, ADR 0010) or its task (surveys and screens, ADR 0011 D2), the purpose, the year
window, the cut-off date and the per-source status. This module reads those rows back: one entry per
(claim, task, query text, window), so searches that asked different things are never merged.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .errors import LibraryError

_TASK = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:\-/]{0,127}$")


def task_label(task_id: str, *, name: str = "task_id") -> str:
    """A task id such as ``R261210/survey-b/critics``: letters, digits, ``. _ : - /``, at most
    128 characters."""
    t = str(task_id or "").strip()
    if not _TASK.match(t):
        raise LibraryError(
            "invalid_argument", f"{name} must be a short label (letters, digits, . _ : - /)"
        )
    return t


def optional_task_label(task_id: str | None) -> str | None:
    """``task_label`` for an optional argument: None or blank means no task. Every tool that
    takes a ``task_id`` checks it here, so an id one tool accepts is never refused by another."""
    if task_id is None or not str(task_id).strip():
        return None
    return task_label(task_id)


def source_names(sources: Any, *, ok: bool) -> set[str]:
    """Sources that answered (``ok``) or that failed; imported rows are neither."""
    if not isinstance(sources, list):
        return set()
    wanted = ("ok",) if ok else ("failed", "unavailable")
    return {
        str(s["source"])
        for s in sources
        if isinstance(s, dict) and s.get("source") and s.get("status") in wanted
    }


def qkey(query: str) -> str:
    return " ".join(query.lower().split())


def window_label(wf: int | None, wt: int | None) -> str:
    if wf is None:
        return f"unbounded (to {wt})" if wt else "unbounded"
    return f"{wf}–{wt or 'now'}"


def query_ledger(
    c: Any,
    project: str,
    *,
    claim_ids: set[str] | None = None,
    include_unattributed: bool = True,
    claim_id: str | None = None,
    task_prefix: str | None = None,
) -> list[dict[str, Any]]:
    """One entry per (claim, task, query text, window) of ``project``.

    Filters: ``claim_ids`` keeps the entries of those claims (plus, with ``include_unattributed``,
    the project's entries that name neither a claim nor a task: plain project searches and imported
    legacy queries); ``claim_id`` one claim; ``task_prefix`` the tasks whose id starts with it.

    For each source an entry keeps the latest attempt, the latest answered run and the number of
    answered and failed runs. ``sources_failed`` are the sources whose latest attempt in this window
    failed (that window was not searched there); ``sources_ok`` those whose latest attempt answered.
    ``last_full_run`` is the date from which every source ever asked in this window has an answered
    search (the oldest of their latest answered runs; ``None`` while one never answered): resume
    from there."""
    sql = (
        "SELECT query, mode, purpose, claim_id, task_id, window_from, window_to, cutoff_date, "
        "sources_json, created_at FROM search_runs WHERE project=?"
    )
    args: list[Any] = [project]
    if claim_ids is not None:
        ids = sorted(claim_ids)
        cond = f"claim_id IN ({','.join('?' * len(ids))})" if ids else "0"
        if include_unattributed:
            cond = f"({cond} OR (claim_id IS NULL AND task_id IS NULL))"
        sql += f" AND {cond}"
        args += ids
    if claim_id is not None:
        sql += " AND claim_id=?"
        args.append(claim_id)
    if task_prefix is not None:
        sql += " AND task_id IS NOT NULL AND substr(task_id, 1, ?)=?"
        args += [len(task_prefix), task_prefix]
    rows = c.execute(sql + " ORDER BY created_at, rowid", args).fetchall()
    ledger: dict[tuple[Any, ...], dict[str, Any]] = {}
    for r in rows:
        sources = json.loads(r["sources_json"] or "[]")
        legacy = (
            str(sources[0].get("window") or "") if r["mode"] == "imported" and sources else None
        )
        key = (
            r["claim_id"],
            r["task_id"],
            qkey(r["query"]),
            r["window_from"],
            r["window_to"],
            legacy,
        )
        day = r["created_at"][:10]
        e = ledger.setdefault(
            key,
            {
                "claim_id": r["claim_id"],
                "task_id": r["task_id"],
                "query": r["query"],
                "window_from": r["window_from"],
                "window_to": r["window_to"],
                "window": (
                    f"imported: {legacy or 'no window stated'}"
                    if legacy is not None
                    else window_label(r["window_from"], r["window_to"])
                ),
                "runs": 0,
                "first_run": day,
                "purposes": set(),
                "sources": {},
            },
        )
        e.update(
            runs=e["runs"] + 1,
            last_run=day,
            last_purpose=r["purpose"],
            cutoff_date=r["cutoff_date"],
            imported=r["mode"] == "imported",
        )
        if r["purpose"]:
            e["purposes"].add(r["purpose"])
        ok, failed = source_names(sources, ok=True), source_names(sources, ok=False)
        for name in sorted(ok | failed):
            st = e["sources"].setdefault(
                name, {"latest": None, "last_ok": None, "runs_ok": 0, "runs_failed": 0}
            )
            st["latest"] = "ok" if name in ok else "failed"
            if name in ok:
                st["last_ok"] = day
                st["runs_ok"] += 1
            else:
                st["runs_failed"] += 1
    for e in ledger.values():
        srcs = e["sources"]
        e["purposes"] = sorted(e["purposes"])
        e["sources_ok"] = sorted(n for n, st in srcs.items() if st["latest"] == "ok")
        e["sources_failed"] = sorted(n for n, st in srcs.items() if st["latest"] == "failed")
        oks = [st["last_ok"] for st in srcs.values()]
        e["last_full_run"] = min(oks) if oks and None not in oks else None
    return list(ledger.values())


def summarise(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Counts per task (claim entries count under ``claim:<id>``, the rest under ``(none)``) and
    per source: entries whose latest attempt answered or failed, and answered / failed runs (the
    answer rate)."""
    groups: dict[str, dict[str, Any]] = {}
    totals: dict[str, dict[str, int]] = {}
    for e in entries:
        name = e["task_id"] or (f"claim:{e['claim_id']}" if e["claim_id"] else "(none)")
        g = groups.setdefault(
            name,
            {
                "entries": 0,
                "runs": 0,
                "first_run": e["first_run"],
                "last_run": e["last_run"],
                "cutoff_dates": set(),
                "full_runs": [],
                "sources": {},
            },
        )
        g["entries"] += 1
        g["runs"] += e["runs"]
        g["first_run"] = min(g["first_run"], e["first_run"])
        g["last_run"] = max(g["last_run"], e["last_run"])
        if e["cutoff_date"]:
            g["cutoff_dates"].add(e["cutoff_date"])
        g["full_runs"].append(e["last_full_run"])
        for src, st in e["sources"].items():
            for counts in (
                g["sources"].setdefault(src, _zero()),
                totals.setdefault(src, _zero()),
            ):
                counts["entries_answered" if st["latest"] == "ok" else "entries_failed"] += 1
                counts["runs_ok"] += st["runs_ok"]
                counts["runs_failed"] += st["runs_failed"]
    out = []
    for name, g in sorted(groups.items()):
        fr = g.pop("full_runs")
        out.append(
            {
                "task": name,
                **g,
                "cutoff_dates": sorted(g["cutoff_dates"]),
                # the date from which every entry of the task has a full run (None: one has not)
                "last_full_run": min(fr) if fr and None not in fr else None,
            }
        )
    return {"tasks": out, "sources": totals}


def _zero() -> dict[str, int]:
    return {"entries_answered": 0, "entries_failed": 0, "runs_ok": 0, "runs_failed": 0}
