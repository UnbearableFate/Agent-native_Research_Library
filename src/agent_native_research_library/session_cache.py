"""Trusted host only: never expose this object or its storage to a Scout.

Objects are immutable SQLite blobs so publication, generation fences, accounting
and orphan recovery share one commit. No provider work runs inside a transaction.
"""

import hashlib
import json
import os
import sqlite3
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal
from uuid import uuid4

from pydantic import Field

from . import search_receipts
from . import survey_intake as intake
from .autonomy import Strict, authorize, digest, require
from .errors import LibraryError
from .identifiers import parse_identifier
from .library import Library

if TYPE_CHECKING:
    from .foreground import Host
    from .prefill import Reserve
Row = dict[str, Any]


class Query(Strict):
    provider: str
    endpoint: str
    query: str
    filters: dict
    window: tuple[str, str]
    cutoff: str
    sort: str
    cursor: str
    options: dict
    fresh_seconds: int = Field(gt=0, le=86400)


class Document(Strict):
    arxiv: str


class Extraction(Strict):
    source_digest: str = Field(pattern="^[a-f0-9]{64}$")
    extractor: str = Field(min_length=1)
    options: dict
    coordinates: Literal["physical", "parser"]


class Page(Strict):
    count: int = Field(ge=0)
    hits: list[dict]


def checksum(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=32).hexdigest()


def edition(lib: Library, request: Document) -> tuple[str, str | None]:
    a = parse_identifier(request.arxiv)
    require(a.version and a.namespace.value == "arxiv", "unresolved_edition")
    pid = lib.registry.resolve_paper("arxiv", a.value)
    versions = [
        v
        for v in ((lib.registry.get_paper(pid) or {}).get("versions", []) if pid else [])
        if v["source"] == "arxiv" and v["version_label"] == a.version and v.get("digest")
    ]
    require(
        len(versions) <= 1 and all(v["integrity"] == "ok" for v in versions), "edition_conflict"
    )
    assert a.version
    return "arxiv:" + a.value + a.version, versions[0]["version_id"] if versions else None


class Coordinator:
    """One trusted coordinator, possibly multiple local processes. No ambient caller roles."""

    def __init__(
        self,
        lib: Library,
        project: str,
        run: str,
        access: str,
        *,
        public_reuse_allowed: bool,
        retention: int = 86400,
    ) -> None:
        require(
            public_reuse_allowed and project and run and access and 0 < retention <= 7 * 86400,
            "cache_disabled",
        )
        self.lib, self.project = lib, project
        self.library = lib.registry.library_id()
        self.policy = authorize(lib, self.library, project, "cache")
        self.sid = digest([self.library, project, run, access])
        self.root = lib.cfg.home / "session-cache"
        self.root.mkdir(mode=0o700, exist_ok=True)
        info = self.root.lstat()
        require(
            not self.root.is_symlink() and info.st_uid == os.getuid() and not info.st_mode & 0o077,
            "unsafe_cache",
        )
        with self.tx(initial=True) as c:
            c.execute(
                "CREATE TABLE IF NOT EXISTS sessions(s PRIMARY KEY,expires,closed,policy,retention)"
            )
            c.execute(
                "CREATE TABLE IF NOT EXISTS work(s,k,kind,request,owner,g INTEGER,state,attempt UNIQUE,at REAL,reserved INTEGER,h,detail,PRIMARY KEY(s,k,g))"
            )
            c.execute("CREATE TABLE IF NOT EXISTS objects(s,h,data BLOB,PRIMARY KEY(s,h))")
            c.execute("CREATE TABLE IF NOT EXISTS consumers(s,k,g,actor,PRIMARY KEY(s,k,g,actor))")
            c.execute(
                "CREATE TABLE IF NOT EXISTS intents(s,k,g,submission,manifest,status,PRIMARY KEY(s,k,g))"
            )
            self.clean(c)
            c.execute(
                "INSERT OR IGNORE INTO sessions VALUES(?,?,0,?,?)",
                (self.sid, time.time() + retention, self.policy, retention),
            )
            require(
                c.execute(
                    "SELECT 1 FROM sessions WHERE s=? AND policy=? AND retention=?",
                    (self.sid, self.policy, retention),
                ).fetchone(),
                "session_policy_changed",
            )

    @contextmanager
    def tx(self, initial: bool = False, recovery: bool = False) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.root / "local.sqlite", timeout=15)
        c.row_factory = sqlite3.Row
        try:
            c.execute("PRAGMA secure_delete=ON")
            c.execute("BEGIN IMMEDIATE")
            require(
                authorize(self.lib, self.library, self.project, "cache") == self.policy,
                "policy_changed",
            )
            if not initial:
                require(
                    c.execute(
                        "SELECT 1 FROM sessions WHERE s=? AND policy=?", (self.sid, self.policy)
                    ).fetchone(),
                    "session_closed",
                )
            if not initial and not recovery:
                require(
                    c.execute(
                        "SELECT 1 FROM sessions WHERE s=? AND expires>? AND closed=0",
                        (self.sid, time.time()),
                    ).fetchone(),
                    "session_closed",
                )
            yield c
            c.commit()
        finally:
            c.close()

    def clean(self, c: sqlite3.Connection) -> None:
        for (s,) in c.execute(
            "SELECT s FROM sessions WHERE expires<=? AND NOT EXISTS (SELECT 1 FROM work WHERE s=sessions.s AND state IN ('GRANTED','UNCERTAIN')) AND NOT EXISTS (SELECT 1 FROM intents WHERE s=sessions.s AND status='pending') LIMIT 16",
            (time.time(),),
        ).fetchall():
            for table in ["consumers", "intents", "objects", "work", "sessions"]:
                c.execute(f"DELETE FROM {table} WHERE s=?", (s,))  # noqa: S608

    def close(self) -> None:
        with self.tx() as c:
            require(
                not c.execute(
                    "SELECT 1 FROM work WHERE s=? AND state IN ('GRANTED','UNCERTAIN') UNION ALL SELECT 1 FROM intents WHERE s=? AND status='pending'",
                    (self.sid, self.sid),
                ).fetchone(),
                "unsettled",
            )
            c.execute("UPDATE sessions SET closed=1,expires=0 WHERE s=?", (self.sid,))
            self.clean(c)

    def batch(self, assignments: list[Row]) -> list[Row]:
        require(0 < len(assignments) <= 100, "invalid_batch")
        out = []
        for args in assignments:
            try:
                out.append(self.claim(**args))
            except (ValueError, LibraryError) as e:
                out.append(dict(error=getattr(e, "code", "invalid_request")))
        return out

    def claim(
        self,
        actor: str,
        request: Query | Document | Extraction,
        limit: int,
        *,
        attempt_scope: str = "shared",
    ) -> Row:
        require(
            type(request) in (Query, Document, Extraction)
            and 0 < len(actor) <= 128
            and 0 < limit <= 32 << 20,
            "invalid_assignment",
        )
        kind = type(request).__name__
        data = request.model_dump(mode="json")
        with self.tx() as c:
            now = time.time()
            if isinstance(request, Document):
                name, vid = edition(self.lib, request)
                data = {"arxiv": name}
                if vid:
                    return dict(state="HELD", version_id=vid)
            raw = json.dumps(data, sort_keys=True)
            require(len(raw) <= 16384, "request_size")
            k = digest([kind, data, attempt_scope])
            s = self.sid
            r = c.execute(
                "SELECT * FROM work WHERE s=? AND k=? ORDER BY g DESC LIMIT 1", (s, k)
            ).fetchone()
            g = r["g"] if r else 0
            state = r["state"] if r else "NEW"
            if state == "READY":
                if isinstance(request, Query) and now >= r["at"] + request.fresh_seconds:
                    state = "NEW"
                elif not self.object(c, r["h"]):
                    state = "CORRUPT"
            if state in ("NEW", "RETRY"):
                total, used, n, count = c.execute(
                    "SELECT coalesce(sum(reserved),0),coalesce(sum(CASE WHEN s=? THEN reserved ELSE 0 END),0),sum(s=?),count(*) FROM work",
                    (s, s),
                ).fetchone()
                require(
                    total + limit <= 512 << 20
                    and used + limit <= 128 << 20
                    and (n or 0) < 2048
                    and count < 8192,
                    "cache_full",
                )
                g += 1
                attempt = uuid4().hex
                state = "GRANTED"
                c.execute(
                    "INSERT INTO work VALUES(?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
                    (s, k, kind, raw, actor, g, state, attempt, now, limit),
                )
            else:
                attempt = r["attempt"]
                if state in ("GRANTED", "UNCERTAIN"):
                    state = "IN_PROGRESS"
            require(
                c.execute(
                    "SELECT count(*) FROM consumers WHERE s=? AND k=? AND g=?", (s, k, g)
                ).fetchone()[0]
                < 128,
                "consumer_limit",
            )
            c.execute("INSERT OR IGNORE INTO consumers VALUES(?,?,?,?)", (s, k, g, actor))
            return dict(state=state, key=k, generation=g, attempt=attempt)

    def object(self, c: sqlite3.Connection, h: str) -> bytes | None:
        row = c.execute("SELECT data FROM objects WHERE s=? AND h=?", (self.sid, h)).fetchone()
        return row[0] if row and checksum(row[0]) == h else None

    def current(self, c: sqlite3.Connection, attempt: str) -> sqlite3.Row:
        r = c.execute("SELECT * FROM work WHERE s=? AND attempt=?", (self.sid, attempt)).fetchone()
        require(
            r
            and not c.execute(
                "SELECT 1 FROM work WHERE s=? AND k=? AND g>?", (self.sid, r["k"], r["g"])
            ).fetchone(),
            "stale_generation",
        )
        return r

    def recover(self, attempt: str, *, exit_and_accounting_verified: bool = False) -> None:
        with self.tx(recovery=True) as c:
            r = self.current(c, attempt)
            require(r["state"] not in ("READY", "RETRY"), "already_resolved")
            c.execute(
                "UPDATE work SET state=? WHERE attempt=?",
                ("RETRY" if exit_and_accounting_verified else "UNCERTAIN", attempt),
            )

    def publish(
        self,
        actor: str,
        attempt: str,
        data: bytes,
        expected: str,
        *,
        status: str = "READY",
        detail: str = "",
    ) -> str:
        h = checksum(data)
        require(
            h == expected
            and status in ("READY", "failed", "not_run", "partial")
            and len(detail) <= 1024,
            "invalid_result",
        )
        with self.tx() as c:
            r = self.current(c, attempt)
            require(actor == r["owner"] and len(data) <= r["reserved"], "owner_or_size")
            if r["state"] != "GRANTED":
                require(
                    (r["state"], r["h"], r["detail"]) == (status, h, detail), "publication_conflict"
                )
                return h
            if status == "READY":
                require(data, "empty_object")
                if r["kind"] == "Query":
                    page = Page.model_validate_json(data)
                    require(page.count >= len(page.hits), "invalid_count")
                elif r["kind"] == "Document":
                    require(data.startswith(b"%PDF-"), "not_pdf")
                else:
                    data.decode("utf8")
            else:
                require(detail, "missing_reason")
            c.execute("INSERT OR IGNORE INTO objects VALUES(?,?,?)", (self.sid, h, data))
            c.execute(
                "UPDATE work SET state=?,h=?,at=?,detail=? WHERE attempt=?",
                (status, h, time.time(), detail, attempt),
            )
            return h

    def read(self, actor: str, attempt: str, offset: int = 0, limit: int = 20) -> bytes | Row:
        require(offset >= 0 and 0 < limit <= 100, "invalid_page")
        with self.tx() as c:
            r = self.current(c, attempt)
            require(
                r["state"] == "READY"
                and c.execute(
                    "SELECT 1 FROM consumers WHERE s=? AND k=? AND g=? AND actor=?",
                    (self.sid, r["k"], r["g"], actor),
                ).fetchone(),
                "not_assigned",
            )
            data = self.object(c, r["h"])
            if not data:
                raise LibraryError("corrupt_object", "corrupt object")
            if r["kind"] == "Query":
                require(
                    time.time() < r["at"] + json.loads(r["request"])["fresh_seconds"], "stale_query"
                )
                p = Page.model_validate_json(data)
                return dict(
                    attempt=attempt,
                    count=p.count,
                    hits=p.hits[offset : offset + limit],
                    next_offset=offset + limit if offset + limit < len(p.hits) else None,
                )
            return data

    def prefill_query(
        self,
        actor: str,
        request: Query,
        limit: int,
        *,
        host: "Host",
        run: str,
        reservation: "Reserve",
    ) -> Row:
        """Reserve only the winning attempt. Never dispatch or refund here."""
        from . import foreground, prefill

        require(
            type(request) is Query
            and reservation.actor == actor
            and reservation.route
            and reservation.provider == request.provider,
            "invalid_route",
        )
        result = self.claim(actor, request, limit)
        if result["state"] != "GRANTED":
            return result
        grant = reservation.model_copy(update={"id": result["attempt"]})
        # A timeout here leaves an ambiguous claim. Inspect the ledger by attempt ID.
        reply = prefill.apply(
            self.lib,
            foreground.root_for(self.lib),
            run,
            grant.model_dump_json().encode(),
            foreground_host=host,
            cache_binding=(self.project, request.query, request.cutoff),
        )
        require(reply.get("reserved") == result["attempt"], "no_grant")
        return dict(result, state="RESERVED")

    def flush(self, events: list[tuple[str, Row]]) -> Row:
        """Bind actual attempts to their original routes, never to consumers."""
        require(0 < len(events) <= 100, "invalid_batch")
        receipts = []
        with self.tx() as c:
            for attempt, context in events:
                try:
                    r = self.current(c, attempt)
                    require(
                        r["kind"] == "Query"
                        and r["state"] in ("READY", "failed", "not_run", "partial"),
                        "not_finished",
                    )
                    q = json.loads(r["request"])
                    ok = r["state"] == "READY"
                    page = Page.model_validate_json(self.object(c, r["h"]) or b"") if ok else None
                    receipt = dict(
                        context,
                        receipt_id="sc-" + attempt,
                        source=q["provider"],
                        query=q["query"],
                        cutoff_date=q["cutoff"],
                        status="ok" if ok else "not_run" if r["state"] == "not_run" else "failed",
                        count=page.count if page else None,
                        detail=r["detail"][:1000],
                        hits=[h["url"] for h in page.hits if h.get("url")][:50] if page else [],
                    )
                    receipts.append(receipt)
                except (ValueError, TypeError, LibraryError):
                    receipts.append({})
            return search_receipts.record_many(self.lib, self.project, receipts)

    def promote_batch(self, items: list[tuple[str, str]]) -> list[Row]:
        require(0 < len(items) <= 100, "invalid_batch")
        out = []
        for attempt, url in items:
            try:
                out.append(self.promote(attempt, url))
            except (OSError, ValueError, LibraryError) as e:
                out.append(dict(error=getattr(e, "code", "handoff_failed")))
        return out

    def promote(self, attempt: str, source_url: str) -> Row:
        with self.tx() as c:
            r = self.current(c, attempt)
            require(r["kind"] == "Document" and r["state"] == "READY", "not_document")
            name = json.loads(r["request"])["arxiv"]
            submission = "sc-" + attempt
            require(source_url == "https://arxiv.org/pdf/" + name[6:], "identity_conflict")
            data = self.object(c, r["h"])
            if not data:
                raise LibraryError("corrupt_object", "corrupt object")
            args = (self.sid, r["k"], r["g"])
            c.execute(
                "INSERT OR IGNORE INTO intents VALUES(?,?,?,?,?,'pending')",
                (*args, submission, source_url),
            )
        require(self.lib.cfg.library.import_dirs, "import_not_allowed")
        root = Path(self.lib.cfg.library.import_dirs[0]).expanduser().resolve()
        with tempfile.NamedTemporaryFile(dir=root) as f:
            f.write(data)
            f.flush()
            item = intake.SurveyItem(
                item_id=attempt,
                source_kind="paper",
                source_url=source_url,
                identifiers=[name],
                path=f.name,
                media_type="application/pdf",
            )
            with self.tx() as c:
                result = intake._accept(
                    self.lib, submission, self.project, item, expected_digest=r["h"]
                )
                c.execute("UPDATE intents SET status='accepted' WHERE s=? AND k=? AND g=?", args)
        return dict(result, submission_id=submission)
