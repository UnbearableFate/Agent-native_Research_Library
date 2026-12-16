"""Trusted Linux launcher adapter; the host supplies sandbox, child start gate and authenticated usage."""

import os
import signal
from collections.abc import Callable, Iterable
from contextlib import suppress
from pathlib import Path
from typing import Any

from ..autonomy import require
from ..library import Library
from . import ledger as l


def account_reports(lib: Library, run: str, role: str, reports: Iterable[dict[str, Any]]) -> None:
    """Claude transcript chunks may repeat final usage and IDs. Accept host-parsed messages only."""
    for msg in reports:
        if msg.get("type") == "assistant" and "message" in msg:
            msg = msg["message"]
        if msg.get("role") != "assistant" and msg.get("type") != "assistant":
            continue
        if not msg.get("id"):
            continue
        report = msg.get("usage")
        usage = (
            l.Usage.claude(report)
            if report and {"input_tokens", "output_tokens"} <= report.keys()
            else None
        )
        l.observe(lib, run, "claude:" + msg["id"], role, usage)


def dispatch(
    lib: Library,
    run: str,
    ticket: str,
    role: l.Role,
    model: str,
    start_gated: Callable[[str], int],
    release: Callable[[str], None],
) -> str:
    """The callback creates a suspended, isolated, fail-closed session. No CLI execution here.

    `release` only writes the local start byte. An ambiguous start keeps the reservation.
    The host must not allow breakaway processes or give children direct owner privileges.
    """
    grant = l.reserve(lib, run, role, model, ticket=ticket)
    pid = start_gated(grant)
    require(os.getsid(pid) == pid and os.getpgid(pid) == pid, "isolation_required")
    l.bind(lib, grant, pid)
    with l.transaction(lib) as c:
        r = l.access(lib, c, run, "explore")
        agents = r["agents"]
        active = c.execute(
            "SELECT COUNT(*) FROM grants WHERE account=? AND ended=0 AND role!='review'",
            (r["account"],),
        ).fetchone()[0]
        require(
            active <= agents.scout.max_parallel
            and model in (agents.review.models if role == "review" else agents.scout.models)
            and (role != "review_scout" or agents.review.allow_scout),
            "authority_changed",
        )
        require(
            c.execute("SELECT process FROM grants WHERE id=? AND ended=0", (grant,)).fetchone()[0]
            == l.identity(pid),
            "identity_changed",
        )
        release(grant)
        l.log(c, run, "dispatched", grant=grant)
    return grant


def terminate(lib: Library, grant: str) -> None:
    """Signal only an attested live session, via PID descriptors. Never free the slot here."""
    import json

    with l.transaction(lib) as c:
        row = c.execute("SELECT process FROM grants WHERE id=? AND ended=0", (grant,)).fetchone()
        require(row and row[0], "unbound")
        pid, _, _, group, session = json.loads(row[0])
        require(pid == group == session and l.identity(pid) == row[0], "unverified_session")
        targets = []
        try:
            for path in Path("/proc").glob("[0-9]*/stat"):
                with suppress(FileNotFoundError, ProcessLookupError):
                    child = int(path.parent.name)
                    if json.loads(l.identity(child))[4] == session:
                        fd = os.pidfd_open(child)
                        targets.append(fd)
                        require(json.loads(l.identity(child))[4] == session, "changed_session")
            require(l.identity(pid) == row[0], "unverified_session")
            for fd in targets:
                with suppress(ProcessLookupError):
                    signal.pidfd_send_signal(fd, signal.SIGTERM)
        finally:
            for fd in targets:
                os.close(fd)
