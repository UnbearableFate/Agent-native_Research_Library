"""Review records bound to the exact inputs a reviewer saw (Release B item 4).

A record stores the digests of the reviewed inputs (dossier revisions, or local drafts before
they have a revision), the cut-off, the reviewer identity evidence, what the host could and could
not provide (capability gaps, attempted and unavailable search channels, the Scout policy and
use), the dispositions and the unresolved items. Resulting dossier revisions are linked
separately: bytes equal to a reviewed input are ``reviewed_input``; changed bytes are
``author_resolved`` and are not themselves reviewed.

The library derives model families from model names (never from the CLI name). ``completed``
needs an attributable reviewer identity (a model, evidence for it, and observed models that are
all of that family unless the host attributed roles) of a different known family than the
session. Anything less is stored as ``not_completed`` with the reasons, never as completed.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .errors import LibraryError
from .labels import optional_task_label
from .library import Library
from .novelty import _label as _plain_label
from .novelty import project_label, today
from .registry import new_id
from .research_policy import model_family
from .schemas import utcnow

DISPOSITIONS = ("accepted", "partially_accepted", "rejected", "deferred")
_HEX = re.compile(r"^[0-9a-f]{32,128}$")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _text(name: str, value: Any, max_len: int, required: bool = False) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise LibraryError("invalid_argument", f"{name} is required")
        return None
    if not isinstance(value, str):
        raise LibraryError("invalid_argument", f"{name} must be a string")
    v = value.strip()
    if len(v) > max_len:
        raise LibraryError("invalid_argument", f"{name} is at most {max_len} characters")
    return v


def _strings(name: str, value: Any, max_items: int, max_len: int) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > max_items:
        raise LibraryError("invalid_argument", f"{name} is a list of at most {max_items} strings")
    return [s for s in (_text(name, v, max_len, required=True) for v in value) if s]


def _inputs(c: Any, inputs: Any, project: str) -> list[dict[str, Any]]:
    if not isinstance(inputs, list) or not 1 <= len(inputs) <= 20:
        raise LibraryError("invalid_argument", "inputs is a list of 1 to 20 reviewed inputs")
    out = []
    for i, item in enumerate(inputs):
        if not isinstance(item, dict):
            raise LibraryError("invalid_argument", f"inputs[{i}] is an object")
        extra = set(item) - {"name", "digest", "label", "kind", "revision"}
        if extra:
            raise LibraryError(
                "invalid_argument", f"inputs[{i}] has unknown fields {sorted(extra)}"
            )
        name = _text(f"inputs[{i}].name", item.get("name"), 200, required=True)
        digest = str(item.get("digest") or "").strip().lower()
        if not _HEX.match(digest):
            raise LibraryError(
                "invalid_argument",
                f"inputs[{i}].digest is the hex digest of the reviewed bytes (as `research-library "
                "audit` or get_dossier reports it)",
            )
        entry: dict[str, Any] = {"name": name, "digest": digest}
        if any(item.get(k) is not None for k in ("label", "kind", "revision")):
            label, kind, rev = item.get("label"), item.get("kind"), item.get("revision")
            if not (isinstance(rev, int) and not isinstance(rev, bool) and label and kind):
                raise LibraryError(
                    "invalid_argument", f"inputs[{i}]: label, kind and revision go together"
                )
            row = c.execute(
                "SELECT digest FROM dossiers WHERE label=? AND kind=? AND revision=?",
                (project_label(str(label)), str(kind), rev),
            ).fetchone()
            if row is None:
                raise LibraryError("not_found", f"inputs[{i}]: no {kind} revision {rev} of {label}")
            if row[0] != digest:
                raise LibraryError(
                    "conflict", f"inputs[{i}]: {kind} revision {rev} of {label} has other bytes"
                )
            entry.update(label=project_label(str(label)), kind=str(kind), revision=rev)
        out.append(entry)
    return out


def _identity(
    reviewer_model: str | None,
    evidence: str | None,
    observed: list[str],
    role_attributed: bool,
) -> tuple[str, list[str]]:
    """``verified`` or ``unverified`` with the reasons."""
    why = []
    family = model_family(reviewer_model) if reviewer_model else "other"
    if not reviewer_model:
        why.append("no reviewer model")
    elif family == "other":
        why.append(f"the family of {reviewer_model} is not known")
    if not evidence:
        why.append("no identity evidence (e.g. the model the CLI reported in its output)")
    if observed:
        families = {model_family(m) for m in observed}
        if reviewer_model and reviewer_model not in observed:
            why.append("the reviewer model is not among the observed models")
        if len(families) > 1 and not role_attributed:
            why.append("models of several families were observed without role attribution")
        elif families - {family} and not role_attributed:
            why.append("the observed models are of another family")
    return ("unverified" if why else "verified"), why


def record_review(
    lib: Library,
    *,
    project: str,
    inputs: list[dict[str, Any]],
    status: str,
    session_model: str,
    reviewer_model: str | None = None,
    reviewer_cli: str | None = None,
    reviewer_effort: str | None = None,
    identity_evidence: str | None = None,
    observed_models: list[str] | None = None,
    role_attributed: bool = False,
    cutoff_date: str | None = None,
    capability_gaps: list[str] | None = None,
    search_attempted: list[str] | None = None,
    search_unavailable: list[str] | None = None,
    allow_scout: bool = False,
    host_scout_permitted: bool = False,
    scouts_used: int = 0,
    dispositions: list[dict[str, Any]] | None = None,
    unresolved: list[str] | None = None,
    reason: str | None = None,
    agent: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Store one review record. ``status`` is what the caller claims (``completed`` or
    ``not_completed``); the stored status is ``completed`` only when the identity is verified and
    the families differ, otherwise ``not_completed`` with the reasons in ``why``."""
    proj = project_label(project)
    if status not in ("completed", "not_completed"):
        raise LibraryError("invalid_argument", "status is completed or not_completed")
    session_model = _plain_label("session_model", session_model) or ""
    if not session_model:
        raise LibraryError("invalid_argument", "session_model is the author session's model id")
    rmodel = _plain_label("reviewer_model", reviewer_model)
    cli = _plain_label("reviewer_cli", reviewer_cli)
    effort = _plain_label("reviewer_effort", reviewer_effort)
    evidence = _text("identity_evidence", identity_evidence, 1000)
    observed = [
        m for m in (_plain_label("observed_models", x) for x in (observed_models or [])) if m
    ]
    if len(observed) > 20:
        raise LibraryError("invalid_argument", "at most 20 observed models")
    if cutoff_date is not None and (not _DAY.match(str(cutoff_date)) or cutoff_date > today()):
        raise LibraryError("invalid_argument", "cutoff_date is YYYY-MM-DD, not in the future")
    gaps = _strings("capability_gaps", capability_gaps, 20, 300)
    attempted = _strings("search_attempted", search_attempted, 50, 200)
    unavailable = _strings("search_unavailable", search_unavailable, 50, 200)
    for name, flag in (
        ("role_attributed", role_attributed),
        ("allow_scout", allow_scout),
        ("host_scout_permitted", host_scout_permitted),
    ):
        if not isinstance(flag, bool):  # "false" is a non-empty string, never a declaration
            raise LibraryError("invalid_argument", f"{name} is true or false (a JSON boolean)")
    if not isinstance(scouts_used, int) or isinstance(scouts_used, bool) or scouts_used < 0:
        raise LibraryError("invalid_argument", "scouts_used is a count")
    if scouts_used and not (allow_scout and host_scout_permitted):
        raise LibraryError(
            "invalid_argument",
            "reviewer Scouts need both review.allow_scout and the host's actual permission: "
            "record the review as searched directly, with the gap",
        )
    disp = []
    for i, d in enumerate(dispositions or []):
        if not isinstance(d, dict) or d.get("disposition") not in DISPOSITIONS:
            raise LibraryError(
                "invalid_argument", f"dispositions[{i}]: disposition is one of {list(DISPOSITIONS)}"
            )
        disp.append(
            {
                "finding": _text(f"dispositions[{i}].finding", d.get("finding"), 1000, True),
                "disposition": d["disposition"],
                "note": _text(f"dispositions[{i}].note", d.get("note"), 1000),
            }
        )
    if len(disp) > 100:
        raise LibraryError("invalid_argument", "at most 100 dispositions")
    open_items = _strings("unresolved", unresolved, 50, 1000)
    why_text = _text("reason", reason, 1000)
    task = optional_task_label(task_id)
    agent = _plain_label("agent", agent)
    identity, why = _identity(rmodel, evidence, observed, bool(role_attributed))
    sfam, rfam = model_family(session_model), model_family(rmodel) if rmodel else "other"
    if sfam == "other":
        why.append(f"the family of the session model {session_model} is not known")
    elif sfam == rfam:
        why.append("the reviewer is of the session's own family (advisory only)")
    stored = "completed" if status == "completed" and not why else "not_completed"
    if stored == "not_completed" and not (why_text or why):
        raise LibraryError("invalid_argument", "status=not_completed needs a reason")
    rid = new_id()
    with lib.registry.write() as c:
        bound = _inputs(c, inputs, proj)
        c.execute(
            "INSERT INTO research_reviews (review_id,project,inputs_json,cutoff_date,status,"
            "identity,reviewer_json,session_json,capability_json,dispositions_json,"
            "unresolved_json,reason,agent,task_id,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid,
                proj,
                json.dumps(bound),
                cutoff_date,
                stored,
                identity,
                json.dumps(
                    {
                        "model": rmodel,
                        "cli": cli,
                        "effort": effort,
                        "family": rfam,
                        "identity_evidence": evidence,
                        "observed_models": observed,
                        "role_attributed": bool(role_attributed),
                    }
                ),
                json.dumps({"model": session_model, "family": sfam}),
                json.dumps(
                    {
                        "gaps": gaps,
                        "search_attempted": attempted,
                        "search_unavailable": unavailable,
                        "allow_scout": bool(allow_scout),
                        "host_scout_permitted": bool(host_scout_permitted),
                        "scouts_used": scouts_used,
                    }
                ),
                json.dumps(disp),
                json.dumps(open_items),
                "; ".join([*([why_text] if why_text else []), *why]) or None,
                agent,
                task,
                utcnow(),
            ),
        )
    return {
        "review_id": rid,
        "project": proj,
        "status": stored,
        "status_requested": status,
        "identity": identity,
        "why": why,
        "inputs": bound,
    }


def review_inputs(c: Any, review_id: str) -> list[dict[str, Any]]:
    """The reviewed inputs of one review, in the caller's transaction."""
    r = c.execute(
        "SELECT inputs_json FROM research_reviews WHERE review_id=?", (review_id,)
    ).fetchone()
    if r is None:
        raise LibraryError("not_found", f"no review {review_id}")
    return list(json.loads(r[0]))


def link_in(c: Any, review_id: str, dossier_id: str, digest: str, now: str) -> str:
    """Link a dossier revision to a review in the caller's write transaction (idempotent):
    ``reviewed_input`` when the review read its bytes, as this document or as a draft without a
    label, else ``author_resolved``. Returns the stored relation (an earlier link keeps its own).
    A review is recorded under the project or the label of what it reviewed; one of another
    project is refused, unless it read these bytes as such a draft."""
    inputs = review_inputs(c, review_id)
    project, label, kind, own = c.execute(
        "SELECT r.project, d.label, d.kind, d.project FROM research_reviews r, dossiers d "
        "WHERE r.review_id=? AND d.dossier_id=?",
        (review_id, dossier_id),
    ).fetchone()
    names = ((None, None), (label, kind))
    reviewed = digest in {i["digest"] for i in inputs if (i.get("label"), i.get("kind")) in names}
    if not reviewed and project not in (label, own):
        raise LibraryError(
            "conflict", f"review {review_id} belongs to project {project}, not to {label}"
        )
    relation = "reviewed_input" if reviewed else "author_resolved"
    c.execute(
        "INSERT OR IGNORE INTO research_review_links (review_id,dossier_id,relation,created_at) "
        "VALUES (?,?,?,?)",
        (review_id, dossier_id, relation, now),
    )
    return str(
        c.execute(
            "SELECT relation FROM research_review_links WHERE review_id=? AND dossier_id=?",
            (review_id, dossier_id),
        ).fetchone()[0]
    )


def link_review(
    lib: Library, review_id: str, label: str, kind: str, revision: int
) -> dict[str, Any]:
    """Link a dossier revision to a review: ``reviewed_input`` when its bytes are among the
    reviewed inputs, else ``author_resolved``. Idempotent."""
    lab = project_label(label)
    with lib.registry.write() as c:
        review_inputs(c, review_id)  # an unknown review is not_found before the revision
        d = c.execute(
            "SELECT dossier_id, digest FROM dossiers WHERE label=? AND kind=? AND revision=?",
            (lab, kind, revision),
        ).fetchone()
        if d is None:
            raise LibraryError("not_found", f"no {kind} revision {revision} of {lab}")
        stored = link_in(c, review_id, d["dossier_id"], d["digest"], utcnow())
    return {"review_id": review_id, "dossier_id": d["dossier_id"], "relation": stored}


def get_reviews(
    lib: Library, project: str, *, review_id: str | None = None, offset: int = 0
) -> dict[str, Any]:
    proj = project_label(project)
    if offset < 0:
        raise LibraryError("invalid_argument", "negative offset")
    sql = "SELECT * FROM research_reviews WHERE project=?"
    args: list[Any] = [proj]
    if review_id:
        sql += " AND review_id=?"
        args.append(review_id)
    with lib.registry.read() as c:
        c.execute("BEGIN")
        try:
            rows = c.execute(sql + " ORDER BY created_at, rowid LIMIT 21 OFFSET ?", (*args, offset))
            out = []
            for r in rows.fetchall()[:21]:
                links = [
                    {
                        "dossier_id": x[0],
                        "label": x[1],
                        "kind": x[2],
                        "revision": x[3],
                        "relation": x[4],
                    }
                    for x in c.execute(
                        "SELECT l.dossier_id, d.label, d.kind, d.revision, l.relation FROM "
                        "research_review_links l JOIN dossiers d ON d.dossier_id=l.dossier_id "
                        "WHERE l.review_id=? ORDER BY d.label, d.kind, d.revision",
                        (r["review_id"],),
                    )
                ]
                out.append(
                    {
                        "review_id": r["review_id"],
                        "author_uid": r["author_uid"],
                        "status": r["status"],
                        "identity": r["identity"],
                        "inputs": json.loads(r["inputs_json"]),
                        "cutoff_date": r["cutoff_date"],
                        "reviewer": json.loads(r["reviewer_json"]),
                        "session": json.loads(r["session_json"]),
                        "capabilities": json.loads(r["capability_json"]),
                        "dispositions": json.loads(r["dispositions_json"]),
                        "unresolved": json.loads(r["unresolved_json"]),
                        "reason": r["reason"],
                        "task_id": r["task_id"],
                        "created_at": r["created_at"],
                        "links": links,
                    }
                )
        finally:
            c.execute("ROLLBACK")
    return {
        "project": proj,
        "reviews": out[:20],
        "next_offset": offset + 20 if len(out) > 20 else None,
    }


__all__ = ["DISPOSITIONS", "get_reviews", "link_review", "record_review"]
