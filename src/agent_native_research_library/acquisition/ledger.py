"""Short SQLite transactions. Host identity, usage events and process exits are not MCP inputs."""

import json
import os
import secrets
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from ..autonomy import Strict, digest, require
from ..errors import LibraryError
from ..library import Library
from ..storage import data_dir, data_file, shared
from . import policy

FORMAT = 4

SCHEMA = """
CREATE TABLE IF NOT EXISTS installation(library TEXT PRIMARY KEY, format INTEGER);
CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY,owner_uid INTEGER NOT NULL,closed TEXT,spent INTEGER DEFAULT 0,estimated INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,account TEXT,request TEXT,spec TEXT,revision TEXT,
    state TEXT DEFAULT 'running',local INTEGER DEFAULT 0,epoch INTEGER DEFAULT 0,answer TEXT,
    UNIQUE(account,request));
CREATE TABLE IF NOT EXISTS usage(account TEXT,event TEXT,role TEXT,actual INTEGER,estimate INTEGER,
    PRIMARY KEY(account,event));
CREATE TABLE IF NOT EXISTS stops(account TEXT PRIMARY KEY,budget INTEGER);
CREATE TABLE IF NOT EXISTS queue(id TEXT PRIMARY KEY,account TEXT,run TEXT,role TEXT,model TEXT,grant_id TEXT);
CREATE TABLE IF NOT EXISTS grants(id TEXT PRIMARY KEY,account TEXT,run TEXT,role TEXT,model TEXT,
    process TEXT,ended INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS works(run TEXT,id TEXT,metadata TEXT,reason TEXT,local INTEGER,
    state TEXT DEFAULT 'pending',intake TEXT DEFAULT 'pending',error TEXT,hash TEXT,
    paper TEXT,version TEXT,job TEXT,representation_gap TEXT,retry REAL DEFAULT 0,attempt INTEGER DEFAULT 0,
    basis TEXT,PRIMARY KEY(run,id));
CREATE TABLE IF NOT EXISTS decisions(run TEXT,id TEXT,group_id TEXT,withdrawn INTEGER,reason TEXT,PRIMARY KEY(run,id));
CREATE TABLE IF NOT EXISTS events(run TEXT,kind TEXT,payload TEXT,at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE INDEX IF NOT EXISTS events_run_kind ON events(run,kind);
CREATE INDEX IF NOT EXISTS works_run ON works(run);
CREATE TABLE IF NOT EXISTS routes(run TEXT,id TEXT,spec TEXT,state TEXT,receipt TEXT,result TEXT,
    PRIMARY KEY(run,id));
CREATE TABLE IF NOT EXISTS pressure(id INTEGER PRIMARY KEY,blocked INTEGER);
CREATE TABLE IF NOT EXISTS pacing(provider TEXT PRIMARY KEY,until REAL,delay REAL);
"""


class Scope(Strict):
    project: policy.Name = "default"
    workflow: policy.Profile
    question: str = Field(min_length=1, max_length=4000)
    cutoff: str
    exclusions: list[str] = Field(default_factory=list)
    cohort: policy.Name = "main"
    parent: policy.Name | None = None
    providers: list[policy.Name] = Field(default_factory=list)


def install(lib: Library, expected: str) -> None:
    require(lib.registry.library_id() == expected, "wrong_library")
    policy.read(lib)
    root = policy.root(lib)
    for d in (root, root / "staging"):
        data_dir(d, lib.cfg.home)
        _check_dir(d, lib.cfg.home)
    with transaction(lib, init=True) as c:
        # Never turn an install into an implicit upgrade or mutate a stale ledger.
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table'").fetchone():
            for statement in SCHEMA.split(";"):
                if statement.strip():
                    c.execute(statement)
            c.execute("INSERT INTO installation VALUES(?,?)", (expected, FORMAT))
        _check(c, lib)


def _check_dir(path: Path, home: Path) -> None:
    s = path.lstat()
    require(
        (shared(path) and s.st_gid == home.stat().st_gid)
        if shared(home)
        else (stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o077),
        "unsafe_ledger",
    )


def _check(c: sqlite3.Connection, lib: Library, *, moving: bool = False) -> None:
    """Under the ledger's writer lock. Only ``relocate`` still opens the ledger of a home that it
    has marked: it takes this lock to copy, so a write that passed this check before the mark is
    finished by then and copied."""
    require(
        [tuple(r) for r in c.execute("SELECT * FROM installation")]
        == [(lib.registry.library_id(here=not moving), FORMAT)],
        "wrong_installation",
    )


@contextmanager
def transaction(
    lib: Library, *, init: bool = False, moving: bool = False
) -> Iterator[sqlite3.Connection]:
    root = policy.root(lib)
    require(root.is_dir(), "not_installed")
    _check_dir(root, lib.cfg.home)
    _check_dir(root / "staging", lib.cfg.home)
    path = root / "ledger.sqlite"
    require(not path.is_symlink() and (init or path.is_file()), "not_installed")
    c = sqlite3.connect(path, timeout=30)
    data_file(path, 0o600)
    c.create_function("anrl_uid", 0, lambda: lib.actor_uid)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA synchronous=FULL")
        if not init:
            c.execute("BEGIN IMMEDIATE")
            _check(c, lib, moving=moving)
        yield c
        c.commit()
    except sqlite3.OperationalError as exc:
        if "locked" in str(exc) or "busy" in str(exc):
            raise LibraryError("busy", "Retry ledger operation") from exc
        raise
    finally:
        c.close()


def log(c: sqlite3.Connection, run: str, kind: str, **facts: Any) -> None:
    c.execute("INSERT INTO events(run,kind,payload) VALUES(?,?,?)", (run, kind, json.dumps(facts)))


def label(lib: Library, run: str) -> str:
    """Stable public receipt namespace; never a lookup key or a capability."""
    return "aq-" + digest(["acquisition-label", lib.registry.library_id(), lib.actor_uid, run])[:24]


def account_id(lib: Library, c: sqlite3.Connection, issuer: str, task: str) -> str:
    key = [issuer, lib.registry.library_id(), task]
    old = digest(key)
    if c.execute("SELECT 1 FROM accounts WHERE id=? AND owner_uid=anrl_uid()", (old,)).fetchone():
        return old
    return digest([lib.actor_uid, *key])


def open_run(
    lib: Library,
    issuer: str,
    task: str,
    request: str,
    spec: Scope,
    *,
    enrollment: tuple[int, list[str]] | None = None,
) -> str:
    """Host-only: issuer/task come from authenticated launcher, never model input."""
    p, a = policy.read(lib)
    require(
        issuer.strip()
        and task.strip()
        and request.strip()
        and date.fromisoformat(spec.cutoff) <= date.today(),
        "invalid_scope",
    )
    require(
        spec.workflow in p.workflows and set(spec.providers) <= set(p.providers),
        "not_authorized",
    )
    from ..novelty import project_label

    project_label(spec.project)
    require(
        date.fromisoformat(spec.cutoff).isoformat() == spec.cutoff and spec.question.strip(),
        "invalid_scope",
    )
    with transaction(lib) as c:
        account = account_id(lib, c, issuer, task)
        row = c.execute(
            "SELECT * FROM runs WHERE account=? AND request=?", (account, request)
        ).fetchone()
        if row:
            require(json.loads(row["spec"]) == spec.model_dump(), "request_conflict")
            return str(row["id"])
        if spec.parent:
            prior = access(lib, c, spec.parent, "read")
            require(
                prior["scope"].project == spec.project
                and prior["scope"].cohort == spec.cohort
                and prior["answer"],
                "invalid_parent",
            )
        c.execute("INSERT OR IGNORE INTO accounts(id,owner_uid) VALUES(?,anrl_uid())", (account,))
        require(
            not c.execute("SELECT closed FROM accounts WHERE id=?", (account,)).fetchone()[0],
            "account_closed",
        )
        run = secrets.token_hex(32)
        rev = digest([p.model_dump(), a.model_dump()])
        c.execute(
            "INSERT INTO runs(id,account,request,spec,revision) VALUES(?,?,?,?,?)",
            (run, account, request, spec.model_dump_json(), rev),
        )
        log(
            c,
            run,
            "opened",
            revision=rev,
            budget=p.token_budget,
            limit=a.scout.max_parallel,
            target=p.workflows[spec.workflow].min_papers,
        )
        if enrollment is not None:
            protocol, queries = enrollment
            log(c, run, "owner_enrolled", task=task, queries=queries, protocol=protocol)
            log(c, run, "refusals_reviewed")  # nothing of an earlier release to look at
        return run


def access(lib: Library, c: sqlite3.Connection, run: str, mode: str = "observe") -> dict[str, Any]:
    row = c.execute(
        "SELECT r.*,a.owner_uid,a.closed,a.spent,a.estimated FROM runs r JOIN accounts a ON a.id=r.account WHERE a.owner_uid=anrl_uid() AND r.id=?",
        (run,),
    ).fetchone()
    require(row, "unknown_run")
    s = Scope.model_validate_json(row["spec"])
    if mode == "reconcile":
        return dict(row) | dict(scope=s)
    p, a = policy.read(lib)
    require(
        s.workflow in p.workflows and set(s.providers) <= set(p.providers),
        "revoked",
    )
    state = row["state"]
    if mode != "observe":
        require(state != "cancelled" and row["closed"] != "cancelled", "cancelled")
    if mode in ("explore", "transfer"):
        require(state == "running" or (mode == "transfer" and state == "finished"), "not_running")
    if mode == "explore":
        require(
            not row["closed"] and row["spent"] + row["estimated"] < p.token_budget, "budget_reached"
        )
    return dict(row) | dict(policy=p, agents=a, scope=s)


def control(lib: Library, run: str, action: Literal["pause", "resume", "cancel"]) -> None:
    with transaction(lib) as c:
        row = c.execute(
            "SELECT account,state FROM runs WHERE id=? AND account IN (SELECT id FROM accounts WHERE owner_uid=anrl_uid())",
            (run,),
        ).fetchone()
        require(row, "unknown_run")
        if action == "cancel":
            c.execute("UPDATE accounts SET closed='cancelled' WHERE id=?", (row[0],))
            c.execute("UPDATE runs SET state='cancelled' WHERE account=?", (row[0],))
        else:
            access(lib, c, run, "read")
            require(
                (row[1], action) in [("running", "pause"), ("paused", "resume")],
                "invalid_transition",
            )
            c.execute(
                "UPDATE runs SET state=? WHERE id=?",
                ("paused" if action == "pause" else "running", run),
            )
        log(c, run, action)


class Usage(Strict):
    """Non-overlapping provider components; omit already inclusive cache/reasoning fields."""

    inputs: int = Field(ge=0)
    outputs: int = Field(ge=0)
    extra_cache: int = Field(default=0, ge=0)
    extra_reasoning: int = Field(default=0, ge=0)

    @classmethod
    def claude(cls, report: dict[str, Any]) -> "Usage":
        return cls(
            inputs=report["input_tokens"],
            outputs=report["output_tokens"],
            extra_cache=report.get("cache_creation_input_tokens", 0)
            + report.get("cache_read_input_tokens", 0),
        )

    @classmethod
    def pi(cls, report: dict[str, Any]) -> "Usage":
        return cls(
            inputs=report["input"],
            outputs=report["output"],
            extra_cache=report.get("cacheRead", 0) + report.get("cacheWrite", 0),
        )


def observe(
    lib: Library,
    run: str,
    event: str,
    role: str,
    actual: Usage | None = None,
    estimate: int | None = None,
    *,
    correction: bool = False,
) -> None:
    """One key per physical call (or cumulative stream); replace, never sum, snapshots."""
    require(
        event and role and (estimate is None or type(estimate) is int and estimate >= 0),
        "invalid_usage",
    )
    total = sum(actual.model_dump().values()) if actual else None
    with transaction(lib) as c:
        r = c.execute(
            "SELECT account FROM runs WHERE id=? AND account IN (SELECT id FROM accounts WHERE owner_uid=anrl_uid())",
            (run,),
        ).fetchone()
        require(r, "unknown_run")
        account = r[0]
        old = c.execute(
            "SELECT * FROM usage WHERE account=? AND event=?", (account, event)
        ).fetchone()
        if old:
            require(old["role"] == role, "usage_conflict")
            if not correction and (
                old["actual"] is not None
                and (total is None or total <= old["actual"])
                or total is None
                and (estimate or 0) <= (old["estimate"] or 0)
            ):
                return
        predicted = None if actual else estimate
        c.execute(
            "INSERT OR REPLACE INTO usage VALUES(?,?,?,?,?)",
            (account, event, role, total, predicted),
        )
        c.execute(
            "UPDATE accounts SET spent=spent+?, estimated=estimated+? WHERE id=?",
            (
                (total or 0) - ((old["actual"] or 0) if old else 0),
                (predicted or 0) - ((old["estimate"] or 0) if old else 0),
                account,
            ),
        )
        try:
            budget = policy.read(lib)[0].token_budget
        except LibraryError:
            budget = None
        if budget:
            c.execute(
                "INSERT OR IGNORE INTO stops SELECT id,? FROM accounts WHERE id=? AND closed IS NULL AND spent+estimated>=?",
                (budget, account, budget),
            )
            c.execute(
                "UPDATE accounts SET closed='budget_reached' WHERE id=? AND closed IS NULL AND spent+estimated>=?",
                (account, budget),
            )
        log(
            c,
            run,
            "usage",
            event=event,
            role=role,
            actual=total,
            estimate=predicted,
            correction=correction,
        )


def extend(lib: Library, run: str) -> None:
    with transaction(lib) as c:
        r = access(lib, c, run, "read")
        budget = r["policy"].token_budget
        previous = c.execute("SELECT budget FROM stops WHERE account=?", (r["account"],)).fetchone()
        require(
            previous
            and r["closed"] == "budget_reached"
            and budget > max(previous[0], r["spent"] + r["estimated"]),
            "increase_required",
        )
        c.execute("DELETE FROM stops WHERE account=?", (r["account"],))
        c.execute("UPDATE accounts SET closed=NULL WHERE id=?", (r["account"],))
        log(c, run, "extended", budget=budget, revision=digest(r["policy"].model_dump()))


def identity(pid: int) -> str:
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    statline = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return json.dumps([pid, boot, statline[19], int(statline[2]), int(statline[3])])


Role = Literal["scout", "review", "review_scout"]


def schedule(lib: Library, run: str, role: Role, model: str, assignment: str) -> str:
    with transaction(lib) as c:
        r = access(lib, c, run, "explore")
        a = r["agents"]
        require(
            assignment
            and (
                (role == "review" and model in a.review.models)
                or (role in ("scout", "review_scout") and model in a.scout.models)
            ),
            "unsupported_assignment",
        )
        ticket = digest([run, assignment])
        c.execute(
            "INSERT OR IGNORE INTO queue(id,account,run,role,model) VALUES(?,?,?,?,?)",
            (ticket, r["account"], run, role, model),
        )
        require(
            tuple(c.execute("SELECT role,model FROM queue WHERE id=?", (ticket,)).fetchone())
            == (role, model),
            "assignment_conflict",
        )
        return ticket


def reserve(lib: Library, run: str, role: Role, model: str, *, ticket: str | None = None) -> str:
    with transaction(lib) as c:
        r = access(lib, c, run, "explore")
        a = r["agents"]
        first = c.execute(
            "SELECT q.id,q.run,q.role,q.model FROM queue q JOIN runs r ON r.id=q.run WHERE q.account=? AND q.grant_id IS NULL AND r.state='running' ORDER BY q.rowid LIMIT 1",
            (r["account"],),
        ).fetchone()
        require(
            (not first and not ticket) or (first and tuple(first) == (ticket, run, role, model)),
            "queue_scout",
        )
        live = [
            x[0]
            for x in c.execute(
                "SELECT role FROM grants WHERE account=? AND ended=0", (r["account"],)
            )
        ]
        if role == "review":
            require(not live and model in a.review.models, "review_unavailable")
        else:
            require(
                role in ("scout", "review_scout") and model in a.scout.models, "unsupported_scout"
            )
            require(
                (role == "scout" and not set(live) - {"scout"})
                or (role == "review_scout" and a.review.allow_scout and "review" in live),
                "wrong_pool",
            )
            require(
                live.count("scout") + live.count("review_scout") < a.scout.max_parallel,
                "queue_scout",
            )
        if role == "review_scout":
            require(
                c.execute(
                    "SELECT 1 FROM grants WHERE run=? AND role='review' AND ended=0", (run,)
                ).fetchone(),
                "wrong_pool",
            )
        grant = secrets.token_hex(24)
        if ticket:
            c.execute("UPDATE queue SET grant_id=? WHERE id=?", (grant, ticket))
        c.execute(
            "INSERT INTO grants(id,account,run,role,model) VALUES(?,?,?,?,?)",
            (grant, r["account"], run, role, model),
        )
        log(
            c,
            run,
            "reserved",
            role=role,
            model=model,
            grant=grant,
            effort=(a.review if role == "review" else a.scout).effort,
        )
        return grant


def bind(lib: Library, grant: str, pid: int) -> None:
    with transaction(lib) as c:
        require(
            c.execute(
                "UPDATE grants SET process=? WHERE id=? AND process IS NULL AND ended=0 AND account IN (SELECT id FROM accounts WHERE owner_uid=anrl_uid())",
                (identity(pid), grant),
            ).rowcount,
            "invalid_grant",
        )


def reconcile(lib: Library, grant: str, *, confirmed_unlaunched: bool = False) -> None:
    with transaction(lib) as c:
        row = c.execute(
            "SELECT process,run FROM grants WHERE id=? AND ended=0 AND account IN (SELECT id FROM accounts WHERE owner_uid=anrl_uid())",
            (grant,),
        ).fetchone()
        require(row, "invalid_grant")
        if row[0]:
            pid, boot, start, group, session = json.loads(row[0])
            if boot == Path("/proc/sys/kernel/random/boot_id").read_text().strip():
                with suppress(FileNotFoundError):
                    require(json.loads(identity(pid))[2] != start, "still_running")
                if session == pid:
                    for path in Path("/proc").glob("[0-9]*/stat"):
                        with suppress(FileNotFoundError, ProcessLookupError):
                            require(
                                int(path.read_text().rsplit(")", 1)[1].split()[3]) != session,
                                "live_descendant",
                            )
        else:
            require(confirmed_unlaunched, "unknown_exit")
        c.execute("UPDATE grants SET ended=1 WHERE id=?", (grant,))
        log(c, row[1], "exit", grant=grant)
