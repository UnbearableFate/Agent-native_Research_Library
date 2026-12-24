"""Which held arXiv papers have been withdrawn since they were archived. An operator step: one
request every three seconds, resumable, and only the mark changes."""

import time
from collections.abc import Callable

import httpx

from ..errors import LibraryError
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
        try:
            record = _history(lib, base, transport)
        except LibraryError as exc:
            if exc.code != "not_found":
                raise  # the next run starts again from this paper
            counts["unknown"] += 1  # no record of it says nothing: a listing stays
        else:
            if reason := record.withdrawal():
                counts["marked"] += lib.registry.mark_withdrawn("arxiv", base, reason)
            else:  # never listed, or a later version restored it
                counts["cleared"] += lib.registry.clear_withdrawn("arxiv", base)
        lib.registry.set_meta(CURSOR, base)
        counts["checked"] += 1
        counts["remaining"] -= 1
        report(counts)
    if not counts["remaining"]:
        lib.registry.set_meta(CURSOR, None)  # the next run starts a new round
    return counts


def _history(lib: Library, base: str, transport: httpx.BaseTransport | None) -> sources.History:
    while True:
        try:
            with provider.paced(
                lib,
                "arxiv",
                sources.history_url(base),
                transport,
                hosts=provider.ARXIV_HOSTS,
                follow=False,
                wait=True,
            ) as response:
                provider.check(response)
                return sources.parse_history(response.read())
        except provider.Cooldown as exc:
            time.sleep(max(0.0, exc.until - time.time()))
        except LibraryError as exc:
            if exc.code != "busy":  # the acquisition host is using the connection
                raise
            time.sleep(3)
