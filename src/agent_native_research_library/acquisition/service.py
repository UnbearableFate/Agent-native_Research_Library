"""Agent surface: search locally, screen, observe and publish without owning host grants."""

import json
import re
from collections import Counter
from datetime import date
from typing import Any

from pydantic import Field

from ..autonomy import Strict, digest, require
from ..errors import LibraryError
from ..identifiers import identity_key, parse_identifier
from ..library import Library
from ..registry import WITHDRAWN_PAPERS
from ..retrieval import search_local
from ..service import index_facts, retry_index
from . import sources
from .ledger import access, log, transaction


class Work(Strict):
    identifier: str
    title: str = Field(min_length=1, max_length=1000)
    author: str = ""
    year: int | None = Field(default=None, ge=1, le=9999)
    published: str | None = None

    def key(self) -> str:
        return digest(str(parse_identifier(self.identifier)))


class Stored(Work):
    """A screened work as the ledger holds it, with what the host added."""

    edition: str | None = None  # the identifier, with its version, that was fetched or reused
    edition_date: str | None = None  # the day that version was submitted, as its source says
    substitute_for: str | None = None  # the key of the work this preprint stands in for


def local(lib: Library, run: str, query: str, top_k: int = 10) -> dict[str, Any]:
    with transaction(lib) as c:
        access(lib, c, run, "explore")
        if access(lib, c, run, "explore")["scope"].workflow == "research-prefill":
            return _metadata(lib, c, run, query, 0, top_k)
    result = search_local(lib, query, local_only=True, level="paper", top_k=top_k)
    with transaction(lib) as c:
        access(lib, c, run, "explore")
        c.execute("UPDATE runs SET local=1 WHERE id=?", (run,))
        log(c, run, "local", query=query, top_k=top_k)
    return result


def holdings(
    lib: Library, run: str, query: str = "", after: int = 0, limit: int = 100
) -> dict[str, Any]:
    with transaction(lib) as c:
        return _metadata(lib, c, run, query, after, limit)


def _metadata(lib: Library, c: Any, run: str, query: str, after: int, limit: int) -> dict[str, Any]:
    scope = access(lib, c, run, "explore")["scope"]
    require(0 < limit <= 250 and after >= 0, "invalid_page")
    with lib.registry.read() as db:
        rows = db.execute(
            f"""SELECT rowid AS cursor,paper_id,title,authors_json,year,abstract FROM papers
            WHERE rowid>? AND paper_id NOT IN ({WITHDRAWN_PAPERS}) AND (year IS NULL OR year<=?) AND
            (instr(lower(coalesce(title,'')||' '||coalesce(abstract,'')),lower(?)) OR EXISTS
            (SELECT 1 FROM identifiers i WHERE i.paper_id=papers.paper_id AND instr(lower(i.value),lower(?))))
            ORDER BY rowid LIMIT ?""",  # noqa: S608 - constant
            (after, int(scope.cutoff[:4]), query, query, limit + 1),
        ).fetchall()
        items = [
            dict(
                row,
                identifiers=[
                    dict(x)
                    for x in db.execute(
                        "SELECT namespace,value FROM identifiers WHERE paper_id=?",
                        (row["paper_id"],),
                    )
                ],
                versions=[
                    dict(x)
                    for x in db.execute(
                        "SELECT version_id,source,version_label,media_type,integrity,state,digest IS NOT NULL AS has_artifact FROM versions WHERE paper_id=?",
                        (row["paper_id"],),
                    )
                ],
            )
            for row in rows[:limit]
        ]
    access(lib, c, run, "explore")
    c.execute("UPDATE runs SET local=1 WHERE id=?", (run,))
    log(c, run, "holdings", query=query, after=after, limit=limit)
    return dict(
        results=items,
        next_after=items[-1]["cursor"] if len(rows) > limit else None,
        scope="metadata_only",
        date_check="year_only",
    )


# A work no source has withdrawn (the alias is the ``works`` row ``w``)
STANDING = (
    "NOT EXISTS (SELECT 1 FROM events x WHERE x.run=w.run AND x.kind='source_withdrawn' "
    "AND json_extract(x.payload,'$.key')=w.id)"
)


# A read receipt that still supports an answer: same bytes, no conflict, not withdrawn
CITABLE = (
    "SELECT 1 FROM events e JOIN works w ON w.run=e.run AND w.id=json_extract(e.payload,'$.key') "  # noqa: S608
    "LEFT JOIN decisions d ON d.run=w.run AND d.id=w.id WHERE e.run=? AND e.kind='read' "
    "AND json_extract(e.payload,'$.ref')=? AND w.hash=json_extract(e.payload,'$.hash') "
    "AND w.state!='conflict' AND coalesce(d.withdrawn,0)=0 AND " + STANDING
)


def settle(lib: Library, c: Any, run: str) -> dict[str, str]:
    """Why each withdrawn work of the run was withdrawn. What the library lists by now is applied
    first: a withdrawn paper takes every edition of it in the run and the preprints taken for
    those. A source's withdrawal is not a relevance decision: ``adjudicate`` cannot undo it."""
    gone = dict(
        c.execute(
            "SELECT json_extract(payload,'$.key'),json_extract(payload,'$.reason') FROM events "
            "WHERE run=? AND kind='source_withdrawn'",
            (run,),
        ).fetchall()
    )
    papers, identifiers = lib.registry.withdrawn_marks()
    if not identifiers:
        return gone
    listed: dict[str, str] = {}
    for key, stored, paper in c.execute(
        "SELECT id,metadata,paper FROM works WHERE run=?", (run,)
    ).fetchall():
        ident = parse_identifier(Stored.model_validate_json(stored).identifier)
        if reason := identifiers.get((ident.namespace.value, ident.value)) or papers.get(paper):
            listed[key] = reason
    for requested, copy in c.execute(
        "SELECT json_extract(payload,'$.key'),json_extract(payload,'$.found') FROM events "
        "WHERE run=? AND kind='substitute_search' AND json_extract(payload,'$.found') IS NOT NULL",
        (run,),
    ).fetchall():
        if requested in listed:
            listed.setdefault(copy, listed[requested])
    for key, reason in listed.items():
        if key not in gone:
            exclude(c, run, key, reason)
            gone[key] = reason
    return gone


def dropped(c: Any, run: str, key: str) -> bool:
    """Whether the task has withdrawn the work as not relevant; it can still take it back."""
    return bool(
        c.execute(
            "SELECT 1 FROM decisions WHERE run=? AND id=? AND withdrawn=1", (run, key)
        ).fetchone()
    )


def exclude(c: Any, run: str, key: str, reason: str) -> None:
    """A source withdrew this work: out of the task's counts, reads and deliveries. A ready
    original keeps its row, so an accepted import is still reconciled."""
    log(c, run, "source_withdrawn", key=key, reason=reason)
    c.execute(
        "UPDATE works SET state='unavailable',error='withdrawn',retry=0 WHERE run=? AND id=? "
        "AND state IN ('pending','active','retry_wait','unavailable')",
        (run, key),
    )
    c.execute("UPDATE runs SET epoch=epoch+1 WHERE id=?", (run,))


def resolve(lib: Library, w: Work) -> str | None:
    ident = parse_identifier(w.identifier)
    return lib.registry.resolve_paper(ident.namespace.value, ident.value)


def screen(lib: Library, run: str, work: Work, reason: str) -> str:
    key = work.key()
    ident = parse_identifier(work.identifier)
    if gone := lib.registry.withdrawn_identifier(ident.namespace.value, ident.value):
        raise LibraryError("withdrawn", f"withdrawn: {gone}")
    pid = resolve(lib, work)
    with transaction(lib) as c:
        r = access(lib, c, run, "explore")
        require(r["local"] and reason.strip() and work.title.strip(), "local_or_reason_missing")
        require(not work.year or 0 < work.year <= int(r["scope"].cutoff[:4]), "outside_cutoff")
        if work.published is not None:
            day = date.fromisoformat(work.published)
            require(
                day.isoformat() == work.published
                and (not work.year or day.year == work.year)
                and work.published <= r["scope"].cutoff,
                "outside_cutoff",
            )
        old = c.execute("SELECT metadata FROM works WHERE run=? AND id=?", (run, key)).fetchone()
        if old:
            # The agent and operator discovery may both screen one edition. The first record
            # stays as stored: intake receipts are derived from it.
            if not compatible(Stored.model_validate_json(old[0]), work):
                raise LibraryError("metadata_conflict", "metadata conflict")
            return key
        c.execute(
            "INSERT INTO works(run,id,metadata,reason,local,paper) VALUES(?,?,?,?,?,?)",
            (run, key, work.model_dump_json(), reason, int(bool(pid)), pid),
        )
        log(c, run, "included", key=key, reason=reason)
        c.execute("UPDATE runs SET epoch=epoch+1 WHERE id=?", (run,))
    return key


def compatible(a: Work, b: Work) -> bool:
    """Whether two observations of one edition agree where both state a fact.

    Titles compare without case and spacing; first authors agree when their names share a
    word, which tolerates initials and name order.
    """

    def norm(text: str) -> str:
        return " ".join(text.split()).casefold()

    def words(name: str) -> set[str]:
        return {w for w in re.findall(r"\w+", name.casefold()) if len(w) > 1}

    return (
        norm(a.title) == norm(b.title)
        and all(
            x is None or y is None or x == y
            for x, y in ((a.year, b.year), (a.published, b.published))
        )
        and (not a.author or not b.author or bool(words(a.author) & words(b.author)))
        and not (a.year and b.published and int(b.published[:4]) != a.year)
        and not (b.year and a.published and int(a.published[:4]) != b.year)
    )


def adjudicate(
    lib: Library, run: str, key: str, group: str | None, withdrawn: bool, reason: str
) -> None:
    """Correct relevance or link aliases without erasing original transfer history."""
    with transaction(lib) as c:
        access(lib, c, run, "explore")
        require(
            reason.strip()
            and c.execute("SELECT 1 FROM works WHERE run=? AND id=?", (run, key)).fetchone(),
            "unknown_work",
        )
        if group:
            require(
                c.execute("SELECT 1 FROM works WHERE run=? AND id=?", (run, group)).fetchone(),
                "unknown_group",
            )
        decide(c, run, key, group, withdrawn, reason)


def decide(c: Any, run: str, key: str, group: str | None, withdrawn: bool, reason: str) -> None:
    """Record one decision. Preprints the host took for this work share its withdrawal."""
    targets = [(key, group)] + [
        (other, key)
        for other, was in c.execute(
            "SELECT w.id,coalesce(d.withdrawn,0) FROM works w LEFT JOIN decisions d USING(run,id) "
            "WHERE w.run=? AND json_extract(w.metadata,'$.substitute_for')=?",
            (run, key),
        ).fetchall()
        if bool(was) != withdrawn
    ]
    for target, joined in targets:
        if c.execute(
            "INSERT INTO decisions VALUES(?,?,?,?,?) ON CONFLICT(run,id) DO UPDATE SET group_id=excluded.group_id,withdrawn=excluded.withdrawn,reason=excluded.reason WHERE group_id IS NOT excluded.group_id OR withdrawn!=excluded.withdrawn OR reason!=excluded.reason",
            (run, target, joined, withdrawn, reason),
        ).rowcount:
            log(
                c,
                run,
                "adjudicated",
                key=target,
                group=joined,
                withdrawn=withdrawn,
                reason=reason,
            )
            c.execute("UPDATE runs SET epoch=epoch+1 WHERE id=?", (run,))


def norm(text: str) -> str:
    return re.sub(r"\W+", "", text.casefold())


def breadth(rows: list[dict[str, Any]]) -> dict[str, int]:
    # Union, including transitive aliases. Ambiguous title pairs get at most one credit.
    parent = list(range(len(rows)))

    def root(i: int) -> int:
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen: dict[Any, int] = {}
    held = 0
    for i, row in enumerate(rows):
        w = Stored.model_validate_json(row["metadata"])
        keys: list[Any] = [identity_key(parse_identifier(w.identifier))]
        if row.get("id"):
            keys.append(("group", row["id"]))
        if row.get("group_id"):
            keys.append(("group", row["group_id"]))
        if row["paper"]:
            keys.append(("paper", row["paper"]))
        if w.author and w.year:
            keys.extend((norm(w.title), norm(w.author), y) for y in (w.year, w.year + 1))
        for key in keys:
            prior = seen.setdefault(key, i)
            if root(i) != root(prior):
                held += int(isinstance(key, tuple) and len(key) == 3)
                parent[root(i)] = root(prior)
    count = len({root(i) for i in range(len(rows))})
    local_count = len({root(i) for i, r in enumerate(rows) if r["local"]})
    return dict(
        relevant=count, local=local_count, new=count - local_count, possible_duplicates=held
    )


def stop(r: dict[str, Any]) -> str | None:
    return r["closed"] or (
        "budget_reached" if r["spent"] + r["estimated"] >= r["policy"].token_budget else None
    )


def contract(r: dict[str, Any]) -> dict[str, Any]:
    """The agent-facing task contract, identical at binding and in details."""
    s = r["scope"]
    return dict(
        state=r["state"],
        stop=stop(r),
        scope=dict(
            project=s.project,
            workflow=s.workflow,
            topic=s.question,
            cutoff=s.cutoff,
            exclusions=s.exclusions,
        ),
        delivery=s.providers,
        local_checked=bool(r["local"]),
    )


WAITING = ("pending", "active", "retry_wait")
READY = ("verified", "reused")


def _archived_as(facts: dict[str, dict[str, Any]], item: Any) -> dict[str, Any] | None:
    """The index facts of an archived item; None when the archive holds other bytes for it."""
    f = facts.get(item["version"])
    return f if f and f["digest"] == item["hash"] else None


def _failed(facts: dict[str, dict[str, Any]], rows: list[Any]) -> dict[str, bool]:
    """The failed index jobs behind these items, one per version however many items share it:
    whether ``retry`` takes each without ``known_failures``."""
    out = {}
    for x in rows:
        f = _archived_as(facts, x) if x["version"] else None
        if f and f["stage"] == "failed":
            out[x["version"]] = f["retryable"]
    return out


LIVE = (
    "FROM works w LEFT JOIN decisions d USING(run,id) WHERE w.run=? AND coalesce(d.withdrawn,0)=0 "
    "AND " + STANDING
)


def progress(lib: Library, run: str) -> dict[str, Any]:
    """Readiness and counts per stage; its size does not grow with the task.

    ``ready`` and ``originals`` are about the originals alone. ``intake`` counts the ready
    originals by intake state and ``index`` the archived ones by index stage (``conflict``: the
    archive holds other bytes). ``errors`` gives the error codes behind each stage. ``retryable``
    counts the failed index jobs ``retry`` takes now (one per archived version, none once the
    task is cancelled), and ``next_action`` says what can be done."""
    with transaction(lib) as c:
        settle(lib, c, run)
        r = access(lib, c, run)
        rows = c.execute(
            "SELECT w.state,w.intake,w.error,w.version,w.hash " + LIVE,  # noqa: S608 - constant
            (run,),
        ).fetchall()
    facts = index_facts(lib, [x["version"] for x in rows if x["version"]])
    originals = Counter(
        "ready" if x["state"] in READY else "waiting" if x["state"] in WAITING else "unavailable"
        for x in rows
    )
    errors = dict(
        originals=Counter(x["error"] for x in rows if x["state"] not in READY and x["error"]),
        intake=Counter(x["error"] for x in rows if x["state"] in READY and x["error"]),
        index=Counter[str](),
    )
    index = Counter[str]()
    for x in rows:
        if x["version"]:
            f = _archived_as(facts, x)
            index[f["stage"] if f else "conflict"] += 1
            if f and f["stage"] == "failed":
                errors["index"][f["error_code"] or "unknown"] += 1
    # ``retry`` is refused after cancellation, so nothing is offered then
    failed = {} if "cancelled" in (r["state"], r["closed"]) else _failed(facts, rows)
    retryable = sum(failed.values())
    todo = []
    if retryable:
        todo.append(f'{{"op":"retry"}} requeues {retryable} failed index jobs')
    if known := len(failed) - retryable:
        todo.append(
            f"{known} failed twice or for a cause a retry does not fix: "
            '{"op":"retry","known_failures":true} only after the cause is fixed'
        )
    if index["not_queued"]:
        todo.append(
            f"{index['not_queued']} have no index job: `research-library reindex` (an operator step)"
        )
    intake = Counter(x["intake"] for x in rows if x["state"] in READY)
    if intake["failed"]:
        todo.append(
            f"{intake['failed']} failed intake for good: report each `error` from "
            '{"op":"details"}; a retry does not recover an import'
        )
    return dict(
        state=r["state"],
        stop=stop(r),
        ready=not originals["waiting"],
        originals={k: originals[k] for k in ("ready", "waiting", "unavailable")},
        intake={k: v for k, v in intake.items() if v},
        index={k: v for k, v in index.items() if v},
        errors={k: dict(v) for k, v in errors.items() if v},
        retryable=retryable,
        next_action="; ".join(todo) or None,
    )


RETRY_CHUNK = 100


def retry(lib: Library, run: str, known_failures: bool = False) -> dict[str, Any]:
    """Requeue the failed index jobs of the task's archived originals. Counts only: ``progress``
    shows the stages afterwards.

    Not after cancellation or revocation. The failed jobs are those of the task's items when the
    call starts, and the request is on record (``index_retry``) before any job changes: the two
    databases do not commit together, so an outcome (``index_retried``) can be lost with the
    process, the request cannot. The ledger lock is held across the registry writes of a chunk
    (the lock order of ``transfer.admission``), so a cancellation waits for the chunk and stops
    the next one."""
    with transaction(lib) as c:
        access(lib, c, run, "read")
        settle(lib, c, run)
        rows = c.execute(
            "SELECT w.version,w.hash " + LIVE + " AND w.version IS NOT NULL",  # noqa: S608 - constant
            (run,),
        ).fetchall()
        jobs = list(_failed(index_facts(lib, [x["version"] for x in rows]), rows))
        log(c, run, "index_retry", known_failures=known_failures, jobs=len(jobs))
    requeued, skipped = 0, Counter[str]()
    for i in range(0, len(jobs), RETRY_CHUNK):
        with transaction(lib) as c:
            access(lib, c, run, "read")
            out = retry_index(lib, jobs[i : i + RETRY_CHUNK], known_failures=known_failures)
            del out["items"]
            log(c, run, "index_retried", **out)
        requeued += out["requeued"]
        skipped.update(out["skipped"])
    return dict(requeued=requeued, skipped=dict(skipped))


ROWS = "SELECT w.rowid AS seq,w.*,d.group_id,coalesce(d.withdrawn,0) withdrawn,d.reason correction FROM works w LEFT JOIN decisions d USING(run,id) WHERE w.run=? AND w.rowid>? ORDER BY w.rowid"


def _withdrawn(rows: list[dict[str, Any]], gone: dict[str, str]) -> list[dict[str, Any]]:
    """The item view of source withdrawals: withdrawn, with the source's reason."""
    for x in rows:
        if x["id"] in gone:
            x.update(withdrawn=1, correction=gone[x["id"]])
    return rows


def _snapshot(lib: Library, c: Any, run: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    gone = settle(lib, c, run)
    r = access(lib, c, run)
    rows = _withdrawn([dict(x) for x in c.execute(ROWS, (run, 0))], gone)
    r["unmeasured"] = [
        dict(x)
        for x in c.execute(
            "SELECT role,count(*) AS calls FROM usage WHERE account=? AND actual IS NULL GROUP BY role",
            (r["account"],),
        )
    ]
    r["live"] = c.execute(
        "SELECT count(*) FROM grants WHERE account=? AND ended=0 AND role!='review'",
        (r["account"],),
    ).fetchone()[0]
    return r, rows


def _accounting(lib: Library, r: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    for item in rows:
        item["paper"] = resolve(lib, Stored.model_validate_json(item["metadata"])) or item["paper"]
    b = breadth([x for x in rows if not x["withdrawn"]])
    budget = r["policy"].token_budget
    target = r["policy"].workflows[r["scope"].workflow].min_papers
    return dict(
        epoch=r["epoch"],
        breadth=b | dict(target=target, shortfall=max(0, target - b["relevant"])),
        usage=dict(
            measured=r["spent"],
            estimated=r["estimated"],
            unmeasured=r["unmeasured"],
            coverage="host-reported only; pre-task and unreported calls unknown",
            budget=budget,
            observed_overrun=max(0, r["spent"] - budget),
            signal_overrun=max(0, r["spent"] + r["estimated"] - budget),
        ),
        live_scouts=r["live"],
        max_parallel=r["agents"].scout.max_parallel,
        answer=json.loads(r["answer"]) if r["answer"] else None,
    )


def _expand(items: list[dict[str, Any]], lib: Library) -> list[dict[str, Any]]:
    """Add the stored metadata and, for archived items, ``index_state`` (the stage ``progress``
    counts the item under) and the error code of a failed index job, in one registry read."""
    facts = index_facts(lib, [x["version"] for x in items if x["version"]])
    return [_expanded(x, facts) for x in items]


def _expanded(item: dict[str, Any], facts: dict[str, dict[str, Any]]) -> dict[str, Any]:
    w = json.loads(item.pop("metadata"))
    if item["version"]:
        f = _archived_as(facts, item)
        item["index_state"] = f["stage"] if f else "conflict"
        item["index_error"] = f["error_code"] if f and f["stage"] == "failed" else None
    precision = "day" if w.get("published") else ("year" if w.get("year") else "unknown")
    if item["state"] not in READY:  # where a person can fetch a missing original
        item["link"] = sources.landing(parse_identifier(w["identifier"]))
    return item | w | dict(date_precision=precision)


ITEM_FIELDS = frozenset(
    ["identifier", "title", "author", "year", "published", "date_precision", "reason", "local"]
    + ["state", "intake", "error", "paper", "version", "job", "hash", "representation_gap"]
    + ["index_state", "index_error", "withdrawn", "correction", "metadata_job"]
    + ["edition", "substitute_for", "link"]
)


def details(lib: Library, run: str, after: int = 0, limit: int = 100) -> dict[str, Any]:
    """Item-level facts on request, paged in screening order; allowlisted fields only.

    Every page carries the task contract; the first also carries task-wide accounting and
    operator result references, which need every row.
    """
    require(0 < limit <= 250 and after >= 0, "invalid_page")
    with transaction(lib) as c:
        if after:
            gone = settle(lib, c, run)
            r, rows = access(lib, c, run), None
            page = [dict(x) for x in c.execute(ROWS + " LIMIT ?", (run, after, limit + 1))]
            page = _withdrawn(page, gone)
        else:
            r, rows = _snapshot(lib, c, run)
            page = rows[: limit + 1]
            routes = [
                dict(key=key, state=state) | _receipt(receipt)
                for key, state, receipt in c.execute(
                    "SELECT id,state,receipt FROM routes WHERE run=? ORDER BY rowid", (run,)
                )
            ]
        acks = dict(
            c.execute(
                "SELECT json_extract(payload,'$.key'),json_extract(payload,'$.job') FROM events WHERE run=? AND kind='metadata_accepted' AND json_extract(payload,'$.key') IN (SELECT value FROM json_each(?))",
                (run, json.dumps([x["id"] for x in page[:limit]])),
            ).fetchall()
        )
    if rows is None:
        extra: dict[str, Any] = {}
        for x in page[:limit]:
            x["paper"] = resolve(lib, Stored.model_validate_json(x["metadata"])) or x["paper"]
    else:
        extra = _accounting(lib, r, rows) | dict(results=routes)
    items = [
        dict(key=x["id"], group=x["group_id"])
        | {k: v for k, v in (x | dict(metadata_job=acks.get(x["id"]))).items() if k in ITEM_FIELDS}
        for x in _expand(page[:limit], lib)
    ]
    next_after = page[limit - 1]["seq"] if len(page) > limit else None
    return contract(r) | extra | dict(items=items, next_after=next_after)


def _receipt(raw: str | None) -> dict[str, Any]:
    receipt = json.loads(raw) if raw else {}
    return dict(status=receipt.get("status"), count=receipt.get("count"))


def owner_view(lib: Library, run: str) -> dict[str, Any]:
    """Owner-only administrative view, including raw rows and the first audit events."""
    with transaction(lib) as c:
        r, rows = _snapshot(lib, c, run)
        changes = [
            dict(x)
            for x in c.execute(
                "SELECT rowid AS cursor,* FROM events WHERE run=? ORDER BY rowid LIMIT 100",
                (run,),
            )
        ]
        pending = c.execute(
            "SELECT count(*) FROM routes WHERE run=? AND state!='projected'", (run,)
        ).fetchone()[0]
    facts = _accounting(lib, r, rows)
    return (
        dict(
            owner_uid=r["owner_uid"],
            state=r["state"],
            scope=r["scope"].model_dump(),
            local_checked=bool(r["local"]),
            stop=stop(r),
            limit_scope="host_task",
            items=_expand(rows, lib),
            events=changes,
            unprojected=pending,
        )
        | facts
    )


def publish(
    lib: Library, run: str, epoch: int, summary: str, limitations: str, refs: list[str]
) -> dict[str, Any]:
    """Freeze a foreground snapshot, not a validation or owner-confirmation decision."""
    with transaction(lib) as c:
        access(lib, c, run, "read")
        settle(lib, c, run)  # a withdrawal learnt since the snapshot changes the epoch
        r = access(lib, c, run, "read")
        result = dict(epoch=epoch, summary=summary, limitations=limitations, refs=refs)
        if r["answer"]:
            require(json.loads(r["answer"]) == result, "already_published")
            return result
        require(
            r["state"] == "running" and r["local"] and epoch == r["epoch"] and summary.strip(),
            "stale_or_incomplete",
        )
        for ref in refs:
            require(
                c.execute(CITABLE, (run, ref)).fetchone(),
                "invalid_evidence",
            )
        c.execute("UPDATE runs SET answer=?,state='finished' WHERE id=?", (json.dumps(result), run))
        log(c, run, "published", epoch=epoch)
        return result
