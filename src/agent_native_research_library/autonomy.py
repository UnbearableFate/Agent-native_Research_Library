"""Operator grants are read on use, never supplied through MCP or cached on Library."""

import hashlib
import json
from typing import Any

from . import audit, dossiers, refresh
from .authority import snapshot
from .config import Config
from .errors import LibraryError
from .library import Library
from .settings import Grants as Policy
from .settings import Strict as Strict


def digest(value: Any) -> str:
    return hashlib.blake2b(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
        digest_size=32,
    ).hexdigest()


def require(ok: object, code: str) -> None:
    if not ok:
        raise LibraryError(code, code.replace("_", " "))


def load(lib: Library, settings: Config | LibraryError | None = None) -> tuple[str, Policy | None]:
    try:
        if isinstance(settings, LibraryError):
            raise settings
        cfg = settings or snapshot(lib.cfg)
        if "grants" in cfg._invalid_domains:
            return "invalid", None
        p = cfg.grants
        if p is None:
            return "absent", None
        if p.library_id != lib.registry.library_id():
            return "wrong_library", None
        return "active", p
    except LibraryError as exc:
        return ("absent" if exc.code == "absent" else "invalid"), None


def authorize(lib: Library, expected: str, project: str, action: str) -> str:
    require(expected == lib.registry.library_id(), "wrong_library")
    _, p = load(lib)
    require(p and project in p.projects and getattr(p, action, False), "not_authorized")
    assert p is not None
    return digest(p.model_dump(mode="json"))


def capabilities(lib: Library, settings: Config | LibraryError | None = None) -> dict[str, Any]:
    state, p = load(lib, settings)
    return dict(
        library_id=lib.registry.library_id(),
        policy_state=state,
        supported=["audit_dossier", "plan_refresh"],
        grants={k: bool(p and getattr(p, k)) for k in ("drafts", "working", "cache")},
    )


def audit_dossier(lib: Library, label: str, text: str) -> dict[str, Any]:
    require(0 < len(text) <= dossiers.MAX_TEXT, "invalid_size")
    result = audit.audit_text(lib, text, project=dossiers._label(label), evidence_mode="local_only")
    return dict(
        library_id=lib.registry.library_id(),
        digest=dossiers._digest(text),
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
