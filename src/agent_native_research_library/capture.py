"""Reconcile citations from an existing report with the local archive."""

from __future__ import annotations

import hashlib
from typing import Any

from . import service
from .identifiers import TEXT_ID_RE as _TEXT_ID
from .identifiers import paper_identifier as _as_paper
from .library import Library
from .schemas import PaperIdentifier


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
        "note": "a citation records attribution; submit source files separately to archive them",
    }
    return out
