"""The local search index: what retrieval needs beyond RAGFlow's chunk vectors.

A derived, disposable SQLite file (``<home>/search/index.sqlite3``) outside the registry. It is
built from the registry, RAGFlow's parsed chunks, the native text cache and the embedding service,
can be deleted and rebuilt (``research-library search-index sync``) and is not part of backups.

Rows are grouped by *source*, each with a stamp of what it was built from:

* ``paper`` (paper id): the title and abstract of every paper, as one lexical unit and one
  SPECTER3 document vector, so a paper is findable before, or without, any full text;
* ``chunk`` (RAGFlow document id): the parsed chunks of one indexed document, each with the
  heading in force where it starts (the heuristics of ``outline``);
* ``native`` (PDF digest): passages of the native text of an archived PDF that RAGFlow does not
  hold (not indexed yet, parse failed, or RAGFlow disabled).

Every unit is in one FTS5 table, so lexical ranks are comparable across kinds. A query names the
sources its registry snapshot allows, so a stale source is never served: the chunks of a document
that is no longer indexed are not eligible, and a native passage is served only while its
publication is still the one the read path serves.

A hit is a lead, not a read: searching records no observation, verifies nothing, launches no
extraction and changes no index state.
"""

from __future__ import annotations

import bisect
import contextlib
import hashlib
import json
import logging
import math
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from . import native_text
from . import outline as outlines
from .embedding.model import Role, paper_document
from .errors import DEGRADABLE
from .library import Library, LibraryError
from .ragflow import RagflowError
from .registry import NETWORK_FS, _refuse_if_moved, filesystem_type, set_journal_mode
from .text_index import _TOKENS, _terms

log = logging.getLogger(__name__)

SCHEMA = "1"
# the term rules (text_index._terms, unicode61 with '_' as a token character) and the native cut
SEGMENTER = "text_index-terms-v1;window-700-cut-350-overlap-1"
PAPER_FORMAT = "title-abstract-v1"  # the text a paper vector is made of
WINDOW = 700  # characters of a native passage, and of an excerpt, at most
MIN_CUT = 350  # a passage is cut at its last whitespace after this many characters
LEAD = 150  # characters an excerpt keeps before the first matched term
EMBED_BATCH = 32
EMBED_CHARS = 8000  # first cut of an over-long title + abstract; halved until the service accepts
STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "can",
        "could",
        "do",
        "does",
        "for",
        "from",
        "how",
        "in",
        "is",
        "it",
        "its",
        "of",
        "on",
        "or",
        "should",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "this",
        "those",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "why",
        "will",
        "with",
        "would",
    ]
)
BUSY_TIMEOUT_MS = 5000

# (index file, RAGFlow document) -> when its chunks could last not be indexed, in this process
_failed: dict[tuple[str, str], float] = {}


class Unavailable(Exception):
    """The index cannot be used (no FTS5, no file yet, another schema): search without it."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def path(lib: Library) -> Path:
    return lib.cfg.search_dir / "index.sqlite3"


def _stamp(*parts: str) -> str:
    return hashlib.blake2b("\0".join(parts).encode(), digest_size=16).hexdigest()


# -- connections -------------------------------------------------------------------------------
def _journal(lib: Library, where: Path) -> str:
    mode = str(lib.cfg.library.journal_mode or "auto")
    if mode.lower() == "auto":
        return "DELETE" if filesystem_type(where) in NETWORK_FS else "WAL"
    return mode.upper()


def _connect(lib: Library) -> sqlite3.Connection:
    conn = sqlite3.connect(path(lib), timeout=BUSY_TIMEOUT_MS / 1000, isolation_level=None)
    conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
    return conn


_CREATE = (
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    "CREATE TABLE sources (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL, "
    "stamp TEXT NOT NULL, units INTEGER NOT NULL, skipped_pages INTEGER NOT NULL, "
    "UNIQUE (kind, key))",
    "CREATE TABLE units (id INTEGER PRIMARY KEY, source INTEGER NOT NULL, chunk_id TEXT, "
    "page INTEGER, start INTEGER, end INTEGER, section TEXT, body TEXT)",
    "CREATE INDEX units_source ON units(source)",
    "CREATE INDEX units_chunk ON units(chunk_id)",
    "CREATE VIRTUAL TABLE units_fts USING fts5(title, section, body, "
    "tokenize=\"unicode61 tokenchars '_'\")",
    "CREATE VIRTUAL TABLE units_vocab USING fts5vocab(units_fts, 'row')",
    "CREATE TABLE vectors (paper_id TEXT PRIMARY KEY, stamp TEXT NOT NULL, "
    "fingerprint TEXT NOT NULL, vector BLOB NOT NULL)",
)
_TABLES = ("units_vocab", "units_fts", "units", "sources", "vectors", "meta")


def _schema_ok(conn: sqlite3.Connection) -> bool:
    """Whether every table of this schema exists and describes this schema and segmenter. A
    missing object is ``False`` (a writer recreates the schema); a damaged file, a lock or an I/O
    error raises (``sqlite3.Error``), so nothing is reset on such errors."""
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    if not {*_TABLES, "units_source", "units_chunk"}.issubset(have):
        return False
    meta = dict(conn.execute("SELECT key, value FROM meta").fetchall())
    return meta.get("schema") == SCHEMA and meta.get("segmenter") == SEGMENTER


@contextlib.contextmanager
def _writer(lib: Library) -> Iterator[sqlite3.Connection]:
    """A connection whose schema is current (created or rebuilt here, by a writer only). Raises
    ``Unavailable`` without FTS5."""
    with lib.registry.read() as registry:
        _refuse_if_moved(registry)
    from .storage import data_dir, data_file

    data_dir(path(lib).parent, lib.cfg.home)
    conn = _connect(lib)
    try:
        want = _journal(lib, path(lib).parent)
        set_journal_mode(conn, want)
        conn.execute("PRAGMA synchronous=NORMAL" if want == "WAL" else "PRAGMA synchronous=FULL")
        if not _schema_ok(conn):
            try:
                with _transaction(conn):
                    if not _schema_ok(conn):  # another writer may have built it meanwhile
                        for name in _TABLES:
                            conn.execute(f"DROP TABLE IF EXISTS {name}")
                        for stmt in _CREATE:
                            conn.execute(stmt)
                        # counts vector writes, from a random start: a recreated index never
                        # repeats a count that a cached matrix (``_matrix``) was read at
                        conn.executemany(
                            "INSERT INTO meta (key, value) VALUES (?, ?)",
                            [
                                ("schema", SCHEMA),
                                ("segmenter", SEGMENTER),
                                ("vectors_rev", str(secrets.randbits(48))),
                            ],
                        )
            except sqlite3.OperationalError as e:
                if "fts5" in str(e).lower():
                    raise Unavailable("no_fts5") from e
                raise
        data_file(path(lib), 0o600)
        yield conn
    finally:
        conn.close()


@contextlib.contextmanager
def _transaction(conn: sqlite3.Connection) -> Iterator[None]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()  # nothing to do after a full disk: SQLite rolled back itself
        raise
    conn.execute("COMMIT")


@contextlib.contextmanager
def _reader(lib: Library) -> Iterator[sqlite3.Connection]:
    """A connection for queries, reading one snapshot (row ids are reused after a delete). A
    reader never creates or resets the schema: a missing file or another schema is
    ``Unavailable`` until a writer (worker, extraction, sync) builds it."""
    if not path(lib).is_file():
        raise Unavailable("no_search_index")
    try:
        conn = _connect(lib)
    except sqlite3.Error as e:
        raise Unavailable("search_index_unreadable") from e
    try:
        conn.execute("BEGIN")  # closing the connection ends it
        if not _schema_ok(conn):
            raise Unavailable("search_index_schema")
        yield conn
    except sqlite3.Error as e:  # damage found while reading (the file is derived)
        raise Unavailable("search_index_unreadable") from e
    finally:
        conn.close()


# -- writing sources ---------------------------------------------------------------------------
def _remove(conn: sqlite3.Connection, kind: str, key: str) -> None:
    row = conn.execute("SELECT id FROM sources WHERE kind=? AND key=?", (kind, key)).fetchone()
    if row is None:
        return
    conn.execute(
        "DELETE FROM units_fts WHERE rowid IN (SELECT id FROM units WHERE source=?)", (row[0],)
    )
    conn.execute("DELETE FROM units WHERE source=?", (row[0],))
    conn.execute("DELETE FROM sources WHERE id=?", (row[0],))


def _replace(
    conn: sqlite3.Connection,
    kind: str,
    key: str,
    stamp: str,
    title: str,
    units: list[dict[str, Any]],
    *,
    skipped_pages: int = 0,
) -> None:
    """Make the source ``(kind, key)`` hold exactly ``units``. A unit's ``text`` is indexed; its
    ``body`` is stored only where no other store can give the text back (chunks)."""
    _remove(conn, kind, key)
    source = conn.execute(
        "INSERT INTO sources (kind, key, stamp, units, skipped_pages) VALUES (?, ?, ?, ?, ?)",
        (kind, key, stamp, len(units), skipped_pages),
    ).lastrowid
    title_terms = " ".join(_terms(title))
    for u in units:
        rowid = conn.execute(
            "INSERT INTO units (source, chunk_id, page, start, end, section, body) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                source,
                u.get("chunk_id"),
                u.get("page"),
                u.get("start"),
                u.get("end"),
                u.get("section"),
                u.get("body"),
            ),
        ).lastrowid
        conn.execute(
            "INSERT INTO units_fts (rowid, title, section, body) VALUES (?, ?, ?, ?)",
            (
                rowid,
                title_terms,
                " ".join(_terms(u.get("section") or "")),
                " ".join(_terms(u["text"])),
            ),
        )


def _stamps(conn: sqlite3.Connection, kind: str) -> dict[str, str]:
    return dict(conn.execute("SELECT key, stamp FROM sources WHERE kind=?", (kind,)).fetchall())


def _papers(lib: Library) -> dict[str, tuple[str, str]]:
    with lib.registry.read() as c:
        return {
            r[0]: ((r[1] or "").strip(), (r[2] or "").strip())
            for r in c.execute("SELECT paper_id, title, abstract FROM papers")
        }


def sync_papers(lib: Library) -> dict[str, int]:
    """One lexical unit per paper from its title and abstract (registry only)."""
    with _writer(lib) as conn:
        have = _stamps(conn, "paper")  # the index first: a source added meanwhile is no orphan
        papers = _papers(lib)
        changed = [p for p, v in papers.items() if have.get(p) != _stamp(*v)]
        gone = sorted(set(have) - set(papers))
        with _transaction(conn):
            for pid in changed:
                title, abstract = papers[pid]
                _replace(conn, "paper", pid, _stamp(title, abstract), title, [{"text": abstract}])
            for pid in gone:
                _remove(conn, "paper", pid)
                conn.execute("DELETE FROM vectors WHERE paper_id=?", (pid,))
            if gone:
                _bump_vectors(conn)
    return {"updated": len(changed), "removed": len(gone)}


def _bump_vectors(conn: sqlite3.Connection) -> None:
    conn.execute("UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key='vectors_rev'")


def _embed(
    lib: Library, texts: list[str], role: Role, cap: int = EMBED_CHARS
) -> tuple[list[list[float]], str]:
    """One vector per text, in order. Only a text the service refuses for its length is cut
    shorter, and only itself, so that a vector does not depend on what shared its batch."""
    try:
        return lib.encode([t[:cap] for t in texts], role)
    except LibraryError as e:
        if e.code != "embedding_input_too_long" or (len(texts) == 1 and cap < 500):
            raise
    if len(texts) == 1:
        return _embed(lib, texts, role, cap // 2)
    half = len(texts) // 2
    head, made_by = _embed(lib, texts[:half], role, cap)
    tail, again = _embed(lib, texts[half:], role, cap)
    if again != made_by:
        raise LibraryError("embedding_drift", "the embedding runtime changed between requests")
    return head + tail, made_by


def sync_vectors(lib: Library, limit: int | None = None) -> dict[str, int]:
    """A SPECTER3 document vector of every paper's title and abstract, in the runtime the
    service serves now (vectors of another runtime are made again)."""
    import numpy as np  # late, as in Library.encode

    fingerprint = str(lib.pinned_runtime().get("fingerprint_id"))
    with _writer(lib) as conn:
        papers = _papers(lib)
        have = {
            r[0]: (r[1], r[2])
            for r in conn.execute("SELECT paper_id, stamp, fingerprint FROM vectors")
        }
        need = [
            (pid, stamp, paper_document(*v))
            for pid, v in sorted(papers.items())
            if any(v) and have.get(pid) != ((stamp := _stamp(PAPER_FORMAT, *v)), fingerprint)
        ]
        todo = need if limit is None else need[:limit]
        for i in range(0, len(todo), EMBED_BATCH):
            batch = todo[i : i + EMBED_BATCH]
            vectors, made_by = _embed(lib, [t for _, _, t in batch], Role.DOCUMENT)
            if made_by != fingerprint:
                raise LibraryError("embedding_drift", "the embedding runtime changed during a sync")
            with _transaction(conn):
                conn.executemany(
                    "INSERT OR REPLACE INTO vectors (paper_id, stamp, fingerprint, vector) "
                    "VALUES (?, ?, ?, ?)",
                    [
                        (pid, stamp, made_by, np.asarray(v, dtype="<f4").tobytes())
                        for (pid, stamp, _), v in zip(batch, vectors, strict=True)
                    ],
                )
                _bump_vectors(conn)
    return {"updated": len(todo), "pending": len(need) - len(todo)}


def sections(texts: list[str]) -> list[str | None]:
    """Per chunk, the heading in force where it starts (one that opens in its first three lines
    counts), by the heuristics of ``outline`` over the chunks in reading order."""
    lines: list[str] = []
    starts: list[int] = []
    for text in texts:
        starts.append(len(lines) + 1)
        lines += [row.lstrip("# ") for row in text.split("\n")]
    heads = [
        (e["line"], e["headings"][-1])
        for e in outlines.lines("\n".join(lines), markdown=False).entries
        if e["headings"]
    ]
    at = [line for line, _ in heads]
    out: list[str | None] = []
    for start in starts:
        i = bisect.bisect_right(at, start + 2)
        out.append(heads[i - 1][1] if i else None)
    return out


def _indexed_documents(lib: Library, doc_id: str | None = None) -> list[dict[str, Any]]:
    with lib.registry.read() as c:
        rows = c.execute(
            "SELECT d.ragflow_doc_id, d.dataset_name, d.chunk_count, v.digest, p.title "
            "FROM index_documents d JOIN versions v ON v.version_id=d.version_id "
            "JOIN papers p ON p.paper_id=v.paper_id WHERE d.state='indexed' "
            "AND d.ragflow_doc_id IS NOT NULL AND (?1 IS NULL OR d.ragflow_doc_id=?1) ORDER BY d.id",
            (doc_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def _document_stamp(doc: dict[str, Any]) -> str:
    return f"{doc['chunk_count']}:{_stamp(doc['title'] or '')}"


def index_document(lib: Library, doc: dict[str, Any]) -> str:
    """The chunks of one indexed document (``ragflow_doc_id``, ``dataset_name``, ``chunk_count``,
    ``title``, ``digest``): ``indexed``, or ``incomplete`` when RAGFlow's listing is not provably
    whole. Its native passages are dropped once the chunks supersede them for every version of
    the bytes. Refuses a dataset that is not this library's."""
    from .retrieval import chunk_order, chunk_page, fetch_chunks

    lib.claim_dataset(doc["dataset_name"])  # never cache text of a dataset that is not ours
    chunks, complete = fetch_chunks(lib, doc)
    if not complete:
        return "incomplete"
    chunks = sorted(chunks, key=chunk_order)
    texts = [c.get("content") or "" for c in chunks]
    units = [
        {
            "chunk_id": c["id"],
            "page": chunk_page(c),
            "section": section,
            "body": text,
            "text": text,
        }
        for c, text, section in zip(chunks, texts, sections(texts), strict=True)
    ]
    with _writer(lib) as conn, _transaction(conn):
        _replace(
            conn,
            "chunk",
            doc["ragflow_doc_id"],
            _document_stamp(doc),
            doc["title"] or "",
            units,
        )
        if doc.get("digest") and doc["digest"] in _covered(lib, doc["digest"]):
            _remove(conn, "native", doc["digest"])
    return "indexed"


def sync_documents(lib: Library, limit: int | None = None) -> dict[str, Any]:
    """Chunk sources for exactly the documents the registry holds as indexed. ``limit`` bounds
    the attempts; documents that failed before are tried after the others. A dataset that is not
    this library's, or that RAGFlow does not have, takes no attempt and is named by ``error``."""
    with _writer(lib) as conn:
        have = _stamps(conn, "chunk")  # the index first: a source added meanwhile is no orphan
        docs = _indexed_documents(lib)
        gone = sorted(set(have) - {d["ragflow_doc_id"] for d in docs})
        with _transaction(conn):
            for key in gone:
                _remove(conn, "chunk", key)
    need = [d for d in docs if have.get(d["ragflow_doc_id"]) != _document_stamp(d)]
    here = str(path(lib))
    need.sort(key=lambda d: _failed.get((here, d["ragflow_doc_id"]), 0.0))
    done = failed = tried = 0
    refused: dict[str, str] = {}  # dataset -> why none of its documents are listed
    for doc in need:
        if limit is not None and tried >= limit:
            break
        name = doc["dataset_name"]
        if name not in refused:
            try:
                lib.claim_dataset(name)  # asks RAGFlow once per process and dataset
            except RagflowError as e:
                if e.retryable:
                    log.warning("chunks not indexed locally: %s", e)
                    break  # an outage
                log.error("dataset %s is not indexed locally: %s", name, e)
                refused[name] = "dataset_unavailable"
            except LibraryError as e:
                if e.code in DEGRADABLE:
                    log.warning("chunks not indexed locally: %s", e)
                    break
                log.error("dataset %s is not indexed locally: %s", name, e)
                refused[name] = e.code
        if name in refused:
            failed += 1
            continue
        tried += 1
        key = doc["ragflow_doc_id"]
        try:
            complete = index_document(lib, doc) == "indexed"
        except RagflowError as e:
            log.warning("chunks of %s not indexed locally: %s", key, e)
            _failed[here, key] = time.monotonic()
            failed += 1
            if e.retryable:
                break  # an outage: the rest would fail the same way
            continue
        if complete:
            _failed.pop((here, key), None)
            done += 1
        else:
            _failed[here, key] = time.monotonic()
            failed += 1
    report: dict[str, Any] = {"updated": done, "removed": len(gone), "failed": failed}
    report["pending"] = len(need) - done
    if refused:
        report["error"] = sorted(refused.values())[0]
    return report


def windows(text: str) -> Iterator[tuple[int, int]]:
    """``[start, end)`` windows of one page: at most ``WINDOW`` characters, cut at the last
    whitespace after ``MIN_CUT``; an unbroken run is cut hard and the next window starts one
    character earlier (no character bigram is lost at the cut). Always advances."""
    n, a = len(text), 0
    while a < n:
        while a < n and text[a].isspace():
            a += 1
        if a >= n:
            return
        if n - a <= WINDOW:
            yield a, n
            return
        b = a + WINDOW
        k = b
        while k > a + MIN_CUT and not text[k].isspace():
            k -= 1
        if k > a + MIN_CUT:
            yield a, k
            a = k + 1
        else:
            yield a, b
            a = b - 1


def passages(text: native_text.NativeText) -> tuple[list[dict[str, Any]], int]:
    """The units of a native text, and the number of pages that failed their hash check or
    could not be read (pages without text are legitimate gaps, not failures). Offsets are into
    the page's normalized text."""
    out: list[dict[str, Any]] = []
    skipped = 0
    for p in text.manifest["pages"]:
        if p["gap"] not in native_text.USABLE_GAPS or not p.get("file"):
            continue
        try:
            page = text.page_text(p["page"])
        except native_text.NativeCorrupt:
            skipped += 1
            continue
        for a, b in windows(page or ""):
            assert page is not None
            out.append({"page": p["page"], "start": a, "end": b, "text": page[a:b]})
    return out, skipped


def publication_of(lib: Library, digest: str) -> str | None:
    win = native_text.winner(lib, digest)
    return native_text.publication(win) if win is not None else None


def index_native(lib: Library, digest: str, title: str) -> str:
    """Make the native source of ``digest`` describe the entry the read path serves now (or
    remove it when nothing is served). A complete source for that publication is left alone; a
    partial one (pages that failed their check) is read again, and is ``current`` too while the
    same pages fail. The winner is taken and checked
    again inside the write lock, so a delayed writer cannot index a withdrawn entry."""
    with _writer(lib) as conn:
        for _ in range(2):
            conn.execute("BEGIN IMMEDIATE")
            try:
                win = native_text.winner(lib, digest)
                row = conn.execute(
                    "SELECT stamp, skipped_pages, id FROM sources WHERE kind='native' AND key=?",
                    (digest,),
                ).fetchone()
                if win is None:
                    _remove(conn, "native", digest)
                    conn.execute("COMMIT")
                    return "removed" if row else "none"
                pub = native_text.publication(win)
                stamp = f"{pub}\n{_stamp(title)}"
                if row is not None and row[0] == stamp and row[1] == 0:
                    conn.execute("COMMIT")
                    return "current"
                units, skipped = passages(win)
                if (
                    row is not None
                    and (row[0], row[1]) == (stamp, skipped)
                    and conn.execute(
                        "SELECT page, start, end FROM units WHERE source=? ORDER BY id", (row[2],)
                    ).fetchall()
                    == [(u["page"], u["start"], u["end"]) for u in units]
                ):
                    conn.execute("COMMIT")
                    return "current"  # nothing gained: no progress to follow up at once
                _replace(conn, "native", digest, stamp, title, units, skipped_pages=skipped)
                if publication_of(lib, digest) != pub:  # withdrawn or replaced meanwhile
                    conn.execute("ROLLBACK")
                    continue
                conn.execute("COMMIT")
                return "indexed"
            finally:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
    return "changed"


def _pdfs(lib: Library, digest: str | None = None) -> tuple[dict[str, str], set[str]]:
    """``{digest: title}`` of the archived PDFs (of one ``digest``), and those the primary
    RAGFlow dataset covers: every version holding the bytes is indexed there. The title is empty
    when the versions disagree, so that one paper's title never finds another's text."""
    one = "AND v.digest=? " if digest else ""
    sql = (
        "SELECT v.digest, p.title, EXISTS (SELECT 1 FROM index_documents d "  # noqa: S608
        "WHERE d.version_id=v.version_id AND d.state='indexed' AND d.dataset_name=?) "
        "FROM versions v JOIN papers p ON p.paper_id=v.paper_id "
        f"WHERE v.media_type='application/pdf' AND v.digest IS NOT NULL {one}ORDER BY v.rowid"
    )
    with lib.registry.read() as c:
        rows = c.execute(
            sql, (lib.cfg.ragflow.primary_dataset, *([digest] if digest else []))
        ).fetchall()
    titles: dict[str, str] = {}
    for found, title, _ in rows:
        if titles.setdefault(found, title or "") != (title or ""):
            titles[found] = ""
    return titles, set(titles) - {r[0] for r in rows if not r[2]}


def _covered(lib: Library, digest: str) -> set[str]:
    """``{digest}`` when RAGFlow holds the text of every version of these bytes, else nothing."""
    return _pdfs(lib, digest)[1] if lib.cfg.ragflow.enabled else set()


def sync_native(lib: Library, limit: int | None = None) -> dict[str, int]:
    """Native sources for exactly the archived PDFs with a version whose text RAGFlow does not
    hold. ``failed`` counts the entries this pass could not index, ``partial`` those the index
    holds with pages that failed their check."""
    with _writer(lib) as conn:
        # the index first: a source added meanwhile is no orphan
        have = {
            key: (stamp, skipped)
            for key, stamp, skipped in conn.execute(
                "SELECT key, stamp, skipped_pages FROM sources WHERE kind='native'"
            )
        }
        titles, indexed = _pdfs(lib)
        covered = indexed if lib.cfg.ragflow.enabled else set()
        want = {d: t for d, t in titles.items() if d not in covered}
        gone = sorted(set(have) - set(want))
        with _transaction(conn):
            for digest in gone:
                _remove(conn, "native", digest)
    done = failed = pending = 0
    current: dict[str, str] = {}
    for digest, title in want.items():
        if limit is not None and done >= limit:
            pending += 1
            continue
        try:
            if digest in have:  # nearly always complete: no write lock to find that out
                stamp = f"{publication_of(lib, digest)}\n{_stamp(title)}"
                if have[digest] == (stamp, 0):
                    current[digest] = stamp
                    continue
            if index_native(lib, digest, title) in ("indexed", "removed"):
                done += 1
        except Exception as e:  # noqa: BLE001 -- one unreadable entry must not stop the rest
            failed += 1
            log.warning("native text of %s not indexed: %s", digest[:12], e)
    with _writer(lib) as conn:
        rows = conn.execute("SELECT key, stamp, skipped_pages FROM sources WHERE kind='native'")
        held = {key: (stamp, skipped) for key, stamp, skipped in rows}
    partial = sum(skipped > 0 for _, skipped in held.values())
    # another process may have written to the index meanwhile
    pending += sum(held.get(digest, ("",))[0] != stamp for digest, stamp in current.items())
    report = {"updated": done, "removed": len(gone), "pending": pending}
    return {**report, "failed": failed, "partial": partial}


def add_native(lib: Library, digest: str) -> str:
    """``index_native`` for the extraction job, unless RAGFlow already holds the text of every
    version of these bytes. Never raises: search is optional, evidence is not."""
    try:
        titles, indexed = _pdfs(lib, digest)
        if digest not in titles or (lib.cfg.ragflow.enabled and digest in indexed):
            return "superseded"
        return index_native(lib, digest, titles[digest])
    except Exception as e:  # noqa: BLE001 -- logged and reported in the job result
        log.warning("native text of %s not indexed: %s", digest[:12], e)
        return "error"


def add_document(lib: Library, doc_id: str) -> str:
    """``index_document`` for the index job. Never raises: a sync makes up for a failure."""
    try:
        docs = _indexed_documents(lib, doc_id)
        return index_document(lib, docs[0]) if docs else "not_indexed"
    except Exception as e:  # noqa: BLE001 -- the job itself succeeded
        log.warning("chunks of %s not indexed locally: %s", doc_id, e)
        return "error"


def forget_native(lib: Library, digest: str, publications: list[str]) -> bool:
    """Drop the native source of ``digest`` if it describes one of the withdrawn
    ``publications``. Never raises: a stale source is not served anyway."""
    if not publications or not path(lib).is_file():
        return False
    try:
        with _writer(lib) as conn, _transaction(conn):
            row = conn.execute(
                "SELECT stamp FROM sources WHERE kind='native' AND key=?", (digest,)
            ).fetchone()
            hit = row is not None and row[0].partition("\n")[0] in publications
            if hit:
                _remove(conn, "native", digest)
            return hit
    except Exception as e:  # noqa: BLE001
        log.warning("native search cleanup of %s failed: %s", digest[:12], e)
        return False


def sync(
    lib: Library,
    *,
    limit: int | None = None,
    rebuild: bool = False,
    documents: bool = True,
    vectors: bool = True,
) -> dict[str, Any]:
    """Bring the index in line with the registry, the chunk listings, the native cache and the
    embedding service. ``limit`` bounds each kind's work (what is left is ``pending``);
    ``documents`` and ``vectors`` allow the RAGFlow and embedding calls, which a worker of the
    local lane must not make and which are skipped when RAGFlow is disabled."""
    remote = lib.cfg.ragflow.enabled
    report: dict[str, Any] = {}
    try:
        if rebuild:
            with _writer(lib) as conn, _transaction(conn):
                for name in ("units_fts", "units", "sources", "vectors"):
                    conn.execute(f"DELETE FROM {name}")  # noqa: S608 -- fixed table names
                _bump_vectors(conn)
        report["papers"] = sync_papers(lib)
        if remote and documents:  # before native: an indexed PDF needs no native passages
            report["documents"] = sync_documents(lib, limit)
        report["native"] = sync_native(lib, limit)
        if remote and vectors:
            try:
                report["vectors"] = sync_vectors(lib, limit)
            except LibraryError as e:
                if e.code not in DEGRADABLE:
                    raise  # a drifted or other model is not an outage
                report["vectors"] = {"error": e.code}
    except Unavailable as e:
        return {"status": "unavailable", "reason": e.reason}
    except sqlite3.OperationalError as e:  # a lock held too long, a full disk: try again later
        return {"status": "error", "error": f"{type(e).__name__}: {e}"[:200]}
    except sqlite3.DatabaseError as e:  # never reset in place beside live writers
        return {
            "status": "damaged",
            "error": f"{type(e).__name__}: {e}"[:200],
            "recovery": f"stop the workers, move {path(lib)} aside, then run "
            "`research-library search-index sync` (the index is derived data)",
        }
    return report


def pending(report: dict[str, Any]) -> bool:
    """Whether a bounded ``sync`` made progress and has more to do."""
    return any(
        isinstance(v, dict) and v.get("updated") and v.get("pending") for v in report.values()
    )


def failed(report: dict[str, Any]) -> bool:
    """Whether a ``sync`` could not bring everything in line."""
    return "status" in report or any(
        isinstance(v, dict) and (v.get("error") or v.get("failed") or v.get("partial"))
        for v in report.values()
    )


def status(lib: Library) -> dict[str, Any]:
    """How many rows the index holds against what the library holds now."""
    papers = _papers(lib)
    docs = _indexed_documents(lib) if lib.cfg.ragflow.enabled else []
    try:
        with _reader(lib) as conn:
            stamps = {kind: _stamps(conn, kind) for kind in ("paper", "chunk", "native")}
            vectors = conn.execute("SELECT COUNT(*) FROM vectors").fetchone()[0]
    except Unavailable as e:
        return {"status": "unavailable", "reason": e.reason}
    return {
        "status": "ok",
        "papers": len(papers),
        "papers_indexed": len(set(stamps["paper"]) & set(papers)),
        "paper_vectors": vectors,
        "documents": len(docs),
        "documents_indexed": sum(d["ragflow_doc_id"] in stamps["chunk"] for d in docs),
        "native_only_pdfs": len(stamps["native"]),
    }


def entry_states(lib: Library, versions: list[tuple[str, str]]) -> dict[str, dict[str, Any]]:
    """Whether the passages of these ``(version_id, digest)`` PDF versions are searchable now:
    ``complete``, ``partial`` (pages failed their check), ``empty`` (no text, e.g. a scan) or
    ``missing``; ``unavailable`` without a usable index. A version RAGFlow holds is searched as
    its own chunks, any other from the native text of its bytes. Call it outside any registry
    transaction."""
    if not versions:
        return {}
    docs: dict[str, str] = {}
    if lib.cfg.ragflow.enabled:
        with lib.registry.read() as c:
            docs = dict(
                c.execute(
                    "SELECT version_id, ragflow_doc_id FROM index_documents WHERE state='indexed' "
                    "AND dataset_name=? AND version_id IN (SELECT value FROM json_each(?))",
                    (lib.cfg.ragflow.primary_dataset, json.dumps([v for v, _ in versions])),
                ).fetchall()
            )
    try:
        with _reader(lib) as conn:
            chunks = dict(
                conn.execute("SELECT key, units FROM sources WHERE kind='chunk'").fetchall()
            )
            native = {
                r[0]: r[1:]
                for r in conn.execute(
                    "SELECT key, stamp, units, skipped_pages FROM sources WHERE kind='native'"
                )
            }
    except Unavailable as e:
        return {v: {"search": "unavailable", "reason": e.reason} for v, _ in versions}
    out: dict[str, dict[str, Any]] = {}
    for vid, digest in versions:
        row = native.get(digest)
        if vid in docs:
            held = chunks.get(docs[vid])
            out[vid] = {"search": "missing" if held is None else "complete", "passages": held or 0}
        elif row is None or row[0].partition("\n")[0] != publication_of(lib, digest):
            out[vid] = {"search": "missing", "passages": 0}
        else:
            state = "partial" if row[2] else "empty" if not row[1] else "complete"
            out[vid] = {"search": state, "passages": row[1], "skipped_pages": row[2]}
    return out


# -- querying ----------------------------------------------------------------------------------
def terms_of(query: str) -> list[str]:
    """The words a query is matched on: its terms without English function words, which BM25 over
    a disjunction would otherwise reward (all of them when nothing else is left)."""
    terms = list(dict.fromkeys(_terms(query)))
    return ([t for t in terms if t not in STOPWORDS] or terms)[:64]


def metadata_overlap(wanted: set[str], title: str, abstract: str) -> int:
    """Lexical fallback for unindexed registry metadata, favoring title matches."""
    return 2 * len(wanted.intersection(_terms(title))) + len(wanted.intersection(_terms(abstract)))


def paper_matches(
    lib: Library, terms: list[str], *, exact: bool, vectors: bool = False
) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Search paper units only. Return their stamps in the *same* index snapshot so
    a caller can check freshness against its registry snapshot before trusting misses.
    Phrase tokens include repetitions and stopwords; punctuation is never FTS syntax.
    """
    escaped = [t.replace('"', '""') for t in terms]
    match = '"' + (" " if exact else '" OR "').join(escaped) + '"'
    with _reader(lib) as conn:
        rows = conn.execute(
            "SELECT s.key FROM units_fts JOIN units u ON u.id=units_fts.rowid "
            "JOIN sources s ON s.id=u.source WHERE s.kind='paper' AND units_fts MATCH ? "
            "ORDER BY CASE WHEN ? THEN 0 ELSE bm25(units_fts,2,1,1) END,s.key",
            (match, exact),
        )
        hits = [pid for (pid,) in rows]
        stamps = _stamps(conn, "paper")
        embedded = dict(conn.execute("SELECT paper_id,stamp FROM vectors")) if vectors else {}
    return hits, stamps, embedded


# bm25() is only callable in the query that matches: materialise it before ranking
_RANKED = """
WITH hit AS MATERIALIZED (
  SELECT rowid AS id, bm25(units_fts, :title, :section, :body) AS score
  FROM units_fts WHERE units_fts MATCH :terms),
ranked AS (
  SELECT u.id, score, s.kind,
         row_number() OVER (PARTITION BY u.source ORDER BY score, u.id) AS n
  FROM {hits} JOIN sources s ON s.id=u.source
  WHERE u.source IN (SELECT value FROM json_each(:ids))),
picked AS (
  SELECT * FROM (SELECT id, score FROM ranked WHERE kind != 'native' AND n <= :per_source
                 ORDER BY score, id LIMIT :limit)
  UNION ALL SELECT id, score FROM ranked WHERE kind = 'native')
SELECT s.kind, s.key, s.stamp, u.chunk_id, u.page, u.start, u.end, u.section, u.body
FROM picked JOIN units u USING (id) JOIN sources s ON s.id=u.source ORDER BY score, picked.id"""
_ALL = "hit JOIN units u USING (id)"
# The ``depth`` best and every native one. CROSS JOIN: look up these few, never scan all units
_BEST = """(
  SELECT * FROM (SELECT id, score FROM hit ORDER BY score, id LIMIT :depth)
  UNION SELECT id, score FROM hit WHERE id IN
    (SELECT id FROM units WHERE source IN (SELECT value FROM json_each(:native)))
) CROSS JOIN units u USING (id)"""


@contextlib.contextmanager
def changes(lib: Library) -> Iterator[Callable[[], bool]]:
    """Tells whether the index may have changed since the block began: somebody wrote to it, its
    path names another file or none, or it could not be read."""

    def state(conn: sqlite3.Connection) -> tuple[int, int]:
        return path(lib).stat().st_ino, conn.execute("PRAGMA data_version").fetchone()[0]

    def changed() -> bool:
        try:
            return state(conn) != before
        except (OSError, sqlite3.Error):
            return True

    with contextlib.ExitStack() as opened:
        try:
            conn = opened.enter_context(_reader(lib))
            conn.execute("ROLLBACK")  # its snapshot would hide every change
            before = state(conn)
        except (Unavailable, OSError):
            yield lambda: True
            return
        yield changed


def lexical(
    lib: Library,
    terms: list[str],
    allowed: dict[str, set[str]],
    *,
    limit: int,
    per_source: int,
    weights: tuple[float, float, float],
) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]], dict[str, float]]:
    """The units of the ``allowed`` sources (``{kind: keys}``) by BM25 (title, section and body
    ``weights``), best first; ``{kind: {key: stamp}}`` of the allowed sources with units in the
    index; and a rarity weight per term. Raises ``Unavailable``.

    Paper and chunk units are the best ``limit``, at most ``per_source`` of one source so that a
    long document cannot use up the ranking. Every matching native unit is returned: it is only
    known to be servable once its page is read, so the caller applies both bounds to them."""
    with _reader(lib) as conn:
        held: dict[str, dict[str, str]] = {kind: {} for kind in allowed}
        ids, native = [], []
        total = in_scope = eligible = 0  # units; ``eligible``: that may count against ``limit``
        for rowid, kind, key, units, stamp in conn.execute(
            "SELECT id, kind, key, units, stamp FROM sources"
        ):
            total += units
            if key in allowed.get(kind, ()):
                ids.append(rowid)
                in_scope += units
                if kind == "native":
                    native.append(rowid)
                else:
                    eligible += min(units, per_source)
                if units:
                    held[kind][key] = stamp
        if not terms or not ids:
            return [], held, {}
        asked = {
            "terms": " OR ".join(f'"{t}"' for t in terms),
            "ids": json.dumps(ids),
            "native": json.dumps(native),
            "per_source": per_source,
            "limit": limit,
            "depth": 4 * limit,
            **dict(zip(("title", "section", "body"), weights, strict=True)),
        }
        # rank only the best hits when they can suffice: most are in scope, and enough may count
        best = 2 * in_scope > total and 0 < limit <= eligible
        rows = conn.execute(_RANKED.format(hits=_BEST if best else _ALL), asked).fetchall()
        if best and sum(r[0] != "native" for r in rows) < limit:
            rows = conn.execute(_RANKED.format(hits=_ALL), asked).fetchall()
        found = dict(
            conn.execute(
                "SELECT term, doc FROM units_vocab WHERE term IN (SELECT value FROM json_each(?))",
                (json.dumps(terms),),
            ).fetchall()
        )
    names = ("kind", "key", "stamp", "chunk_id", "page", "start", "end", "section", "body")
    rarity = {t: math.log(1 + total / (1 + found.get(t, 0))) for t in terms}
    return [dict(zip(names, r, strict=True)) for r in rows], held, rarity


def native_passage(
    lib: Library, row: dict[str, Any], winners: dict[str, native_text.NativeText | None]
) -> dict[str, Any] | None:
    """The text of a native unit, only while its publication is the one served and its page
    passes the hash check; else None (a stale or damaged unit is dropped, never served)."""
    digest = row["key"]
    if digest not in winners:
        winners[digest] = native_text.winner(lib, digest)
    win = winners[digest]
    if win is None or native_text.publication(win) != row["stamp"].partition("\n")[0]:
        return None
    try:
        if row["page"] > len(win.manifest["pages"]):
            return None
        page = win.page_text(row["page"])
    except native_text.NativeCorrupt:
        return None
    if page is None or row["end"] > len(page):
        return None
    ocr = win.manifest["pages"][row["page"] - 1].get("ocr", False)
    return {
        "text": page[row["start"] : row["end"]].strip(),
        "generation": win.generation,
        "publication": native_text.publication(win),
        **({"ocr": True} if ocr else {}),
    }


def searchable(lib: Library, held: dict[str, dict[str, str]]) -> bool:
    """Whether the index holds something in scope that would be served (``held`` as ``lexical``
    gives it). A native source counts only if its publication is the one served and one of its
    passages can be read now."""
    if held.get("chunk") or held.get("paper"):
        return True
    winners: dict[str, native_text.NativeText | None] = {}
    for digest, stamp in held.get("native", {}).items():
        if stamp.partition("\n")[0] != publication_of(lib, digest):
            continue
        units: list[Any] = []
        with contextlib.suppress(Unavailable), _reader(lib) as conn:
            units = conn.execute(
                "SELECT u.page, u.start, u.end FROM units u JOIN sources s ON s.id=u.source "
                "WHERE s.kind='native' AND s.key=? ORDER BY u.id",
                (digest,),
            ).fetchall()
        unreadable: set[int] = set()
        for page, start, end in units:
            if page in unreadable:
                continue
            row = {"key": digest, "stamp": stamp, "page": page, "start": start, "end": end}
            if native_passage(lib, row, winners) is not None:
                return True
            unreadable.add(page)
    return False


def chunk_sections(lib: Library, chunk_ids: list[str]) -> dict[str, str]:
    """The section labels of these chunks, as far as the index holds them."""
    try:
        with _reader(lib) as conn:
            return dict(
                conn.execute(
                    "SELECT chunk_id, section FROM units WHERE section IS NOT NULL AND chunk_id "
                    "IN (SELECT value FROM json_each(?))",
                    (json.dumps(chunk_ids),),
                ).fetchall()
            )
    except Unavailable:
        return {}


_matrices: dict[tuple[str, str], tuple[str, list[str], Any]] = {}
_matrix_lock = threading.Lock()


def _matrix(lib: Library, fingerprint: str) -> tuple[list[str], Any]:
    """``(paper ids, one unit vector per row)`` of a runtime, reread only after a write."""
    import numpy as np  # late, as in Library.encode

    with _reader(lib) as conn, _matrix_lock:
        rev = conn.execute("SELECT value FROM meta WHERE key='vectors_rev'").fetchone()[0]
        key = (str(path(lib)), fingerprint)
        cached = _matrices.get(key)
        if cached is None or cached[0] != str(rev):
            ids, data = [], bytearray()
            for pid, vector in conn.execute(
                "SELECT paper_id, vector FROM vectors WHERE fingerprint=? ORDER BY paper_id",
                (fingerprint,),
            ):
                ids.append(pid)
                data += vector
            flat = np.frombuffer(data, dtype="<f4")
            matrix = flat.reshape(len(ids), flat.size // len(ids) if ids else 0)
            cached = _matrices[key] = (str(rev), ids, matrix)
    return cached[1], cached[2]


def nearest(
    lib: Library,
    vector: Any,
    fingerprint: str,
    *,
    allowed: set[str] | None,
    limit: int,
) -> tuple[list[tuple[str, float]], int]:
    """The papers (of ``allowed``; None: all) whose title-and-abstract vector is closest to
    ``vector``, and how many of them have no vector of this runtime. Raises ``Unavailable``."""
    import numpy as np  # late, as in Library.encode

    ids, matrix = _matrix(lib, fingerprint)
    if allowed is None:
        with lib.registry.read() as c:
            wanted = c.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    else:
        wanted = len(allowed)
    keep = [i for i, pid in enumerate(ids) if allowed is None or pid in allowed]
    missing = max(0, wanted - len(keep))
    if not keep:
        return [], missing
    scores = (matrix @ np.asarray(vector, dtype="<f4"))[keep]
    order = np.argsort(-scores, kind="stable")[:limit]
    return [(ids[keep[i]], float(scores[i])) for i in order], missing


def vector_of(lib: Library, paper_id: str) -> tuple[Any, str] | None:
    """``(vector, fingerprint)`` of a paper's title and abstract. Raises ``Unavailable``."""
    import numpy as np  # late, as in Library.encode

    with _reader(lib) as conn:
        row = conn.execute(
            "SELECT vector, fingerprint FROM vectors WHERE paper_id=?", (paper_id,)
        ).fetchone()
    return None if row is None else (np.frombuffer(row[0], dtype="<f4"), str(row[1]))


def excerpt(text: str, rarity: dict[str, float], limit: int = WINDOW) -> str:
    """At most ``limit`` characters of ``text``: the stretch holding the most (and rarest) of
    the query's terms, else its head."""
    text = text.strip()
    if len(text) <= limit:
        return text
    spans: list[tuple[int, str]] = []
    for m in _TOKENS.finditer(text):
        spans += [(m.start(), t) for t in _terms(m.group()) if t in rarity]
    best, start, held, j = 0.0, 0, dict[str, int](), 0
    score = 0.0
    for pos, term in spans:  # windows that open a little before one of the matches
        while j < len(spans) and spans[j][0] < pos + limit - LEAD:
            t = spans[j][1]
            if not held.get(t):
                score += rarity[t]
            held[t] = held.get(t, 0) + 1
            j += 1
        if score > best + 1e-9:
            best, start = score, max(0, pos - LEAD)
        held[term] -= 1
        if not held[term]:
            score -= rarity[term]
    if start:
        cut = text.find(" ", start, start + LEAD // 2)
        start = cut + 1 if cut >= 0 else start
    start = max(0, min(start, len(text) - limit))
    end = start + limit
    if end < len(text):
        cut = text.rfind(" ", start + limit // 2, end)
        end = cut if cut > 0 else end
    head = "… " if start else ""
    tail = " …" if end < len(text) else ""
    return head + text[start:end].strip() + tail
