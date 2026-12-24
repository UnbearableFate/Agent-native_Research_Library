"""Local full-text index of immutable UTF-8 snapshots. Line and character offsets are
relative to the archived text decoded with universal newlines; every hit can be reopened."""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterator
from typing import Any

from .errors import LibraryError
from .library import Library
from .registry import WITHDRAWN_PAPERS
from .schemas import utcnow

TEXT_TYPES = frozenset({"text/markdown", "text/plain"})
SOURCE_KINDS = frozenset({"paper", "blog", "repo_doc", "web_doc"})
_CJK = r"\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff"
_TOKENS = re.compile(rf"[{_CJK}]+|(?:(?![{_CJK}])\w)+")
_CJK_RUN = re.compile(rf"^[{_CJK}]+$")


def _terms(text: str) -> Iterator[str]:
    for token in _TOKENS.findall(text.casefold()):
        if _CJK_RUN.fullmatch(token) and len(token) > 1:
            # Adjacent pairs also match inside a longer sentence without a word segmenter.
            yield from (token[i : i + 2] for i in range(len(token) - 1))
        else:
            yield token


def _has_fts(conn: sqlite3.Connection) -> bool:
    return (
        conn.execute("SELECT 1 FROM sqlite_master WHERE name='text_passages_fts'").fetchone()
        is not None
    )


def missing_versions(lib: Library) -> list[sqlite3.Row]:
    with lib.registry.read() as conn:
        missing = "NOT EXISTS (SELECT 1 FROM text_passages t WHERE t.version_id=v.version_id)"
        if _has_fts(conn):
            missing += (
                " OR EXISTS (SELECT 1 FROM text_passages t WHERE t.version_id=v.version_id "
                "AND NOT EXISTS (SELECT 1 FROM text_passages_fts WHERE rowid=t.id))"
            )
        return conn.execute(
            "SELECT v.version_id,v.digest FROM versions v WHERE v.media_type IN ('text/plain','text/markdown') "  # noqa: S608 -- fixed predicates
            f"AND v.digest IS NOT NULL AND ({missing}) ORDER BY v.created_at,v.rowid"
        ).fetchall()


def body(lib: Library, version: dict[str, Any]) -> str:
    path = lib.archive.artifact_path(version["digest"], version["media_type"])
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise LibraryError(
            "archive_unavailable", f"cannot read snapshot {version['version_id']}"
        ) from exc


def index_version(lib: Library, version_id: str, *, if_needed: bool = False) -> None:
    version = lib.registry.get_version(version_id)
    if not version or not version["digest"] or version["media_type"] not in TEXT_TYPES:
        raise LibraryError("invalid_version", "text index requires an archived UTF-8 snapshot")
    if if_needed and version["state"] == "indexed":
        return
    source = body(lib, version)
    with lib.registry.write() as conn:
        if (
            if_needed
            and conn.execute(
                "SELECT state FROM versions WHERE version_id=?", (version_id,)
            ).fetchone()[0]
            == "indexed"
        ):
            return
        use_fts = _has_fts(conn)
        if use_fts:
            conn.execute(
                "DELETE FROM text_passages_fts WHERE rowid IN "
                "(SELECT id FROM text_passages WHERE version_id=?)",
                (version_id,),
            )
        conn.execute("DELETE FROM text_passages WHERE version_id=?", (version_id,))
        offset = 0
        # An empty passage records successful indexing for whitespace-only snapshots.
        lines = source.split("\n") if source.strip() else [""]
        for line_num, line in enumerate(lines, 1):
            for start in range(0, max(1, len(line)), 700):
                content = line[start : start + 700]
                if len(lines) != 1 and not content.strip():
                    continue
                row = conn.execute(
                    "INSERT INTO text_passages(version_id,line_number,char_offset,body) VALUES (?,?,?,?)",
                    (version_id, line_num, offset + start, content),
                )
                if use_fts:
                    conn.execute(
                        "INSERT INTO text_passages_fts(rowid,tokens) VALUES(?,?)",
                        (row.lastrowid, " ".join(_terms(content))),
                    )
            offset += len(line) + 1
        conn.execute(
            "UPDATE versions SET state='indexed', updated_at=? WHERE version_id=?",
            (utcnow(), version_id),
        )


def in_scope(conn: sqlite3.Connection, filters: dict[str, Any]) -> bool:
    """Whether a snapshot passage with text passes these search filters (a local corpus in
    scope). The empty passage that marks a whitespace-only snapshot as indexed is no corpus."""
    sql = (
        "SELECT 1 FROM text_passages t JOIN versions v ON v.version_id=t.version_id "  # noqa: S608
        "JOIN papers p ON p.paper_id=v.paper_id WHERE t.body <> '' "
        f"AND p.paper_id NOT IN ({WITHDRAWN_PAPERS}) "  # constant
    )
    args: list[Any] = []
    if filters.get("project"):
        sql += (
            "AND EXISTS (SELECT 1 FROM observations o WHERE o.paper_id=p.paper_id AND o.project=?) "
        )
        args.append(filters["project"])
    if filters.get("paper_ids"):
        pids = filters["paper_ids"]
        sql += f"AND p.paper_id IN ({','.join('?' for _ in pids)}) "
        args.extend(pids)
    if filters.get("source_kind"):
        sql += "AND p.source_kind=? "
        args.append(filters["source_kind"])
    return conn.execute(sql + "LIMIT 1", args).fetchone() is not None


def matches(
    lib: Library, query: str, filters: dict[str, Any], limit: int
) -> tuple[list[dict[str, Any]], str]:
    terms = list(dict.fromkeys(_terms(query)))[:64]
    with lib.registry.read() as conn:
        use_fts = _has_fts(conn)
        method = "fts5" if use_fts else "literal"
        if not terms:
            return [], method
        sql = (
            "SELECT t.*,v.paper_id,v.media_type,v.source_url,v.version_label,p.source_kind "
            "FROM text_passages t JOIN versions v ON v.version_id=t.version_id "
            "JOIN papers p ON p.paper_id=v.paper_id "
        )
        args: list[Any] = []
        if use_fts:
            sql += "JOIN text_passages_fts ON text_passages_fts.rowid=t.id WHERE text_passages_fts MATCH ? "
            args.append(" OR ".join(f'"{term}"' for term in terms))
        else:
            sql += "WHERE (" + " OR ".join("instr(lower(t.body),?)" for _ in terms) + ") "
            args.extend(terms)
        sql += f"AND p.paper_id NOT IN ({WITHDRAWN_PAPERS}) "
        if filters.get("project"):
            sql += "AND EXISTS (SELECT 1 FROM observations o WHERE o.paper_id=p.paper_id AND o.project=?) "
            args.append(filters["project"])
        if filters.get("paper_ids"):
            pids = filters["paper_ids"]
            sql += f"AND p.paper_id IN ({','.join('?' for _ in pids)}) "
            args.extend(pids)
        if filters.get("source_kind"):
            sql += "AND p.source_kind=? "
            args.append(filters["source_kind"])
        sql += ("ORDER BY rank,t.id " if use_fts else "ORDER BY t.id ") + "LIMIT ?"
        rows = conn.execute(sql, [*args, limit]).fetchall()
    hits = []
    for rank, r in enumerate(rows, 1):
        hits.append(
            {
                "chunk_id": f"text:{r['version_id']}:{r['char_offset']}",
                "paper_id": r["paper_id"],
                "version_id": r["version_id"],
                "version_label": r["version_label"],
                "text": r["body"],
                "source_kind": r["source_kind"],
                "media_type": r["media_type"],
                "source_url": r["source_url"],
                "locator": f"L{r['line_number']}",
                "line_start": r["line_number"],
                "line_end": r["line_number"],
                "offset": r["char_offset"],
                "page": None,
                "section": None,
                "dataset": None,
                "model": None,
                "legs": {"text": {"rank": rank, "method": method}},
            }
        )
    return hits, method


def read_snapshot(
    lib: Library,
    version: dict[str, Any],
    start: int | None,
    end: int | None,
    offset: int,
    limit: int,
) -> dict[str, Any]:
    source = body(lib, version)
    lines = source.split("\n")
    left = 0
    right = len(source)
    if start is not None or end is not None:
        first = 1 if start is None else start
        last = max(len(lines), first) if end is None else end
        if first < 1 or last < first:
            raise LibraryError("invalid_argument", "line ranges are one-based and inclusive")
        left = min(len(source), sum(len(line) + 1 for line in lines[: first - 1]))
        right = min(len(source), left + sum(len(line) + 1 for line in lines[first - 1 : last]))
    pos = min(left + offset, right)
    stop = min(pos + limit, right)
    window = source[pos:stop]
    first_line = source.count("\n", 0, pos) + 1
    last_line = first_line + window.removesuffix("\n").count("\n")
    return {
        "paper_id": version["paper_id"],
        "version_id": version["version_id"],
        "source_url": version["source_url"],
        "version_label": version["version_label"],
        "media_type": version["media_type"],
        "text": window,
        "local_path": str(lib.archive.artifact_path(version["digest"], version["media_type"])),
        "index_state": version["state"],
        "read_scope": "full_text" if pos == 0 and stop == len(source) else "sections",
        "coverage": {
            "chars_returned": len(window),
            "chars_available": right - left,
            "offset": offset,
            "truncated": pos > left or stop < right,
            "snapshot_offset": pos,
        },
        "locator": f"L{first_line}-L{last_line}" if window else None,
        "line_start": first_line if window else None,
        "line_end": last_line if window else None,
    }
