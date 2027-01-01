"""SQLite registry: authoritative metadata, identities, versions, jobs and provenance.

Rules: one short-lived connection per operation and thread (``Registry.read``), explicit ``BEGIN
IMMEDIATE`` write transactions, no network calls inside a transaction, foreign keys on, busy timeout,
WAL on local disks (rollback journal on network filesystems), numbered SQL migrations.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import uuid
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from contextlib import AbstractContextManager, closing, contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib import resources
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from .dates import normalise_date, pick_first_public
from .errors import LibraryError, LibraryMoved
from .schemas import (
    STRONG_NAMESPACES,
    AccessState,
    JobState,
    PaperDate,
    PaperRecord,
    VersionState,
    utcnow,
)
from .storage import check_registry, data_file, new_data_file

log = logging.getLogger(__name__)

BUSY_TIMEOUT_MS = 30_000
NETWORK_FS = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "fuse.sshfs", "9p", "afs", "ceph", "lustre"}
# The listed identifiers that papers hold (the short list drives the join), and so the papers a
# source has withdrawn
LISTED = "withdrawals x CROSS JOIN identifiers i USING(namespace,value)"
WITHDRAWN_PAPERS = f"SELECT i.paper_id FROM {LISTED}"  # noqa: S608 - constant
# library_meta, by identifier: the notices an operator has cleared, a JSON list, latest last
CLEARED = "withdrawal_cleared:"

Names = Collection[tuple[str, str]]  # identifiers as (namespace, value)


def new_id() -> str:
    return uuid.uuid4().hex


def _initial_library_id(conn: sqlite3.Connection) -> str:
    """The id a registry gets when migration 0008 runs. A registry that already knows datasets
    derives it from them (BLAKE2b over name, RAGFlow id and creation time), so every copy and backup
    of it made before 0008 gets the id the original got: a restored pre-upgrade backup, upgraded
    again, still owns the dataset the first upgrade marked. A registry without datasets gets a
    random id."""
    rows = conn.execute(
        "SELECT name, ragflow_id, created_at FROM datasets ORDER BY name"
    ).fetchall()
    if not rows:
        return new_id()
    h = hashlib.blake2b(digest_size=16, person=b"rl-library-id")
    for row in rows:
        h.update("\x1f".join(str(v) for v in row).encode() + b"\x1e")
    return h.hexdigest()


def _iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def in_seconds(seconds: float) -> str:
    return _iso(datetime.now(UTC) + timedelta(seconds=seconds))


@functools.cache
def filesystem_type(path: Path) -> str:
    """Filesystem type of the mount containing ``path`` (Linux); ``unknown`` elsewhere."""
    try:
        target = str(path.resolve())
        best, fstype = "", "unknown"
        with open("/proc/self/mountinfo") as f:
            for line in f:
                parts = line.split()
                mount_point = parts[4].replace("\\040", " ")
                sep = parts.index("-")
                if (
                    target == mount_point or target.startswith(mount_point.rstrip("/") + "/")
                ) and len(mount_point) >= len(best):
                    best, fstype = mount_point, parts[sep + 1]
        return fstype
    except (OSError, ValueError, IndexError):
        return "unknown"


@dataclass(frozen=True)
class IdentityOutcome:
    paper_id: str
    created: bool
    conflicts: list[tuple[str, str]]  # (namespace, value) claims that disagreed
    metadata_conflicts: tuple[str, ...] = ()


class IdempotencyConflict(Exception):
    """An idempotency key was already used for different content."""


OWNERS = 17  # the migration that must be told who owned the records: scripts/upgrade_unix.py


def pending_migrations(conn: sqlite3.Connection) -> dict[int, Traversable]:
    """The migrations of this release that a registry lacks, in order: all of them for a new one,
    which is empty. Refuses a database of something else."""
    applied = (
        {r[0] for r in conn.execute("SELECT version FROM schema_migrations")}
        if has_table(conn, "schema_migrations")
        else set()
    )
    if not applied and conn.execute("SELECT 1 FROM sqlite_master").fetchone():
        file = conn.execute("PRAGMA database_list").fetchone()[2]
        raise LibraryError(
            "not_a_registry",
            f"{file} is a database of something else and was left as it is: check the path",
        )
    migrations = {
        int(entry.name.split("_", 1)[0]): entry
        for entry in resources.files(__package__).joinpath("migrations").iterdir()
        if entry.name.endswith(".sql")
    }
    if applied - migrations.keys():
        raise LibraryError("schema_mismatch", "Registry has migrations unknown to this release")
    return {version: migrations[version] for version in sorted(migrations.keys() - applied)}


def how_to_upgrade(missing: Iterable[int]) -> str:
    """What gives a registry the migrations that it lacks."""
    return "docs/unix-upgrade.md" if OWNERS in missing else "research-library upgrade-registry"


def require_current(conn: sqlite3.Connection) -> None:
    """Refuse an existing registry that lacks migrations. No release changes one by opening it."""
    if missing := pending_migrations(conn):
        raise LibraryError(
            "migration_required",
            f"The registry lacks schema changes of this release ({', '.join(map(str, missing))}) "
            "and was left as it is. Only the library's operator upgrades it, with every program "
            f"that uses it stopped: {how_to_upgrade(missing)}",
        )


def copy_registry(src: sqlite3.Connection, dest: Path) -> None:
    """A consistent copy of the registry that ``src`` has open, made through ``src``: its name may
    lead to another file by now. ``src`` must not be writing, SQLite would wait for that without
    end. ``dest`` is a new file, private from the start."""
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.close(os.open(dest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    with closing(sqlite3.connect(dest)) as dst:
        src.backup(dst)


def _changes(conn: sqlite3.Connection) -> int:
    """A number that differs once another connection has written to this database."""
    return int(conn.execute("PRAGMA data_version").fetchone()[0])


def _has_open(file: os.stat_result) -> bool:
    """Whether this process has this very file open, wherever a name leads by now."""
    for fd in os.listdir("/dev/fd"):
        with suppress(OSError):  # the one that listed them
            if os.path.samestat(os.fstat(int(fd)), file):
                return True
    return False


class Registry:
    def __init__(
        self,
        path: Path,
        journal_mode: str = "auto",
        *,
        upgrade: Callable[[sqlite3.Connection], AbstractContextManager[Any]] | None = None,
        previous_uid: int | None = None,
    ) -> None:
        """A new registry gets the schema of this release. An existing one that lacks some of it is
        refused and left as it is, unless ``upgrade`` is given (``maintenance.upgrade_registry``).
        That is entered with the registry before anything changes, checks it, raises to refuse it,
        and copies it. It is left once nobody else can write, and with an error if somebody has
        written since: what was checked and copied is what changes."""
        self.actor_uid = os.getuid()
        self.path = path
        self._kept = threading.local()  # .value: whose ``keep``, of which file, idle connections
        if upgrade is None:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            check_registry(path)
            new_data_file(path, 0o600)
        if journal_mode == "auto":
            journal_mode = "DELETE" if filesystem_type(path.parent) in NETWORK_FS else "WAL"
        self.journal_mode = journal_mode.upper()
        self._migrate(upgrade, previous_uid)

    # -- connections ---------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        check_registry(self.path)
        data_file(self.path, 0o600)
        conn = self._open()
        set_journal_mode(conn, self.journal_mode)
        conn.execute(
            "PRAGMA synchronous=FULL" if self.journal_mode != "WAL" else "PRAGMA synchronous=NORMAL"
        )
        return conn

    def _open(self) -> sqlite3.Connection:
        """A connection to the registry as it is, which creates and changes nothing."""
        conn = sqlite3.connect(
            f"{self.path.absolute().as_uri()}?mode=rw",
            uri=True,
            timeout=BUSY_TIMEOUT_MS / 1000,
            isolation_level=None,
        )
        conn.create_function("anrl_uid", 0, lambda: self.actor_uid)
        conn.row_factory = sqlite3.Row
        conn.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def read(self, owner_uid: int | None = None) -> Iterator[sqlite3.Connection]:
        """A connection for queries, each of which sees what is committed by then."""
        value = getattr(self._kept, "value", None)
        by, file, idle = value or (None, None, None)
        # a copy of this registry may act for another user, whom its connections name
        if by is not self or owner_uid is not None or self._file() != file:
            idle = None
        conn = idle.pop() if idle else self._connect()
        try:
            if owner_uid is not None:
                conn.execute("PRAGMA query_only=ON")
                conn.create_function("anrl_uid", 0, lambda: owner_uid)
            yield conn
        finally:
            # a read may outlast the block that kept its connection
            if idle is not None and self._kept.value is value and self._finished(conn):
                idle.append(conn)
            else:
                conn.close()

    @contextmanager
    def keep(self) -> Iterator[None]:
        """Leave the connections of this thread's reads open until the block ends. Later reads
        take them over, one read at a time, so an operation of many reads opens the file once.
        Its writes also cost less: SQLite makes a checkpoint, with an fsync, whenever the last
        connection to a WAL database closes."""
        before = getattr(self._kept, "value", None)
        if before and before[0] is self:
            yield
            return
        file, idle = self._file(), [self._connect()]
        self._kept.value = (self, file, idle)
        try:
            yield
        finally:
            self._kept.value = before
            for conn in idle:
                conn.close()

    def _file(self) -> tuple[int, int] | None:
        """Which file the path names now: a restored registry is another one."""
        try:
            found = os.stat(self.path)
        except FileNotFoundError:
            return None
        return found.st_dev, found.st_ino

    def _finished(self, conn: sqlite3.Connection) -> bool:
        """End the transaction of a connection, and tell whether its queries are done too. One
        that is not read to its end holds the state of the time it began."""
        try:  # SQLite refuses to replace a function while a query is open
            conn.rollback()
            conn.create_function("anrl_uid", 0, lambda: self.actor_uid)
        except sqlite3.Error:
            return False
        return True

    @contextmanager
    def write(
        self, *, allow_moving: bool = False, durable: bool = False
    ) -> Iterator[sqlite3.Connection]:
        """Short write transaction. Never do I/O other than SQLite inside this block.

        A registry that ``relocate`` marked as moving or moved takes no more writes (ADR 0011
        D9): every process that still has it open stops writing with ``library_moved``. Only
        ``relocate`` itself passes ``allow_moving``."""
        conn = self._connect()
        try:
            if durable:
                conn.execute("PRAGMA synchronous=FULL")
            conn.execute("BEGIN IMMEDIATE")
            try:
                if (
                    conn.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
                    != self._schema_version
                ):
                    raise LibraryError(
                        "schema_mismatch",
                        "Registry schema changed; restart with a matching release",
                    )
                if not allow_moving:
                    _refuse_if_moved(conn)
                yield conn
            except BaseException:
                conn.rollback()  # nothing to do after a full disk: SQLite rolled back itself
                raise
            else:
                conn.execute("COMMIT")
        finally:
            conn.close()

    def _migrate(
        self,
        upgrade: Callable[[sqlite3.Connection], AbstractContextManager[Any]] | None,
        previous_uid: int | None,
    ) -> None:
        # A registry that is refused, or whose upgrade fails, keeps even its mode and its journal
        # mode: ``_connect`` sets both.
        check_registry(self.path)
        file = self.path.stat()
        conn = self._open()

        def require_same() -> None:
            """The name leads to the file that is open here, as it did before it was opened."""
            if not (_has_open(file) and os.path.samestat(file, self.path.stat())):
                raise LibraryError("registry_moved", f"{self.path} led to another file meanwhile")

        try:
            # Rebuild referenced tables together; validate the final graph before commit.
            conn.execute("PRAGMA foreign_keys=OFF")
            if upgrade:
                require_same()
                before = _changes(conn)
                with upgrade(conn):
                    conn.execute("BEGIN IMMEDIATE")
                    if _changes(conn) != before:
                        raise LibraryError(
                            "registry_in_use",
                            "Something wrote to the registry while it was copied. Stop every "
                            "program that uses it, then start again",
                        )
            else:
                conn.execute("BEGIN IMMEDIATE")
            existing = conn.execute("SELECT 1 FROM sqlite_master").fetchone()
            pending = pending_migrations(conn)
            if existing and not upgrade:
                require_current(conn)
            if not existing:
                conn.execute(
                    "CREATE TABLE schema_migrations "
                    "(version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
                )
            for version, entry in pending.items():
                if version == OWNERS:
                    if existing and (previous_uid is None or not 0 <= previous_uid < 2**32 - 1):
                        raise LibraryError(
                            "migration_required", "Offline upgrade requires previous_uid"
                        )
                    conn.create_function("previous_uid", 0, lambda: previous_uid)
                for stmt in _split_sql(entry.read_text()):
                    conn.execute(stmt)
                if version == 4:  # data step the SQL cannot do: normalise identifiers in Python
                    _backfill_ident_keys(conn)
                if version == 6:  # FTS5 is optional in some SQLite builds: never fail the registry
                    _create_annotations_fts(conn)
                if version == 11:
                    try:
                        conn.execute(
                            "CREATE VIRTUAL TABLE text_passages_fts USING fts5("
                            "tokens, tokenize=\"unicode61 tokenchars '_'\")"
                        )
                    except sqlite3.OperationalError as exc:
                        if "no such module: fts5" not in str(exc):
                            raise
                        log.warning("text snapshot search falls back to literal matches: %s", exc)
                if version == 8:  # ADR 0011 D9: the library id
                    conn.execute(
                        "INSERT OR IGNORE INTO library_meta (key,value,updated_at) VALUES (?,?,?)",
                        ("library_id", _initial_library_id(conn), utcnow()),
                    )
                conn.execute("INSERT INTO schema_migrations VALUES (?, ?)", (version, utcnow()))
            if pending and (broken := conn.execute("PRAGMA foreign_key_check").fetchone()):
                raise LibraryError("migration_failed", f"Broken reference in {broken[0]}")
            self._schema_version = conn.execute(
                "SELECT MAX(version) FROM schema_migrations"
            ).fetchone()[0]
            if upgrade:
                require_same()
            conn.execute("COMMIT")
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    # -- papers & identities ---------------------------------------------------
    def resolve_paper(self, namespace: str, value: str) -> str | None:
        with self.read() as c:
            r = c.execute(
                "SELECT paper_id FROM identifiers WHERE namespace=? AND value=?", (namespace, value)
            ).fetchone()
        return r["paper_id"] if r else None

    def with_pdf(self, identifiers: list[tuple[str, str]]) -> set[tuple[str, str]]:
        """Those of these ``(namespace, value)`` pairs whose paper has an archived PDF."""
        with self.read() as c:
            rows = c.execute(
                "SELECT i.namespace,i.value FROM json_each(?) j JOIN identifiers i "
                "ON i.namespace=json_extract(j.value,'$[0]') AND i.value=json_extract(j.value,'$[1]') "
                "WHERE EXISTS (SELECT 1 FROM versions v WHERE v.paper_id=i.paper_id "
                "AND v.digest IS NOT NULL AND v.media_type='application/pdf')",
                (json.dumps(identifiers),),
            ).fetchall()
        return {(r["namespace"], r["value"]) for r in rows}

    def withdrawn(self, paper_id: str) -> str | None:
        """Why a source says this paper is withdrawn; None while it stands."""
        with self.read() as c:
            return self._withdrawn(c, paper_id)

    @staticmethod
    def _withdrawn(c: sqlite3.Connection, paper_id: str) -> str | None:
        r = c.execute(
            "SELECT x.reason FROM identifiers i JOIN withdrawals x USING(namespace,value) "
            "WHERE i.paper_id=? ORDER BY x.observed_at,x.namespace,x.value",
            (paper_id,),
        ).fetchone()
        return str(r[0]) if r else None

    @staticmethod
    def withdrawal(c: sqlite3.Connection, namespace: str, value: str) -> str | None:
        """Why the paper of this identifier is withdrawn: the identifier itself is listed, or
        another one of the paper that holds it."""
        r = c.execute(
            "SELECT reason FROM withdrawals WHERE (namespace,value) IN (SELECT ?,? UNION ALL "
            "SELECT namespace,value FROM identifiers WHERE paper_id="
            "(SELECT paper_id FROM identifiers WHERE namespace=? AND value=?)) "
            "ORDER BY observed_at,namespace,value",
            (namespace, value, namespace, value),
        ).fetchone()
        return str(r[0]) if r else None

    def withdrawn_identifier(self, namespace: str, value: str) -> str | None:
        with self.read() as c:
            return self.withdrawal(c, namespace, value)

    def withdrawn_marks(self) -> tuple[dict[str, str], dict[tuple[str, str], str]]:
        """The reasons of the withdrawn papers, by paper ID and by identifier: the listed ones
        and every identifier of the papers that hold one. Of several notices the first counts."""
        with self.read() as c:
            rows = c.execute(
                "SELECT NULL AS paper_id,namespace,value,reason,observed_at,namespace AS n,value AS v "  # noqa: S608
                "FROM withdrawals UNION ALL "
                "SELECT i.paper_id,j.namespace,j.value,x.reason,x.observed_at,x.namespace,x.value "
                f"FROM {LISTED} JOIN identifiers j ON j.paper_id=i.paper_id "
                "ORDER BY observed_at DESC,n DESC,v DESC"  # the last one written below stays
            ).fetchall()
        return (
            {r["paper_id"]: r["reason"] for r in rows if r["paper_id"]},
            {(r["namespace"], r["value"]): r["reason"] for r in rows},
        )

    # What a source says about a paper is kept before the next request to that source, so that its
    # answers count in the order in which it gave them. Only an operator changes the list otherwise.
    # ``names``: the identifiers that the source's record gives to the paper it was asked about.

    def mark_withdrawn(
        self, namespace: str, value: str, reason: str, names: Names = ()
    ) -> bool | None:
        """List an identifier that its source reports as withdrawn, in the words that it uses now.
        None if an operator has cleared this very notice, else whether the identifier is new on
        the list."""
        with self.write() as c:
            if self._cleared(c, (namespace, value), names, reason, {}):
                return None
            listed = c.execute(
                "SELECT 1 FROM withdrawals WHERE namespace=? AND value=?", (namespace, value)
            ).fetchone()
            c.execute(
                "INSERT INTO withdrawals VALUES(?,?,?,?) ON CONFLICT(namespace,value) DO UPDATE "
                "SET reason=excluded.reason,observed_at=excluded.observed_at "
                "WHERE reason<>excluded.reason",
                (namespace, value, reason, utcnow()),
            )
            return not listed

    def mark_sound(
        self, namespace: str, value: str, names: Names, before: Mapping[str, int]
    ) -> bool:
        """The source of this identifier, asked when ``before`` were the ``clearances``, says
        nothing against the paper. The identifier leaves the list (True if it was on it), and what
        an operator had cleared by then under a name in the record is over: the same words would
        be news."""
        asked = (namespace, value)
        on_list = "FROM withdrawals WHERE namespace=? AND value=?"
        ended = sorted(before.keys() & {f"{n}:{v}" for n, v in (asked, *names)})
        with self.read() as c:
            if not (ended or c.execute("SELECT 1 " + on_list, asked).fetchone()):
                return False  # as nearly always: nothing to write
        now = utcnow()
        with self.write() as c:
            for name in ended:
                [kept] = c.execute(
                    "SELECT value FROM library_meta WHERE key=?", (CLEARED + name,)
                ).fetchone()
                entries = json.loads(kept)
                for entry in entries[: before[name]]:
                    entry.setdefault("ended_at", now)
                c.execute(
                    "UPDATE library_meta SET value=?,updated_at=? WHERE key=?",
                    (json.dumps(entries), now, CLEARED + name),
                )
            return bool(c.execute("DELETE " + on_list, asked).rowcount)

    def overrule_withdrawal(self, namespace: str, value: str, reason: str) -> dict[str, Any] | None:
        """Take a notice off the list that the operator knows to be wrong, and keep why. The source
        does not list the paper again by repeating itself. None if there is no such notice."""
        with self.write(durable=True) as c:
            row = c.execute(
                "DELETE FROM withdrawals WHERE namespace=? AND value=? "
                "RETURNING reason AS notice,observed_at",
                (namespace, value),
            ).fetchone()
            if not row:
                return None
            entry = dict(row) | dict(reason=reason, cleared_at=utcnow(), cleared_by=self.actor_uid)
            c.execute(
                "INSERT INTO library_meta(key,value,updated_at) VALUES(?1,json_array(json(?2)),?3) "
                "ON CONFLICT(key) DO UPDATE SET value=json_insert(value,'$[#]',json(?2)),"
                "updated_at=?3",
                (f"{CLEARED}{namespace}:{value}", json.dumps(entry), entry["cleared_at"]),
            )
            return entry

    def clearances(self) -> dict[str, int]:
        """How many notices an operator has cleared so far, by identifier."""
        with self.read() as c:
            rows = c.execute(
                "SELECT key,json_array_length(value) FROM library_meta WHERE key GLOB ?",
                (CLEARED + "*",),
            ).fetchall()
        return {key.removeprefix(CLEARED): n for key, n in rows}

    @staticmethod
    def _standing(c: sqlite3.Connection, identifiers: Iterable[str]) -> list[dict[str, Any]]:
        """The cleared notices against these identifiers that their sources have not taken back
        since. ``at``: the place among all that were ever cleared for the identifier."""
        rows = c.execute(
            "SELECT m.key,e.key,e.value FROM library_meta m,json_each(m.value) e WHERE m.key IN "
            "(SELECT ?1||value FROM json_each(?2)) AND e.value->>'ended_at' IS NULL "
            "ORDER BY m.key,e.key",
            (CLEARED, json.dumps(list(identifiers))),
        )
        return [
            {"identifier": k.removeprefix(CLEARED), "at": at} | json.loads(entry)
            for k, at, entry in rows
        ]

    def _cleared(
        self,
        c: sqlite3.Connection,
        asked: tuple[str, str],
        names: Names,
        claim: str,
        ended: Mapping[str, int],
    ) -> bool:
        # A name that the library gives to another paper does not count: the source, or the
        # library, has mixed up two papers, and only one of them is cleared.
        paper = c.execute(
            "WITH own AS (SELECT paper_id FROM identifiers WHERE namespace=?1 AND value=?2) "
            "SELECT namespace||':'||value FROM identifiers JOIN own USING(paper_id) "
            "UNION SELECT (n.value->>0)||':'||(n.value->>1) FROM json_each(?3) n "
            "LEFT JOIN identifiers i ON i.namespace=n.value->>0 AND i.value=n.value->>1 "
            "WHERE i.paper_id IS NULL",
            (*asked, json.dumps([asked, *names])),
        )
        return any(
            x["notice"] == claim and x["at"] >= ended.get(x["identifier"], 0)
            for x in self._standing(c, [identifier for (identifier,) in paper])
        )

    def cleared(
        self, asked: tuple[str, str], names: Names, claim: str, ended: Mapping[str, int]
    ) -> bool:
        """Whether an operator has cleared this very notice, under any identifier of the paper.
        ``ended``: how many of the ``clearances`` its source has made void since."""
        with self.read() as c:
            return self._cleared(c, asked, names, claim, ended)

    def withdrawals(self) -> dict[str, list[dict[str, Any]]]:
        """The identifiers that sources have withdrawn, and every notice an operator has cleared."""
        with self.read() as c:
            listed = c.execute(
                "SELECT namespace||':'||value AS identifier,reason AS notice,observed_at "
                "FROM withdrawals ORDER BY observed_at,identifier"
            ).fetchall()
            cleared = c.execute(
                "SELECT key,value FROM library_meta WHERE key GLOB ? ORDER BY key", (CLEARED + "*",)
            ).fetchall()
        return dict(
            listed=[dict(r) for r in listed],
            cleared=[
                {"identifier": key.removeprefix(CLEARED)} | entry
                for key, entries in cleared
                for entry in json.loads(entries)
            ],
        )

    def upsert_paper(
        self,
        record: PaperRecord,
        provenance: str,
        *,
        source_kind: str | None = None,
        fill_only_dates: bool = False,
    ) -> IdentityOutcome:
        """Find or create the paper for ``record``.

        Strong identifiers only. If the record's identifiers point at *different* existing
        papers, nothing is merged: the first identifier's paper wins and the disagreement is
        quarantined in ``identity_conflicts``. Title/author similarity is never used here.
        """
        now = utcnow()
        # A versioned source URL and an unversioned identifier name one paper.
        strong = dict.fromkeys(
            (i.namespace.value, i.value)
            for i in record.identifiers
            if i.namespace in STRONG_NAMESPACES or i.namespace.value == "url"
        )
        if not strong:
            raise ValueError("record has no identifiers")
        with self.write() as c:
            found: dict[tuple[str, str], str] = {}
            for key in strong:
                r = c.execute(
                    "SELECT paper_id FROM identifiers WHERE namespace=? AND value=?", key
                ).fetchone()
                if r:
                    found[key] = r["paper_id"]
            # Intake binds real bytes and notes: a disputed identity must have no side effects.
            if found and source_kind is not None:
                ids = set(found.values())
                if len(ids) != 1:
                    raise LibraryError(
                        "identity_conflict", "identifiers resolve to different papers"
                    )
                existing_kind = c.execute(
                    "SELECT source_kind FROM papers WHERE paper_id=?", (next(iter(ids)),)
                ).fetchone()[0]
                if existing_kind != source_kind:
                    raise LibraryError(
                        "identity_conflict", "source kind disagrees with existing paper"
                    )
            created = False
            if found:
                paper_id = next(iter(found.values()))  # first identifier that resolved
            else:
                paper_id = new_id()
                created = True
                c.execute(
                    "INSERT INTO papers (paper_id,title,authors_json,abstract,year,venue,created_at,updated_at,source_kind)"
                    " VALUES (?,?,?,?,?,?,?,?,?)",
                    (
                        paper_id,
                        record.title,
                        json.dumps(record.authors),
                        record.abstract,
                        record.year,
                        record.venue,
                        now,
                        now,
                        source_kind or "paper",
                    ),
                )
            conflicts: list[tuple[str, str]] = []
            for (ns, val), pid in found.items():
                if pid != paper_id:
                    conflicts.append((ns, val))
                    c.execute(
                        "INSERT INTO identity_conflicts (namespace,value,existing_paper_id,"
                        "claimed_paper_id,claimed_by,detail,created_at) VALUES (?,?,?,?,?,?,?)",
                        (
                            ns,
                            val,
                            pid,
                            paper_id,
                            provenance,
                            "record's identifiers map to different papers; not merged",
                            now,
                        ),
                    )
            for key in strong:
                if key in found:
                    continue
                c.execute(
                    "INSERT INTO identifiers (paper_id,namespace,value,provenance,created_at)"
                    " VALUES (?,?,?,?,?)",
                    (paper_id, *key, provenance, now),
                )
            differences = [] if created else self._fill_paper(c, paper_id, record, now)
            self._store_dates(
                c,
                paper_id,
                record.source,
                dates_of_record(record),
                now,
                fill_only_conflicts=differences if fill_only_dates else None,
            )
            self._link_orphan_observations(c, paper_id)
        return IdentityOutcome(paper_id, created, conflicts, tuple(differences))

    @staticmethod
    def _link_orphan_observations(c: sqlite3.Connection, paper_id: str) -> None:
        """Observations recorded before their paper existed (hook capture, ``record_access`` of a
        not-yet-fetched id, a second agent's deduplicated fetch) carry only an identifier. Once the
        paper has that identifier, attach them, so per-project provenance and exports see them.
        A keyed update on the normalised ``ident_key`` (version suffixes already stripped), so the
        cost does not depend on how many unlinkable orphans have piled up."""
        c.execute(_LINK_ORPHANS_SQL, (paper_id, paper_id))

    @staticmethod
    def _fill_paper(
        c: sqlite3.Connection, paper_id: str, record: PaperRecord, now: str
    ) -> list[str]:
        """Fill unknown fields only. The survey job retains the received values; return
        disagreements by name so a receipt can flag them without duplicating abstracts."""
        row = c.execute("SELECT * FROM papers WHERE paper_id=?", (paper_id,)).fetchone()
        updates: dict[str, Any] = {}
        differences = []
        for field in ("title", "authors", "abstract", "year", "venue"):
            value = getattr(record, field)
            if not value:
                continue
            if field == "authors":
                known = json.loads(row["authors_json"] or "[]")
                if not known:
                    updates["authors_json"] = json.dumps(value)
            else:
                known = row[field]
                if known is None or known == "":
                    updates[field] = value
            if known and known != value:
                differences.append(field)
        if updates:
            sets = ",".join(f"{k}=?" for k in updates)
            c.execute(
                f"UPDATE papers SET {sets}, updated_at=? WHERE paper_id=?",  # noqa: S608
                (*updates.values(), now, paper_id),
            )
        return differences

    def has_paper(self, paper_id: str) -> bool:
        with self.read() as c:
            row = c.execute("SELECT 1 FROM papers WHERE paper_id=?", (paper_id,)).fetchone()
        return row is not None

    def get_paper(self, paper_id: str) -> dict[str, Any] | None:
        with self.read() as c:
            p = c.execute("SELECT * FROM papers WHERE paper_id=?", (paper_id,)).fetchone()
            if not p:
                return None
            idents = c.execute(
                "SELECT namespace,value FROM identifiers WHERE paper_id=? ORDER BY id", (paper_id,)
            ).fetchall()
            versions = c.execute(
                "SELECT * FROM versions WHERE paper_id=? ORDER BY created_at, rowid",
                (paper_id,),
            ).fetchall()
            date_rows = c.execute(
                "SELECT source,kind,detail,date,precision,observed_at FROM paper_dates "
                "WHERE paper_id=? ORDER BY date,source,kind,detail",
                (paper_id,),
            ).fetchall()
            cleared = self._standing(c, (f"{r['namespace']}:{r['value']}" for r in idents))
            withdrawn = self._withdrawn(c, paper_id)
        d = dict(p)
        d["dates"] = [dict(r) for r in date_rows]
        d["authors"] = json.loads(d.pop("authors_json") or "[]")
        d["identifiers"] = {}
        for r in idents:
            d["identifiers"].setdefault(r["namespace"], []).append(r["value"])
        d["versions"] = [_version_dict(v) for v in versions]
        for v in d["versions"]:
            v["version_date"] = _version_date(v, d["dates"])
        d["withdrawn"] = withdrawn
        if cleared:  # a source may still speak against the paper: whoever uses it should know
            shown = ("identifier", "notice", "reason", "cleared_at")
            d["withdrawals_cleared"] = [{k: x[k] for k in shown} for x in cleared]
        return d

    # -- dates -------------------------------------------------------------------------------
    def record_dates(self, paper_id: str, source: str, dates: list[PaperDate]) -> int:
        """Store dates a source reported for an existing paper (e.g. arXiv version dates).
        Returns how many were usable; unusable ones (placeholders, garbage) are dropped."""
        usable = [(d, n) for d in dates if (n := normalise_date(d.value)) is not None]
        with self.read() as c:  # a search that sees only known papers must not take the writer lock
            if all(self._date_known(c, paper_id, source, d, n) for d, n in usable):
                want, have = self._first_public(c, paper_id)
                if want == have:
                    return len(usable)
        with self.write() as c:
            return self._store_dates(c, paper_id, source, dates, utcnow())

    @staticmethod
    def _date_known(
        c: sqlite3.Connection, paper_id: str, source: str, d: PaperDate, norm: tuple[str, str]
    ) -> bool:
        return (
            c.execute(
                "SELECT 1 FROM paper_dates WHERE paper_id=? AND source=? AND kind=? AND detail=?"
                " AND date=? AND precision=?",
                (paper_id, source, d.kind, d.detail or "", norm[0], norm[1]),
            ).fetchone()
            is not None
        )

    @staticmethod
    def _first_public(
        c: sqlite3.Connection, paper_id: str
    ) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
        """``(wanted, stored)`` first-public columns of a paper, from its stored dates."""
        rows = [
            dict(r)
            for r in c.execute(
                "SELECT source,kind,detail,date,precision FROM paper_dates WHERE paper_id=?",
                (paper_id,),
            )
        ]
        best = pick_first_public(rows)
        want = (
            best["date"] if best else None,
            f"{best['source']}:{best['kind']}" if best else None,
            best["precision"] if best else None,
        )
        have = c.execute(
            "SELECT first_public_date, first_public_source, first_public_precision "
            "FROM papers WHERE paper_id=?",
            (paper_id,),
        ).fetchone()
        return want, tuple(have)

    @staticmethod
    def _store_dates(
        c: sqlite3.Connection,
        paper_id: str,
        source: str,
        dates: list[PaperDate],
        now: str,
        *,
        fill_only_conflicts: list[str] | None = None,
    ) -> int:
        stored = 0
        changed = False
        for d in dates:
            norm = normalise_date(d.value)
            if norm is None:
                continue
            stored += 1
            if Registry._date_known(c, paper_id, source, d, norm):
                continue  # nothing new: no row is rewritten
            if (
                fill_only_conflicts is not None
                and c.execute(
                    "SELECT 1 FROM paper_dates WHERE paper_id=? AND source=? AND kind=? AND detail=?",
                    (paper_id, source, d.kind, d.detail or ""),
                ).fetchone()
            ):
                fill_only_conflicts.append(d.kind)
                continue
            changed = True
            c.execute(
                "INSERT INTO paper_dates (paper_id,source,kind,detail,date,precision,observed_at)"
                " VALUES (?,?,?,?,?,?,?) ON CONFLICT(paper_id,source,kind,detail) DO UPDATE SET"
                " date=excluded.date, precision=excluded.precision, observed_at=excluded.observed_at",
                (paper_id, source, d.kind, d.detail or "", norm[0], norm[1], now),
            )
        if stored:
            want, have = Registry._first_public(c, paper_id)
            if changed or have != want:
                c.execute(
                    "UPDATE papers SET first_public_date=?, first_public_source=?,"
                    " first_public_precision=?, updated_at=? WHERE paper_id=?",
                    (*want, now, paper_id),
                )
        return stored

    # -- versions ----------------------------------------------------------------
    def get_version(self, version_id: str) -> dict[str, Any] | None:
        with self.read() as c:
            r = c.execute("SELECT * FROM versions WHERE version_id=?", (version_id,)).fetchone()
        return _version_dict(r) if r else None

    def find_version(
        self, paper_id: str, source: str, label: str, digest: str | None = None
    ) -> dict[str, Any] | None:
        with self.read() as c:
            if digest is None:
                r = c.execute(
                    "SELECT * FROM versions WHERE paper_id=? AND source=? AND version_label=? "
                    "ORDER BY (digest IS NULL), created_at LIMIT 1",
                    (paper_id, source, label),
                ).fetchone()
            else:
                r = c.execute(
                    "SELECT * FROM versions WHERE paper_id=? AND source=? AND version_label=? "
                    "AND digest=?",
                    (paper_id, source, label, digest),
                ).fetchone()
        return _version_dict(r) if r else None

    def versions_of(self, paper_id: str) -> list[dict[str, Any]]:
        with self.read() as c:
            rows = c.execute(
                "SELECT * FROM versions WHERE paper_id=? ORDER BY created_at, rowid", (paper_id,)
            ).fetchall()
        return [_version_dict(r) for r in rows]

    def ensure_pending_version(
        self,
        paper_id: str,
        source: str,
        label: str,
        source_url: str | None,
        metadata: dict[str, Any],
    ) -> str:
        """Get-or-create the digest-less row for a source version (idempotent)."""
        now = utcnow()
        with self.write() as c:
            r = c.execute(
                "SELECT version_id FROM versions WHERE paper_id=? AND source=? AND "
                "version_label=? AND digest IS NULL",
                (paper_id, source, label),
            ).fetchone()
            if r:
                return r["version_id"]
            vid = new_id()
            c.execute(
                "INSERT INTO versions (version_id,paper_id,source,version_label,state,access_state,"
                "source_url,metadata_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    vid,
                    paper_id,
                    source,
                    label,
                    VersionState.METADATA_ONLY.value,
                    AccessState.METADATA_ONLY.value,
                    source_url,
                    json.dumps(metadata, default=str),
                    now,
                    now,
                ),
            )
            return vid

    def attach_artifact(
        self,
        pending_version_id: str,
        *,
        digest: str,
        path: str,
        size: int,
        final_url: str,
        retrieved_at: str | None,
        warnings: list[str],
        license_: str | None,
    ) -> tuple[str, str]:
        """Attach downloaded bytes to a source version. Returns ``(version_id, integrity)``.

        * pending row without bytes -> filled in.
        * same source version already archived with the same digest -> that row is reused.
        * same source version archived with *different* bytes -> a new row flagged
          ``byte_conflict``; the older artifact is never overwritten.
        """
        with self.write() as c:
            now = utcnow()  # in the order of the writers, whenever each began to wait
            v = c.execute(
                "SELECT * FROM versions WHERE version_id=?", (pending_version_id,)
            ).fetchone()
            if v is None:
                raise KeyError(pending_version_id)
            if v["digest"] is None:
                same = c.execute(
                    "SELECT version_id, integrity FROM versions WHERE paper_id=? AND source=? "
                    "AND version_label=? AND digest=?",
                    (v["paper_id"], v["source"], v["version_label"], digest),
                ).fetchone()
                if same:  # identical bytes already archived: drop the placeholder row
                    c.execute(
                        "DELETE FROM versions WHERE version_id=? AND digest IS NULL",
                        (pending_version_id,),
                    )
                    return same["version_id"], same["integrity"]
                other = c.execute(
                    "SELECT 1 FROM versions WHERE paper_id=? AND source=? AND version_label=? "
                    "AND digest IS NOT NULL",
                    (v["paper_id"], v["source"], v["version_label"]),
                ).fetchone()
                integrity = "byte_conflict" if other else "ok"
                # Archived last, whenever it was registered: ``edition_order`` goes by this.
                c.execute(
                    "UPDATE versions SET state=?, access_state=?, digest=?, path=?, size_bytes=?,"
                    " final_url=?, retrieved_at=?, integrity=?, warnings_json=?, license=?,"
                    " updated_at=?, created_at=?, rowid=(SELECT max(rowid)+1 FROM versions)"
                    " WHERE version_id=?",
                    (
                        VersionState.ARCHIVED.value,
                        AccessState.FULLTEXT_AVAILABLE.value,
                        digest,
                        path,
                        size,
                        final_url,
                        retrieved_at,
                        integrity,
                        json.dumps(warnings),
                        license_,
                        now,
                        now,
                        pending_version_id,
                    ),
                )
                return pending_version_id, integrity
            if v["digest"] == digest:
                return pending_version_id, v["integrity"]
            raise ValueError("pending version already has different bytes")  # caller bug

    def set_version_state(self, version_id: str, state: VersionState) -> None:
        with self.write() as c:
            c.execute(
                "UPDATE versions SET state=?, updated_at=? WHERE version_id=?",
                (state.value, utcnow(), version_id),
            )

    # -- datasets ------------------------------------------------------------------
    def get_dataset(self, name: str) -> dict[str, Any] | None:
        with self.read() as c:
            r = c.execute("SELECT * FROM datasets WHERE name=?", (name,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["fingerprint"] = json.loads(d.pop("fingerprint_json"))
        return d

    def put_dataset(
        self, name: str, ragflow_id: str, fingerprint_id: str, fingerprint: dict[str, Any]
    ) -> None:
        now = utcnow()
        with self.write() as c:
            c.execute(
                "INSERT INTO datasets (name,ragflow_id,fingerprint_id,fingerprint_json,created_at,"
                "updated_at) VALUES (?,?,?,?,?,?) ON CONFLICT(name) DO NOTHING",
                (
                    name,
                    ragflow_id,
                    fingerprint_id,
                    json.dumps(fingerprint, sort_keys=True),
                    now,
                    now,
                ),
            )

    # -- index documents -----------------------------------------------------------
    def ensure_index_document(
        self, version_id: str, dataset: str, fingerprint_id: str, filename: str
    ) -> dict[str, Any]:
        now = utcnow()
        with self.write() as c:
            c.execute(
                "INSERT INTO index_documents (version_id,dataset_name,fingerprint_id,doc_filename,"
                "state,updated_at) VALUES (?,?,?,?,?,?) ON CONFLICT(version_id,dataset_name,"
                "fingerprint_id) DO NOTHING",
                (version_id, dataset, fingerprint_id, filename, "uploading", now),
            )
            r = c.execute(
                "SELECT * FROM index_documents WHERE version_id=? AND dataset_name=? AND "
                "fingerprint_id=?",
                (version_id, dataset, fingerprint_id),
            ).fetchone()
        return dict(r)

    def update_index_document(self, row_id: int, **fields: Any) -> None:
        allowed = {
            "ragflow_doc_id",
            "state",
            "attempt",
            "chunk_count",
            "error",
            "parse_started_at",
            "running_since",
            "parse_finished_at",
            "parse_failures",
        }
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"unknown index_documents fields: {bad}")
        sets = ",".join(f"{k}=?" for k in fields)
        with self.write() as c:
            cur = c.execute(
                f"UPDATE index_documents SET {sets}, updated_at=? WHERE id=?",  # noqa: S608
                (*fields.values(), utcnow(), row_id),
            )
        if cur.rowcount != 1:
            raise LookupError(f"index_documents row {row_id} no longer exists")

    def parse_activity_since(self) -> str | None:
        """Latest moment the *parser* did something for any document of this library: started one
        (first seen RUNNING) or reported one COMPLETED/FAILED. The parser is shared by every
        dataset, and the library's own timeout verdicts are not parser events, so a dead parser
        cannot keep itself alive by being declared dead."""
        with self.read() as c:
            row = c.execute(
                "SELECT MAX(ts) FROM ("
                " SELECT running_since AS ts FROM index_documents WHERE running_since IS NOT NULL"
                " UNION ALL"
                " SELECT parse_finished_at AS ts FROM index_documents"
                "  WHERE parse_finished_at IS NOT NULL)"
            ).fetchone()
        return row[0] if row and row[0] else None

    def timed_out_remote_ids(self) -> frozenset[str]:
        """RAGFlow documents this library gave up on after they ran too long. If RAGFlow still lists
        one as RUNNING it is a hung task, not evidence that the parser is working."""
        with self.read() as c:
            rows = c.execute(
                "SELECT ragflow_doc_id FROM index_documents WHERE state='parse_failed' "
                "AND ragflow_doc_id IS NOT NULL AND error LIKE 'parse exceeded%'"
            ).fetchall()
        return frozenset(r[0] for r in rows)

    def index_documents_for_dataset(self, dataset: str) -> list[dict[str, Any]]:
        with self.read() as c:
            rows = c.execute(
                "SELECT * FROM index_documents WHERE dataset_name=? ORDER BY id", (dataset,)
            ).fetchall()
        return [dict(r) for r in rows]

    def drop_index_documents(self, row_ids: list[int]) -> None:
        """Forget index rows whose remote documents no longer exist (they are derived data)."""
        if not row_ids:
            return
        with self.write() as c:
            c.execute(
                f"DELETE FROM index_documents WHERE id IN ({','.join('?' * len(row_ids))})",  # noqa: S608
                row_ids,
            )

    def drop_dataset(self, name: str) -> None:
        """Forget a dataset whose remote counterpart is gone, with all its index rows."""
        with self.write() as c:
            c.execute("DELETE FROM index_documents WHERE dataset_name=?", (name,))
            c.execute("DELETE FROM datasets WHERE name=?", (name,))

    def find_job_by_key(self, idempotency_key: str) -> dict[str, Any] | None:
        with self.read() as c:
            r = c.execute(
                "SELECT * FROM jobs WHERE (owner_uid IS NULL OR owner_uid=anrl_uid()) AND idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
        return _job_dict(r) if r else None

    def index_documents_for_version(self, version_id: str) -> list[dict[str, Any]]:
        with self.read() as c:
            rows = c.execute(
                "SELECT * FROM index_documents WHERE version_id=? ORDER BY rowid", (version_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    def enqueue_job(
        self,
        type_: str,
        idempotency_key: str,
        payload: dict[str, Any],
        project: str | None = None,
        delay_s: float = 0,
    ) -> tuple[dict[str, Any], bool]:
        """Insert a job unless the idempotency key exists. Returns ``(job, created)``."""
        now = utcnow()
        with self.write() as c:
            r = c.execute(
                "SELECT * FROM jobs WHERE owner_uid IS NULL AND idempotency_key=?",
                (idempotency_key,),
            ).fetchone()
            if r:
                return _job_dict(r), False
            jid = new_id()
            c.execute(
                "INSERT INTO jobs (job_id,idempotency_key,type,payload_json,state,next_run,project,"
                "created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    jid,
                    idempotency_key,
                    type_,
                    json.dumps(payload, sort_keys=True),
                    JobState.QUEUED.value,
                    in_seconds(delay_s) if delay_s else now,
                    project,
                    now,
                    now,
                ),
            )
            r = c.execute("SELECT * FROM jobs WHERE job_id=?", (jid,)).fetchone()
        return _job_dict(r), True

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self.read() as c:
            r = c.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
        return _job_dict(r) if r else None

    def lease_job(
        self,
        owner: str,
        lease_s: float,
        types: list[str] | None = None,
        job_ids: list[str] | None = None,
        priority: list[str] | None = None,
        index_window: int | None = None,
    ) -> dict[str, Any] | None:
        """Atomically lease the oldest due job. Expired leases are reclaimable.

        ``job_ids`` restricts the choice (used by ``--wait`` so a caller only ever drives the
        jobs it is waiting for, never someone else's long-running job). ``priority`` lists job
        types to prefer, in order, before the age of the job (the worker's lane order).
        """
        now = utcnow()
        with self.write() as c:
            q = (
                "SELECT * FROM jobs WHERE ((state IN ('queued','retry_wait') AND next_run<=?) "
                "OR (state='leased' AND lease_expires<=?))"
            )
            args: list[Any] = [now, now]
            if types:
                q += f" AND type IN ({','.join('?' * len(types))})"
                args += types
            if job_ids is not None:
                if not job_ids:
                    return None
                q += f" AND job_id IN ({','.join('?' * len(job_ids))})"
                args += job_ids
            if index_window is not None and (not types or "index" in types):
                # Only new uploads consume a slot. Already admitted jobs must still poll,
                # recover expired leases and retry even when the window is full. Count
                # and lease in this same write transaction across concurrent workers.
                active = c.execute(
                    "SELECT count(*) FROM jobs WHERE type='index' AND state IN ('leased','retry_wait')"
                ).fetchone()[0]
                if active >= index_window:
                    q += " AND NOT (type='index' AND state='queued')"
            order = "next_run, created_at"
            if priority:
                order = (
                    "CASE type "
                    + " ".join(f"WHEN ? THEN {i}" for i in range(len(priority)))
                    + f" ELSE {len(priority)} END, "
                    + order
                )
                args += priority
            q += f" ORDER BY {order} LIMIT 1"
            r = c.execute(q, args).fetchone()
            if not r:
                return None
            c.execute(
                "UPDATE jobs SET state='leased', lease_owner=?, lease_expires=?, "
                "attempts=attempts+1, updated_at=? WHERE job_id=?",
                (owner, in_seconds(lease_s), now, r["job_id"]),
            )
            r = c.execute("SELECT * FROM jobs WHERE job_id=?", (r["job_id"],)).fetchone()
        return _job_dict(r)

    def finish_job(
        self,
        job_id: str,
        owner: str,
        state: JobState,
        *,
        result: dict | None = None,
        error_code: str | None = None,
        error: str | None = None,
        delay_s: float = 0,
        refund_attempt: bool = False,
        outage: bool = False,
    ) -> bool:
        """Transition a leased job. Returns False if the lease was lost (stale worker).

        ``outage`` records that this try ended in a dependency outage: it counts in ``outages``
        and refunds the attempt (migration 0009)."""
        with self.write() as c:
            r = c.execute("SELECT lease_owner,state FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            if not r or r["state"] != "leased" or r["lease_owner"] != owner:
                return False
            c.execute(
                "UPDATE jobs SET state=?, lease_owner=NULL, lease_expires=NULL, error_code=?, "
                "error=?, result_json=COALESCE(?, result_json), next_run=?, updated_at=?, "
                "attempts=attempts-?, outages=outages+? WHERE job_id=?",
                (
                    state.value,
                    error_code,
                    error,
                    json.dumps(result, default=str) if result is not None else None,
                    in_seconds(delay_s) if delay_s else utcnow(),
                    utcnow(),
                    1 if refund_attempt or outage else 0,
                    1 if outage else 0,
                    job_id,
                ),
            )
        return True

    def extend_lease(self, job_id: str, owner: str, lease_s: float) -> bool:
        with self.write() as c:
            cur = c.execute(
                "UPDATE jobs SET lease_expires=?, updated_at=? WHERE job_id=? AND state='leased' "
                "AND lease_owner=?",
                (in_seconds(lease_s), utcnow(), job_id, owner),
            )
        return cur.rowcount == 1

    def requeue_job(
        self,
        job_id: str,
        *,
        min_age_s: float = 0.0,
        states: tuple[str, ...] = ("permanent_failure",),
    ) -> bool:
        """Retry a finished job (default: a permanently failed one). ``min_age_s`` keeps a
        flood of identical requests from hammering a source: only jobs whose last update is at
        least that old are revived."""
        cutoff = in_seconds(-min_age_s) if min_age_s else utcnow()
        marks = ",".join("?" * len(states))
        sql = (
            "UPDATE jobs SET state='queued', attempts=0, outages=0, error_code=NULL, error=NULL, "  # noqa: S608
            "next_run=?, updated_at=? WHERE job_id=? AND updated_at<=? "
            "AND (owner_uid IS NULL OR owner_uid=anrl_uid()) "
            f"AND state IN ({marks})"
        )
        with self.write() as c:
            cur = c.execute(sql, (utcnow(), utcnow(), job_id, cutoff, *states))
        return cur.rowcount == 1

    def jobs_summary(self) -> dict[str, Any]:
        with self.read() as c:
            by_state = {
                r["state"]: r["n"]
                for r in c.execute("SELECT state, COUNT(*) AS n FROM jobs GROUP BY state")
            }
            oldest = c.execute(
                "SELECT MIN(created_at) AS t FROM jobs WHERE state IN ('queued','retry_wait','leased')"
            ).fetchone()["t"]
        return {"by_state": by_state, "oldest_open": oldest}

    # -- observations ------------------------------------------------------------------
    def record_observation(
        self,
        event_id: str,
        *,
        action: str,
        read_scope: str = "unknown",
        paper_id: str | None = None,
        version_id: str | None = None,
        identifier: str | None = None,
        project: str | None = None,
        agent: str | None = None,
        task_id: str | None = None,
        source_url: str | None = None,
        locator: str | None = None,
        observed_at: str | None = None,
    ) -> bool:
        """Idempotent. Returns True if the event was new, False if it was a duplicate."""
        now = utcnow()
        key = ident_key(identifier)
        with self.write() as c:
            if paper_id is None and key is not None:
                # resolved inside the writing transaction: a paper committed a moment ago cannot
                # be missed (a later upsert would otherwise be the only chance to link it)
                ns, _, value = key.partition(":")
                hit = c.execute(
                    "SELECT paper_id FROM identifiers WHERE namespace=? AND value=?", (ns, value)
                ).fetchone()
                paper_id = hit[0] if hit else None
            facts = (
                paper_id,
                version_id,
                identifier,
                project,
                agent,
                task_id,
                source_url,
                action,
                read_scope,
                locator,
            )
            cur = c.execute(
                "INSERT INTO observations (event_id,paper_id,version_id,identifier,project,"
                "agent,task_id,source_url,action,read_scope,locator,observed_at,created_at,ident_key) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(owner_uid,event_id) DO NOTHING",
                (event_id, *facts, observed_at or now, now, key),
            )
            if cur.rowcount:
                return True
            previous = c.execute(
                "SELECT paper_id,version_id,identifier,project,agent,task_id,source_url,action,read_scope,locator "
                "FROM observations WHERE owner_uid=anrl_uid() AND event_id=?",
                (event_id,),
            ).fetchone()
            if tuple(previous) != facts:
                raise LibraryError(
                    "idempotency_conflict", "event_id already used for a different observation"
                )
            return False

    def observations_for(self, paper_id: str) -> list[dict[str, Any]]:
        with self.read() as c:
            rows = c.execute(
                "SELECT * FROM observations WHERE paper_id=? ORDER BY observed_at", (paper_id,)
            ).fetchall()
        return [dict(r) for r in rows]

    # -- annotations (ADR 0009) ---------------------------------------------------------------
    def insert_annotation(
        self,
        row: dict[str, Any],
        fts_text: str,
        *,
        allow_revert: bool = False,
        implicit_version: bool = False,
    ) -> tuple[dict[str, Any], bool]:
        """Append a note. Returns ``(row, created)``; an existing idempotency key returns that row.

        The revision counter and ``supersedes`` follow (paper, version, kind, agent, model): a
        second note of the same author for the same version is a new revision of the first.
        The key check, the content-conflict check and the insert are one transaction. With
        ``allow_revert`` (a content-derived key), saving content that an earlier revision had, and
        that a later revision has replaced, stores a new revision instead of returning the old one.
        """
        with self.write() as c:
            prev = c.execute(
                "SELECT * FROM annotations WHERE owner_uid=anrl_uid() AND paper_id=? AND version_id IS ?"
                " AND kind=? AND agent IS ? AND model IS ? ORDER BY revision DESC LIMIT 1",
                (row["paper_id"], row["version_id"], row["kind"], row["agent"], row["model"]),
            ).fetchone()
            dup = c.execute(
                "SELECT * FROM annotations WHERE owner_uid=anrl_uid() AND idempotency_key=?",
                (row["idempotency_key"],),
            ).fetchone()
            if dup is not None:
                if allow_revert:
                    fields: tuple[str, ...] = ("paper_id", "content_json", "evidence_origins_json")
                else:
                    # An unpinned retry keeps the originally selected artifact, even after a new edition.
                    fields = tuple(k for k in row if not (implicit_version and k == "version_id"))
                if any(dup[k] != row[k] for k in fields):
                    raise IdempotencyConflict(row["idempotency_key"])
                superseded = prev is not None and prev["annotation_id"] != dup["annotation_id"]
                if not (allow_revert and superseded):
                    return _annotation_dict(dup), False
                if (
                    prev["content_json"] == row["content_json"]
                    and prev["evidence_origins_json"] == row["evidence_origins_json"]
                ):  # already stored
                    return _annotation_dict(prev), False
                row = {
                    **row,
                    "idempotency_key": hashlib.blake2b(
                        f"{row['idempotency_key']}\x1f{prev['annotation_id']}".encode(),
                        digest_size=16,
                    ).hexdigest(),
                }
            revision = (prev["revision"] + 1) if prev else 1
            now = utcnow()
            full = {
                **row,
                "annotation_id": new_id(),
                "revision": revision,
                "supersedes": prev["annotation_id"] if prev else None,
                "created_at": now,
            }
            cols = ",".join(full)
            c.execute(
                f"INSERT INTO annotations ({cols}) VALUES ({','.join('?' * len(full))})",  # noqa: S608
                tuple(full.values()),
            )
            if has_table(c, "annotations_fts"):
                c.execute(
                    "INSERT INTO annotations_fts (text, annotation_id, kind) VALUES (?,?,?)",
                    (fts_text, full["annotation_id"], row["kind"]),
                )
            stored = c.execute(
                "SELECT * FROM annotations WHERE annotation_id=?", (full["annotation_id"],)
            ).fetchone()
        return _annotation_dict(stored), True

    def annotations_for_paper(
        self,
        paper_id: str,
        *,
        kind: str | None = None,
        version_id: str | None = None,
        include_history: bool = False,
    ) -> list[dict[str, Any]]:
        """Notes of a paper, oldest first. By default only the newest revision of each author."""
        sql = "SELECT * FROM annotations WHERE paper_id=?"
        args: list[Any] = [paper_id]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        if version_id:
            sql += " AND version_id=?"
            args.append(version_id)
        if not include_history:
            sql += " AND NOT EXISTS (SELECT 1 FROM annotations b WHERE b.supersedes=annotations.annotation_id)"
        sql += " ORDER BY rowid"
        with self.read() as c:
            return [_annotation_dict(r) for r in c.execute(sql, args)]

    def search_annotations(
        self,
        terms: list[str],
        *,
        kind: str | None,
        basis: str | None,
        project: str | None,
        limit: int,
    ) -> tuple[list[dict[str, Any]], str]:
        """Keyword search over the newest revisions. Returns ``(rows, method)`` where method is
        ``fts5`` (trigram index) or ``like`` (a term shorter than three characters, or no FTS5)."""
        filters = ""
        fargs: list[Any] = []
        if kind:
            filters += " AND a.kind=?"
            fargs.append(kind)
        if basis:
            filters += " AND a.basis=?"
            fargs.append(basis)
        if project:
            filters += " AND a.project=?"
            fargs.append(project)
        current = " AND NOT EXISTS (SELECT 1 FROM annotations b WHERE b.supersedes=a.annotation_id)"
        with self.read() as c:
            use_fts = has_table(c, "annotations_fts") and all(len(t) >= 3 for t in terms)
            if use_fts:
                match = " ".join('"' + t.replace('"', '""') + '"' for t in terms)
                rows = c.execute(
                    "SELECT a.*, p.title AS paper_title FROM annotations_fts f"  # noqa: S608
                    " JOIN annotations a ON a.annotation_id=f.annotation_id"
                    " JOIN papers p ON p.paper_id=a.paper_id"
                    f" WHERE annotations_fts MATCH ?{filters}{current} ORDER BY f.rank LIMIT ?",
                    [match, *fargs, limit],
                ).fetchall()
                return [_annotation_dict(r) for r in rows], "fts5"
            like = ""
            largs: list[Any] = []
            for t in terms:
                esc = t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                like += " AND (a.content_json LIKE ? ESCAPE '\\' OR p.title LIKE ? ESCAPE '\\')"
                largs += [f"%{esc}%", f"%{esc}%"]
            rows = c.execute(
                "SELECT a.*, p.title AS paper_title FROM annotations a"  # noqa: S608
                " JOIN papers p ON p.paper_id=a.paper_id"
                f" WHERE 1=1{like}{filters}{current} ORDER BY a.rowid DESC LIMIT ?",
                [*largs, *fargs, limit],
            ).fetchall()
        return [_annotation_dict(r) for r in rows], "like"

    # -- misc ------------------------------------------------------------------------------
    def archive_bytes(self) -> int:
        """Bytes held by the archive: distinct files only (a file shared by versions counts once)."""
        with self.read() as c:
            r = c.execute(
                "SELECT COALESCE(SUM(size_bytes), 0) FROM "
                "(SELECT digest, MAX(size_bytes) AS size_bytes FROM versions "
                "WHERE digest IS NOT NULL GROUP BY digest)"
            ).fetchone()
        return int(r[0])

    def counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        with self.read() as c:
            for t in ("papers", "versions", "index_documents", "observations", "jobs"):
                out[t] = c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608
        return out

    # -- library identity and relocation (ADR 0011 D9) --------------------------------------
    def library_id(self, *, here: bool = False) -> str:
        """``here``: refuse a library that ``relocate`` marked as moving or moved."""
        with self.read() as c:
            if here:
                _refuse_if_moved(c)
            r = c.execute("SELECT value FROM library_meta WHERE key='library_id'").fetchone()
        return str(r[0])

    def relocation(self) -> dict[str, str] | None:
        """``{"state": "moving" | "placing" | "moved", "target": NEW_HOME}`` once ``relocate``
        marked this registry, else None."""
        with self.read() as c:
            return _relocation(c)

    def set_meta(self, key: str, value: str | None, *, allow_moving: bool = False) -> None:
        """Set (or, with ``None``, remove) one ``library_meta`` entry."""
        with self.write(allow_moving=allow_moving) as c:
            if value is None:
                c.execute("DELETE FROM library_meta WHERE key=?", (key,))
            else:
                c.execute(
                    "INSERT INTO library_meta (key,value,updated_at) VALUES (?,?,?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                    "updated_at=excluded.updated_at",
                    (key, value, utcnow()),
                )

    def backup_to(self, dest: Path) -> None:
        with closing(self._open()) as conn:
            copy_registry(conn, dest)


# INDEXED BY: without ANALYZE statistics the planner prefers observations_paper and scans every
# orphan (10 ms per upsert at 100k orphans, against 0.3 ms through the partial index); a test pins it
_LINK_ORPHANS_SQL = (
    "UPDATE observations INDEXED BY observations_orphans SET paper_id=? "
    "WHERE paper_id IS NULL AND ident_key IN "
    "(SELECT namespace || ':' || value FROM identifiers WHERE paper_id=?)"
)


def ident_key(identifier: str | None) -> str | None:
    """``namespace:value`` of a paper identifier as an agent may have written it (URL, version
    suffix, any case), or None when it is not a recognisable identifier."""
    if not identifier:
        return None
    from .identifiers import InvalidIdentifier, identity_key, parse_identifier

    try:
        return identity_key(parse_identifier(identifier))
    except InvalidIdentifier:
        return None


def _backfill_ident_keys(conn: sqlite3.Connection) -> None:
    """Migration 0004: key and link every existing observation (the old scan skipped most)."""
    rows = conn.execute(
        "SELECT event_id, identifier FROM observations WHERE identifier IS NOT NULL"
    ).fetchall()
    for r in rows:
        key = ident_key(r[1])
        if key is not None:
            conn.execute("UPDATE observations SET ident_key=? WHERE event_id=?", (key, r[0]))
    conn.execute(
        "UPDATE observations SET paper_id = (SELECT i.paper_id FROM identifiers i "
        "WHERE i.namespace || ':' || i.value = observations.ident_key) "
        "WHERE paper_id IS NULL AND ident_key IN (SELECT namespace || ':' || value FROM identifiers)"
    )


def _relocation(c: sqlite3.Connection) -> dict[str, str] | None:
    rows = dict(
        c.execute(
            "SELECT key, value FROM library_meta WHERE key IN ('moving_to','move_stage','moved_to')"
        ).fetchall()
    )
    if rows.get("moved_to"):
        return {"state": "moved", "target": rows["moved_to"]}
    if rows.get("moving_to"):
        return {"state": rows.get("move_stage") or "moving", "target": rows["moving_to"]}
    return None


def _refuse_if_moved(c: sqlite3.Connection) -> None:
    mark = _relocation(c)
    if mark is not None:
        raise LibraryMoved(mark["target"], done=mark["state"] == "moved")


def _split_sql(script: str) -> list[str]:
    """Split SQL at complete statements, including multi-statement trigger bodies."""
    statements: list[str] = []
    start = 0
    for delimiter in re.finditer(";", script):
        end = delimiter.end()
        statement = script[start:end]
        if sqlite3.complete_statement(statement):
            statements.append(statement)
            start = end
    # A valid final statement need not have a trailing semicolon (e.g. migration 0008).
    if tail := script[start:].strip():
        statements.append(tail)
    return statements


def dates_of_record(record: PaperRecord) -> list[PaperDate]:
    """Typed dates of a record; a bare ``published`` (no typed dates) counts as a publication date."""
    if record.dates:
        return list(record.dates)
    if record.published:
        return [PaperDate(kind="publication", value=record.published)]
    return []


def _version_date(version: dict[str, Any], dates: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The date the *source* gives for this archived version, when it gave one."""
    meta = version.get("metadata") or {}
    if meta.get("source_kind") and (reported := normalise_date(meta.get("updated_at"))):
        return {
            "date": reported[0],
            "precision": reported[1],
            "source": meta.get("updated_at_source")
            or meta.get("date_source")
            or version["source_url"],
        }
    label = version.get("version_label")
    for d in dates:
        if (
            d["kind"] == "arxiv_version"
            and d["detail"] == label
            and version.get("source") == "arxiv"
        ):
            return {"date": d["date"], "precision": d["precision"], "source": d["source"]}
    if label == "v1" and version.get("source") == "arxiv":
        for d in dates:
            if d["kind"] == "preprint_v1":
                return {"date": d["date"], "precision": d["precision"], "source": d["source"]}
    return None


def set_journal_mode(conn: sqlite3.Connection, want: str) -> None:
    """Switch the journal mode only when it differs, and wait out a concurrent switch.

    Changing to WAL needs a lock that ``busy_timeout`` does not cover: two processes opening a
    brand-new database at once (two agents starting together) made the second fail at once with
    "database is locked". Reading the current mode needs no lock, and the switch is retried
    for as long as the connection's busy timeout.
    """
    deadline = time.monotonic() + conn.execute("PRAGMA busy_timeout").fetchone()[0] / 1000
    while True:
        try:
            if conn.execute("PRAGMA journal_mode").fetchone()[0].upper() != want:
                conn.execute(f"PRAGMA journal_mode={want}")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or time.monotonic() > deadline:
                raise
            time.sleep(0.05)


def has_table(c: sqlite3.Connection, name: str) -> bool:
    return c.execute("SELECT 1 FROM sqlite_master WHERE name=?", (name,)).fetchone() is not None


def _annotation_dict(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["content"] = json.loads(d.pop("content_json"))
    d["evidence_origins"] = json.loads(d.pop("evidence_origins_json"))
    d["generated"] = bool(d["generated"])
    return d


def _create_annotations_fts(conn: sqlite3.Connection) -> None:
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS annotations_fts USING fts5("
            "text, annotation_id UNINDEXED, kind UNINDEXED, tokenize='trigram')"
        )
    except sqlite3.OperationalError as e:  # FTS5 or the trigram tokenizer not compiled in
        log.warning("annotation keyword search falls back to LIKE: %s", e)


def _version_dict(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    if not d["digest"]:
        d.pop("media_type", None)
    d["warnings"] = json.loads(d.pop("warnings_json") or "[]")
    d["metadata"] = json.loads(d.pop("metadata_json") or "{}")
    return d


def _job_dict(r: sqlite3.Row) -> dict[str, Any]:
    d = dict(r)
    d["payload"] = json.loads(d.pop("payload_json"))
    rj = d.pop("result_json")
    d["result"] = json.loads(rj) if rj else None
    return d
