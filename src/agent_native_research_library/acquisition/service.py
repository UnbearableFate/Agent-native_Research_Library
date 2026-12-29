"""Managed selection, live observation, index recovery and foreground answer snapshots."""

import json
import re
from collections import Counter
from typing import Any

from .. import PROTOCOL
from ..autonomy import require
from ..identifiers import identity_key, parse_identifier
from ..library import Library
from ..schemas import Namespace, utcnow
from ..service import index_facts, retry_index
from . import sources
from .ledger import access, label, log, transaction
from .local import local as local
from .registration import Group as Group
from .registration import Stored as Stored
from .registration import Work as Work
from .registration import catalog, excluded
from .registration import screen as screen

# ``registration.excluded`` for one work in a query (works alias w)
STANDING = (
    "(SELECT x.kind FROM events x WHERE x.run=w.run "
    "AND x.kind IN ('source_withdrawn','source_restored') "
    "AND json_extract(x.payload,'$.key')=w.id ORDER BY x.rowid DESC LIMIT 1) "
    "IS NOT 'source_withdrawn'"
)
CITABLE = (
    "SELECT 1 FROM events e JOIN works w ON w.run=e.run AND w.id=json_extract(e.payload,'$.key') "  # noqa: S608
    "LEFT JOIN decisions d ON d.run=w.run AND d.id=w.id WHERE e.run=? AND e.kind='read' "
    "AND json_extract(e.payload,'$.ref')=? AND w.hash=json_extract(e.payload,'$.hash') "
    "AND w.state IN ('verified','reused') AND coalesce(d.withdrawn,0)=0 AND " + STANDING
)


def settle(lib: Library, c: Any, run: str) -> dict[str, str]:
    """Bring the task in line with the library's list of withdrawals, for every edition and its
    substitutes: newly listed works leave it, those no longer listed come back, and the reason of
    the others is a notice that stands. A withdrawn submission is on no list and stays out."""
    gone = excluded(c, run)
    papers, identifiers = lib.registry.withdrawn_marks()
    if not identifiers and not gone:
        return gone
    listed: dict[str, str] = {}
    for key, identifier, paper in c.execute(
        "SELECT id,json_extract(metadata,'$.identifier'),paper FROM works WHERE run=?", (run,)
    ):
        ident = parse_identifier(identifier)
        if reason := identifiers.get((ident.namespace.value, ident.value)) or papers.get(paper):
            listed[key] = reason
    for requested, copy in c.execute(
        "SELECT json_extract(payload,'$.key'),json_extract(payload,'$.found') FROM events "
        "WHERE run=? AND kind='substitute_search' AND json_extract(payload,'$.found') IS NOT NULL",
        (run,),
    ):
        if requested in listed:
            listed.setdefault(copy, listed[requested])
    for key, reason in listed.items():
        if key not in gone:
            exclude(c, run, key, reason)
        elif gone[key] in (reason, sources.SUBMISSION_WITHDRAWN):
            continue
        else:
            log(c, run, "source_withdrawn", key=key, reason=reason)
        gone[key] = reason
    for key in sorted(gone.keys() - listed.keys()):
        if gone[key] != sources.SUBMISSION_WITHDRAWN:
            restore(c, run, key)
            del gone[key]
    return gone


def dropped(c: Any, run: str, key: str) -> bool:
    return bool(
        c.execute(
            "SELECT 1 FROM decisions WHERE run=? AND id=? AND withdrawn=1", (run, key)
        ).fetchone()
    )


def exclude(c: Any, run: str, key: str, reason: str) -> None:
    """A ready original keeps its row so an accepted job can still be reconciled."""
    log(c, run, "source_withdrawn", key=key, reason=reason)
    c.execute(
        "UPDATE works SET state='unavailable',error='withdrawn',retry=0 WHERE run=? AND id=? "
        "AND state IN ('pending','active','retry_wait','unavailable')",
        (run, key),
    )
    c.execute("UPDATE runs SET epoch=epoch+1 WHERE id=?", (run,))


def restore(c: Any, run: str, key: str) -> None:
    """Fetched again unless its original is there."""
    log(c, run, "source_restored", key=key)
    c.execute(
        "UPDATE works SET state='pending',error=NULL,retry=0 WHERE run=? AND id=? "
        "AND state='unavailable'",
        (run, key),
    )
    c.execute("UPDATE runs SET epoch=epoch+1 WHERE id=?", (run,))


def resolve(lib: Library, w: Work) -> str | None:
    ident = parse_identifier(w.identifier)
    return lib.registry.resolve_paper(ident.namespace.value, ident.value)


def adjudicate(
    lib: Library, run: str, key: str, group: str | None, withdrawn: bool, reason: str
) -> None:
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
    """Preprints the host took for this work share its relevance decision."""
    targets = [(key, group)] + [
        (other, key)
        for other, was in c.execute(
            "SELECT w.id,coalesce(d.withdrawn,0) FROM works w LEFT JOIN decisions d USING(run,id) "
            "WHERE w.run=? AND json_extract(w.metadata,'$.substitute_for')=?",
            (run, key),
        )
        if bool(was) != withdrawn
    ]
    for target, joined in targets:
        if c.execute(
            "INSERT INTO decisions VALUES(?,?,?,?,?) ON CONFLICT(run,id) DO UPDATE SET group_id=excluded.group_id,withdrawn=excluded.withdrawn,reason=excluded.reason WHERE group_id IS NOT excluded.group_id OR withdrawn!=excluded.withdrawn OR reason!=excluded.reason",
            (run, target, joined, withdrawn, reason),
        ).rowcount:
            log(c, run, "adjudicated", key=target, group=joined, withdrawn=withdrawn, reason=reason)
            c.execute("UPDATE runs SET epoch=epoch+1 WHERE id=?", (run,))


def norm(text: str) -> str:
    return re.sub(r"\W+", "", text.casefold())


def breadth(rows: list[dict[str, Any]]) -> dict[str, int]:
    """Union transitive aliases, giving ambiguous title pairs at most one credit."""
    parent = list(range(len(rows)))

    def root(i: int) -> int:
        while i != parent[i]:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    seen: dict[Any, int] = {}
    held = 0
    for i, row in enumerate(rows):
        keys: list[Any] = [identity_key(parse_identifier(row["identifier"]))]
        for field in ("id", "group_id", "substitute_for"):
            if row.get(field):
                keys.append(("group", row[field]))
        if row["paper"]:
            keys.append(("paper", row["paper"]))
        if row.get("title") and row.get("author") and row.get("year"):
            keys.extend(
                (norm(row["title"]), norm(row["author"]), y) for y in (row["year"], row["year"] + 1)
            )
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


def contract(lib: Library, r: dict[str, Any]) -> dict[str, Any]:
    scope = r["scope"]
    return dict(
        protocol=PROTOCOL,
        label=label(lib, r["id"]),
        state=r["state"],
        stop=stop(r),
        scope=dict(
            project=scope.project,
            workflow=scope.workflow,
            topic=scope.question,
            cutoff=scope.cutoff,
            exclusions=scope.exclusions,
        ),
        delivery=scope.providers,
        local_checked=bool(r["local"]),
    )


WAITING = ("pending", "active", "retry_wait")
READY = ("verified", "reused")
PAGE_BYTES = 24 * 1024
# Don't carry source abstracts or complete author lists over the ledger boundary for counts.
ROWS = """SELECT w.rowid AS seq,w.id,w.reason,w.basis,w.local,w.state,w.intake,w.error,w.hash,
 w.paper,w.version,w.job,w.representation_gap,d.group_id,coalesce(d.withdrawn,0) withdrawn,
 d.reason correction, json_extract(w.metadata,'$.identifier') identifier,
 json_extract(w.metadata,'$.edition') edition,json_extract(w.metadata,'$.edition_date') edition_date,
 json_extract(w.metadata,'$.substitute_for') substitute_for,json_extract(w.metadata,'$.title') submitted_title,
 json_extract(w.metadata,'$.facts.source') metadata_source,json_extract(w.metadata,'$.facts.edition') metadata_edition,
 json_extract(w.metadata,'$.facts.title') resolved_title,json_extract(w.metadata,'$.known.title') known_title,
 json_extract(w.metadata,'$.facts.authors[0]') first_author, json_extract(w.metadata,'$.author') author,
 json_extract(w.metadata,'$.facts.abstract') IS NOT NULL has_abstract,
 json_extract(w.metadata,'$.year') submitted_year, json_extract(w.metadata,'$.published') submitted_published,
 json_extract(w.metadata,'$.facts.date_kind') date_kind, json_extract(w.metadata,'$.facts.published') source_date
 FROM works w LEFT JOIN decisions d USING(run,id) WHERE w.run=?"""


def _snapshot(
    lib: Library,
    run: str,
    *,
    owner: bool = False,
    keys: set[str] | None = None,
    after: int = 0,
    limit: int | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """One ledger snapshot. Registry changes between stores may leave a pending binding."""
    with transaction(lib) as c:
        access(lib, c, run)
        gone = settle(lib, c, run)
        r = access(lib, c, run)
        r["as_of"] = utcnow()
        sql = ROWS
        params: list[Any] = [run]
        if keys is not None:
            sql += " AND w.id IN (SELECT value FROM json_each(?))"
            params.append(json.dumps(list(keys)))
        sql += " AND w.rowid>? ORDER BY w.rowid LIMIT ?"
        params.extend((after, limit + 1 if limit else -1))
        rows = [dict(x) for x in c.execute(sql, params)]
        acks = dict(
            c.execute(
                "SELECT json_extract(payload,'$.key'),json_extract(payload,'$.job') FROM events WHERE run=? AND kind='metadata_accepted'",
                (run,),
            ).fetchall()
        )
        r["unmeasured"] = [
            dict(x)
            for x in c.execute(
                "SELECT role,count(*) AS calls FROM usage WHERE account=? AND actual IS NULL GROUP BY role",
                (r["account"],),
            )
        ]
        r["live_scouts"] = c.execute(
            "SELECT count(*) FROM grants WHERE account=? AND ended=0 AND role!='review'",
            (r["account"],),
        ).fetchone()[0]
        if owner:
            raw = {x["id"]: dict(x) for x in c.execute("SELECT * FROM works WHERE run=?", (run,))}
            for x in rows:
                extra = raw[x["id"]]
                x.update(json.loads(extra.pop("metadata")))
                x.update(extra)
            r["events"] = [
                dict(x)
                for x in c.execute(
                    "SELECT rowid AS cursor,* FROM events WHERE run=? ORDER BY rowid LIMIT 100",
                    (run,),
                )
            ]
            r["unprojected"] = c.execute(
                "SELECT count(*) FROM routes WHERE run=? AND state!='projected'", (run,)
            ).fetchone()[0]
    identifiers = [parse_identifier(x["identifier"]) for x in rows]
    known = catalog(lib, identifiers)
    facts = index_facts(lib, [x["version"] for x in rows if x["version"]])
    for x, ident in zip(rows, identifiers, strict=True):
        record = known.get(str(ident), {})
        x["identifier"] = str(ident)
        x["key"] = x["id"]
        x["group"] = x["group_id"]
        x["metadata_job"] = acks.get(x["key"])
        x["paper"] = record.get("paper_id") or x["paper"]
        x["resolved_title"] = x["resolved_title"] or record.get("title") or x["known_title"]
        x["title"] = x["resolved_title"] or x["submitted_title"]
        x["has_abstract"] = bool(x["has_abstract"] or record.get("has_abstract"))
        x["has_authors"] = bool(x["first_author"] or record.get("has_authors"))
        x["submitted_author"] = x["author"]
        x["author"] = x["first_author"] or record.get("author") or x["submitted_author"]
        x["published"] = x["source_date"] or record.get("first_public_date")
        if not x["source_date"]:
            x["date_kind"] = "catalog_first_public" if x["published"] else None
        x["year"] = int(x["published"][:4]) if x["published"] else record.get("year")
        if not x["year"] and (x["submitted_year"] or x["submitted_published"]):
            x["date_kind"] = "submitted_hint"
            x["published"] = x["submitted_published"]
            x["year"] = x["submitted_year"] or int(x["published"][:4])
        x["date_precision"] = {10: "day", 7: "month", 4: "year"}.get(
            len(x["published"] or ""), "year" if x["year"] else "unknown"
        )
        if limit and (mismatches := _hint_mismatches(x)):
            x["hint_mismatch"] = mismatches
        x["source"] = sources.source_of(ident) or ident.namespace.value
        if x["key"] in gone:
            x.update(withdrawn=1, correction=gone[x["key"]], partition="withdrawn")
        elif x["withdrawn"]:
            x["partition"] = "dropped"
        elif x["state"] == "ineligible":
            x["partition"] = "ineligible"
        else:
            x["partition"] = "live"
        x["availability"] = (
            x["partition"]
            if x["partition"] != "live"
            else "ready"
            if x["state"] in READY
            else "waiting"
            if x["state"] in WAITING
            else "unavailable"
        )
        if x["availability"] != "ready" or x["intake"] == "failed" or x["version"]:
            x["link"] = (
                sources.landing(ident)
                if ident.namespace != Namespace.URL
                else sources.publisher_url(ident.value)
            )
        if x["version"]:
            f = facts.get(x["version"])
            if f and f["digest"] == x["hash"] and x["hash"]:
                x.update(
                    index_state=f["stage"],
                    index_error=f["error_code"] if f["stage"] == "failed" else None,
                    retryable=f["retryable"] and _retry_allowed(r),
                )
            else:
                x.update(index_state="conflict" if f else "pending", index_error=None)
    return r, rows


def _hint_mismatches(x: dict[str, Any]) -> list[str]:
    """Surface differences, including non-blocking changes across revisions/date kinds."""
    differences = []
    for field in ("title", "author"):
        hint, value = x["submitted_" + field], x[field]
        if hint and value and sources._plain(hint) != sources._plain(value):
            differences.append(field)
    if x["submitted_year"] and x["year"] and x["submitted_year"] != x["year"]:
        differences.append("year")
    if (
        x["submitted_published"]
        and x["published"]
        and not x["submitted_published"].startswith(x["published"])
    ):
        differences.append("published")
    return differences


def _accounting(r: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any]:
    b = breadth([x for x in rows if x["partition"] == "live"])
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
        live_scouts=r["live_scouts"],
        max_parallel=r["agents"].scout.max_parallel,
    )


def _rules(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rules: dict[tuple[str, str], dict[str, Any]] = {}
    for x in rows:
        basis = "substitute" if x["substitute_for"] else x["basis"] or "unknown"
        rule = rules.setdefault(
            (basis, x["reason"]),
            dict(seq=x["seq"], key=x["key"], basis=basis, reason=x["reason"], count=0),
        )
        rule["count"] += 1
    return list(rules.values())


def _retry_allowed(r: dict[str, Any]) -> bool:
    return r["state"] not in ("paused", "cancelled") and r["closed"] != "cancelled"


def _issues(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for x in rows:
        stages: dict[str, str] = {}
        action = "report_gap"
        if x["partition"] == "withdrawn":
            stages["originals"] = "withdrawn"
            action = "exclude"
        elif x["availability"] in ("ineligible", "unavailable"):
            stages["originals"] = x["error"] or x["state"]
            if x["state"] == "conflict":
                action = "investigate_conflict"
            elif x["error"] == "source_not_configured":
                action = "owner_configuration"
        elif x["availability"] == "ready":
            if x["intake"] == "failed":
                stages["intake"] = x["error"] or "failed"
            if x.get("index_state") in ("failed", "conflict", "not_queued"):
                stages["index"] = x.get("index_error") or x["index_state"]
                action = "retry_index" if x.get("retryable") else "operator_check"
        if stages:
            out.append(
                dict(
                    seq=x["seq"],
                    key=x["key"],
                    identifier=x["identifier"],
                    source=x["source"],
                    stages=stages,
                    code=next(iter(stages.values())),
                    link=x.get("link"),
                    action=action,
                )
            )
    return out


ITEM_FIELDS = frozenset(
    ["key", "group", "identifier", "edition", "edition_date", "substitute_for", "title"]
    + ["submitted_title", "resolved_title", "metadata_edition", "metadata_source", "author"]
    + ["submitted_year", "submitted_published", "date_kind", "year", "published", "date_precision"]
    + ["submitted_author", "hint_mismatch"]
    + ["reason", "basis", "local", "availability"]
    + ["state", "intake", "error", "paper", "version", "job", "hash", "representation_gap"]
    + ["index_state", "index_error", "withdrawn", "correction", "metadata_job", "link"]
)


def _page(
    rows: list[dict[str, Any]],
    after: int,
    limit: int,
    *,
    items: bool = False,
    budget: int = PAGE_BYTES,
) -> dict[str, Any]:
    shown: list[dict[str, Any]] = []
    last = None
    remaining = budget - 2
    for x in rows:
        if x["seq"] <= after:
            continue
        item = (
            {k: v for k, v in x.items() if k in ITEM_FIELDS}
            if items
            else {k: v for k, v in x.items() if k != "seq"}
        )
        size = len(json.dumps(item)) + 2  # conservative even for ASCII-escaping clients
        if size > budget - 2:
            item = {
                k: v
                for k, v in item.items()
                if k
                in (
                    "key",
                    "identifier",
                    "basis",
                    "count",
                    "code",
                    "state",
                    "availability",
                    "version",
                    "hash",
                    "job",
                )
            }
            item["oversized"] = True
            size = len(json.dumps(item)) + 2
            if size > budget - 2:
                item = dict(key=x["key"], oversized=True)
                size = len(json.dumps(item)) + 2
        if len(shown) >= limit or size > remaining:
            break
        shown.append(item)
        last = x["seq"]
        remaining -= size
    else:
        last = None
    result: dict[str, Any] = dict(items=shown, next_after=last)
    if not items:
        result["total"] = len(rows)
    return result


def progress(lib: Library, run: str) -> dict[str, Any]:
    r, rows = _snapshot(lib, run)
    counts = Counter(x["partition"] for x in rows)
    live = [x for x in rows if x["partition"] == "live"]
    ready = [x for x in live if x["availability"] == "ready"]
    originals = Counter(x["availability"] for x in live)
    intake = Counter(x["intake"] for x in ready)
    index = Counter(x["index_state"] for x in ready if "index_state" in x)
    errors = dict(
        originals=Counter(x["error"] for x in live if x["state"] not in READY and x["error"]),
        intake=Counter(x["error"] for x in ready if x["error"]),
        index=Counter(
            x["index_error"] or "unknown" for x in ready if x.get("index_state") == "failed"
        ),
    )
    stopped = not _retry_allowed(r)
    failed = (
        {}
        if stopped
        else {x["version"]: x["retryable"] for x in ready if x.get("index_state") == "failed"}
    )
    retryable = sum(failed.values())
    todo = []
    if retryable:
        todo.append(f'{{"op":"retry"}} requeues {retryable} failed index jobs')
    if known := len(failed) - retryable:
        todo.append(
            f'{known} known failures: {{"op":"retry","known_failures":true}} only after the owner verifies a fix'
        )
    if index["not_queued"]:
        todo.append(
            f"{index['not_queued']} have no index job: `research-library reindex` (an operator step)"
        )
    if intake["failed"]:
        todo.append(
            f"{intake['failed']} failed intake for good; report the issues, index retry cannot recover an import"
        )
    rules = _rules(rows)
    by_basis = Counter(x["basis"] or "unknown" for x in rows if not x["substitute_for"])
    issues = _issues(rows)
    return (
        contract(lib, r)
        | _accounting(r, rows)
        | {k: counts[k] for k in ("withdrawn", "dropped", "ineligible", "live")}
        | dict(
            as_of=r["as_of"],
            registered=len(rows),
            originals={k: originals[k] for k in ("ready", "waiting", "unavailable")},
            intake=dict(intake),
            index=dict(index),
            errors={k: dict(v) for k, v in errors.items() if v},
            retryable=retryable,
            next_action="; ".join(todo) or None,
            missing_metadata={
                k: sum(not x.get(field) for x in live)
                for k, field in (
                    ("title", "title"),
                    ("authors", "has_authors"),
                    ("abstract", "has_abstract"),
                    ("year", "year"),
                    ("published", "published"),
                )
            },
            selection=dict(
                by_basis=dict(by_basis),
                substitutes=len(rows) - sum(by_basis.values()),
                rules=_page(rules, 0, 20, budget=PAGE_BYTES // 2),
            ),
            issues=_page(issues, 0, 20, budget=PAGE_BYTES // 2),
        )
    )


def details(
    lib: Library,
    run: str,
    after: int = 0,
    limit: int = 100,
    *,
    view: str = "items",
    identifiers: list[str] | None = None,
    keys: list[str] | None = None,
) -> dict[str, Any]:
    require(
        0 < limit <= 100 and after >= 0 and view in ("items", "issues", "rules", "routes"),
        "invalid_page",
    )
    require(
        not (keys and identifiers) and (view == "items" or not (keys or identifiers)),
        "invalid_filter",
    )
    if view == "routes":
        with transaction(lib) as c:
            access(lib, c, run)
            rows = [
                dict(seq=seq, key=key, state=state, status=status, count=count)
                for seq, key, state, status, count in c.execute(
                    "SELECT rowid,id,state,json_extract(receipt,'$.status'),json_extract(receipt,'$.count') FROM routes WHERE run=? ORDER BY rowid",
                    (run,),
                )
            ]
        return dict(as_of=utcnow()) | _page(rows, after, limit)
    if view == "items":
        wanted = (
            {Work(identifier=i).key() for i in identifiers}
            if identifiers
            else set(keys)
            if keys
            else None
        )
        r, rows = _snapshot(lib, run, keys=wanted, after=after, limit=limit)
    else:
        r, rows = _snapshot(lib, run)
        rows = _issues(rows) if view == "issues" else _rules(rows)
    return dict(as_of=r["as_of"]) | _page(rows, after, limit, items=view == "items")


RETRY_CHUNK = 100


def retry(lib: Library, run: str, known_failures: bool = False) -> dict[str, Any]:
    """Journal before registry writes. Cancellation fences the next chunk, not a committed one."""
    with transaction(lib) as c:
        r = access(lib, c, run, "read")
        require(r["state"] != "paused", "not_running")
        settle(lib, c, run)
        rows = c.execute(
            "SELECT w.version,w.hash FROM works w LEFT JOIN decisions d USING(run,id) WHERE w.run=? "  # noqa: S608
            "AND w.state IN ('verified','reused') AND w.version IS NOT NULL AND coalesce(d.withdrawn,0)=0 AND "
            + STANDING,
            (run,),
        ).fetchall()
        facts = index_facts(lib, [x["version"] for x in rows])
        jobs = list(
            dict.fromkeys(
                v
                for v, h in rows
                if h and (f := facts.get(v)) and f["digest"] == h and f["stage"] == "failed"
            )
        )
        log(c, run, "index_retry", known_failures=known_failures, jobs=len(jobs))
    requeued, skipped = 0, Counter[str]()
    for i in range(0, len(jobs), RETRY_CHUNK):
        with transaction(lib) as c:
            require(access(lib, c, run, "read")["state"] != "paused", "not_running")
            out = retry_index(lib, jobs[i : i + RETRY_CHUNK], known_failures=known_failures)
            del out["items"]
            log(c, run, "index_retried", **out)
        requeued += out["requeued"]
        skipped.update(out["skipped"])
    return dict(requeued=requeued, skipped=dict(skipped))


def owner_view(lib: Library, run: str) -> dict[str, Any]:
    """Raw administrative state, never returned over the agent interface."""
    r, rows = _snapshot(lib, run, owner=True)
    return _accounting(r, rows) | dict(
        owner_uid=r["owner_uid"],
        state=r["state"],
        scope=r["scope"].model_dump(),
        local_checked=bool(r["local"]),
        stop=stop(r),
        limit_scope="host_task",
        items=rows,
        events=r["events"],
        unprojected=r["unprojected"],
        answer=json.loads(r["answer"]) if r["answer"] else None,
    )


def publish(
    lib: Library, run: str, epoch: int, summary: str, limitations: str, refs: list[str]
) -> dict[str, Any]:
    """Freeze a foreground snapshot, not a validation or owner-confirmation decision."""
    with transaction(lib) as c:
        require(
            access(lib, c, run, "read")["scope"].workflow != "research-prefill", "preparation_only"
        )
        settle(lib, c, run)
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
            require(c.execute(CITABLE, (run, ref)).fetchone(), "invalid_evidence")
        c.execute("UPDATE runs SET answer=?,state='finished' WHERE id=?", (json.dumps(result), run))
        log(c, run, "published", epoch=epoch)
        return result
