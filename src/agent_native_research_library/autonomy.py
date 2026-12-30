"""Shared research checks and planning."""

import hashlib
import json
from typing import Any

from . import audit, dossiers, refresh
from .errors import LibraryError
from .library import Library
from .settings import Strict as Strict


def digest(value: Any) -> str:
    return hashlib.blake2b(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
        digest_size=32,
    ).hexdigest()


def require(ok: object, code: str) -> None:
    if not ok:
        raise LibraryError(code, code.replace("_", " "))


def audit_dossier(lib: Library, label: str, text: str) -> dict[str, Any]:
    require(0 < len(text) <= dossiers.MAX_TEXT, "invalid_size")
    result = audit.audit_text(lib, text, project=dossiers._label(label), evidence_mode="local_only")
    return dict(
        library_id=lib.registry.library_id(),
        digest=audit.text_digest(text),
        summary=result["summary"],
        problems=result["problems"][:100],
        draft_only=True,
    )


def plan(
    lib: Library, label: str, run: str, cutoff_date: str, project: str | None
) -> dict[str, Any]:
    return dict(
        library_id=lib.registry.library_id(),
        selection="confirmed",
        **refresh.plan(lib, label, run=run, cutoff_date=cutoff_date, project=project),
    )
