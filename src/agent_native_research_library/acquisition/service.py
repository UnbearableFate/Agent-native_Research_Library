"""Agent surface: search locally, screen, observe and publish without owning host grants."""

import json
import re
from datetime import date
from typing import Any

from pydantic import Field

from ..autonomy import Strict, digest, require
from ..identifiers import identity_key, parse_identifier
from ..library import Library
from ..retrieval import search_local
from .ledger import access, log, transaction


class Work(Strict):
    identifier: str
    title: str = Field(min_length=1, max_length=1000)
    author: str = ""
    year: int | None = Field(default=None, ge=1, le=9999)
    published: str | None = None

    def key(self) -> str:
        return digest(str(parse_identifier(self.identifier)))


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
            """SELECT rowid AS cursor,paper_id,title,authors_json,year,abstract FROM papers
            WHERE rowid>? AND (year IS NULL OR year<=?) AND
            (instr(lower(coalesce(title,'')||' '||coalesce(abstract,'')),lower(?)) OR EXISTS
            (SELECT 1 FROM identifiers i WHERE i.paper_id=papers.paper_id AND instr(lower(i.value),lower(?))))
            ORDER BY rowid LIMIT ?""",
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


def resolve(lib: Library, w: Work) -> str | None:
    ident = parse_identifier(w.identifier)
    return lib.registry.resolve_paper(ident.namespace.value, ident.value)


def screen(lib: Library, run: str, work: Work, reason: str) -> str:
    key = work.key()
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
            require(Work.model_validate_json(old[0]) == work, "metadata_conflict")
            return key
        c.execute(
            "INSERT INTO works(run,id,metadata,reason,local,paper) VALUES(?,?,?,?,?,?)",
            (run, key, work.model_dump_json(), reason, int(bool(pid)), pid),
        )
        log(c, run, "included", key=key, reason=reason)
        c.execute("UPDATE runs SET epoch=epoch+1 WHERE id=?", (run,))
    return key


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
        if c.execute(
            "INSERT INTO decisions VALUES(?,?,?,?,?) ON CONFLICT(run,id) DO UPDATE SET group_id=excluded.group_id,withdrawn=excluded.withdrawn,reason=excluded.reason WHERE group_id IS NOT excluded.group_id OR withdrawn!=excluded.withdrawn OR reason!=excluded.reason",
            (run, key, group, withdrawn, reason),
        ).rowcount:
            log(c, run, "adjudicated", key=key, group=group, withdrawn=withdrawn, reason=reason)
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
        w = Work.model_validate_json(row["metadata"])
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


def progress(lib: Library, run: str, cursor: int = 0) -> dict[str, Any]:
    require(cursor >= 0, "invalid_cursor")
    with transaction(lib) as c:
        r = access(lib, c, run)
        rows = [
            dict(x)
            for x in c.execute(
                "SELECT w.*,d.group_id,coalesce(d.withdrawn,0) withdrawn,d.reason correction FROM works w LEFT JOIN decisions d USING(run,id) WHERE w.run=? ORDER BY w.rowid",
                (run,),
            )
        ]
        changes = [
            dict(x)
            for x in c.execute(
                "SELECT rowid AS cursor,* FROM events WHERE run=? AND rowid>? ORDER BY rowid LIMIT 100",
                (run, cursor),
            )
        ]
        unknown = [
            dict(x)
            for x in c.execute(
                "SELECT role,count(*) AS calls FROM usage WHERE account=? AND actual IS NULL GROUP BY role",
                (r["account"],),
            )
        ]
        live = c.execute(
            "SELECT count(*) FROM grants WHERE account=? AND ended=0 AND role!='review'",
            (r["account"],),
        ).fetchone()[0]
        pending = c.execute(
            "SELECT count(*) FROM routes WHERE run=? AND state!='projected'", (run,)
        ).fetchone()[0]
    for item in rows:
        item["paper"] = resolve(lib, Work.model_validate_json(item["metadata"])) or item["paper"]
    b = breadth([x for x in rows if not x["withdrawn"]])
    policy = r["policy"]
    budget = policy.token_budget
    target = policy.workflows[r["scope"].workflow].min_papers
    used = r["spent"] + r["estimated"]
    items = []
    for item in rows:
        w = json.loads(item.pop("metadata"))
        if item["version"]:
            version = lib.registry.get_version(item["version"])
            item["index_state"] = (
                version["state"] if version and version["digest"] == item["hash"] else "conflict"
            )
        items.append(
            item
            | w
            | dict(
                date_precision="day"
                if w.get("published")
                else ("year" if w.get("year") else "unknown")
            )
        )
    return dict(
        owner_uid=r["owner_uid"],
        state=r["state"],
        scope=r["scope"].model_dump(),
        epoch=r["epoch"],
        local_checked=bool(r["local"]),
        breadth=b | dict(target=target, shortfall=max(0, target - b["relevant"])),
        usage=dict(
            measured=r["spent"],
            estimated=r["estimated"],
            unmeasured=unknown,
            coverage="host-reported only; pre-task and unreported calls unknown",
            budget=budget,
            observed_overrun=max(0, r["spent"] - budget),
            signal_overrun=max(0, used - budget),
        ),
        stop=r["closed"] or ("budget_reached" if used >= budget else None),
        live_scouts=live,
        limit_scope="host_task",
        max_parallel=r["agents"].scout.max_parallel,
        items=items,
        events=changes,
        next_cursor=changes[-1]["cursor"] if changes else cursor,
        unprojected=pending,
        answer=json.loads(r["answer"]) if r["answer"] else None,
    )


def publish(
    lib: Library, run: str, epoch: int, summary: str, limitations: str, refs: list[str]
) -> dict[str, Any]:
    """Freeze a foreground snapshot, not a validation or owner-confirmation decision."""
    with transaction(lib) as c:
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
                c.execute(
                    "SELECT 1 FROM events e JOIN works w ON w.run=e.run AND w.id=json_extract(e.payload,'$.key') LEFT JOIN decisions d ON d.run=w.run AND d.id=w.id WHERE e.run=? AND e.kind='read' AND json_extract(e.payload,'$.ref')=? AND w.hash=json_extract(e.payload,'$.hash') AND w.state!='conflict' AND coalesce(d.withdrawn,0)=0",
                    (run, ref),
                ).fetchone(),
                "invalid_evidence",
            )
        c.execute("UPDATE runs SET answer=?,state='finished' WHERE id=?", (json.dumps(result), run))
        log(c, run, "published", epoch=epoch)
        return result
