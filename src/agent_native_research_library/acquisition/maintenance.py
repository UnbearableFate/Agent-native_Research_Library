"""Explicit operator maintenance. Neither operation is reachable via the acquisition wire."""

import json
import os
import sqlite3
from collections import Counter
from contextlib import ExitStack

from ..autonomy import require
from ..identifiers import parse_identifier
from ..library import Library
from . import ledger, policy, provider, service, sources, transfer


def _denials(c: sqlite3.Connection) -> dict[str, int]:
    """Retain ambiguous historical failures rather than attributing them to a provider."""
    dispatched = {
        (run, key)
        for run, key in c.execute(
            "SELECT run,json_extract(payload,'$.work_key') FROM events WHERE kind='dispatch'"
        )
    }
    counts: Counter[str] = Counter()
    for run, key, identifier, local in c.execute(
        "SELECT w.run,w.id,json_extract(w.metadata,'$.identifier'),r.local FROM works w "
        "JOIN runs r ON r.id=w.run WHERE w.error='provider_denied'"
    ).fetchall():
        source = sources.source_of(parse_identifier(identifier))
        # The old guard combined a missing local-first check with a missing grant. Never
        # infer a cause from current settings or relabel an actual dispatched attempt.
        code = "unknown_denial"
        if (run, key) not in dispatched:
            if not local:
                code = "local_required"
            elif source:
                code = "source_not_configured"
        c.execute("UPDATE works SET error=? WHERE run=? AND id=?", (code, run, key))
        ledger.log(c, run, "denial_migrated", key=key, code=code)
        counts[code] += 1
    return dict(counts)


def upgrade_ledger(lib: Library, expected: str) -> dict[str, object]:
    """Offline 3→4 upgrade after backup, restore rehearsal and quiescing all writers."""
    root = policy.root(lib)
    path = root / "ledger.sqlite"
    require(
        lib.actor_uid == os.getuid() == os.geteuid() == lib.cfg.home.stat().st_uid, "wrong_owner"
    )
    require(expected == lib.registry.library_id(), "wrong_library")
    require(path.is_file() and not path.is_symlink(), "not_installed")
    with lib.registry.read() as db:
        require(db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "damaged_registry")
        require(not db.execute("PRAGMA foreign_key_check").fetchone(), "damaged_registry")
        require(not db.execute("SELECT 1 FROM jobs WHERE state='leased'").fetchone(), "live_lease")
    with ExitStack() as locks, ledger.transaction(lib, init=True) as c:
        c.execute("BEGIN EXCLUSIVE")
        require(c.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "damaged_ledger")
        require(not c.execute("PRAGMA foreign_key_check").fetchone(), "damaged_ledger")
        require(
            [tuple(row) for row in c.execute("SELECT library,format FROM installation")]
            == [(expected, 3)],
            "wrong_installation",
        )
        require(not c.execute("SELECT 1 FROM grants WHERE ended=0").fetchone(), "live_grant")
        owners = {lib.actor_uid} | {
            uid for (uid,) in c.execute("SELECT DISTINCT owner_uid FROM accounts")
        }
        for uid in owners:
            locks.enter_context(provider.lock(lib, f"owner-pump:{uid}"))
        # A v4 crash after rename but before the ledger commit can leave a final
        # path with no verified digest. Never adopt or delete it during migration.
        for run, key in c.execute("SELECT run,id FROM works WHERE hash IS NULL"):
            require(not os.path.lexists(transfer.stage(lib, run, key)), "unreconciled_staging")
        c.execute("ALTER TABLE works ADD COLUMN basis TEXT")
        for statement in ledger.SCHEMA.split(";"):  # a ledger of an early release has no indexes
            if statement.split()[:2] == ["CREATE", "INDEX"]:
                c.execute(statement)
        denials = _denials(c)
        c.execute(
            "UPDATE works SET state='ineligible' WHERE state='unavailable' AND error='outside_cutoff'"
        )
        c.execute("UPDATE installation SET format=?", (ledger.FORMAT,))
        ledger._check(c, lib)
    return dict(format=ledger.FORMAT, denials=denials)


def reopen_prefill(lib: Library, run: str, reason: str) -> None:
    """An owner can resume one finished preparation, never reset a budget or undo a stop."""
    from .supervisor import _hosted

    require(reason.strip() and len(reason) <= 500, "invalid_reason")
    require(policy.capabilities(lib).get("staging_approved"), "staging_not_approved")
    with ledger.transaction(lib) as c:
        task = ledger.access(lib, c, run, "read")
        _hosted(lib, c, run, task["account"])
        require(task["scope"].workflow == "research-prefill", "not_prefill")
        require(task["state"] == "finished" and task["answer"], "not_finished")
        require(not service.stop(task), "budget_reached")
        ledger.log(c, run, "prefill_reopened", reason=reason, answer=json.loads(task["answer"]))
        c.execute("UPDATE runs SET state='running',answer=NULL,epoch=epoch+1 WHERE id=?", (run,))
