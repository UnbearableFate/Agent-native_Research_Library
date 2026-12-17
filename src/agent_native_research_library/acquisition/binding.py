"""Owner-opted-in, local-only rendezvous for the installed skills. No launcher RPC."""

import json
import os
import socket
import struct
from contextlib import suppress
from datetime import date
from typing import Any, Literal

from pydantic import Field, StrictBool

from .. import PROTOCOL
from ..autonomy import Strict, digest, require
from ..errors import LibraryError
from ..library import Library
from . import ledger, policy


class Bind(Strict):
    op: Literal["bind"]
    workflow: policy.Profile
    topic: str = Field(min_length=1, max_length=4000)
    project: policy.Name = "default"
    cutoff: str | None = None
    exclusions: list[str] = Field(default_factory=list, max_length=100)
    public_arxiv: StrictBool = False
    explicit_prefill: StrictBool = False


def _endpoint(lib: Library) -> str:
    return (
        "\0anrl-"
        + digest([PROTOCOL, os.getuid(), lib.registry.library_id(), str(policy.root(lib))])[:48]
    )


def _peer(s: socket.socket) -> None:
    _, uid, _ = struct.unpack("3i", s.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    require(uid == os.getuid() == os.geteuid() != 0, "wrong_owner")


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
            result = json.loads(client.recv(4096))
    except (OSError, ValueError) as e:
        raise LibraryError("binding_unavailable", "Skill host not reachable") from e
    if "error" in result:
        raise LibraryError(result["error"], "Skill host declined binding")
    require(result["protocol"] == PROTOCOL, "protocol_mismatch")
    return dict(result)


def bind(lib: Library, spec: Bind, projects: set[str]) -> dict[str, Any]:
    from .supervisor import attach, enroll

    require(spec.project in projects, "project_denied")
    require(
        spec.explicit_prefill == (spec.workflow == "research-prefill"), "explicit_prefill_required"
    )
    require(policy.capabilities(lib).get("staging_approved"), "staging_not_approved")
    scope = ledger.Scope(
        project=spec.project,
        workflow=spec.workflow,
        question=spec.topic.strip(),
        cutoff=spec.cutoff if spec.cutoff is not None else date.today().isoformat(),
        exclusions=spec.exclusions,
        providers=["arxiv"] if spec.public_arxiv else [],
        cohort="skills-v1",
    )
    # The single owner listener serializes all binds. A lost response can be retried;
    # never replace a stopped task or mint another budget for the same scope.
    with ledger.transaction(lib) as c:
        row = c.execute(
            """SELECT id FROM runs WHERE (spec=? OR (? IS NULL AND
                json_remove(spec,'$.cutoff')=json_remove(?,'$.cutoff')))
                AND EXISTS (SELECT 1 FROM events WHERE run=runs.id AND kind='owner_enrolled')
                ORDER BY rowid DESC LIMIT 1""",
            (scope.model_dump_json(), spec.cutoff, scope.model_dump_json()),
        ).fetchone()
    b = attach(lib, row[0])[0] if row else enroll(lib, scope, [])
    with ledger.transaction(lib) as c:
        task = ledger.access(lib, c, b.run, "read")
    return dict(
        protocol=PROTOCOL,
        run=b.run,
        resumed=bool(row),
        host_connected=True,
        cutoff=task["scope"].cutoff,
        state=task["state"],
        stop=task["closed"],
        providers=scope.providers,
        local_checked=bool(task["local"]),
        scout_dispatch=False,
    )


def listen(lib: Library, projects: set[str]) -> None:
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
                    reply = bind(lib, Bind.model_validate_json(data), projects)
                except Exception as exc:
                    reply = {"error": error(exc)}
                with suppress(OSError):  # An interrupted caller can repeat its exact request.
                    conn.sendall(json.dumps(reply).encode())
