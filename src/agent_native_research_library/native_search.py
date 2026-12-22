"""Local lexical search over the native text of archived PDFs.

A derived, disposable index next to the native text cache (``<home>/native/search.sqlite3``),
outside the registry: rebuilt from the cache without re-extraction, ignored by older builds,
absent from registry backups. Rows describe one *publication* of an entry
(``native_text.publication``); a writer indexes only the entry the read path serves
(``native_text.winner``), checked again before it commits, and a withdrawal deletes rows only of
the publications it withdrew. A query serves a passage only while its publication is still the
winner and its page passes the per-page hash check, so a stale row is dropped, never served.

A hit is a lead, not a read: searching records no observation, verifies nothing, launches no
extraction and changes no index state.
"""

from __future__ import annotations

import contextlib
import json
import logging
import sqlite3
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from . import native_text
from .library import Library
from .registry import NETWORK_FS, _refuse_if_moved, filesystem_type
from .schemas import utcnow
from .text_index import _terms

log = logging.getLogger(__name__)

SCHEMA = "1"
# the term rules (text_index._terms, unicode61 with '_' as a token character) and the passage cut
SEGMENTER = "text_index-terms-v1;window-700-cut-350-overlap-1"
WINDOW = 700  # characters per passage at most
MIN_CUT = 350  # a passage is cut at its last whitespace after this many characters
BUSY_TIMEOUT_MS = 5000
BATCHES = 4  # match batches per query at most
EXPAND = 8  # versions one passage expands to at most (shared bytes)
COVERAGE_PROBE = 200  # entries read per page when deciding whether a local corpus exists


class Unavailable(Exception):
    """The side index cannot be used (no FTS5, no file yet, another schema): search without it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def path(lib: Library) -> Path:
    return lib.cfg.native_dir / "search.sqlite3"


def _journal(lib: Library, where: Path) -> str:
    mode = str(lib.cfg.library.journal_mode or "auto")
    if mode.lower() == "auto":
        return "DELETE" if filesystem_type(where) in NETWORK_FS else "WAL"
    return mode.upper()


def _connect(lib: Library) -> sqlite3.Connection:
    conn = sqlite3.connect(path(lib), timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    return conn


_REQUIRED = {
    ("table", "meta"),
    ("table", "entries"),
    ("table", "passages"),
    ("table", "passages_fts"),
    ("index", "passages_digest"),
}


def _schema_ok(conn: sqlite3.Connection) -> bool:
    """Whether every object of this schema exists and the tables describe this schema and
    segmenter. A missing object is ``False`` (a writer recreates the schema); a damaged file,
    a lock or an I/O error raises (``sqlite3.Error``), so nothing is reset on such errors."""
    have = set(conn.execute("SELECT type, name FROM sqlite_master").fetchall())
    if not _REQUIRED.issubset(have):
        return False
    meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    return meta.get("schema") == SCHEMA and meta.get("segmenter") == SEGMENTER


_CREATE = (
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE entries (digest TEXT PRIMARY KEY, generation TEXT NOT NULL, "
    "publication TEXT NOT NULL, passages INTEGER NOT NULL, skipped_pages INTEGER NOT NULL, "
    "indexed_at TEXT NOT NULL)",
    "CREATE TABLE passages (id INTEGER PRIMARY KEY, digest TEXT NOT NULL, page INTEGER NOT NULL, "
    "region INTEGER NOT NULL, start INTEGER NOT NULL, end INTEGER NOT NULL)",
    "CREATE INDEX passages_digest ON passages(digest)",
    "CREATE VIRTUAL TABLE passages_fts USING fts5(tokens, tokenize=\"unicode61 tokenchars '_'\")",
)


@contextlib.contextmanager
def _writer(lib: Library) -> Iterator[sqlite3.Connection]:
    """A connection whose schema is current (created or rebuilt here, by a writer only). Raises
    ``Unavailable`` without FTS5."""
    # Do not take the registry write lock across potentially slow FTS rebuilds.
    # Workers must be stopped before an offline snapshot or relocation.
    with lib.registry.read() as registry:
        _refuse_if_moved(registry)
    from .storage import data_dir, data_file

    data_dir(path(lib).parent, lib.cfg.home)
    conn = _connect(lib)
    try:
        want = _journal(lib, path(lib).parent)
        deadline = time.monotonic() + BUSY_TIMEOUT_MS / 1000
        while True:  # switching to WAL needs a lock busy_timeout does not cover (as the registry)
            try:
                if conn.execute("PRAGMA journal_mode").fetchone()[0].upper() != want:
                    conn.execute(f"PRAGMA journal_mode={want}")
                break
            except sqlite3.OperationalError as e:
                if "locked" not in str(e) or time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
        conn.execute("PRAGMA synchronous=NORMAL" if want == "WAL" else "PRAGMA synchronous=FULL")
        if not _schema_ok(conn):
            conn.execute("BEGIN IMMEDIATE")
            try:
                if not _schema_ok(conn):  # another writer may have built it meanwhile
                    for name in ("passages_fts", "passages", "entries", "meta"):
                        conn.execute(f"DROP TABLE IF EXISTS {name}")
                    for stmt in _CREATE:
                        conn.execute(stmt)
                    conn.executemany(
                        "INSERT INTO meta (key, value) VALUES (?, ?)",
                        [("schema", SCHEMA), ("segmenter", SEGMENTER)],
                    )
                conn.execute("COMMIT")
            except sqlite3.OperationalError as e:
                conn.execute("ROLLBACK")
                if "fts5" in str(e).lower():
                    raise Unavailable("no_fts5") from e
                raise
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        data_file(path(lib), 0o600)
        yield conn
    finally:
        conn.close()


@contextlib.contextmanager
def _reader(lib: Library) -> Iterator[sqlite3.Connection]:
    """A connection for queries. A reader never creates or resets the schema: a missing file or
    another schema is ``Unavailable`` until a writer (extraction, backfill, repair) builds it."""
    if not path(lib).is_file():
        raise Unavailable("no_search_index")
    try:
        conn = _connect(lib)
    except sqlite3.Error as e:
        raise Unavailable("search_index_unreadable") from e
    try:
        if not _schema_ok(conn):
            raise Unavailable("search_index_schema")
        yield conn
    except sqlite3.Error as e:  # damage found while reading (the file is derived and optional)
        raise Unavailable("search_index_unreadable") from e
    finally:
        conn.close()


# -- passages ---------------------------------------------------------------------------------
def windows(region: str) -> Iterator[tuple[int, int]]:
    """``[start, end)`` windows of one region: at most ``WINDOW`` characters, cut at the last
    whitespace after ``MIN_CUT``; an unbroken run is cut hard and the next window starts one
    character earlier (no character bigram is lost at the cut). Always advances."""
    n, a = len(region), 0
    while a < n:
        while a < n and region[a].isspace():
            a += 1
        if a >= n:
            return
        if n - a <= WINDOW:
            yield a, n
            return
        b = a + WINDOW
        k = b
        while k > a + MIN_CUT and not region[k].isspace():
            k -= 1
        if k > a + MIN_CUT:
            yield a, k
            a = k + 1
        else:
            yield a, b
            a = b - 1


def passages(text: native_text.NativeText) -> tuple[list[tuple[int, int, int, int, str]], int]:
    """``(page, region, start, end, body)`` of every passage, and the number of pages that failed
    their hash check or could not be read (pages without text are legitimate gaps, not
    failures). Offsets are into the page's normalized text."""
    out: list[tuple[int, int, int, int, str]] = []
    skipped = 0
    for p in text.manifest["pages"]:
        if p["gap"] not in native_text.USABLE_GAPS or not p.get("file"):
            continue
        try:
            page = text.page_text(p["page"])
        except native_text.NativeCorrupt:
            skipped += 1
            continue
        if not page:
            continue
        cuts = [0, *p.get("breaks", []), len(page)]
        for k, (a, b) in enumerate(zip(cuts, cuts[1:], strict=False)):
            for s, e in windows(page[a:b]):
                out.append((p["page"], k, a + s, a + e, page[a + s : a + e]))
    return out, skipped


def _delete(conn: sqlite3.Connection, digest: str) -> None:
    conn.execute(
        "DELETE FROM passages_fts WHERE rowid IN (SELECT id FROM passages WHERE digest=?)",
        (digest,),
    )
    conn.execute("DELETE FROM passages WHERE digest=?", (digest,))
    conn.execute("DELETE FROM entries WHERE digest=?", (digest,))


def _publication_of(lib: Library, digest: str) -> str | None:
    win = native_text.winner(lib, digest)
    return native_text.publication(win) if win is not None else None


def index_digest(lib: Library, digest: str) -> dict[str, Any]:
    """Make the rows of ``digest`` describe the entry the read path serves now (or remove them
    when nothing is served). A complete entry for that publication is left alone; a partial one
    (pages that failed their check) is read again. Serialized by the side write lock; the winner
    is taken and checked again inside it, so a delayed writer cannot index a withdrawn entry."""
    with _writer(lib) as conn:
        for _ in range(2):
            conn.execute("BEGIN IMMEDIATE")
            try:
                win = native_text.winner(lib, digest)
                if win is None:
                    had = conn.execute("SELECT 1 FROM entries WHERE digest=?", (digest,)).fetchone()
                    _delete(conn, digest)
                    conn.execute("COMMIT")
                    return {"status": "removed" if had else "none"}
                pub = native_text.publication(win)
                row = conn.execute(
                    "SELECT publication, skipped_pages, passages FROM entries WHERE digest=?",
                    (digest,),
                ).fetchone()
                if row is not None and row[0] == pub and row[1] == 0:
                    conn.execute("COMMIT")
                    return {"status": "current", "passages": row[2], "skipped_pages": 0}
                rows, skipped = passages(win)
                _delete(conn, digest)
                for page, region, start, end, body in rows:
                    rid = conn.execute(
                        "INSERT INTO passages (digest, page, region, start, end) "
                        "VALUES (?, ?, ?, ?, ?)",
                        (digest, page, region, start, end),
                    ).lastrowid
                    conn.execute(
                        "INSERT INTO passages_fts (rowid, tokens) VALUES (?, ?)",
                        (rid, " ".join(_terms(body))),
                    )
                conn.execute(
                    "INSERT INTO entries (digest, generation, publication, passages, "
                    "skipped_pages, indexed_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (digest, win.generation, pub, len(rows), skipped, utcnow()),
                )
                if _publication_of(lib, digest) != pub:  # withdrawn or replaced meanwhile
                    conn.execute("ROLLBACK")
                    continue
                conn.execute("COMMIT")
                return {"status": "indexed", "passages": len(rows), "skipped_pages": skipped}
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
    return {"status": "changed", "detail": "the served entry changed twice while indexing"}


def index_quietly(lib: Library, digest: str) -> dict[str, Any]:
    """``index_digest`` for the extraction job: never raises (search is optional, evidence is
    not)."""
    try:
        return index_digest(lib, digest)
    except Unavailable as e:
        return {"status": "unavailable", "reason": e.reason}
    except Exception as e:  # noqa: BLE001 -- logged and reported in the job result
        log.warning("native search index of %s failed: %s", digest[:12], e)
        return {"status": "error", "error": f"{type(e).__name__}: {e}"[:200]}


def forget(lib: Library, digest: str, publications: list[str]) -> bool:
    """Delete the rows of ``digest`` if they describe one of the withdrawn ``publications``
    (never a later publication). Never raises: a stale row is dropped at query time anyway."""
    if not publications or not path(lib).is_file():
        return False
    try:
        with _writer(lib) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = conn.execute(
                    "SELECT publication FROM entries WHERE digest=?", (digest,)
                ).fetchone()
                hit = row is not None and row[0] in publications
                if hit:
                    _delete(conn, digest)
                conn.execute("COMMIT")
                return hit
            except BaseException:
                conn.execute("ROLLBACK")
                raise
    except Exception as e:  # noqa: BLE001
        log.warning("native search cleanup of %s failed: %s", digest[:12], e)
        return False


def reconcile(
    lib: Library, *, rebuild: bool = False, version_ids: list[str] | None = None
) -> dict[str, Any]:
    """Bring the index in line with the cache: index digests whose entry is missing, of another
    publication or partial; remove rows of digests the registry no longer holds. Reads pages,
    never re-extracts. ``rebuild`` clears every table first; ``version_ids`` reconciles only
    their bytes (no orphan pass). Safe beside running workers: the registry is read after the
    side index is cleared or snapshotted, and an orphan is removed only if its row still
    describes the observed publication and the registry still lacks its bytes."""
    counts: dict[str, int] = {}
    try:
        side: dict[str, str] = {}
        with _writer(lib) as conn:
            if rebuild:
                conn.execute("BEGIN IMMEDIATE")
                for name in ("passages_fts", "passages", "entries"):
                    conn.execute(f"DELETE FROM {name}")  # noqa: S608 -- fixed table names
                conn.execute("COMMIT")
            elif version_ids is None:
                side = dict(conn.execute("SELECT digest, publication FROM entries").fetchall())
        digests = _registry_digests(lib, version_ids)
        for d in sorted(set(side) - set(digests)):  # candidates: no archived PDF has these bytes
            if _drop_orphan(lib, d, side[d]):
                counts["orphans_removed"] = counts.get("orphans_removed", 0) + 1
    except Unavailable as e:
        return {"status": "unavailable", "reason": e.reason}
    except sqlite3.Error as e:  # e.g. not a database: never reset in place beside live writers
        return {
            "status": "damaged",
            "error": f"{type(e).__name__}: {e}"[:200],
            "recovery": f"stop the workers, move {path(lib)} aside, then run "
            "`research-library native search-repair --rebuild` (the index is derived data)",
        }
    for d in digests:
        status = index_quietly(lib, d)["status"]
        counts[status] = counts.get(status, 0) + 1
    return {"digests": len(digests), **counts}


def _registry_digests(lib: Library, version_ids: list[str] | None) -> list[str]:
    sql = "SELECT digest FROM versions WHERE media_type='application/pdf' AND digest IS NOT NULL"
    args: list[Any] = []
    if version_ids is not None:
        sql += " AND version_id IN (SELECT value FROM json_each(?))"
        args.append(json.dumps(version_ids))
    with lib.registry.read() as c:
        return sorted({r[0] for r in c.execute(sql, args)})


def _drop_orphan(lib: Library, digest: str, publication: str) -> bool:
    """Remove the rows of ``digest`` if they still describe ``publication`` and no archived PDF
    has these bytes now (checked under the side write lock)."""
    with _writer(lib) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT publication FROM entries WHERE digest=?", (digest,)
            ).fetchone()
            with lib.registry.read() as c:
                held = c.execute(
                    "SELECT 1 FROM versions WHERE media_type='application/pdf' AND digest=? "
                    "LIMIT 1",
                    (digest,),
                ).fetchone()
            hit = row is not None and row[0] == publication and held is None
            if hit:
                _delete(conn, digest)
            conn.execute("COMMIT")
            return hit
        except BaseException:
            conn.execute("ROLLBACK")
            raise


# -- reading the index ------------------------------------------------------------------------
def entry_state(lib: Library, digest: str | None) -> dict[str, Any]:
    """Whether the bytes are searchable now: ``complete``, ``partial`` (pages failed their
    check), ``empty`` (no searchable passages, e.g. a scan) or ``missing`` (no rows for the
    publication served now); ``unavailable`` without a usable index."""
    if not digest:
        return {"search": "missing", "passages": 0}
    return entry_states(lib, [digest])[digest]


def entry_states(lib: Library, digests: list[str]) -> dict[str, dict[str, Any]]:
    """``entry_state`` of many digests with one side connection and one query (one bounded
    lock wait for the whole batch). Call it outside any registry transaction."""
    want = sorted(set(digests))
    if not want:
        return {}
    try:
        with _reader(lib) as conn:
            rows = {
                r[0]: r[1:]
                for r in conn.execute(
                    "SELECT digest, publication, passages, skipped_pages FROM entries "
                    "WHERE digest IN (SELECT value FROM json_each(?))",
                    (json.dumps(want),),
                )
            }
    except Unavailable as e:
        return {d: {"search": "unavailable", "reason": e.reason} for d in want}
    out: dict[str, dict[str, Any]] = {}
    for d in want:
        row = rows.get(d)
        if row is None or row[0] != _publication_of(lib, d):
            out[d] = {"search": "missing", "passages": 0}
            continue
        state = "partial" if row[2] else "empty" if not row[1] else "complete"
        out[d] = {"search": state, "passages": row[1], "skipped_pages": row[2]}
    return out


def covers(lib: Library, digests: list[str], failed: set[tuple[str, int]] | None = None) -> bool:
    """Whether some of these bytes have searchable rows for the publication served now (a local
    corpus in scope exists). Pages through the scoped entries until one is served or none is
    left; an unusable index covers nothing. ``failed`` holds ``(digest, page)`` pages a query
    just found unreadable: an entry counts only with a passage on another page."""
    if not digests:
        return False
    bad: dict[str, list[int]] = {}
    for d, page in failed or ():
        bad.setdefault(d, []).append(page)
    scope = json.dumps(sorted(set(digests)))
    after = ""
    while True:
        try:
            with _reader(lib) as conn:
                rows = conn.execute(
                    "SELECT digest, publication FROM entries WHERE passages > 0 AND digest > ? "
                    "AND digest IN (SELECT value FROM json_each(?)) ORDER BY digest LIMIT ?",
                    (after, scope, COVERAGE_PROBE),
                ).fetchall()
                for d, pub in rows:
                    if _publication_of(lib, d) != pub:
                        continue
                    if (
                        d not in bad
                        or conn.execute(
                            "SELECT 1 FROM passages WHERE digest=? AND page NOT IN "
                            "(SELECT value FROM json_each(?)) LIMIT 1",
                            (d, json.dumps(bad[d])),
                        ).fetchone()
                    ):
                        return True
        except Unavailable:
            return False
        if len(rows) < COVERAGE_PROBE:
            return False
        after = rows[-1][0]


def _count(pool: list[dict[str, Any]], level: str, cap: int) -> int:
    """How many results the envelope can select from the pool: distinct papers for a paper-level
    result, hits the per-paper cap admits for a passage-level one."""
    if level == "paper":
        return len({e[0] for p in pool for e in p["versions"]})
    per: dict[str, int] = {}
    n = 0
    for p in pool:
        for pid, _ in p["versions"]:
            if per.get(pid, 0) < cap:
                per[pid] = per.get(pid, 0) + 1
                n += 1
    return n


def matches(
    lib: Library,
    query: str,
    eligible: list[tuple[str, str, str]],
    *,
    top_k: int,
    level: str,
    per_paper_cap: int,
) -> tuple[list[dict[str, Any]], dict[str, Any], set[tuple[str, int]]]:
    """Ranked native hits for ``query`` among ``eligible`` ``(digest, paper_id, version_id)``
    tuples (already restricted by the caller's filters; hits expand only through them), the
    leg's report and the ``(digest, page)`` pages found unreadable. Raises nothing for a missing
    or unusable index: the leg is ``unavailable``."""
    versions: dict[str, list[tuple[str, str]]] = {}
    for digest, pid, vid in eligible:
        versions.setdefault(digest, []).append((pid, vid))
    for d in versions:
        versions[d] = sorted(set(versions[d]))[:EXPAND]
    terms = list(dict.fromkeys(_terms(query)))[:64]
    leg: dict[str, Any] = {"status": "ok", "method": "fts5", "count": 0}
    allowed = json.dumps(sorted(versions))
    try:
        with _reader(lib) as conn:
            leg["without_entry"] = conn.execute(
                "SELECT COUNT(*) FROM json_each(?) j "
                "WHERE NOT EXISTS (SELECT 1 FROM entries e WHERE e.digest=j.value)",
                (allowed,),
            ).fetchone()[0]
            if not terms or not versions:
                return [], leg, set()
            pool, stale, failed, truncated = _pool(
                lib, conn, terms, allowed, versions, top_k, level, per_paper_cap
            )
    except Unavailable as e:
        return [], {"status": "unavailable", "reason": e.reason}, set()
    hits: list[dict[str, Any]] = []
    for rank, p in enumerate(pool, 1):  # the survivors, ranked 1..n
        for pid, vid in p["versions"]:
            hits.append(
                {
                    "chunk_id": f"native:{vid}:{p['page']}:{p['start']}",
                    "paper_id": pid,
                    "version_id": vid,
                    "text": p["body"].strip(),
                    "page": p["page"],
                    "section": None,
                    "region": p["region"],
                    "offset": p["start"],
                    "text_source": "native",
                    **({"ocr": True} if p.get("ocr") else {}),
                    "generation": p["generation"],
                    "publication": p["publication"],
                    "dataset": None,
                    "model": None,  # local lexical rank, not the envelope's embedding model
                    "legs": {"native": {"rank": rank, "method": "fts5"}},
                }
            )
    leg.update(count=len(pool), stale=stale, corrupt_pages=len(failed), truncated=truncated)
    return hits, leg, failed


def _pool(
    lib: Library,
    conn: sqlite3.Connection,
    terms: list[str],
    allowed: str,
    versions: dict[str, list[tuple[str, str]]],
    top_k: int,
    level: str,
    cap: int,
) -> tuple[list[dict[str, Any]], int, set[tuple[str, int]], bool]:
    batch = max(30, 4 * top_k)
    match = " OR ".join(f'"{t}"' for t in terms)
    winners: dict[str, native_text.NativeText | None] = {}
    final: dict[str, bool] = {}  # digest -> still the winner at its final check
    checked: dict[str, int] = {}  # digest -> its passages in the pool at its last positive check
    pool: list[dict[str, Any]] = []
    stale = 0
    failed: set[tuple[str, int]] = set()  # (digest, page) pages that failed their check
    offset = batches = 0
    exhausted = False
    conn.execute("BEGIN")  # one read snapshot of the side index for every batch
    try:
        while True:
            while _count(pool, level, cap) < top_k and batches < BATCHES and not exhausted:
                rows = conn.execute(
                    "SELECT p.digest, p.page, p.region, p.start, p.end, e.publication "
                    "FROM passages_fts JOIN passages p ON p.id = passages_fts.rowid "
                    "JOIN entries e ON e.digest = p.digest "
                    "WHERE passages_fts MATCH ? AND p.digest IN (SELECT value FROM json_each(?)) "
                    "ORDER BY passages_fts.rank, p.id LIMIT ? OFFSET ?",
                    (match, allowed, batch, offset),
                ).fetchall()
                batches += 1
                exhausted = len(rows) < batch
                have = _count(pool, level, cap)
                consumed = 0
                for digest, page, region, start, end, pub in rows:
                    if have >= top_k:  # full: later rows wait for a refill (same snapshot)
                        exhausted = False
                        break
                    consumed += 1
                    if final.get(digest) is False:
                        stale += 1
                        continue
                    if digest not in winners:
                        winners[digest] = native_text.winner(lib, digest)
                    win = winners[digest]
                    if win is None or native_text.publication(win) != pub:
                        stale += 1
                        continue
                    try:
                        if page > len(win.manifest["pages"]):
                            raise native_text.NativeCorrupt("page beyond the entry")
                        text = win.page_text(page)  # checked against its hash (once per page)
                    except native_text.NativeCorrupt:
                        failed.add((digest, page))
                        continue
                    if text is None or end > len(text):
                        failed.add((digest, page))
                        continue
                    pool.append(
                        {
                            "digest": digest,
                            "page": page,
                            "region": region,
                            "start": start,
                            "body": text[start:end],
                            "publication": pub,
                            "generation": win.generation,
                            "ocr": win.manifest["pages"][page - 1].get("ocr", False),
                            "versions": versions[digest],
                        }
                    )
                    have = _count(pool, level, cap)
                offset += consumed
            # final check of each digest with passages read since its last check (a refill reads
            # pages after an earlier positive check): still the entry the read path serves
            held: dict[str, int] = {}
            for p in pool:
                held[p["digest"]] = held.get(p["digest"], 0) + 1
            for digest, n in held.items():
                if checked.get(digest, 0) < n:
                    win = winners[digest]
                    final[digest] = win is not None and _publication_of(
                        lib, digest
                    ) == native_text.publication(win)
                    if final[digest]:
                        checked[digest] = n
            dropped = [p for p in pool if not final[p["digest"]]]
            if dropped:
                stale += len(dropped)
                pool = [p for p in pool if final[p["digest"]]]
            if _count(pool, level, cap) >= top_k or batches >= BATCHES or exhausted:
                break
    finally:
        conn.execute("COMMIT")
    truncated = not exhausted and batches >= BATCHES and _count(pool, level, cap) < top_k
    return pool, stale, failed, truncated


__all__ = [
    "Unavailable",
    "covers",
    "entry_state",
    "entry_states",
    "forget",
    "index_digest",
    "index_quietly",
    "matches",
    "passages",
    "path",
    "reconcile",
    "windows",
]
