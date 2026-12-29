"""A read-only progress snapshot of one project's intake and evidence (Release B item 2).

It reads what the registry and the native cache already hold: per submitted item the import
state, the bound paper and version, the native-text and index state of that version, and the
project's evidence on it that is not settled yet. It takes no lease, runs no job, contacts no
service, verifies nothing and writes nothing. A relationship that is not stored is reported as
unknown (null), never as zero.
"""

from __future__ import annotations

import json
from typing import Any

from . import native_text, search_index
from .errors import LibraryError
from .labels import task_label
from .library import Library
from .novelty import project_label
from .service import index_facts

PAGE = 50
MAX_SUBMISSIONS = 50


def get_progress(
    lib: Library,
    project: str,
    *,
    submission_ids: list[str] | None = None,
    task_prefix: str | None = None,
    offset: int = 0,
    owner_uid: int | None = None,
) -> dict[str, Any]:
    """One snapshot by submission ids or by task prefix (items whose ``task_id`` starts with it,
    plus the host search receipts under it). Follow ``next_offset`` until null."""
    proj = project_label(project)
    if (submission_ids is None) == (task_prefix is None):
        raise LibraryError("invalid_argument", "give submission_ids or task_prefix (one of them)")
    if offset < 0:
        raise LibraryError("invalid_argument", "negative offset")
    subs: list[str] = []
    prefix = None
    if submission_ids is not None:
        if not submission_ids or len(submission_ids) > MAX_SUBMISSIONS:
            raise LibraryError("invalid_argument", f"1 to {MAX_SUBMISSIONS} submission ids")
        subs = [str(s) for s in dict.fromkeys(submission_ids)]
    else:
        prefix = task_label(str(task_prefix))
    with lib.registry.read(owner_uid) as c:
        c.execute("BEGIN")  # one snapshot of every row below
        try:
            if prefix is None:
                marks = ",".join("?" * len(subs))
                rows = c.execute(
                    "SELECT s.submission_id, s.item_id, j.* FROM survey_items s "  # noqa: S608 -- placeholders only
                    f"JOIN jobs j USING(job_id) WHERE s.owner_uid=anrl_uid() AND s.submission_id IN ({marks}) AND j.project=? "
                    "ORDER BY s.rowid LIMIT ? OFFSET ?",
                    (*subs, proj, PAGE + 1, offset),
                ).fetchall()
                known = {
                    r[0]
                    for r in c.execute(
                        f"SELECT DISTINCT s.submission_id FROM survey_items s JOIN jobs j "  # noqa: S608 -- placeholders only
                        f"USING(job_id) WHERE s.owner_uid=anrl_uid() AND s.submission_id IN ({marks}) AND j.project=?",
                        (*subs, proj),
                    )
                }
                receipts = None
            else:
                rows = c.execute(
                    "SELECT s.submission_id, s.item_id, j.* FROM survey_items s JOIN jobs j "
                    "USING(job_id) WHERE s.owner_uid=anrl_uid() AND j.project=? AND "
                    "substr(COALESCE(json_extract(j.payload_json,'$.task_id'),''),1,?)=? "
                    "ORDER BY s.rowid LIMIT ? OFFSET ?",
                    (proj, len(prefix), prefix, PAGE + 1, offset),
                ).fetchall()
                known = set()
                receipts = _receipts(c, proj, prefix)
            items = [_item(lib, c, proj, r) for r in rows[:PAGE]]
        finally:
            c.execute("ROLLBACK")
    _observe_native(lib, items)  # filesystem and search index: after the registry snapshot
    out: dict[str, Any] = {
        "project": proj,
        "owner_uid": lib.actor_uid if owner_uid is None else owner_uid,
        "items": items,
        "next_offset": offset + PAGE if len(rows) > PAGE else None,
        "totals_in_page": _totals(items),
        "note": "a snapshot of stored state: accepted is not archived, archived is not indexed, "
        "and a pending check is not a miss. Call it on resume or after a relevant completion, "
        "not on a timer.",
    }
    if prefix is None:
        out["unknown_submissions"] = [s for s in subs if s not in known]
    else:
        out["task_prefix"] = prefix
        out["search_receipts"] = receipts
    return out


def _observe_native(lib: Library, items: list[dict[str, Any]]) -> None:
    """The native cache and search state of each PDF item, observed now: outside the registry
    snapshot, with one search-index read for the page (an optional, derived file must not hold
    the registry's read lock while it waits)."""
    # Only bound PDFs carry a digest; text snapshots already have their final native state.
    natives = [
        (i["version_id"], n) for i in items if (n := i["native"]) is not None and "digest" in n
    ]
    searches = search_index.entry_states(lib, list({(v, n["digest"]) for v, n in natives}))
    for vid, n in natives:
        digest, latest = n.pop("digest"), n.pop("latest_job_state")
        cached = native_text.load(lib, digest)
        if cached is not None:
            state, reason = "ready", None
        elif latest is None:
            state, reason = "missing", "native_text_not_requested"
        elif latest == "permanent_failure":
            state, reason = "failed", "native_extraction_failed"
        elif latest == "succeeded":
            state, reason = "missing", "native_cache_missing"
        else:
            state, reason = "pending", "native_text_not_ready"
        search = searches[vid]
        n.update(
            state=state,
            reason=reason,
            # whether search_local can find its passages now (complete, partial, empty, missing)
            search=search["search"],
            passages=search.get("passages"),
            build_current=cached.current if cached is not None else None,
        )


def _item(lib: Library, c: Any, project: str, r: Any) -> dict[str, Any]:
    result = json.loads(r["result_json"] or "{}")
    payload = json.loads(r["payload_json"])
    vid = result.get("version_id")
    item: dict[str, Any] = {
        "submission_id": r["submission_id"],
        "item_id": r["item_id"],
        "task_id": payload.get("task_id"),
        "import_state": r["state"],
        "import_error": r["error_code"],
        "paper_id": result.get("paper_id"),
        "version_id": vid,
        "media_type": payload.get("media_type"),
        # byte_conflict: these bytes differ from an archived copy of the same source version
        "integrity": result.get("integrity"),
        "native": None,
        "index": None,
        "evidence": None,
    }
    if vid is None:  # not bound yet (or failed): nothing about its text is known
        return item
    v = c.execute("SELECT * FROM versions WHERE version_id=?", (vid,)).fetchone()
    if v is None:
        return item
    version = dict(v)
    if item["integrity"] is None:  # bound by paper/version id: the version row says it
        item["integrity"] = version.get("integrity")
    if not version["digest"]:
        item["native"] = {"state": "not_applicable"}
        item["index"] = {"state": "metadata_only"}
    elif version["media_type"] == "application/pdf":
        gen = native_text.generation(lib)
        current = _job_by_key(c, native_text.job_key(vid, gen))
        latest = current or _latest_native_job(c, vid)
        first = _job(c, result.get("native_job_id"))
        item["native"] = {
            # state, reason, search, passages and build_current: filled by _observe_native
            "digest": version["digest"],
            "latest_job_state": latest["state"] if latest else None,
            "cache_observed": "filesystem, at the time of this call (not part of the snapshot)",
            # the job of the current build (or the newest one), and the one the import queued
            "job_id": latest["job_id"] if latest else None,
            "job_state": latest["state"] if latest else None,
            "job_error": latest["error_code"] if latest else None,
            "import_job_id": first["job_id"] if first else None,
            "import_job_state": first["state"] if first else None,
        }
        docs = [
            dict(d)
            for d in c.execute(
                "SELECT dataset_name, state, chunk_count FROM index_documents WHERE version_id=? "
                "ORDER BY rowid",
                (vid,),
            )
        ]
        job = _job(c, result.get("index_job_id"))
        item["index"] = {
            # ``versions.state`` would outlive a lost index and hide a failure
            "state": index_facts(lib, [vid], c)[vid]["stage"]
            if lib.cfg.ragflow.enabled
            else "disabled",
            "documents": docs,
            "job_state": job["state"] if job else None,
            "job_error": job["error_code"] if job else None,
        }
    else:
        item["native"] = {"state": "not_applicable"}
        item["index"] = {"state": "text_snapshot"}
    counts: dict[str, int] = {}
    reasons: dict[str, int] = {}
    for e in c.execute(
        "SELECT quote_state, quote_detail_json FROM novelty_evidence WHERE owner_uid=anrl_uid() AND project=? AND "
        "version_id=? AND form='verbatim'",
        (project, vid),
    ):
        counts[e[0]] = counts.get(e[0], 0) + 1
        if e[0] == "pending":
            why = (json.loads(e[1] or "null") or {}).get("reason") or "unknown"
            reasons[why] = reasons.get(why, 0) + 1
    item["evidence"] = {"quote_states": counts, "pending_reasons": reasons}
    return item


def _job(c: Any, job_id: str | None) -> dict[str, Any] | None:
    if not job_id:
        return None
    r = c.execute("SELECT job_id, state, error_code FROM jobs WHERE job_id=?", (job_id,)).fetchone()
    return dict(r) if r else None


def _job_by_key(c: Any, key: str) -> dict[str, Any] | None:
    r = c.execute(
        "SELECT job_id, state, error_code FROM jobs WHERE idempotency_key=?", (key,)
    ).fetchone()
    return dict(r) if r else None


def _latest_native_job(c: Any, vid: str) -> dict[str, Any] | None:
    prefix = f"native:{vid}:"
    r = c.execute(
        "SELECT job_id, state, error_code FROM jobs WHERE type=? AND "
        "substr(idempotency_key,1,?)=? ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (native_text.JOB_TYPE, len(prefix), prefix),
    ).fetchone()
    return dict(r) if r else None


def _receipts(c: Any, project: str, prefix: str) -> dict[str, Any]:
    counts: dict[str, int] = {}
    tasks: set[str] = set()
    for r in c.execute(
        "SELECT task_id, json_extract(top_hits_json,'$.status') FROM search_runs WHERE owner_uid=anrl_uid() AND project=? "
        "AND mode='host' AND substr(task_id,1,?)=?",
        (project, len(prefix), prefix),
    ):
        tasks.add(r[0])
        counts[r[1]] = counts.get(r[1], 0) + 1
    return {"by_status": counts, "tasks": len(tasks), "receipts": sum(counts.values())}


def _totals(items: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, dict[str, int]] = {"import": {}, "integrity": {}, "native": {}, "index": {}}
    for it in items:
        for key, val in (
            ("import", it["import_state"]),
            ("integrity", it["integrity"] or "unknown"),
            ("native", (it["native"] or {}).get("state", "unknown")),
            ("index", (it["index"] or {}).get("state", "unknown")),
        ):
            out[key][val] = out[key].get(val, 0) + 1
    return out


__all__ = ["get_progress"]
