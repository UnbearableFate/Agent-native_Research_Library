"""Operator grants are read on use, never supplied through MCP or cached on Library."""

import hashlib
import json
import os
import stat
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from . import audit, dossiers, refresh
from .errors import LibraryError
from .library import Library
from .prefill import Budget


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class Foreground(Strict):
    budget_id: str = Field(min_length=1, max_length=80)
    period: str = Field(min_length=1, max_length=80)
    start: datetime
    deadline: datetime
    settle_until: datetime
    root: str
    project: str
    limits: Budget
    slots: int = Field(gt=0, le=64)


class Policy(Strict):
    library_id: str
    projects: list[str] = Field(min_length=1)
    drafts: bool = False
    working: bool = False
    cache: bool = False
    foreground: Foreground | None = None


def digest(value: Any) -> str:
    return hashlib.blake2b(
        json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode(),
        digest_size=32,
    ).hexdigest()


def require(ok: object, code: str) -> None:
    if not ok:
        raise LibraryError(code, code.replace("_", " "))


def load(lib: Library) -> tuple[str, Policy | None]:
    path = Path.home() / ".config/research-library/autonomy.json"
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
            info = os.fstat(f.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or info.st_mode & 0o022
                or info.st_size > 65536
            ):
                return "invalid", None
            p = Policy.model_validate_json(f.read(65537))
        if p.library_id != lib.registry.library_id():
            return "wrong_library", None
        return "active", p
    except FileNotFoundError:
        return "absent", None
    except (OSError, ValueError):
        return "invalid", None


def authorize(lib: Library, expected: str, project: str, action: str) -> str:
    require(expected == lib.registry.library_id(), "wrong_library")
    _, p = load(lib)
    require(p and project in p.projects and getattr(p, action, False), "not_authorized")
    assert p is not None
    return digest(p.model_dump(mode="json"))


def capabilities(lib: Library) -> dict[str, Any]:
    state, p = load(lib)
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
