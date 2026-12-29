"""Withdrawal notices, for the operator. ``check``: which held arXiv papers have been withdrawn
since they were archived; one request every three seconds, resumable, and only the mark changes.
``clear``: a notice that is wrong, or that its source has taken back."""

import time
from collections.abc import Callable
from typing import Any

import httpx

from ..autonomy import require
from ..errors import LibraryError
from ..identifiers import parse_identifier
from ..library import Library
from . import provider, sources

CURSOR = "withdrawal_check"  # library_meta: the last arXiv identifier checked


def check(
    lib: Library,
    limit: int = 0,
    transport: httpx.BaseTransport | None = None,
    report: Callable[[dict[str, int]], None] = lambda counts: None,
) -> dict[str, int]:
    """Check the arXiv papers not checked in this round (at most ``limit``; 0: all of them)."""
    with lib.registry.read() as c:
        last = c.execute("SELECT value FROM library_meta WHERE key=?", (CURSOR,)).fetchone()
        rows = c.execute(
            "SELECT value FROM (SELECT value FROM identifiers WHERE namespace='arxiv' UNION "
            "SELECT value FROM withdrawals WHERE namespace='arxiv') WHERE value>? ORDER BY value",
            (last[0] if last else "",),
        ).fetchall()
    batch = rows[:limit] if limit else rows
    counts = dict(checked=0, marked=0, cleared=0, unknown=0, remaining=len(rows))
    for (base,) in batch:
        if outcome := _ask(lib, base, transport):
            counts[outcome] += 1
        lib.registry.set_meta(CURSOR, base)
        counts["checked"] += 1
        counts["remaining"] -= 1
        report(counts)
    if not counts["remaining"]:
        lib.registry.set_meta(CURSOR, None)  # the next run starts a new round
    return counts


def clear(lib: Library, identifier: str, reason: str) -> dict[str, Any]:
    """Take a notice off the list on the operator's word. Tasks take their works back by themselves
    (``service.settle``)."""
    require(lib.actor_uid == lib.cfg.home.stat().st_uid, "wrong_owner")
    reason = reason.strip()
    if not 0 < len(reason) <= 500:
        raise LibraryError("invalid_reason", "Say why the notice is wrong (up to 500 characters)")
    ident = parse_identifier(identifier)
    entry = lib.registry.overrule_withdrawal(ident.namespace.value, ident.value, reason)
    if not entry:
        raise LibraryError(
            "not_listed",
            f"No source has withdrawn {ident.namespace.value}:{ident.value}. A paper is listed by "
            "the identifier its source answered for: research-library withdrawals list",
        )
    rest = lib.registry.withdrawn_identifier(ident.namespace.value, ident.value)
    return {"identifier": f"{ident.namespace.value}:{ident.value}"} | entry | {"still_listed": rest}


def _ask(lib: Library, base: str, transport: httpx.BaseTransport | None) -> str | None:
    """Ask arXiv about one paper, however long its turn takes, and keep the answer. What to count
    it as, unless it changes nothing."""
    while True:
        before = lib.registry.clearances()
        try:
            with provider.paced(
                lib,
                "arxiv",
                sources.history_url(base),
                transport,
                hosts=provider.ARXIV_HOSTS,
                follow=False,
                wait=True,
                about=f"arxiv:{base}",
            ) as response:
                provider.check(response)
                claim = sources.parse_history(response.read(), base).withdrawal()
                if claim is None:  # never listed, or a later version restored it
                    sound = lib.registry.mark_sound("arxiv", base, [], before)
                    return "cleared" if sound else None
                return "marked" if lib.registry.mark_withdrawn("arxiv", base, claim) else None
        except provider.Refused:
            raise  # not a pause to sit through; the next run starts again from this paper
        except provider.Cooldown as exc:
            time.sleep(max(0.0, exc.until - time.time()))
        except LibraryError as exc:
            if exc.code in ("not_found", "metadata_conflict"):
                return "unknown"  # no record of it says nothing: a listing stays
            if exc.code != "busy":  # the acquisition host is using the connection
                raise
            time.sleep(3)
