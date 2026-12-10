"""Domain dossiers (ADR 0011 D8, layer 3): agent-written syntheses of a domain (a problem inventory
or a survey) whose citations and quotes the library checks, not their conclusions.

A dossier is keyed by a domain label (``domain-b.video-world-models``) and a kind; each save that
changes the text, the cut-off or the declared confirmation is a new revision (append-only). The
audit (D3) runs at save time and its facts are stored with the revision; reading a dossier runs it
again against the current records and adds staleness facts. Exports do not include dossiers, and
the label is not access control.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from datetime import date
from typing import Any

from . import audit
from .errors import LibraryError
from .ledger import optional_task_label, query_ledger, summarise
from .library import Library
from .novelty import _label as _plain_label
from .novelty import project_label, today
from .registry import new_id
from .schemas import utcnow

KINDS = ("problem_inventory", "survey")
MAX_TEXT = 2_000_000  # characters
_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _label(label: str) -> str:
    """A domain label is a project label (the same rule as ``search_online(project=…)`` and the
    ledger), so a dossier's label can also carry its searches and reads."""
    try:
        return project_label(str(label or ""))
    except LibraryError:
        raise LibraryError(
            "invalid_argument",
            "label must be a domain label such as domain-b.video-world-models "
            "(letters, digits, . _ -, at most 64 characters)",
        ) from None


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise LibraryError("invalid_argument", f"kind must be one of {', '.join(KINDS)}")
    return kind


def _cutoff(value: str) -> str:
    if not _ISO_DAY.match(str(value or "")):
        raise LibraryError("invalid_argument", "cutoff must be YYYY-MM-DD")
    try:
        d = date.fromisoformat(value)
    except ValueError as e:
        raise LibraryError("invalid_argument", "cutoff is not a real date") from e
    if d > date.fromisoformat(today()):
        raise LibraryError("invalid_argument", "cutoff lies in the future")
    return value


def _digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8"), digest_size=32).hexdigest()


def _row(c: Any, label: str, kind: str, revision: str | int) -> dict[str, Any] | None:
    base = "SELECT * FROM dossiers WHERE label=? AND kind=?"
    if revision == "latest":
        r = c.execute(base + " ORDER BY revision DESC LIMIT 1", (label, kind)).fetchone()
    elif revision == "confirmed":
        r = c.execute(
            base + " AND confirmed=1 ORDER BY revision DESC LIMIT 1", (label, kind)
        ).fetchone()
    else:
        try:
            n = int(revision)
        except (TypeError, ValueError) as e:
            raise LibraryError(
                "invalid_argument", "revision is latest, confirmed or a number"
            ) from e
        r = c.execute(base + " AND revision=?", (label, kind, n)).fetchone()
    return dict(r) if r else None


def _citations(lib: Library, result: dict[str, Any]) -> list[dict[str, Any]]:
    """Per identifier: the paper, its latest archived version now, and the facts about it."""
    quotes: dict[str, dict[str, int]] = {}
    for q in result["quotes"]:
        per = quotes.setdefault(q["ref"], {})
        per[q["state"]] = per.get(q["state"], 0) + 1
    refs = {r["identifier"]: r for r in result["references"] if r.get("identifier")}
    out = []
    for ident in result["identifiers"]:
        pid = ident.get("paper_id")
        paper = result["papers"].get(pid) if pid else None
        ref = refs.get(ident["ref"], {})
        out.append(
            {
                "ref": ident["ref"],
                "paper_id": pid,
                "version_id": paper["latest_version_id"] if paper else None,
                "detail": {
                    "quotes": quotes.get(ident["ref"], {}),
                    "title": ref.get("title"),
                    "first_author": ref.get("first_author"),
                    "year_diff": ref.get("year_diff"),
                    "unresolved": pid is None,
                },
            }
        )
    return out


def save_dossier(
    lib: Library,
    label: str,
    kind: str,
    text: str,
    *,
    cutoff_date: str,
    confirmed: bool = False,
    note: str | None = None,
    agent: str | None = None,
    model: str | None = None,
    project: str | None = None,
    task_id: str | None = None,
    strict: bool = False,
) -> dict[str, Any]:
    """Store a revision. The audit runs first (read scope from the label's ``read_paper`` reads);
    with ``strict`` a strict audit failure refuses the save. Saving the same text with the same
    cut-off again returns the stored revision, unless it is now declared confirmed and the stored
    one was not."""
    lab, knd, cut = _label(label), _kind(kind), _cutoff(cutoff_date)
    if not isinstance(text, str) or not text.strip():
        raise LibraryError("invalid_argument", "the dossier text is empty")
    if len(text) > MAX_TEXT:
        raise LibraryError("too_large", f"a dossier is at most {MAX_TEXT} characters")
    task = optional_task_label(task_id)
    proj = project_label(project) if project is not None and str(project).strip() else None
    agent, model = _plain_label("agent", agent), _plain_label("model", model)
    digest = _digest(text)
    with lib.registry.read() as c:
        last = _row(c, lab, knd, "latest")
    if (
        last is not None
        and last["digest"] == digest
        and last["cutoff_date"] == cut
        and (last["confirmed"] or not confirmed)
    ):
        return {**_meta(last), "duplicate": True}
    result = audit.audit_text(lib, text, name=f"{lab}/{knd}", project=lab)
    summary = result["summary"]
    if strict and summary["strict_problems"]:
        raise LibraryError(
            "audit_failed",
            f"the strict audit failed ({summary['strict_problems']} problems): "
            + "; ".join(f"line {p['line']} {p['kind']}" for p in result["problems"] if p["strict"])[
                :600
            ],
        )
    cites = _citations(lib, result)
    did = new_id()
    now = utcnow()
    with lib.registry.write() as c:
        cur = c.execute(
            "SELECT COALESCE(MAX(revision), 0) FROM dossiers WHERE label=? AND kind=?", (lab, knd)
        ).fetchone()[0]
        rev = int(cur) + 1
        c.execute(
            "INSERT INTO dossiers (dossier_id,label,kind,revision,text,digest,cutoff_date,"
            "confirmed,note,agent,model,project,task_id,audit_json,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                did,
                lab,
                knd,
                rev,
                text,
                digest,
                cut,
                1 if confirmed else 0,
                (note or "").strip()[:2000] or None,
                agent,
                model,
                proj,
                task,
                json.dumps({"summary": summary, "problems": result["problems"]}),
                now,
            ),
        )
        for ct in cites:
            c.execute(
                "INSERT INTO dossier_citations (dossier_id,ref,paper_id,version_id,detail_json) "
                "VALUES (?,?,?,?,?)",
                (did, ct["ref"], ct["paper_id"], ct["version_id"], json.dumps(ct["detail"])),
            )
        row = dict(c.execute("SELECT * FROM dossiers WHERE dossier_id=?", (did,)).fetchone())
    return {**_meta(row), "duplicate": False, "audit": summary, "problems": result["problems"]}


def _meta(row: dict[str, Any]) -> dict[str, Any]:
    return {
        k: (bool(row[k]) if k == "confirmed" else row[k])
        for k in (
            "dossier_id",
            "label",
            "kind",
            "revision",
            "digest",
            "cutoff_date",
            "confirmed",
            "note",
            "agent",
            "model",
            "project",
            "task_id",
            "created_at",
        )
    }


def get_dossier(
    lib: Library, label: str, kind: str, revision: str | int = "latest", *, with_text: bool = True
) -> dict[str, Any]:
    """Text and metadata of one revision; the audit facts recomputed from the current records next
    to those stored at save time; the label's search ledger summary; staleness facts."""
    lab, knd = _label(label), _kind(kind)
    with lib.registry.read() as c:
        row = _row(c, lab, knd, revision)
        if row is None:
            raise LibraryError("not_found", f"no {revision} revision of {knd} {lab}")
        cites = [
            {**dict(r), "detail": json.loads(r["detail_json"])}
            for r in c.execute(
                "SELECT ref, paper_id, version_id, detail_json FROM dossier_citations "
                "WHERE dossier_id=? ORDER BY ref",
                (row["dossier_id"],),
            )
        ]
        revisions = [
            {"revision": r[0], "confirmed": bool(r[1]), "cutoff_date": r[2], "created_at": r[3]}
            for r in c.execute(
                "SELECT revision, confirmed, cutoff_date, created_at FROM dossiers "
                "WHERE label=? AND kind=? ORDER BY revision",
                (lab, knd),
            )
        ]
        ledger = summarise(query_ledger(c, lab))
    now = audit.audit_text(lib, row["text"], name=f"{lab}/{knd}", project=lab)
    for ct in cites:
        ct.pop("detail_json", None)
    out = {
        **_meta(row),
        "revisions": revisions,
        "audit_at_save": json.loads(row["audit_json"])["summary"],
        "audit_now": now["summary"],
        "problems_now": now["problems"],
        "citations": cites,
        "search_ledger": ledger,
        "staleness": _staleness(lib, lab, row, cites),
        "note_on_use": (
            "Agent-written synthesis: the library checked its citations and quotes, not its "
            "conclusions. Read the cited papers before relying on a claim; papers newer than the "
            "cut-off are not covered."
        ),
    }
    if with_text:
        out["text"] = row["text"]
    return out


def _staleness(
    lib: Library, label: str, row: dict[str, Any], cites: list[dict[str, Any]]
) -> dict[str, Any]:
    cut = row["cutoff_date"]
    with lib.registry.read() as c:
        # every paper the label's searches returned, or observed under the label (fetched, read,
        # cited), with the first time it appeared there
        seen = c.execute(
            "SELECT x.paper_id, MIN(x.at) AS first_seen, p.title, p.first_public_date FROM ("
            " SELECT paper_id, observed_at AS at FROM observations"
            "  WHERE project=? AND paper_id IS NOT NULL"
            " UNION ALL"
            " SELECT h.paper_id, s.created_at FROM search_run_papers h"
            "  JOIN search_runs s ON s.run_id=h.run_id WHERE s.project=?"
            ") x JOIN papers p ON p.paper_id=x.paper_id GROUP BY x.paper_id",
            (label, label),
        ).fetchall()
        newer_versions = []
        for ct in cites:
            if not ct["paper_id"] or not ct["version_id"]:
                continue
            latest = c.execute(
                "SELECT version_id, version_label FROM versions WHERE paper_id=? AND digest IS "
                "NOT NULL ORDER BY created_at DESC, version_label DESC LIMIT 1",
                (ct["paper_id"],),
            ).fetchone()
            if latest is not None and latest["version_id"] != ct["version_id"]:
                newer_versions.append(
                    {
                        "ref": ct["ref"],
                        "cited_version_id": ct["version_id"],
                        "latest_version_id": latest["version_id"],
                        "latest_label": latest["version_label"],
                    }
                )
    cited = {ct["paper_id"] for ct in cites if ct["paper_id"]}
    published_after = [
        {
            "paper_id": r["paper_id"],
            "title": r["title"],
            "first_public_date": r["first_public_date"],
        }
        for r in seen
        if r["first_public_date"] and r["first_public_date"][:10] > cut
    ]
    return {
        "cutoff_date": cut,
        "days_since_cutoff": (date.fromisoformat(today()) - date.fromisoformat(cut)).days,
        "papers_seen_under_label_after_cutoff": sum(1 for r in seen if r["first_seen"][:10] > cut),
        "papers_published_after_cutoff": len(published_after),
        "published_after_cutoff_not_cited": [
            p for p in published_after if p["paper_id"] not in cited
        ][:50],
        "cited_papers_with_newer_version": newer_versions,
    }


def list_dossiers(lib: Library, prefix: str | None = None) -> dict[str, Any]:
    """Labels and kinds with their latest and latest confirmed revisions and cut-off dates."""
    sql = (
        "SELECT label, kind, MAX(revision) AS latest, "
        "MAX(CASE WHEN confirmed=1 THEN revision END) AS confirmed FROM dossiers"
    )
    args: list[Any] = []
    if prefix:
        sql += " WHERE substr(label, 1, ?)=?"
        args += [len(prefix), prefix]
    out = []
    with lib.registry.read() as c:
        for r in c.execute(sql + " GROUP BY label, kind ORDER BY label, kind", args).fetchall():
            item: dict[str, Any] = {"label": r["label"], "kind": r["kind"]}
            for name, rev in (("latest", r["latest"]), ("confirmed", r["confirmed"])):
                d = (
                    c.execute(
                        "SELECT revision, cutoff_date, created_at FROM dossiers WHERE label=? "
                        "AND kind=? AND revision=?",
                        (r["label"], r["kind"], rev),
                    ).fetchone()
                    if rev is not None
                    else None
                )
                item[name] = dict(d) if d else None
            out.append(item)
    return {"dossiers": out}


def dossier_text(lib: Library, label: str, kind: str, revision: str | int = "latest") -> str:
    """The stored text of one revision, without the audit and staleness work of ``get_dossier``
    (which can list RAGFlow chunks for every quoted paper)."""
    lab, knd = _label(label), _kind(kind)
    with lib.registry.read() as c:
        row = _row(c, lab, knd, revision)
    if row is None:
        raise LibraryError("not_found", f"no {revision} revision of {knd} {lab}")
    return str(row["text"])


def diff_dossier(lib: Library, label: str, kind: str, a: str | int, b: str | int) -> str:
    lab, knd = _label(label), _kind(kind)
    with lib.registry.read() as c:
        ra, rb = _row(c, lab, knd, a), _row(c, lab, knd, b)
    if ra is None or rb is None:
        raise LibraryError("not_found", f"{knd} {lab} has no revision {a if ra is None else b}")
    return "".join(
        difflib.unified_diff(
            ra["text"].splitlines(keepends=True),
            rb["text"].splitlines(keepends=True),
            fromfile=f"{lab}/{knd}@{ra['revision']}",
            tofile=f"{lab}/{knd}@{rb['revision']}",
        )
    )


def dossiers_citing(lib: Library, paper_id: str) -> list[dict[str, Any]]:
    """The dossier revisions that cite a paper (as references, never as evidence)."""
    with lib.registry.read() as c:
        return [
            {
                "label": r["label"],
                "kind": r["kind"],
                "revision": r["revision"],
                "confirmed": bool(r["confirmed"]),
                "cutoff_date": r["cutoff_date"],
            }
            for r in c.execute(
                "SELECT d.label, d.kind, d.revision, d.confirmed, d.cutoff_date "
                "FROM dossier_citations x JOIN dossiers d ON d.dossier_id=x.dossier_id "
                "WHERE x.paper_id=? ORDER BY d.label, d.kind, d.revision",
                (paper_id,),
            )
        ]


__all__ = [
    "KINDS",
    "diff_dossier",
    "dossiers_citing",
    "get_dossier",
    "list_dossiers",
    "save_dossier",
]
