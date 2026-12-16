"""Session-private in-memory stages; only committed receipts live in the registry."""

import json
import secrets
import threading
import time
from sqlite3 import Connection
from typing import Any, Literal

from pydantic import Field

from . import dossiers
from .autonomy import Strict, authorize, digest, require
from .library import Library

Row = dict[str, Any]


class Target(Strict):
    library_id: str
    project: str = Field(min_length=1, max_length=200)


class Part(Strict):
    handle: str
    digest: str


class Save(Target):
    operation_id: str = Field(min_length=1, max_length=128)
    label: str
    survey: Part
    inventory: Part
    expected_survey: int = Field(ge=0)
    expected_inventory: int = Field(ge=0)
    cutoff_date: str
    task_id: str
    evidence_mode: Literal["local_only", "available_index"] = "local_only"
    checkpoint: bool = False
    strict: bool = False


def install(lib: Library, expected: str) -> Row:
    """Opt-in registry extension. Never applied by Registry startup or legacy clients."""
    require(expected == lib.registry.library_id(), "wrong_library")
    with lib.registry.write() as c:
        c.execute(
            "CREATE TABLE IF NOT EXISTS autonomy_v1 (library TEXT, project TEXT, kind TEXT, op TEXT, fingerprint TEXT, payload TEXT, PRIMARY KEY(library,project,kind,op))"
        )
    return dict(library_id=expected, extension=1)


def installed(c: Connection) -> bool:
    return bool(
        c.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='autonomy_v1'"
        ).fetchone()
    )


def lookup(
    c: Connection, t: Target, kind: str, op: str, fingerprint: str | None = None
) -> Row | None:
    require(installed(c), "upgrade_required")
    row = c.execute(
        "SELECT fingerprint,payload FROM autonomy_v1 WHERE library=? AND project=? AND kind=? AND op=?",
        (t.library_id, t.project, kind, op),
    ).fetchone()
    if row:
        require(fingerprint is None or row[0] == fingerprint, "operation_conflict")
        result: Row = json.loads(row[1])
        return result
    return None


def record(c: Connection, t: Target, kind: str, op: str, fingerprint: str, data: Row) -> None:
    c.execute(
        "INSERT INTO autonomy_v1 VALUES (?,?,?,?,?,?)",
        (t.library_id, t.project, kind, op, fingerprint, json.dumps(data)),
    )


def grant(lib: Library, t: Target, action: str = "drafts") -> str:
    return authorize(lib, t.library_id, t.project, action)


_lock = threading.Lock()
_stages: dict[str, tuple[float, int, tuple[str, ...], str]] = {}


def stage(lib: Library, t: Target, session: str, role: str, text: str) -> Row:
    policy = grant(lib, t)
    require(
        session
        and role in ("survey", "inventory")
        and text.strip()
        and len(text) <= dossiers.MAX_TEXT,
        "invalid_stage",
    )
    size = len(text.encode())
    with _lock:
        now = time.monotonic()
        for key in list(_stages):
            if _stages[key][0] <= now:
                del _stages[key]
        require(
            len(_stages) < 128 and sum(v[1] for v in _stages.values()) + size <= 32_000_000,
            "stage_full",
        )
        handle = secrets.token_urlsafe(32)
        _stages[handle] = (now + 900, size, (t.library_id, t.project, policy, session, role), text)
    return dict(
        handle=handle, digest=dossiers._digest(text), library_id=t.library_id, expires_in=900
    )


def receipt(lib: Library, t: Target, operation_id: str) -> Row:
    grant(lib, t)
    with lib.registry.read() as c:
        return {"receipt": lookup(c, t, "save", operation_id), "library_id": t.library_id}


def save(lib: Library, t: Save, session: str) -> Row:
    policy = grant(lib, t)
    args = t.model_dump(exclude={"operation_id", "library_id", "inventory", "survey"})
    fp = digest([args, t.survey.digest, t.inventory.digest])
    with lib.registry.read() as c:
        previous = lookup(c, t, "save", t.operation_id, fp)
        if previous:
            return previous

    def texts() -> Row:
        values = {}
        with _lock:
            for role in ("survey", "inventory"):
                part = getattr(t, role)
                v = _stages.get(part.handle)
                require(
                    v
                    and v[0] > time.monotonic()
                    and v[2] == (t.library_id, t.project, policy, session, role)
                    and dossiers._digest(v[3]) == part.digest,
                    "invalid_stage",
                )
                assert v is not None
                values[role + "_text"] = v[3]
        return values

    def commit(c: Connection, out: Row) -> Row:
        require(policy == grant(lib, t), "policy_changed")
        texts()
        require(
            all(out[k]["project"] == t.project for k in ("survey", "inventory")), "project_conflict"
        )
        old = lookup(c, t, "save", t.operation_id, fp)
        if old:
            return old
        out.update(library_id=t.library_id, operation_id=t.operation_id)
        out.pop("problems", None)
        record(c, t, "save", t.operation_id, fp, out)
        return out

    return dossiers.save_pair(lib, **args, **texts(), _commit=commit)
