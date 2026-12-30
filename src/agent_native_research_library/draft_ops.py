"""Session-private in-memory stages; only committed receipts live in the registry."""

import json
import secrets
import threading
import time
from sqlite3 import Connection
from typing import Any, Literal

from pydantic import Field

from . import dossiers
from .audit import text_digest
from .autonomy import Strict, digest, require
from .library import Library

Row = dict[str, Any]


class Target(Strict):
    library_id: str
    project: str = Field(default="default", min_length=1, max_length=200)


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


def lookup(
    c: Connection, t: Target, kind: str, op: str, fingerprint: str | None = None
) -> Row | None:
    row = c.execute(
        "SELECT fingerprint,payload FROM autonomy_v1 WHERE owner_uid=anrl_uid() AND library=? AND project=? AND kind=? AND op=?",
        (t.library_id, t.project, kind, op),
    ).fetchone()
    if row:
        require(fingerprint is None or row[0] == fingerprint, "operation_conflict")
        result: Row = json.loads(row[1])
        return result
    return None


def record(c: Connection, t: Target, kind: str, op: str, fingerprint: str, data: Row) -> None:
    c.execute(
        "INSERT INTO autonomy_v1 VALUES (anrl_uid(),?,?,?,?,?,?)",
        (t.library_id, t.project, kind, op, fingerprint, json.dumps(data)),
    )


def check_target(lib: Library, t: Target) -> None:
    require(t.library_id == lib.registry.library_id(), "wrong_library")


_lock = threading.Lock()
_stages: dict[str, tuple[float, int, tuple[str, ...], str]] = {}


def stage(lib: Library, t: Target, session: str, role: str, text: str) -> Row:
    check_target(lib, t)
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
        _stages[handle] = (
            now + 900,
            size,
            (t.library_id, t.project, str(lib.actor_uid), session, role),
            text,
        )
    return dict(handle=handle, digest=text_digest(text), library_id=t.library_id, expires_in=900)


def receipt(lib: Library, t: Target, operation_id: str) -> Row:
    check_target(lib, t)
    with lib.registry.read() as c:
        return {"receipt": lookup(c, t, "save", operation_id), "library_id": t.library_id}


def save(lib: Library, t: Save, session: str) -> Row:
    check_target(lib, t)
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
                    and v[2] == (t.library_id, t.project, str(lib.actor_uid), session, role)
                    and text_digest(v[3]) == part.digest,
                    "invalid_stage",
                )
                assert v is not None
                values[role + "_text"] = v[3]
        return values

    def commit(c: Connection, out: Row) -> Row:
        check_target(lib, t)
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
