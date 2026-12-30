"""Operator-only supervisor. Foreground discovery, durable asynchronous delivery, no RPC shell."""

import argparse
import json
import os
import secrets
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any

from .. import PROTOCOL
from ..autonomy import digest, require
from ..config import find_config_file, load_config
from ..errors import LibraryError
from ..identifiers import parse_identifier
from ..library import Library
from ..registry import require_current
from . import host, ledger, openreview, policy, provider, scouts, service, sources, transfer
from .bridge import Bridge, Principal

# Persisted `owner_enrolled` format. Independent of PROTOCOL, so a contract change never
# orphans existing runs.
ENROLLMENT = 3


def checked_library(config: Path, *, upgrading: bool = False) -> Library:
    cfg = load_config(config)
    with closing(sqlite3.connect(cfg.registry_file.as_uri() + "?mode=ro", uri=True)) as c:
        require_current(c)
        require(
            c.execute("SELECT value FROM library_meta WHERE key='library_id'").fetchone(),
            "wrong_library",
        )
    lib = Library(cfg)
    if not upgrading:
        with ledger.transaction(lib):
            pass
    return lib


def principal(task: str) -> Principal:
    uid = os.geteuid()
    require(uid == os.getuid() == Path.home().stat().st_uid and uid != 0, "wrong_owner")
    machine = Path("/etc/machine-id").read_text().strip()
    return Principal("linux:" + digest([machine, uid]), task, PROTOCOL)


def enroll(lib: Library, scope: ledger.Scope, queries: list[str]) -> Bridge:
    require(policy.capabilities(lib).get("staging_approved"), "staging_not_approved")
    task = secrets.token_hex(24)
    run = ledger.open_run(
        lib, principal(task).issuer, task, "owner-v1", scope, enrollment=(ENROLLMENT, queries)
    )
    return attach(lib, run)[0]


def _hosted(lib: Library, c: sqlite3.Connection, run: str, account: str) -> dict[str, Any]:
    """The enrollment of a run this host owns."""
    record = c.execute(
        "SELECT payload FROM events WHERE run=? AND kind='owner_enrolled'", (run,)
    ).fetchone()
    require(record, "not_hosted")
    data: dict[str, Any] = json.loads(record[0])
    owner = principal(data["task"])
    require(
        data["protocol"] == ENROLLMENT
        and account == ledger.account_id(lib, c, owner.issuer, owner.task),
        "wrong_host",
    )
    return data


def attach(lib: Library, run: str) -> tuple[Bridge, list[str]]:
    with ledger.transaction(lib) as c:
        row = ledger.access(lib, c, run, "read")
        data = _hosted(lib, c, run, row["account"])
    b = Bridge(lib, lambda: principal(data["task"]), "owner-v1", row["scope"])
    require(b.run == run, "wrong_host")
    return b, data["queries"]


def sync(lib: Library) -> None:
    """Make every hosted run of this user download from the owner's current delivery sources, and
    queue again the works that can be delivered after all.

    Embedded runs keep their grants. Until this runs, `access` revokes a run whose sources were
    removed.
    """
    login = openreview.session()
    with ledger.transaction(lib) as c:
        # Read under the writer lock, so two syncs cannot apply settings in reverse order.
        settings, _ = policy.read(lib)
        configured = settings.providers
        runs = c.execute(
            """SELECT r.id,r.account,r.spec,r.state FROM runs r JOIN accounts a ON a.id=r.account
            WHERE a.owner_uid=anrl_uid() AND r.state!='cancelled' AND a.closed IS NOT 'cancelled'
            AND EXISTS (SELECT 1 FROM events WHERE run=r.id AND kind='owner_enrolled')"""
        ).fetchall()
        for run, account, spec, state in runs:
            try:
                _hosted(lib, c, run, account)
            except LibraryError:
                continue
            review_refusals(c, run)
            scope = ledger.Scope.model_validate_json(spec)
            if scope.workflow not in settings.workflows:
                continue
            if scope.providers != configured:
                scope = scope.model_copy(update={"providers": configured})
                c.execute("UPDATE runs SET spec=? WHERE id=?", (scope.model_dump_json(), run))
                ledger.log(c, run, "delivery", sources=configured)
            if state != "paused":
                requeue(lib, c, run, scope, login[1] if login else None)


def requeue(
    lib: Library, c: sqlite3.Connection, run: str, scope: ledger.Scope, login: float | None
) -> None:
    """Queue unavailable works again once their cause is gone: a source was added, the owner
    signed in to OpenReview, or the library has the edition now. A search for a preprint is made
    again once the notice against one that it passed over is gone."""
    service.settle(lib, c, run)
    for key, passed in c.execute(
        f"SELECT work,passed FROM {transfer.searches('?')} WHERE json_array_length(passed)>0",  # noqa: S608
        (run,),
    ).fetchall():
        if not all(lib.registry.withdrawn_identifier("arxiv", x) for x in json.loads(passed)):
            ledger.log(c, run, "search_reopened", key=key)
    rows = c.execute(
        "SELECT id,metadata,error FROM works w WHERE run=? AND state='unavailable' "  # noqa: S608
        "AND NOT EXISTS (SELECT 1 FROM decisions d WHERE d.run=w.run AND d.id=w.id AND withdrawn=1) "
        "AND " + service.STANDING,
        (run,),
    ).fetchall()
    done = {
        tuple(x)
        for x in c.execute(
            "SELECT json_extract(payload,'$.key'),json_extract(payload,'$.cause') FROM events "
            "WHERE run=? AND kind IN ('requeued','login_used')",
            (run,),
        )
    }
    refused = {
        x[0]
        for x in c.execute(
            "SELECT json_extract(payload,'$.key') FROM events WHERE run=? AND kind='host_refused'",
            (run,),
        )
    }
    revision = c.execute(
        "SELECT coalesce(max(rowid),0) FROM events WHERE run=? AND kind='delivery'", (run,)
    ).fetchone()[0]
    works = [(key, service.Stored.model_validate_json(stored), why) for key, stored, why in rows]
    idents = [parse_identifier(work.identifier) for _, work, _ in works]
    # One registry read for all of them: this runs under the ledger lock, on every host cycle.
    held = lib.registry.with_pdf([(i.namespace.value, i.value) for i in idents])
    for (key, work, failure), ident in zip(works, idents, strict=True):
        source = sources.source_of(ident)
        # A holding comes first: it needs no request and no source.
        found = (ident.namespace.value, ident.value) in held
        causes = [
            f"held:{v['version_id']}"
            for v in (transfer.holdings(lib, work, scope.cutoff)[:1] if found else [])
        ]
        if failure == "source_not_configured" and source in scope.providers:
            causes.append(f"source:{source}:{revision}")
        elif failure == "edition_required":  # refused by a release that needed a version
            causes.append("resolver")
        elif login and (
            failure == "login_required" or (failure == "challenge" and source == "openreview")
        ):
            causes.append(f"login:{login}")
        elif key in refused and failure in ("challenge", "forbidden"):
            causes.append("refusal")
        # one retry for each cause, never a loop
        if cause := next((x for x in causes if (key, x) not in done), None):
            c.execute(
                "UPDATE works SET state='pending',error=NULL,retry=0 WHERE run=? AND id=?",
                (run, key),
            )
            ledger.log(c, run, "requeued", key=key, cause=cause)


def review_refusals(c: sqlite3.Connection, run: str) -> None:
    """Once for a task from before this release, which gave up what arXiv or OpenAlex refused the
    host. Note the works whose own last request such a source refused: each gets one more try, also
    if the task is paused or has dropped it for now. A search for a preprint that ended so, or that
    found nothing without OpenAlex, is made again. What this release gave up already is ``refused``
    for good."""
    if c.execute(
        "SELECT 1 FROM events WHERE run=? AND kind='refusals_reviewed'", (run,)
    ).fetchone():
        return
    ledger.log(c, run, "refusals_reviewed")
    for (key,) in c.execute(
        "SELECT w.id FROM works w JOIN (SELECT json_extract(payload,'$.work_key') AS work,"
        "json_extract(payload,'$.provider') AS provider,max(rowid) FROM events WHERE run=?1 "
        "AND kind='dispatch' AND json_extract(payload,'$.mode')='transfer' GROUP BY work) d "
        "ON d.work=w.id WHERE w.run=?1 AND w.state='unavailable' "
        "AND w.error IN ('challenge','forbidden') "
        "AND d.provider IN (SELECT value FROM json_each(?2)) AND w.id NOT IN "
        "(SELECT json_extract(payload,'$.key') FROM events WHERE run=?1 AND kind='refused')",
        (run, json.dumps(sorted(provider.SHARED))),
    ).fetchall():
        ledger.log(c, run, "host_refused", key=key)
    for (key,) in c.execute(
        "SELECT DISTINCT json_extract(s.payload,'$.key') FROM events s WHERE s.run=?1 "
        "AND s.kind='substitute_search' AND json_extract(s.payload,'$.found') IS NULL "
        "AND (json_extract(s.payload,'$.stopped') IN ('challenge','forbidden') "
        "OR json_extract(s.payload,'$.key') IN (SELECT json_extract(payload,'$.key') FROM events "
        "WHERE run=?1 AND kind='openalex_challenged')) AND json_extract(s.payload,'$.key') NOT IN "
        "(SELECT json_extract(payload,'$.key') FROM events WHERE run=?1 AND kind='refused')",
        (run,),
    ).fetchall():
        ledger.log(c, run, "search_reopened", key=key)


def pending(lib: Library) -> list[str]:
    """The tasks with work left, the one whose last request is oldest first: a source serves one
    request at a time, so a long task must not take every turn."""
    with ledger.transaction(lib) as c:
        settings, _ = policy.read(lib)
        c.create_function("namespace", 1, lambda ident: parse_identifier(ident).namespace)
        c.create_function("source", 1, lambda i: sources.source_of(parse_identifier(i)))
        c.create_function("substitutable", 1, lambda code: code in transfer.SUBSTITUTABLE)
        searched = transfer.searches("SELECT id FROM runs WHERE state='running'")
        accepted = transfer.accepted("SELECT id FROM runs WHERE state IN ('running','finished')")
        return [
            r[0]
            for r in c.execute(
                f"""SELECT DISTINCT r.id FROM runs r JOIN works w ON w.run=r.id
            WHERE r.account IN (SELECT id FROM accounts WHERE owner_uid=anrl_uid() AND closed IS NOT 'cancelled')
            AND json_extract(r.spec,'$.workflow') IN (SELECT value FROM json_each(?))
            AND NOT EXISTS (SELECT 1 FROM json_each(r.spec,'$.providers')
                WHERE value NOT IN (SELECT value FROM json_each(?)))
            AND r.state IN ('running','finished') AND EXISTS
              (SELECT 1 FROM events WHERE run=r.id AND kind='owner_enrolled')
            AND (w.intake='accepted' OR NOT EXISTS (SELECT 1 FROM decisions d
                WHERE d.run=w.run AND d.id=w.id AND d.withdrawn=1))
            AND (w.intake='accepted' OR {service.STANDING})
            AND (w.state IN ('active','pending','retry_wait') OR
                 (w.state='verified' AND w.intake IN ('pending','accepted')) OR
                 ({transfer.METADATA_ELIGIBLE} AND EXISTS (SELECT 1 FROM json_each(r.spec,'$.providers')
                    WHERE value=source(json_extract(w.metadata,'$.identifier')))
                    AND (w.run,w.id) NOT IN {accepted}) OR
                 (w.state='unavailable' AND substitutable(w.error)
                    AND r.state='running' AND r.account IN (SELECT id FROM accounts
                        WHERE closed IS NULL AND spent+estimated<?)
                    AND namespace(json_extract(w.metadata,'$.identifier')) NOT IN ('arxiv','local')
                    AND EXISTS (SELECT 1 FROM json_each(r.spec,'$.providers') WHERE value='arxiv')
                    AND (w.run,w.id) NOT IN (SELECT run,work FROM {searched})))
            AND w.retry<=? ORDER BY (SELECT max(rowid) FROM events WHERE run=r.id AND kind='dispatch'),
              r.rowid""",  # noqa: S608 - trusted predicates
                (
                    json.dumps(list(settings.workflows)),
                    json.dumps(settings.providers),
                    settings.token_budget,
                    time.time(),
                ),
            )
        ]


def cycle(lib: Library) -> None:
    try:
        sync(lib)
        scheduled = pending(lib)
    except Exception as exc:
        if error(exc) == "restart_required":
            raise  # the settings changed: only a new process of this host can apply them
        print(json.dumps({"delivery_error": error(exc)}), flush=True)
        return
    for run in scheduled:
        try:
            with lib.registry.read():  # shared by the many reads of a turn
                attach(lib, run)[0].tick()
        except Exception as exc:
            # Never log private handles, queries, paths or credential-bearing exception text.
            print(json.dumps({"delivery_error": error(exc)}), flush=True)


def error(exc: Exception) -> str:
    return exc.code if isinstance(exc, LibraryError) else type(exc).__name__


def connected(lib: Library) -> bool:
    try:
        with provider.lock(lib, f"owner-pump:{lib.actor_uid}"):
            return False
    except LibraryError as exc:
        if exc.code != "busy":
            raise
        return True


def daemon(lib: Library) -> None:
    from threading import Thread

    from .binding import listen

    with provider.lock(lib, f"owner-pump:{lib.actor_uid}"):

        def serve_bindings() -> None:
            while True:
                try:
                    listen(lib)
                except Exception as exc:
                    print(json.dumps({"listener_offline": error(exc)}), flush=True)
                    time.sleep(15)

        Thread(target=serve_bindings, daemon=True).start()
        while True:
            cycle(lib)
            time.sleep(4)


def capacity(b: Bridge) -> int:
    # Called under exclusive discovery ownership. An unbound grant is not proof of exit.
    with ledger.transaction(b.lib) as c:
        c.execute("DELETE FROM queue WHERE run=? AND role='scout' AND grant_id IS NULL", (b.run,))
        outstanding = list(
            c.execute("SELECT id FROM grants WHERE run=? AND role!='review' AND ended=0", (b.run,))
        )
    remaining = policy.read(b.lib)[1].scout.max_parallel
    for (grant,) in outstanding:
        try:
            ledger.reconcile(b.lib, grant)
        except LibraryError as exc:
            if exc.code not in ("unknown_exit", "still_running", "live_descendant"):
                raise
            remaining -= 1
    require(remaining > 0, "queue_scout")
    return remaining


def classify(b: Bridge, key: str, items: list[dict[str, Any]]) -> None:
    scope = b._scope("explore")
    with ledger.transaction(b.lib) as c:
        completed = {
            json.loads(x[0])["batch"]
            for x in c.execute(
                "SELECT payload FROM events WHERE run=? AND kind='screened_batch'", (b.run,)
            )
        }
        saved = {
            p["batch"]: p["flags"]
            for (raw,) in c.execute(
                "SELECT payload FROM events WHERE run=? AND kind='scout_result'", (b.run,)
            )
            if (p := json.loads(raw))["route"] == key
        }

    def finish(i: int, hits: list[dict[str, Any]], child: scouts.Child | None) -> None:
        batch_id = digest([key, i])
        if child is not None:
            flags = child.result(len(hits))
            with ledger.transaction(b.lib) as c:
                ledger.log(c, b.run, "scout_result", batch=batch_id, route=key, flags=flags)
        else:
            flags = saved[batch_id]
        # Raw hints go through exactly the same per-item validation as agent submissions.
        selected = []
        for keep, hit in zip(flags, hits, strict=True):
            if not keep:
                continue
            day = (hit.get("published") or "")[:10]
            selected.append(
                dict(
                    identifier=hit["identifier"],
                    title=hit.get("title"),
                    author=hit.get("author") or "",
                    published=day or None,
                    year=int(day[:4]) if day[:4].isdecimal() else None,
                )
            )
        exceptions: list[dict[str, Any]] = []
        if selected:
            group = service.Group(
                basis="judgment", reason="Public abstract relevance screen", items=selected
            )
            exceptions = service.screen(b.lib, b.run, [group])["exceptions"]
        with ledger.transaction(b.lib) as c:
            for exc in exceptions:
                if exc.get("code") == "metadata_conflict":
                    work = service.Work.model_validate(selected[exc["item"]])
                    ledger.log(c, b.run, "metadata_conflict", key=work.key(), route=key)
            ledger.log(
                c,
                b.run,
                "screened_batch",
                batch=batch_id,
                route=key,
                offset=i,
                flags=flags,
                exceptions=exceptions,
            )

    todo = []
    for i in range(0, len(items), 8):
        if digest([key, i]) in completed:
            continue
        hits = items[i : i + 8]
        if digest([key, i]) in saved:
            finish(i, hits, None)
        else:
            todo.append((i, hits))
    while todo:
        limit = capacity(b)
        batch, todo = todo[:limit], todo[limit:]
        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
            futures = []
            for i, hits in batch:
                child = scouts.Child(b, scouts.prompt(scope.question, hits))
                child.start()
                try:
                    future = pool.submit(finish, i, hits, child)
                except BaseException:
                    child.close()
                    raise
                futures.append(future)
            for future in futures:
                future.result()


def discover(b: Bridge, queries: list[str], *, retry_failed: bool = False) -> None:
    with provider.lock(b.lib, "discovery:" + b.run):
        scope = b._scope("explore")
        service.local(b.lib, b.run, scope.question)
        routes = [
            provider.Route(task_id="owner-" + digest([b.owner.task, i]), query=q)
            for i, q in enumerate(queries)
        ]
        gaps = []
        while routes:
            route = routes.pop(0)
            key = provider.enqueue(b.lib, b.run, route)
            # Only an explicit continuation retries an observed transient failure. Never
            # retry ambiguous dispatches or loop on failures from this invocation.
            while retry_failed:
                with ledger.transaction(b.lib) as c:
                    receipt = c.execute(
                        "SELECT receipt FROM routes WHERE id=? AND state='projected'", (key,)
                    ).fetchone()
                if not receipt or json.loads(receipt[0]).get("detail") not in (
                    "provider_outage",
                    "source_refused",
                ):
                    break
                route = route.model_copy(update={"retry_of": key})
                key = provider.enqueue(b.lib, b.run, route)
            while True:
                try:
                    page = provider.execute(b.lib, b.run, key)
                    break
                except LibraryError as exc:
                    if exc.code not in ("busy", "cooldown"):
                        raise
                    time.sleep(1)
            if page["receipt"]["status"] != "ok":
                gaps.append("search_failed")
                with ledger.transaction(b.lib) as c:
                    ledger.log(c, b.run, "route_gap", route=key, reason=page["receipt"]["detail"])
                continue
            hits = [h for h in page["hits"] if h["cutoff_status"] == "eligible"]
            classify(b, key, hits)
            if page["truncated"] or any(h["cutoff_status"] == "unknown" for h in page["hits"]):
                gaps.append("incomplete_page")
                with ledger.transaction(b.lib) as c:
                    ledger.log(c, b.run, "route_gap", route=key, reason="incomplete_page")
            if page["next_cursor"] is not None:
                routes.append(
                    route.model_copy(update={"cursor": page["next_cursor"], "retry_of": None})
                )
        with ledger.transaction(b.lib) as c:
            ledger.log(c, b.run, "discovery_pass", routes=len(queries), gaps=gaps)
        if gaps:
            raise LibraryError(gaps[0], gaps[0].replace("_", " "))


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    subs.add_parser("serve")
    upgrade = subs.add_parser("upgrade-ledger", help="Offline acquisition format 3 to 4 upgrade")
    upgrade.add_argument("--expected-library", required=True)
    upgrade.add_argument(
        "--offline",
        action="store_true",
        required=True,
        help="Confirm all writers stopped, transfers reconciled, restore verified",
    )
    reopen = subs.add_parser("reopen-prefill", help="Resume an authorized historical Prefill")
    reopen.add_argument("run", choices=["-"], help="Use - to read the private handle from stdin")
    reopen.add_argument("--reason", required=True)
    for name in ("health", "list"):
        subs.add_parser(name)
    create = subs.add_parser("start")
    create.add_argument("--project", default="default")
    create.add_argument("--workflow", required=True)
    create.add_argument("--topic", required=True)
    create.add_argument(
        "--arxiv-query",
        action="append",
        default=[],
        help="Exact public arXiv query for host discovery; sends the topic and public metadata to Claude Scouts",
    )
    for name in ("continue", "status", "cancel", "usage"):
        cmd = subs.add_parser(name)
        cmd.add_argument("run")
        if name == "usage":
            cmd.add_argument("role", choices=["main", "review", "scout"])
            cmd.add_argument("event")
            cmd.add_argument("tokens", type=int)
    try:
        args = parser.parse_args()
        if getattr(args, "run", None) == "-":
            args.run = input().strip()
        principal("startup")
        config = find_config_file()
        require(not config.is_symlink(), "missing_private_config")
        if args.action == "upgrade-ledger":
            from .maintenance import upgrade_ledger

            print(
                json.dumps(
                    upgrade_ledger(checked_library(config, upgrading=True), args.expected_library)
                )
            )
            return
        lib = checked_library(config)
        if args.action == "reopen-prefill":
            from .maintenance import reopen_prefill

            reopen_prefill(lib, args.run, args.reason)
            print(json.dumps({"state": "running"}))
            return
        if args.action == "serve":
            daemon(lib)
            return
        if args.action == "health":
            from .binding import reachable

            print(
                json.dumps(
                    dict(
                        protocol=PROTOCOL,
                        pump_running=connected(lib),
                        listener=reachable(lib),
                        pending=len(pending(lib)),
                        refused_by=provider.refusing(lib),
                        policy=policy.capabilities(lib)["state"],
                        scout_credential_present=bool(os.getenv("CLAUDE_CODE_OAUTH_TOKEN")),
                    )
                )
            )
            return
        if args.action == "list":
            with ledger.transaction(lib) as c:
                print(
                    json.dumps(
                        [
                            dict(x)
                            for x in c.execute(
                                "SELECT r.id,r.state FROM runs r JOIN events e ON e.run=r.id WHERE e.kind='owner_enrolled' AND r.account IN (SELECT id FROM accounts WHERE owner_uid=anrl_uid())"
                            )
                        ]
                    )
                )
            return
        if args.action == "cancel":
            print(json.dumps(dict(reconcile=host.cancel(lib, args.run))))
            return
        if args.action == "start":
            queries = list(dict.fromkeys(args.arxiv_query))
            for q in queries:
                provider.Route(task_id="check", query=q)
            sources = policy.read(lib)[0].providers
            require(not queries or "arxiv" in sources, "arxiv_not_configured")
            require(connected(lib), "pump_offline")
            spec = ledger.Scope(
                project=args.project,
                workflow=args.workflow,
                question=args.topic,
                cutoff=date.today().isoformat(),
                providers=sources,
            )
            b = enroll(lib, spec, queries)
            print(json.dumps(dict(run=b.run)), flush=True)
        else:
            if args.action == "continue":
                sync(lib)
            b, queries = attach(lib, args.run)
        if args.action in ("start", "continue"):
            discover(b, queries, retry_failed=args.action == "continue")
        if args.action == "usage":
            b.usage(
                "operator:" + args.event, args.role, ledger.Usage(inputs=args.tokens, outputs=0)
            )
        print(json.dumps(b.status() | dict(pump_running=connected(lib))))
    except Exception as exc:
        parser.exit(1, json.dumps(dict(error=error(exc))) + "\n")


if __name__ == "__main__":
    main()
