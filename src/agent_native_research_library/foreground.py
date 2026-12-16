"""Foreground host port. No MCP or model-facing grant/finish/settlement API.

Only an operator-integrated host enforcing spend, stream limits, provider timing,
termination and metering may call this port. No such host is installed by default.
"""

import json
import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from . import autonomy as a
from . import prefill as pf
from . import survey_intake
from .autonomy import require
from .errors import LibraryError
from .library import Library
from .prefill import Row
from .session_cache import checksum


class Host(Protocol):
    def verified(self, library: str, project: str) -> bool: ...
    def usage(self) -> dict: ...  # other foreground slots, scouts, downloads, next dispatch, bytes
    def terminated(self, run: str, grant: str) -> bool: ...
    def metered(self, run: str, grant: str) -> dict[str, int] | None: ...
    def enforce(
        self, run: str, grant: dict, deadline: datetime
    ) -> None: ...  # install hard limits; no I/O dispatch


def clock() -> datetime:
    return datetime.now(UTC)


def root_for(lib: Library) -> Path:
    return lib.cfg.home.resolve() / "foreground"


@contextmanager
def ledger(lib: Library) -> Iterator[sqlite3.Connection]:
    root = root_for(lib)
    root.mkdir(mode=0o700, exist_ok=True)
    st = root.lstat()
    require(
        not root.is_symlink() and st.st_uid == os.getuid() and not st.st_mode & 0o077, "unsafe_root"
    )
    c = sqlite3.connect(root / "ledger.sqlite", timeout=10)
    try:
        c.execute("BEGIN IMMEDIATE")
        c.execute("CREATE TABLE IF NOT EXISTS periods(id PRIMARY KEY,state)")
        c.execute(
            "CREATE TABLE IF NOT EXISTS local_files(intent PRIMARY KEY,run,digest,bytes BLOB,accepted,settled)"
        )
        try:
            yield c
        except pf.BacklogPause:
            # Discard refused allocations, but preserve the shared low-water fence.
            for (raw,) in c.execute("SELECT state FROM periods").fetchall():
                budget = json.loads(raw)
                for state in budget["runs"].values():
                    state["throttled"] = True
                budget["throttled"] = True
                save(c, budget)
            c.commit()
            raise
        c.commit()
    finally:
        c.close()


def acknowledge_closed_period(
    lib: Library, budget_id: str, period: str, *, accounting_verified: bool
) -> None:
    """Operator-only acknowledgement; never reopen or refund a period."""
    require(accounting_verified is True, "unverified_accounting")
    with ledger(lib) as c:
        row = c.execute(
            "SELECT state FROM periods WHERE id=?", (a.digest([budget_id, period]),)
        ).fetchone()
        require(row, "unknown_period")
        b = json.loads(row[0])
        require(
            b["closed"] and not any(pf._active(s) for s in b["runs"].values()), "unsettled_period"
        )
        b["reconciled"] = True
        save(c, b)


def configuration(lib: Library, host: Host) -> tuple[a.Foreground | None, str | None]:
    _, policy = a.load(lib)
    if policy is None:
        return None, None
    cfg = policy.foreground
    if (
        not cfg
        or cfg.project not in policy.projects
        or cfg.root != str(root_for(lib))
        or not host.verified(policy.library_id, cfg.project)
    ):
        return None, None
    return cfg, a.digest(policy.model_dump(mode="json"))


def save(c: sqlite3.Connection, state: Row) -> None:
    c.execute("INSERT OR REPLACE INTO periods VALUES(?,?)", (state["id"], json.dumps(state)))


def capture(lib: Library, c: sqlite3.Connection, s: Row, g: Row, now: datetime) -> None:
    cand = s["candidates"][g["candidate"]]
    if "deferred_file" in g or "conflicting_download" in cand or not cand["intents"]:
        return
    i = cand["intents"][-1]
    path = i["payload"]["path"]
    with os.fdopen(survey_intake._open_source(lib, path), "rb") as f:
        data = f.read(min(g["bytes"], lib.cfg.library.max_pdf_bytes) + 1)
    if (
        not data.startswith(b"%PDF-")
        or len(data) > min(g["bytes"], lib.cfg.library.max_pdf_bytes)
        or checksum(data) != i["digest"]
    ):
        return
    stamp = clock()
    if not now <= stamp < datetime.fromisoformat(s["brief"]["deadline"]):
        return
    require(
        c.execute("SELECT coalesce(sum(length(bytes)),0) FROM local_files").fetchone()[0]
        + len(data)
        <= 512 << 20,
        "custody_full",
    )
    c.execute(
        "INSERT INTO local_files VALUES(?,?,?,?,?,NULL)",
        (i["submission_id"], s["run"], i["digest"], data, stamp.isoformat()),
    )
    g["proof"] = dict(
        intent=i["submission_id"], digest=i["digest"], grant=g["id"], accepted=stamp.isoformat()
    )


def settle(
    lib: Library, c: sqlite3.Connection, s: Row, cfg: a.Foreground, host: Host, fp: str
) -> None:
    deadline = datetime.fromisoformat(s["brief"]["deadline"])
    require(deadline <= clock() < cfg.settle_until and not pf._active(s), "not_settleable")
    pf._pressure(lib, s, 0)
    for g in s["grants"].values():
        proof = g.get("proof")
        if not proof:
            continue
        candidate = s["candidates"][g["candidate"]]
        require(
            candidate["tier"] in ("core", "related")
            and not candidate.get("identity_conflict")
            and not candidate.get("conflicting_download"),
            "screen_changed",
        )
        i = candidate["intents"][-1]
        require(
            i["submission_id"] == proof["intent"]
            and i["digest"] == proof["digest"]
            and proof["grant"] == g["id"]
            and datetime.fromisoformat(proof["accepted"]) < deadline,
            "invalid_proof",
        )
        row = c.execute(
            "SELECT bytes,settled FROM local_files WHERE intent=? AND run=? AND digest=? AND accepted=?",
            (proof["intent"], s["run"], proof["digest"], proof["accepted"]),
        ).fetchone()
        require(row and checksum(row[0]) == proof["digest"], "changed_capture")
        if row[1]:
            continue
        if pf._reuse(lib, candidate):
            require(
                (lib.registry.get_version(candidate["reused"]["version_id"]) or {}).get("digest")
                == proof["digest"],
                "edition_conflict",
            )
        require(configuration(lib, host)[1] == fp and clock() < cfg.settle_until, "revoked")
        c.execute(
            "UPDATE local_files SET settled=? WHERE intent=?",
            (clock().isoformat(), proof["intent"]),
        )
        i["status"] = "local_only"


def apply(
    lib: Library,
    root: Path,
    run: str,
    command: bytes,
    host: Host,
    cache_binding: tuple[str, str, str] | None = None,
) -> Row:
    require(root == root_for(lib) and run and len(run) <= 32, "wrong_root_or_run")
    cmd = json.loads(command)
    op = cmd["op"]
    require(
        op in ("start", "reserve", "dispatch", "finish", "settle", "stop", "pause", "status"),
        "unsupported",
    )
    with ledger(lib) as c:
        cfg, fp = configuration(lib, host)
        now = clock()
        prior = [json.loads(r[0]) for r in c.execute("SELECT state FROM periods")]
        b = next((x for x in prior if run in x["runs"]), None)
        if b is None:
            require(
                cfg and op == "start" and cfg.start <= now < cfg.deadline <= cfg.settle_until,
                "no_grant",
            )
            assert cfg is not None
            key = a.digest([cfg.budget_id, cfg.period])
            b = next((x for x in prior if x["id"] == key), None)
            if not b:
                require(
                    all(
                        datetime.fromisoformat(x["end"]) <= cfg.start
                        and not any(pf._active(s) for s in x["runs"].values())
                        and (not x["closed"] or x.get("reconciled"))
                        for x in prior
                    ),
                    "unsettled_period",
                )
                b = dict(
                    id=key,
                    fp=fp,
                    end=cfg.deadline.isoformat(),
                    runs={},
                    closed=None,
                    next={
                        provider: max(x["next"].get(provider, 0) for x in prior)
                        for provider in cfg.limits.provider_seconds
                        if prior
                    },
                    last=now.isoformat(),
                )
        if fp != b["fp"] or now < datetime.fromisoformat(b["last"]):
            b["closed"] = b["closed"] or "revoked"
        b["last"] = now.isoformat()
        if b["closed"] and op not in ("finish", "status", "stop"):
            save(c, b)
            return dict(closed=b["closed"])
        runs = b["runs"]
        s = runs.get(run)
        if op == "start":
            assert cfg is not None
            start = pf.Start.model_validate_json(command)
            limits = cfg.limits.model_dump()
            budget = start.budget.model_dump()
            require(
                s is None
                and start.parent is None
                and start.deadline.tzinfo is not None
                and start.deadline <= cfg.deadline
                and "prefill." + start.domain == cfg.project,
                "invalid_slice",
            )
            for k in ("queries", "candidates", "files", "bytes", "tokens", "retries"):
                require(
                    sum(r["budget"][k] for r in runs.values()) + budget[k] <= limits[k],
                    "slice_exhausted",
                )
            for k in ("provider_seconds", "low", "high", "min_free", "scouts", "downloads"):
                require(budget[k] == limits[k], "policy_mismatch")
            s = runs[run] = pf._start(lib, root, run, start, now)
        require(s, "unknown_run")
        deadline = datetime.fromisoformat(s["brief"]["deadline"])
        if op in ("stop", "pause"):
            s["closure"] = "stop" if op == "stop" else s.get("closure", "pause")
        if now >= deadline:
            s.setdefault("closure", "expiry")
        if op in ("reserve", "dispatch"):
            require(not s.get("closure"), "closed")
            s["throttled"] = s["throttled"] or b.get("throttled", False)
            if op == "reserve":
                req = pf.Reserve.model_validate_json(command)
                if cache_binding:
                    require(
                        req.route in s["routes"]
                        and (s["project"], s["routes"][req.route]["query"], s["brief"]["cutoff"])
                        == cache_binding,
                        "cache_route_mismatch",
                    )
                result = pf._reserve(lib, s, req, now)
                if "reused" in result:
                    require(configuration(lib, host)[1] == fp, "revoked")
                    save(c, b)
                    return dict(result, closed=None, usage=pf._usage(s))
                g = s["grants"][req.id]
            else:
                g = s["grants"][cmd["id"]]
                require("charged" not in g and "dispatch" not in g, "already_dispatched")
            active = [v for r in runs.values() for v in pf._active(r)]
            other = host.usage()
            require(
                all(
                    type(other[k]) is int and other[k] >= 0
                    for k in ("bytes", "slots", "scouts", "downloads")
                ),
                "invalid_usage",
            )
            assert cfg is not None
            ceilings = cfg.limits
            provider = g["provider"]
            require(
                len(active) + other["slots"] <= cfg.slots
                and sum(v["scout"] for v in active) + other["scouts"] <= ceilings.scouts
                and sum(bool(v["candidate"]) for v in active) + other["downloads"]
                <= ceilings.downloads,
                "shared_capacity",
            )
            require(
                now.timestamp() >= max(b["next"].get(provider, 0), other["next"].get(provider, 0)),
                "cooldown",
            )
            pf._pressure(
                lib,
                s,
                other["bytes"]
                + sum(v["bytes"] for r in runs.values() if r is not s for v in pf._active(r)),
            )
            b["throttled"] = False
            if op == "dispatch":
                host.enforce(run, dict(g), deadline)
                stamp = clock()
                require(
                    now <= stamp < deadline and configuration(lib, host)[1] == fp,
                    "expired_or_revoked",
                )
                g["dispatch"] = stamp.isoformat()
                b["next"][provider] = stamp.timestamp() + ceilings.provider_seconds[provider]
        if op == "finish":
            f = pf.Finish.model_validate_json(command)
            g = s["grants"][f.id]
            require(host.terminated(run, f.id), "unverified_exit")
            if "charged" in g:
                require(g["report"] == a.digest(cmd), "conflicting_report")
            else:
                require("dispatch" in g or f.outcome in ("not_run", "cancelled"), "not_dispatched")
                measured = host.metered(run, f.id) or {}
                charges = {}
                for k in ("tokens", "bytes"):
                    v = measured.get(k, g[k])
                    require(type(v) is int and v >= 0, "invalid_usage")
                    charges[k] = max(v, getattr(f, k) or 0)
                f = f.model_copy(update=charges)
                if (
                    b["closed"]
                    or s.get("closure")
                    or (f.bytes or 0) > g["bytes"]
                    or (f.tokens or 0) > g["tokens"]
                ):
                    f = (
                        f.model_copy(
                            update=dict(path=None, outcome="cancelled", leads=[], count=None)
                        )
                        if g["candidate"]
                        else f
                    )
                pf._finish(lib, s, f, now)
                g["report"] = a.digest(cmd)
                if "excess" in g:
                    b["closed"] = "overrun"
                b["next"][g["provider"]] = max(
                    b["next"].get(g["provider"], 0), s["next"][g["provider"]]
                )
                if f.path and not b["closed"] and not s.get("closure"):
                    try:
                        if configuration(lib, host)[1] != fp:
                            b["closed"] = "revoked"
                        else:
                            pf._pressure(lib, s, g["bytes"])
                            capture(lib, c, s, g, now)
                            if configuration(lib, host)[1] != fp:
                                b["closed"] = "revoked"
                    except (ValueError, OSError, KeyError, LibraryError):
                        g["capture_failed"] = True
        if op == "settle":
            require(s.get("closure") == "expiry", "not_normal_expiry")
            assert cfg is not None and fp is not None
            settle(lib, c, s, cfg, host, fp)
        if op != "finish" and not b["closed"]:
            require(configuration(lib, host)[1] == fp, "revoked")
        save(c, b)
        out = dict(
            closed=b["closed"] or s.get("closure"),
            usage=pf._usage(s),
            live=[g["id"] for g in pf._active(s)],
            dispatched=[g["id"] for g in s["grants"].values() if "dispatch" in g],
            candidates=list(s["candidates"]),
            settled=sum(
                i["status"] == "local_only" for v in s["candidates"].values() for i in v["intents"]
            ),
        )
        if op == "dispatch":
            out["dispatch"] = g["id"]
        if op == "reserve":
            out["reserved"] = g["id"]
    return out
