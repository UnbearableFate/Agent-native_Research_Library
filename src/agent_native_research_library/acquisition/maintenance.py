"""Explicit operator maintenance. No operation is reachable via the acquisition wire."""

import json
import os
import shutil
import sqlite3
from collections import Counter
from contextlib import ExitStack, closing
from pathlib import Path

from ..autonomy import require
from ..errors import LibraryError
from ..identifiers import parse_identifier
from ..library import Library
from ..registry import copy_registry
from ..storage import data_dir, data_file, hash_file
from . import ledger, policy, provider, service, sources, transfer


def _stop_hosts(lib: Library, c: sqlite3.Connection, locks: ExitStack) -> None:
    """Take the place of every member's delivery host until ``locks`` closes."""
    owners = {lib.actor_uid} | {
        uid for (uid,) in c.execute("SELECT DISTINCT owner_uid FROM accounts")
    }
    for uid in owners:
        locks.enter_context(provider.lock(lib, f"owner-pump:{uid}"))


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
        _stop_hosts(lib, c, locks)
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


def copy_store(lib: Library, home: Path) -> bool:
    """For ``relocate``, which has marked the registry as moving: copy the ledger and the staged
    originals into ``home``, the library's next one. Whoever wrote to the ledger before the mark has
    finished once this has its lock, and later writers find the mark (``ledger._check``). Lock files
    and unfinished downloads stay behind. False without a ledger."""
    root = policy.root(lib)
    if not os.path.lexists(root):
        return False
    target = home / root.name
    with ExitStack() as locks, ledger.transaction(lib, moving=True) as c:
        try:
            _stop_hosts(lib, c, locks)
        except LibraryError as exc:
            if exc.code != "busy":
                raise
            raise LibraryError(
                "host_running", "a delivery host is running: stop every member's anrl-host first"
            ) from None
        if c.execute("SELECT 1 FROM grants WHERE ended=0").fetchone():
            raise LibraryError(
                "live_grant", "an agent of a managed task is not accounted for: finish it first"
            )
        require(c.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "damaged_ledger")
        for folder in (target, target / "staging"):
            data_dir(folder, home)
        source = (root / "ledger.sqlite").as_uri() + "?mode=ro"
        with closing(sqlite3.connect(source, uri=True)) as db:
            copy_registry(db, target / "ledger.sqlite")
        data_file(target / "ledger.sqlite", 0o600)
        for path in sorted((root / "staging").iterdir()):
            if path.suffix == ".part":
                continue
            copied = target / "staging" / path.name
            try:
                shutil.copyfile(path, copied, follow_symlinks=False)
                same = not copied.is_symlink() and hash_file(copied) == hash_file(path)
            except PermissionError:
                raise LibraryError(
                    "copy_failed",
                    f"{path} is another member's: run their anrl-host and the worker until it is "
                    "archived, then stop both and move the library",
                ) from None
            if not same:
                raise LibraryError("copy_failed", f"staged original differs after copying: {path}")
            data_file(copied, 0o400)  # the members' hosts read it, whoever moved the library
    return True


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
