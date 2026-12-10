"""Best-effort agent capture: hook events and task-report reconciliation.

Hooks are *supplemental*. They see only what the host agent chooses to emit, so the coverage
report states what is observed, what was queued/deduplicated/failed and which paths are
unobservable (e.g. Codex hosted web search, browser downloads). There is no claim of universal
interception.

Safety properties (each covered by tests):
  * nothing from an event is ever executed; identifiers are parsed from known fields only
  * the library's own MCP tools are ignored (no recursive capture)
  * raw prompts / tool output / non-paper URLs are never stored; the capture log holds ids,
    counts and outcomes only
  * idempotent: the event id is a BLAKE2b hash of (agent, session, tool_use_id); a replayed
    event records nothing new
  * enqueue-only: archiving happens later in the worker, never inside the hook
  * fail open: any error is logged and reported, the host tool call is never blocked
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from . import service
from .identifiers import InvalidIdentifier, parse_identifier
from .library import Library, LibraryError
from .schemas import Namespace, PaperIdentifier

OWN_TOOL_PREFIXES = ("mcp__research-library__", "mcp__research_library__")
URL_KEYS = frozenset({"url", "link", "href", "uri", "pdf_url"})
MAX_WALK_CHARS = 400_000
MAX_CANDIDATES = 25
ACCEPT = (Namespace.ARXIV, Namespace.DOI, Namespace.OPENREVIEW)

_TEXT_ID = re.compile(
    r"https?://(?:www\.)?arxiv\.org/(?:abs|pdf)/[A-Za-z0-9./_-]+"
    r"|https?://(?:dx\.)?doi\.org/10\.\d{4,9}/[^\s)\]\"'<>,;]+"
    r"|https?://(?:www\.)?openreview\.net/(?:forum|pdf)\?id=[A-Za-z0-9_.-]+"
    r"|(?<![\w/.])arXiv:\s?\d{4}\.\d{4,5}(?:v\d+)?"
    r"|(?<![\w/.])10\.\d{4,9}/[^\s)\]\"'<>,;]{3,}",
    re.IGNORECASE,
)


def event_id_for(agent: str, event: dict[str, Any]) -> str:
    session = str(event.get("session_id") or "")
    use = str(event.get("tool_use_id") or "")
    if not use:  # fall back to a content hash of the call itself
        use = json.dumps(
            [event.get("tool_name"), event.get("tool_input")], sort_keys=True, default=str
        )
    return hashlib.blake2b(f"{agent}|{session}|{use}".encode(), digest_size=16).hexdigest()


def _walk_strings(
    obj: Any, budget: list[int], key: str | None = None
) -> Iterator[tuple[str | None, str]]:
    if budget[0] <= 0:
        return
    if isinstance(obj, str):
        budget[0] -= len(obj)
        yield key, obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _walk_strings(v, budget, str(k))
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_strings(v, budget, key)


def _as_paper(text: str) -> PaperIdentifier | None:
    try:
        ident = parse_identifier(text.strip().rstrip(".,;)"))
    except (InvalidIdentifier, ValueError):
        return None
    return ident if ident.namespace in ACCEPT else None


def paper_ids_in(obj: Any) -> list[PaperIdentifier]:
    """Paper identifiers found in structured URL fields and in strict id patterns in text."""
    found: dict[str, PaperIdentifier] = {}
    budget = [MAX_WALK_CHARS]
    for key, text in _walk_strings(obj, budget):
        cands = [text] if key in URL_KEYS else []
        cands += _TEXT_ID.findall(text[:20_000])
        for c in cands:
            ident = _as_paper(c)
            if ident is not None:
                found.setdefault(f"{ident.namespace.value}:{ident.value}", ident)
        if len(found) >= MAX_CANDIDATES:
            break
    return list(found.values())


def classify(event: dict[str, Any]) -> tuple[str, list[PaperIdentifier]]:
    """Return ``(kind, identifiers)`` where kind is fetched | discovered | ignored:<why>."""
    tool = str(event.get("tool_name") or "")
    if tool.startswith(OWN_TOOL_PREFIXES):
        return "ignored:own_gateway", []
    tin = event.get("tool_input") or {}
    if tool == "WebFetch":
        ident = _as_paper(str(tin.get("url") or ""))
        return ("fetched", [ident]) if ident else ("ignored:not_a_paper_url", [])
    if tool == "WebSearch":
        ids = paper_ids_in(event.get("tool_response"))
        return ("discovered", ids) if ids else ("ignored:no_paper_ids", [])
    return "ignored:unsupported_tool", []


def _log(lib: Library, entry: dict[str, Any]) -> None:
    path = lib.cfg.logs_dir / "capture.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"ts": datetime.now(UTC).isoformat(timespec="seconds"), **entry}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def capture_event(
    lib: Library, event: dict[str, Any], *, agent: str, project: str | None = None
) -> dict[str, Any]:
    """Process one hook event. Never raises: returns a status dict and appends to capture.jsonl."""
    tool = str(event.get("tool_name") or "?")
    eid = "?"
    try:
        eid = event_id_for(agent, event)
        kind, idents = classify(event)
        if kind.startswith("ignored"):
            out: dict[str, Any] = {
                "event_id": eid,
                "status": "ignored",
                "reason": kind.split(":", 1)[1],
                "discovered": 0,
                "enqueued": 0,
                "duplicates": 0,
            }
        else:
            discovered = enqueued = dupes = over_quota = 0
            for ident in idents[:MAX_CANDIDATES]:
                ref = str(ident)  # canonical, version kept; round-trips through parse_identifier
                if kind == "fetched":
                    # Queue the archive FIRST and always: it is idempotent, so a replayed or
                    # previously half-failed event can never leave "observed but never queued".
                    try:
                        receipt = service.fetch_paper(lib, ident, project=project, agent=agent)
                        enqueued += 0 if receipt["deduplicated"] and not receipt["requeued"] else 1
                    except LibraryError as e:
                        if e.code != "quota_exceeded":
                            raise
                        # the agent did fetch it: keep the provenance event (hooks are not
                        # replayed), report that the archive job was not queued
                        over_quota += 1
                rec = service.record_access(
                    lib,
                    event_id=f"{eid}:{ref}",
                    identifier=ref,
                    action=kind,
                    scope="unknown",
                    project=project,
                    agent=agent,
                )
                if rec["recorded"]:
                    discovered += 1
                else:
                    dupes += 1
            out = {
                "event_id": eid,
                "status": "duplicate" if dupes and not discovered and not enqueued else "captured",
                "kind": kind,
                "discovered": discovered,
                "enqueued": enqueued,
                "duplicates": dupes,
                **({"not_queued_quota_exceeded": over_quota} if over_quota else {}),
            }
    except (LibraryError, OSError, ValueError, KeyError) as e:
        out = {
            "event_id": eid,
            "status": "failed",
            "error": type(e).__name__,
            "message": str(e)[:200],
        }
    with contextlib.suppress(OSError):
        _log(lib, {"agent": agent, "tool": tool, **out})
    return out


def reconcile_report(
    lib: Library, text: str, *, agent: str, task_id: str | None, project: str | None = None
) -> dict[str, Any]:
    """Record ``cited`` observations for identifiers in an agent-written report/bibliography.

    Read scope stays ``unknown``: a citation does not prove the paper was read.
    """
    ids: dict[str, PaperIdentifier] = {}
    for m in _TEXT_ID.findall(text[:2_000_000]):
        ident = _as_paper(m)
        if ident is not None:
            ids.setdefault(f"{ident.namespace.value}:{ident.value}", ident)
    base = hashlib.blake2b(f"{agent}|{task_id}".encode(), digest_size=12).hexdigest()
    new = known = 0
    unresolved: list[str] = []
    for ref in ids:
        r = service.record_access(
            lib,
            event_id=f"reconcile:{base}:{ref}",
            identifier=ref,
            action="cited",
            scope="unknown",
            project=project,
            task_id=task_id,
            agent=agent,
        )
        new += bool(r["recorded"])
        known += bool(r["resolved"])
        if not r["resolved"]:
            unresolved.append(ref)
    out = {
        "identifiers": len(ids),
        "newly_recorded": new,
        "already_in_library": known,
        "not_in_library": unresolved[:50],
        "note": "cited != read; use fetch_paper to archive the ones that matter",
    }
    _log(
        lib,
        {
            "agent": agent,
            "tool": "reconcile",
            "status": "captured",
            "discovered": new,
            "enqueued": 0,
            "duplicates": len(ids) - new,
            "event_id": base,
        },
    )
    return out


UNOBSERVABLE = [
    "Codex hosted web search (documented: hosted tools do not run PostToolUse)",
    "browser-side downloads and manual downloads outside agent tools",
    "papers read from memory/training data without any tool call",
    "tool calls from agents without a configured hook (shell curl/wget are not parsed)",
]


def coverage_report(lib: Library) -> dict[str, Any]:
    path = lib.cfg.logs_dir / "capture.jsonl"
    rows: list[dict[str, Any]] = []
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    by: dict[str, Counter[str]] = {}
    for r in rows:
        by.setdefault(f"{r.get('agent')}/{r.get('tool')}", Counter())[r.get("status", "?")] += 1
    return {
        "events_logged": len(rows),
        "by_agent_tool": {k: dict(v) for k, v in sorted(by.items())},
        "papers_discovered": sum(r.get("discovered", 0) for r in rows),
        "archive_jobs_enqueued": sum(r.get("enqueued", 0) for r in rows),
        "duplicates_collapsed": sum(r.get("duplicates", 0) for r in rows),
        "failed": [r for r in rows if r.get("status") == "failed"][-10:],
        "unobservable_paths": UNOBSERVABLE,
        "claim": "best-effort capture only; not universal interception",
        "papers_without_summary_note": _notes_gap(lib),
    }


def _notes_gap(lib: Library) -> dict[str, Any]:
    """Archived papers (not imported ones) that have no summary note: the hint was not followed."""
    if not lib.cfg.agents.notes_enabled:
        return {"enabled": False}
    rows = lib.registry.papers_without_note("summary")
    return {
        "enabled": True,
        "count": len(rows),
        "examples": [{"paper_id": r["paper_id"], "title": r["title"]} for r in rows[:10]],
        "note": "notes are advisory (fetch_paper note_request); a gap means no agent wrote one",
    }


def read_stdin_event(raw: str, *, limit: int = 8_000_000) -> dict[str, Any]:
    if len(raw) > limit:
        raise ValueError("event too large")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("event must be a JSON object")
    return data


__all__ = [
    "capture_event",
    "classify",
    "coverage_report",
    "reconcile_report",
    "event_id_for",
    "paper_ids_in",
    "read_stdin_event",
]
