"""PostToolUse hook helper (ADR 0009): remind the main agent that a fetched paper has no note.

The hook never blocks and never fails the host: any problem yields no output. It reads the event
the host sends on stdin, finds the ``note_request`` the library put in a fetch/status receipt and,
only when a note is still needed, prints the JSON that makes Claude Code add one reminder to the
model's context. Nothing here touches the registry or the network.
"""

from __future__ import annotations

import json
from typing import Any

_TOOLS = ("__fetch_paper", "__get_ingestion_status")
_MAX_DEPTH = 6


def find_note_request(obj: Any, depth: int = 0) -> dict[str, Any] | None:
    """The first ``note_request`` object anywhere in a tool response (MCP text blocks carry the
    receipt as a JSON string, structured content as an object)."""
    if depth > _MAX_DEPTH:
        return None
    if isinstance(obj, dict):
        nr = obj.get("note_request")
        if isinstance(nr, dict):
            return nr
        for v in obj.values():
            if (found := find_note_request(v, depth + 1)) is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            if (found := find_note_request(v, depth + 1)) is not None:
                return found
    elif isinstance(obj, str) and obj.lstrip().startswith("{") and len(obj) < 200_000:
        try:
            return find_note_request(json.loads(obj), depth + 1)
        except ValueError:
            return None
    return None


def reminder_for(event: dict[str, Any]) -> dict[str, Any] | None:
    """The hook's stdout JSON for ``event``, or ``None`` when nothing should be said."""
    name = str(event.get("tool_name") or "")
    if not name.endswith(_TOOLS):
        return None
    nr = find_note_request(event.get("tool_response"))
    if not nr or nr.get("needed") is not True:
        return None
    sub = nr.get("subagent") or {}
    text = (
        "research-library: the paper just archived has no summary note yet. "
        f"Delegate to the `{sub.get('agent', 'paper-note')}` subagent "
        f"(model={sub.get('model', 'haiku')}, effort={sub.get('effort', 'medium')}) with "
        f"paper_id={nr.get('paper_id')} version_id={nr.get('version_id')} "
        f"pdf_path={nr.get('pdf_path')}; it saves a labelled, model-written note with "
        "save_annotation. Skip it if the paper is not worth keeping a note for. The note is not "
        "evidence."
    )
    return {"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext": text}}
