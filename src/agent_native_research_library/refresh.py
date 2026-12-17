"""A read-only refresh plan for a domain's confirmed survey/inventory pair.

From the host search receipts of the runs that built the pair, the plan lists which searches a
refresh to a new cut-off must run again (replay over the new interval) and which failed searches
must be retried over their original windows, as receipt templates for the new run, and which
cited arXiv papers have a newer archived version or must be checked at the source. It writes
nothing and contacts nothing; the host runs the searches and records receipts as usual. Query
design, back-search of new terms, screening and synthesis stay with the model.

Attempts are grouped by (lineage, exact query, source): the lineage is the task id without its
first segment (the run), so ``R1/RQ2/negative`` and ``R2/RQ2/negative`` are one line of work.
A failed attempt is discharged only by an equivalent answer (same start, same effective end, a
cut-off no earlier); the replay starts at the end of the continuous frontier and repeats that
boundary year.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from .dossiers import _cutoff, _label, _latest_confirmed_pair
from .errors import LibraryError
from .labels import task_label
from .library import Library
from .novelty import project_label

LEFT_TO_THE_MODEL = [
    "back-search of new terms and aliases (record them as ordinary receipts)",
    "checking cited papers for versions newer than the newest archived one",
    "screening, synthesis and ranking",
]
_ARXIV_LABEL = re.compile(r"^v(\d+)$")
MAX_ATTEMPT = 99  # the receipt id must fit for attempt numbers up to this one


def _year(day: str) -> int:
    return int(day[:4])


def _end(a: dict[str, Any]) -> int:
    """The last year an attempt covered: its window end, else its cut-off year."""
    return int(a["window_to"]) if a["window_to"] is not None else _year(a["cutoff_date"])


def _start(a: dict[str, Any]) -> float:
    return float(a["window_from"]) if a["window_from"] is not None else float("-inf")


def _segment(name: str, value: str) -> str:
    v = task_label(value, name=name)
    if "/" in v:
        raise LibraryError("invalid_argument", f"{name} is one task-label segment (no '/')")
    return v


def plan(
    lib: Library,
    label: str,
    *,
    run: str,
    cutoff_date: str,
    project: str | None = None,
    from_runs: list[str] | None = None,
) -> dict[str, Any]:
    lab = _label(label)
    run = _segment("run", run)
    extra = sorted({_segment("from_run", r) for r in from_runs or []})
    c2 = _cutoff(cutoff_date)
    with lib.registry.read() as c:
        c.execute("BEGIN")  # one snapshot for every read below
        try:
            return _plan(c, lab, run, c2, project, extra)
        finally:
            c.execute("COMMIT")


def _plan(
    c: Any, lab: str, run: str, c2: str, project: str | None, extra: list[str]
) -> dict[str, Any]:
    pair = _latest_confirmed_pair(c, lab)
    if pair is None:
        raise LibraryError("no_confirmed_pair", f"{lab} has no confirmed survey/inventory pair")
    c1 = pair["cutoff_date"]
    if c2 < c1:
        raise LibraryError(
            "invalid_argument", f"the new cut-off {c2} is earlier than the pair's {c1}"
        )
    rows = {
        kind: c.execute(
            "SELECT revision, project, task_id, author_uid FROM dossiers WHERE label=? AND kind=? "
            "AND revision<=? ORDER BY revision",
            (lab, kind, pair[key]["revision"]),
        ).fetchall()
        for kind, key in (("survey", "survey"), ("problem_inventory", "inventory"))
    }
    base_survey = rows["survey"][-1]
    proj = project_label(project) if project else base_survey["project"]
    if not proj:
        raise LibraryError(
            "invalid_argument", "the confirmed survey names no project: pass --project"
        )
    sources = {
        (r["author_uid"], r["task_id"].split("/", 1)[0])
        for revisions in rows.values()
        for r in revisions
        if r["task_id"]
    }
    if extra:
        caller = c.execute("SELECT anrl_uid()").fetchone()[0]
        sources.update((caller, prefix) for prefix in extra)
    runs = sorted({prefix for _, prefix in sources})
    if run in runs:
        raise LibraryError("invalid_argument", f"run {run} already built this pair: pick a new one")
    cited = _cited_versions(c, pair)
    attempts, ignored, run_ids = _attempts(c, proj, sources, c2)
    plan_id = hashlib.blake2b(
        json.dumps(
            [pair, c2, run, proj, runs, sorted(run_ids), cited], sort_keys=True, default=str
        ).encode(),
        digest_size=16,
    ).hexdigest()
    out: dict[str, Any] = {
        "label": lab,
        "run": run,
        "project": proj,
        "cutoff_date": c2,
        "plan_id": plan_id,
        "base_pair": pair,
        "base_runs": runs,
        "needs_from_run": not runs,
        "scope": {"receipts": len(run_ids), "ignored": ignored},
        "items": [],
        "bounded": [],
        "errors": [],
        "cited_versions": cited,
        "left_to_the_model": LEFT_TO_THE_MODEL,
    }
    if runs:
        items, bounded = _obligations(attempts, run, c2)
        out["bounded"] = bounded
        stored = _new_run_receipts(c, proj, run)
        for item in items:
            _status(item, stored, run, out["errors"])
        out["items"] = [i for i in items if "receipt" in i]
    counts: dict[str, int] = {"replay": 0, "retry": 0, "pending": 0, "answered": 0, "failed": 0}
    for i in out["items"]:
        for reason in i["reasons"]:
            counts[reason] += 1
        counts[i["status"]] += 1
    out["counts"] = counts
    return out


def _attempts(
    c: Any, project: str, sources: set[tuple[int, str]], c2: str
) -> tuple[list[dict[str, Any]], dict[str, int], list[str]]:
    """Survey receipts of the base runs, read from the host payload (which keeps ``not_run``)."""
    found: list[dict[str, Any]] = []
    ignored = {"later_cutoff": 0}
    ids: list[str] = []
    for r in c.execute(
        "SELECT owner_uid, run_id, receipt_id, task_id, top_hits_json, created_at FROM search_runs "
        "WHERE project=? AND mode='host' AND purpose='survey' AND claim_id IS NULL "
        "ORDER BY created_at, rowid",
        (project,),
    ):
        if (r["owner_uid"], (r["task_id"] or "").split("/", 1)[0]) not in sources:
            continue
        p = json.loads(r["top_hits_json"])
        if p["cutoff_date"] > c2:
            ignored["later_cutoff"] += 1
            continue
        ids.append(r["run_id"])
        found.append(
            {
                "owner_uid": r["owner_uid"],
                "run_id": r["run_id"],
                "receipt_id": r["receipt_id"],
                "task_id": p["task_id"],
                "query": p["query"],
                "source": p["source"],
                "status": p["status"],
                "window_from": p.get("window_from"),
                "window_to": p.get("window_to"),
                "cutoff_date": p["cutoff_date"],
                "count": p.get("count"),
                "recorded_at": r["created_at"],
            }
        )
    return found, ignored, ids


def _lineage(task_id: str) -> str:
    return task_id.split("/", 1)[1] if "/" in task_id else task_id


def _covered_through(ok: list[dict[str, Any]]) -> int | None:
    """The end of the continuous frontier: the connected union of answered intervals that holds
    the earliest frontier answer (one that reached its run's cut-off year or was open). None
    when no answer reached its cut-off: the group was deliberately bounded."""
    frontier = [
        a for a in ok if a["window_to"] is None or a["window_to"] >= _year(a["cutoff_date"])
    ]
    if not frontier:
        return None
    first = min(frontier, key=lambda a: (_start(a), _end(a)))
    lo, hi = _start(first), _end(first)
    grown = True
    while grown:  # absorb every interval that overlaps or touches [lo, hi] (year granularity)
        grown = False
        for a in ok:
            s, e = _start(a), _end(a)
            if s <= hi + 1 and e >= lo - 1 and (s < lo or e > hi):
                lo, hi = min(lo, s), max(hi, e)
                grown = True
    return int(hi)


def _obligations(
    attempts: list[dict[str, Any]], run: str, c2: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for a in attempts:
        groups.setdefault((_lineage(a["task_id"]), a["query"], a["source"]), []).append(a)
    items: dict[tuple[Any, ...], dict[str, Any]] = {}
    bounded: list[dict[str, Any]] = []
    y2 = _year(c2)

    def add(lineage: str, query: str, source: str, wf: int | None, wt: int, reason: str,
            origins: list[dict[str, Any]]) -> None:  # fmt: skip
        task = f"{run}/{lineage}"
        key = (task, query, source, wf, wt)
        item = items.setdefault(
            key,
            {
                "request": {
                    "task_id": task,
                    "query": query,
                    "source": source,
                    "purpose": "survey",
                    "cutoff_date": c2,
                    "window_from": wf,
                    "window_to": wt,
                },
                "reasons": [],
                "origins": [],
            },
        )
        if reason not in item["reasons"]:
            item["reasons"].append(reason)
        seen = {o["run_id"] for o in item["origins"]}
        item["origins"] += [_origin(o) for o in origins if o["run_id"] not in seen]

    for (lineage, query, source), group in groups.items():
        ok = [a for a in group if a["status"] == "ok"]
        for b in (a for a in group if a["status"] in ("failed", "not_run")):
            if any(
                a["window_from"] == b["window_from"]
                and _end(a) == _end(b)
                and a["cutoff_date"] >= b["cutoff_date"]
                for a in ok
            ):
                continue  # an equivalent request answered it
            # exactly its window; an open end is frozen at its own cut-off year
            add(lineage, query, source, b["window_from"], _end(b), "retry", [b])
        if not ok:
            continue
        through = _covered_through(ok)
        if through is None:
            bounded.append(
                {
                    "lineage": lineage,
                    "query": query,
                    "source": source,
                    "origins": [_origin(a) for a in ok],
                }  # fmt: skip
            )
            continue
        add(lineage, query, source, through, y2, "replay", ok)
    out = sorted(
        items.values(),
        key=lambda i: (
            i["request"]["task_id"],
            i["request"]["query"],
            i["request"]["source"],
            -1 if i["request"]["window_from"] is None else i["request"]["window_from"],
            i["request"]["window_to"],
        ),
    )
    for i in out:
        i["reasons"].sort(key=["replay", "retry"].index)
        i["item_id"] = hashlib.blake2b(
            json.dumps(
                [
                    i["request"][k]
                    for k in (
                        "task_id",
                        "query",
                        "source",
                        "purpose",
                        "window_from",
                        "window_to",
                        "cutoff_date",
                    )
                ],  # fmt: skip
                ensure_ascii=False,
            ).encode(),
            digest_size=10,
        ).hexdigest()
    return out, bounded


def _origin(a: dict[str, Any]) -> dict[str, Any]:
    return {
        k: a[k]
        for k in (
            "owner_uid",
            "run_id",
            "receipt_id",
            "task_id",
            "status",
            "window_from",
            "window_to",
            "cutoff_date",
            "count",
        )
    }


def _new_run_receipts(c: Any, project: str, run: str) -> list[dict[str, Any]]:
    """Receipts of the new run (by task id: status is matched by request fields) and receipts
    holding an id under the run (attempt numbers and conflicts), whatever their request."""
    out = []
    n, prefix = len(run) + 1, f"{run}/"
    for r in c.execute(
        "SELECT receipt_id, top_hits_json, created_at FROM search_runs "
        "WHERE owner_uid=anrl_uid() AND project=? AND mode='host' AND (substr(receipt_id, 1, ?)=? OR substr(task_id, 1, ?)=?) "
        "ORDER BY created_at, rowid",
        (project, n, prefix, n, prefix),
    ):
        out.append({"receipt_id": r["receipt_id"], **json.loads(r["top_hits_json"])})
    return out


def _status(
    item: dict[str, Any], stored: list[dict[str, Any]], run: str, errors: list[dict[str, Any]]
) -> None:
    """The item's attempts under the new run (matched by request fields), conflicts on its id
    prefix, and the receipt template of its next attempt (numbered past every occupied
    suffix)."""
    req = item.pop("request")
    prefix = f"{run}/{item['item_id']}/"
    fields = list(req)
    attempts, conflicts, used = [], [], [0]
    for r in stored:
        same = all(r.get(k) == req[k] for k in fields)
        if r["receipt_id"].startswith(prefix):
            tail = r["receipt_id"][len(prefix) :]
            if tail.isdigit():
                used.append(int(tail))
            if not same:
                conflicts.append(r["receipt_id"])
        if same:
            attempts.append(
                {"receipt_id": r["receipt_id"], "status": r["status"], "count": r.get("count")}
            )
    n = max(used) + 1
    try:
        task_label(req["task_id"])
        task_label(f"{prefix}{max(n, MAX_ATTEMPT)}", name="receipt_id")
    except LibraryError as e:
        errors.append(
            {
                "item_id": item["item_id"],
                "task_id": req["task_id"],
                "error": e.message,
                "reasons": item["reasons"],
            }  # fmt: skip
        )
        return
    item["receipt"] = {"receipt_id": f"{prefix}{n}", **req}
    item["attempts"] = attempts
    item["status"] = (
        "answered"
        if any(a["status"] == "ok" for a in attempts)
        else "failed"
        if attempts
        else "pending"
    )
    if conflicts:
        item["conflicts"] = conflicts


def _arxiv_number(label: str | None) -> int | None:
    m = _ARXIV_LABEL.match(label or "")
    return int(m.group(1)) if m else None


def _cited_versions(c: Any, pair: dict[str, Any]) -> list[dict[str, Any]]:
    """Per cited paper with an arXiv identity (a registered arXiv identifier, archived arXiv
    bytes or an arXiv citation): each selector's written pin and its resolution, fallback
    selections of unpinned (legacy) citations, never promoted to pins, and the newest archived
    arXiv version in numeric order, compared with the highest written arXiv pin. Plus arXiv
    citations that resolved to no paper."""
    owner = {pair["survey"]["dossier_id"]: "survey", pair["inventory"]["dossier_id"]: "inventory"}
    cites = c.execute(
        "SELECT dossier_id, ref, paper_id, version_id, detail_json FROM dossier_citations "
        "WHERE dossier_id IN (?, ?) ORDER BY ref, dossier_id",
        (pair["survey"]["dossier_id"], pair["inventory"]["dossier_id"]),
    ).fetchall()
    papers: dict[str, dict[str, Any]] = {}
    unresolved: dict[str, set[str]] = {}

    def observe(bucket: dict[str, dict[str, Any]], obs: dict[str, Any], who: str) -> None:
        """One entry per distinct resolution of a selector; ``in`` names the documents that
        saved it (the survey and the inventory are audited at different times)."""
        key = json.dumps(obs, sort_keys=True)
        bucket.setdefault(key, {**obs, "in": []})["in"].append(who)

    for r in cites:
        who = owner[r["dossier_id"]]
        if r["paper_id"] is None:
            if r["ref"].lower().startswith("arxiv:"):
                unresolved.setdefault(r["ref"], set()).add(who)
            continue
        detail = json.loads(r["detail_json"] or "{}")
        p = papers.setdefault(r["paper_id"], {"refs": set(), "pins": {}, "unpinned": {}})
        p["refs"].add(r["ref"])
        if "pinned" not in detail:  # a row stored before selectors were recorded
            obs = {"selector": r["ref"], "version_id": r["version_id"],
                   "selection_reason": "legacy_row"}  # fmt: skip
            observe(p["unpinned"], obs, who)
        elif detail["pinned"]:
            pin = detail.get("pin") or {}
            obs = {
                "selector": r["ref"],
                "label": pin.get("label"),  # an arXiv vN as written
                "written_version_id": pin.get("version_id"),
                "version_id": r["version_id"],  # what the pin resolved to, if anything
                "error": detail.get("pin_error"),
            }
            observe(p["pins"], obs, who)
        else:
            obs = {"selector": r["ref"], "version_id": r["version_id"],
                   "selection_reason": detail.get("selection_reason")}  # fmt: skip
            observe(p["unpinned"], obs, who)
    out: list[dict[str, Any]] = []
    for pid in sorted(papers):
        p = papers[pid]
        ids = [
            row[0]
            for row in c.execute(
                "SELECT value FROM identifiers WHERE paper_id=? AND namespace='arxiv' "
                "ORDER BY value",
                (pid,),
            )
        ]
        versions = {
            v["version_id"]: dict(v)
            for v in c.execute(
                "SELECT version_id, source, version_label, digest FROM versions WHERE paper_id=?",
                (pid,),
            )
        }
        arxiv = [v for v in versions.values() if v["source"] == "arxiv" and v["digest"]]
        refs = sorted(p["refs"])
        if not ids and not arxiv and not any(x.lower().startswith("arxiv:") for x in refs):
            continue
        by_label: dict[str, set[str]] = {}
        for version in arxiv:
            by_label.setdefault(version["version_label"], set()).add(version["digest"])
        numbered = sorted((n, lbl) for lbl in by_label if (n := _arxiv_number(lbl)) is not None)
        pins = []
        written: list[int] = []
        for key in sorted(p["pins"]):
            pin = {**p["pins"][key], "in": sorted(p["pins"][key]["in"])}
            v = versions.get(pin["version_id"] or "")
            pin["source"] = v["source"] if v else None
            pin["resolved_label"] = v["version_label"] if v else None
            # the arXiv revision the author chose: a written vN, else an id pin to an arXiv copy
            n = _arxiv_number(pin["label"])
            if n is None and v is not None and v["source"] == "arxiv":
                n = _arxiv_number(v["version_label"])
            if n is not None:
                written.append(n)
            pins.append(pin)
        highest = max(written) if written else None
        out.append(
            {
                "paper_id": pid,
                "arxiv_ids": ids,
                "refs": refs,
                "pins": pins,
                "unpinned": [
                    {**p["unpinned"][k], "in": sorted(p["unpinned"][k]["in"])}
                    for k in sorted(p["unpinned"])
                ],
                "highest_pinned_label": f"v{highest}" if highest is not None else None,
                "archived_arxiv_labels": [lbl for _, lbl in numbered],
                "newest_archived_label": numbered[-1][1] if numbered else None,
                # None: no arXiv revision was pinned, so there is nothing to compare (check it)
                "newer_archived": (
                    None if highest is None else bool(numbered and numbered[-1][0] > highest)
                ),
                "conflicting_labels": sorted(k for k, d in by_label.items() if len(d) > 1),
            }
        )
    for ref in sorted(unresolved):
        out.append(
            {"paper_id": None, "refs": [ref], "unresolved": True, "in": sorted(unresolved[ref])}
        )
    return out


__all__ = ["plan"]
