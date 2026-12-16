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
from ..library import Library
from . import policy

SCHEMA = """
CREATE TABLE IF NOT EXISTS installation(library TEXT PRIMARY KEY, format INTEGER);
CREATE TABLE IF NOT EXISTS accounts(id TEXT PRIMARY KEY,closed TEXT,spent INTEGER DEFAULT 0,estimated INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY,account TEXT,request TEXT,spec TEXT,revision TEXT,
    state TEXT DEFAULT 'running',local INTEGER DEFAULT 0,epoch INTEGER DEFAULT 0,answer TEXT,
    UNIQUE(account,request));
CREATE TABLE IF NOT EXISTS usage(account TEXT,event TEXT,role TEXT,actual INTEGER,estimate INTEGER,
    PRIMARY KEY(account,event));
CREATE TABLE IF NOT EXISTS grants(id TEXT PRIMARY KEY,account TEXT,run TEXT,role TEXT,model TEXT,
    process TEXT,ended INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS works(run TEXT,id TEXT,metadata TEXT,reason TEXT,local INTEGER,
    state TEXT DEFAULT 'pending',intake TEXT DEFAULT 'pending',error TEXT,hash TEXT,
    paper TEXT,version TEXT,job TEXT,retry REAL DEFAULT 0,attempt INTEGER DEFAULT 0,
    PRIMARY KEY(run,id));
CREATE TABLE IF NOT EXISTS events(run TEXT,kind TEXT,payload TEXT,at TEXT DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS routes(run TEXT,id TEXT,spec TEXT,state TEXT,receipt TEXT,result TEXT,
    PRIMARY KEY(run,id));
CREATE TABLE IF NOT EXISTS pacing(provider TEXT PRIMARY KEY,until REAL,delay REAL);
"""


class Scope(Strict):
    project: policy.Name
    workflow: policy.Profile
    question: str = Field(min_length=1, max_length=4000)
    cutoff: str
    exclusions: list[str] = Field(default_factory=list)
    cohort: policy.Name = "main"
    providers: list[policy.Name] = Field(default_factory=list)


def install(lib: Library, expected: str) -> None:
    require(policy.read(lib)[0].library_id == expected, "wrong_library")
    root = policy.root(lib)
    for d in (root, root / "staging"):
        d.mkdir(mode=0o700, exist_ok=True)
        _private(d)
    with transaction(lib, init=True) as c:
        c.executescript(SCHEMA)
        c.execute("BEGIN IMMEDIATE")
        c.execute(
            "INSERT INTO installation SELECT ?,2 WHERE NOT EXISTS(SELECT 1 FROM installation)",
            (expected,),
        )
        _check(c, lib)


def _private(path: Path) -> None:
    s = path.lstat()
    require(
        stat.S_ISDIR(s.st_mode) and s.st_uid == os.getuid() and not s.st_mode & 0o077,
        "unsafe_ledger",
    )


def _check(c: sqlite3.Connection, lib: Library) -> None:
    require(
        [tuple(r) for r in c.execute("SELECT * FROM installation")]
        == [(lib.registry.library_id(), 2)],
        "wrong_installation",
    )


@contextmanager
def transaction(lib: Library, *, init: bool = False) -> Iterator[sqlite3.Connection]:
    root = policy.root(lib)
    require(root.is_dir(), "not_installed")
    _private(root)
    _private(root / "staging")
    path = root / "ledger.sqlite"
    require(not path.is_symlink() and (init or path.is_file()), "not_installed")
    c = sqlite3.connect(path, timeout=30)
    c.row_factory = sqlite3.Row
    try:
        c.execute("PRAGMA synchronous=FULL")
        if not init:
            _check(c, lib)
            c.execute("BEGIN IMMEDIATE")
        yield c
        c.commit()
    finally:
        c.close()


def log(c: sqlite3.Connection, run: str, kind: str, **facts: Any) -> None:
    c.execute("INSERT INTO events(run,kind,payload) VALUES(?,?,?)", (run, kind, json.dumps(facts)))


def open_run(lib: Library, issuer: str, task: str, request: str, spec: Scope) -> str:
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
        spec.project in p.projects
        and spec.workflow in p.workflows
        and set(spec.providers) <= set(p.providers),
        "not_authorized",
    )
    account = digest([issuer, p.library_id, task])
    with transaction(lib) as c:
        row = c.execute(
            "SELECT * FROM runs WHERE account=? AND request=?", (account, request)
        ).fetchone()
        if row:
            require(json.loads(row["spec"]) == spec.model_dump(), "request_conflict")
            return str(row["id"])
        c.execute("INSERT OR IGNORE INTO accounts(id) VALUES(?)", (account,))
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
        return run


def access(lib: Library, c: sqlite3.Connection, run: str, mode: str = "observe") -> dict[str, Any]:
    row = c.execute(
        "SELECT r.*,a.closed,a.spent,a.estimated FROM runs r JOIN accounts a ON a.id=r.account WHERE r.id=?",
        (run,),
    ).fetchone()
    require(row, "unknown_run")
    p, a = policy.read(lib)
    s = Scope.model_validate_json(row["spec"])
    require(
        s.project in p.projects
        and s.workflow in p.workflows
        and set(s.providers) <= set(p.providers),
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
        row = c.execute("SELECT account,state FROM runs WHERE id=?", (run,)).fetchone()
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
        r = c.execute("SELECT account FROM runs WHERE id=?", (run,)).fetchone()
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
        from ..errors import LibraryError

        try:
            budget = policy.read(lib)[0].token_budget
        except LibraryError:
            budget = None
        if budget:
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


def identity(pid: int) -> str:
    boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    statline = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return json.dumps([pid, boot, statline[19]])


def reserve(
    lib: Library, run: str, role: Literal["scout", "review", "review_scout"], model: str
) -> str:
    with transaction(lib) as c:
        r = access(lib, c, run, "explore")
        a = r["agents"]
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
        grant = secrets.token_hex(24)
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
                "UPDATE grants SET process=? WHERE id=? AND process IS NULL AND ended=0",
                (identity(pid), grant),
            ).rowcount,
            "invalid_grant",
        )


def reconcile(lib: Library, grant: str, *, confirmed_unlaunched: bool = False) -> None:
    with transaction(lib) as c:
        row = c.execute("SELECT process,run FROM grants WHERE id=?", (grant,)).fetchone()
        require(row, "invalid_grant")
        if row[0]:
            with suppress(FileNotFoundError):
                require(identity(json.loads(row[0])[0]) != row[0], "still_running")
        else:
            require(confirmed_unlaunched, "unknown_exit")
        c.execute("UPDATE grants SET ended=1 WHERE id=?", (grant,))
        log(c, row[1], "exit", grant=grant)
