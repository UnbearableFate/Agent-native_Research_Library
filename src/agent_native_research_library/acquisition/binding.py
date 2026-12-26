"""Owner-opted-in, local-only rendezvous for the installed skills. No launcher RPC."""

import json
import os
import socket
import struct
from contextlib import suppress
from datetime import date
from typing import Any, Literal

from pydantic import Field, field_validator

from .. import PROTOCOL
from ..autonomy import Strict, digest, require
from ..errors import LibraryError
from ..library import Library
from . import ledger, policy, service


class Bind(Strict):
    op: Literal["bind"]
    protocol: Literal[5]
    existing_only: bool = False
    workflow: policy.Profile
    topic: str = Field(min_length=1, max_length=4000)
    project: policy.Name = "default"
    cutoff: str | None = None
    exclusions: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("protocol", mode="before")
    @classmethod
    def integer_protocol(cls, value: Any) -> int:
        if type(value) is not int:
            raise ValueError("integer protocol required")
        return value


# A reply echoes the request (at most 32 KiB, unescaped) plus a few short fields.
REPLY_LIMIT = 65536


def _endpoint(lib: Library) -> str:
    return (
        "\0anrl-"
        + digest([PROTOCOL, os.getuid(), lib.registry.library_id(), str(policy.root(lib))])[:48]
    )


def _peer(s: socket.socket) -> None:
    _, uid, _ = struct.unpack("3i", s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    require(uid == os.getuid() == os.geteuid() != 0, "wrong_owner")


def reachable(lib: Library) -> bool:
    """Whether a host of this protocol listens for this library and user."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as probe:
        try:
            probe.connect(_endpoint(lib))
        except OSError:
            return False
    return True


def request(lib: Library, spec: Bind) -> dict[str, Any]:
    policy.read(lib)
    data = spec.model_dump_json().encode()
    require(len(data) <= 32768, "binding_too_large")
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
            client.settimeout(10)
            client.connect(_endpoint(lib))
            _peer(client)
            client.sendall(data)
            reply, _, flags, _ = client.recvmsg(REPLY_LIMIT)
    except OSError as e:
        raise LibraryError("binding_unavailable", "Skill host not reachable") from e
    require(not flags & socket.MSG_TRUNC, "binding_reply_truncated")
    try:
        result = json.loads(reply)
    except ValueError as e:
        raise LibraryError("binding_unavailable", "Skill host not reachable") from e
    if "error" in result:
        raise LibraryError(result["error"], "Skill host declined binding")
    require(result["protocol"] == PROTOCOL, "protocol_mismatch")
    return dict(result)


def bind(lib: Library, spec: Bind) -> dict[str, Any]:
    from .supervisor import _hosted, enroll, sync

    require(spec.protocol == PROTOCOL, "protocol_mismatch")
    settings, _ = policy.read(lib)
    require(spec.workflow in settings.workflows, "not_authorized")
    require(policy.capabilities(lib).get("staging_approved"), "staging_not_approved")
    scope = ledger.Scope(
        project=spec.project,
        workflow=spec.workflow,
        question=spec.topic.strip(),
        cutoff=spec.cutoff if spec.cutoff is not None else date.today().isoformat(),
        exclusions=spec.exclusions,
        providers=settings.providers,
        cohort="skills-v1",
    )
    if not spec.existing_only:
        sync(lib)
    # The single owner listener serializes all binds. A lost response can be retried;
    # never replace a stopped task or mint another budget for the same scope. Delivery
    # sources come from the settings, so they never split a scope.
    with ledger.transaction(lib) as c:
        row = c.execute(
            """SELECT id FROM runs WHERE account IN (SELECT id FROM accounts WHERE owner_uid=anrl_uid())
                AND (json_remove(spec,'$.providers')=json_remove(?,'$.providers') OR (? IS NULL AND
                json_remove(spec,'$.cutoff','$.providers')=json_remove(?,'$.cutoff','$.providers')))
                AND EXISTS (SELECT 1 FROM events WHERE run=runs.id AND kind='owner_enrolled')
                ORDER BY rowid DESC LIMIT 1""",
            (scope.model_dump_json(), spec.cutoff, scope.model_dump_json()),
        ).fetchone()
        if row:
            # In particular, status-only lookup must not pass through open_run or sync.
            task = ledger.access(lib, c, row[0], "read")
            _hosted(lib, c, row[0], task["account"])
            return dict(run=row[0], resumed=True) | service.contract(lib, task)
        require(not spec.existing_only, "no_matching_task")
    b = enroll(lib, scope, [])
    with ledger.transaction(lib) as c:
        task = ledger.access(lib, c, b.run, "read")
    return dict(run=b.run, resumed=False) | service.contract(lib, task)


def listen(lib: Library) -> None:
    from .supervisor import error

    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as server:
        server.bind(_endpoint(lib))
        server.listen(16)
        while True:
            conn, _ = server.accept()
            with conn:
                try:
                    conn.settimeout(2)
                    _peer(conn)
                    data = conn.recv(32769)
                    require(len(data) <= 32768, "binding_too_large")
                    reply = bind(lib, Bind.model_validate_json(data))
                except Exception as exc:
                    reply = {"error": error(exc)}
                with suppress(OSError):  # An interrupted caller can repeat its exact request.
                    conn.sendall(json.dumps(reply, ensure_ascii=False).encode())
