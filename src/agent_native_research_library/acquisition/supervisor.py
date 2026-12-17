"""Operator-only supervisor. Foreground discovery, durable asynchronous delivery, no RPC shell."""

import argparse
import json
import os
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path
from typing import Any

from .. import PROTOCOL
from ..autonomy import digest, require
from ..config import load_config
from ..errors import LibraryError
from ..library import Library
from . import host, ledger, policy, provider, scouts, service
from .bridge import Bridge, Principal


def principal(task: str) -> Principal:
    uid = os.geteuid()
    require(uid == os.getuid() == Path.home().stat().st_uid and uid != 0, "wrong_owner")
    machine = Path("/etc/machine-id").read_text().strip()
    return Principal("linux:" + digest([machine, uid]), task, PROTOCOL)


def enroll(lib: Library, scope: ledger.Scope, queries: list[str]) -> Bridge:
    require(policy.capabilities(lib).get("staging_approved"), "staging_not_approved")
    task = secrets.token_hex(24)
    b = Bridge(lib, lambda: principal(task), "owner-v1", scope)
    with ledger.transaction(lib) as c:
        ledger.log(c, b.run, "owner_enrolled", task=task, queries=queries, protocol=PROTOCOL)
    return b


def attach(lib: Library, run: str) -> tuple[Bridge, list[str]]:
    with ledger.transaction(lib) as c:
        row = ledger.access(lib, c, run, "read")
        record = c.execute(
            "SELECT payload FROM events WHERE run=? AND kind='owner_enrolled'", (run,)
        ).fetchone()
        require(record, "not_hosted")
        data = json.loads(record[0])
        owner = principal(data["task"])
        require(
            data["protocol"] == PROTOCOL
            and row["account"] == digest([owner.issuer, lib.registry.library_id(), owner.task]),
            "wrong_host",
        )
    b = Bridge(lib, lambda: principal(owner.task), "owner-v1", row["scope"])
    require(b.run == run, "wrong_host")
    return b, data["queries"]


def pending(lib: Library) -> list[str]:
    with ledger.transaction(lib) as c:
        return [
            r[0]
            for r in c.execute(
                """SELECT DISTINCT r.id FROM runs r JOIN works w ON w.run=r.id
            WHERE r.state IN ('running','finished') AND EXISTS
              (SELECT 1 FROM events WHERE run=r.id AND kind='owner_enrolled')
            AND (w.intake='accepted' OR NOT EXISTS (SELECT 1 FROM decisions d
                WHERE d.run=w.run AND d.id=w.id AND d.withdrawn=1))
            AND (w.state IN ('active','pending','retry_wait') OR
                 (w.state='verified' AND w.intake IN ('pending','accepted')) OR
                 (w.state='unavailable' AND EXISTS (SELECT 1 FROM json_each(r.spec,'$.providers')
                    WHERE value IN ('arxiv','doi') AND lower(json_extract(w.metadata,'$.identifier')) LIKE value||':%') AND NOT EXISTS
                   (SELECT 1 FROM events WHERE run=r.id AND kind='metadata_accepted'
                    AND json_extract(payload,'$.key')=w.id)))
            AND w.retry<=? ORDER BY r.rowid""",
                (time.time(),),
            )
        ]


def cycle(lib: Library) -> None:
    for run in pending(lib):
        try:
            b, _ = attach(lib, run)
            b.tick()
        except Exception as exc:
            # Never log private handles, queries, paths or credential-bearing exception text.
            print(json.dumps({"delivery_error": error(exc)}), flush=True)


def error(exc: Exception) -> str:
    return exc.code if isinstance(exc, LibraryError) else type(exc).__name__


def connected(lib: Library) -> bool:
    try:
        with provider.lock(lib, "owner-pump-v1"):
            return False
    except LibraryError as exc:
        if exc.code != "busy":
            raise
        return True


def daemon(lib: Library) -> None:
    with provider.lock(lib, "owner-pump-v1"):
        while True:
            cycle(lib)
            time.sleep(4)


def classify(b: Bridge, key: str, items: list[dict[str, Any]]) -> None:
    scope = b._scope("explore")
    with ledger.transaction(b.lib) as c:
        completed = {
            json.loads(x[0])["batch"]
            for x in c.execute(
                "SELECT payload FROM events WHERE run=? AND kind='screened_batch'", (b.run,)
            )
        }
    todo = [
        (i, items[i : i + 8]) for i in range(0, len(items), 8) if digest([key, i]) not in completed
    ]
    while todo:
        limit = policy.read(b.lib)[1].scout.max_parallel
        batch, todo = todo[:limit], todo[limit:]
        with ThreadPoolExecutor(max_workers=len(batch)) as pool:
            futures = []
            for i, hits in batch:
                child = scouts.Child(b, scouts.prompt(scope.question, hits))
                child.start()
                try:
                    future = pool.submit(child.result, len(hits))
                except BaseException:
                    child.close()
                    raise
                futures.append((i, hits, future))
            for i, hits, future in futures:
                flags = future.result()
                for keep, h in zip(flags, hits, strict=True):
                    if keep:
                        work = service.Work(
                            identifier=h["identifier"],
                            title=h["title"],
                            author=h["author"] or "",
                            published=h["published"][:10],
                            year=int(h["published"][:4]),
                        )
                        service.screen(b.lib, b.run, work, "Public abstract relevance screen")
                with ledger.transaction(b.lib) as c:
                    ledger.log(
                        c,
                        b.run,
                        "screened_batch",
                        batch=digest([key, i]),
                        route=key,
                        offset=i,
                        flags=flags,
                    )


def discover(b: Bridge, queries: list[str], *, retry_failed: bool = False) -> None:
    with provider.lock(b.lib, "discovery:" + b.run):
        scope = b._scope("explore")
        service.local(b.lib, b.run, scope.question)
        routes = [
            provider.Route(task_id="owner-" + digest([b.owner.task, i]), query=q)
            for i, q in enumerate(queries)
        ]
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
                if not receipt or json.loads(receipt[0]).get("detail") != "provider_outage":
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
            require(page["receipt"]["status"] == "ok", "search_failed")
            hits = [h for h in page["hits"] if h["cutoff_status"] == "eligible"]
            classify(b, key, hits)
            require(
                not page["truncated"]
                and not any(h["cutoff_status"] == "unknown" for h in page["hits"]),
                "incomplete_page",
            )
            if page["next_cursor"] is not None:
                routes.append(
                    route.model_copy(update={"cursor": page["next_cursor"], "retry_of": None})
                )
        with ledger.transaction(b.lib) as c:
            ledger.log(c, b.run, "discovery_pass", routes=len(queries))


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="action", required=True)
    for name in ("serve", "health", "list"):
        subs.add_parser(name)
    create = subs.add_parser("start")
    create.add_argument("--project", default="default")
    create.add_argument("--workflow", required=True)
    create.add_argument("--topic", required=True)
    create.add_argument(
        "--public-arxiv",
        action="append",
        default=[],
        help="Exact public arXiv query; authorizes sending the topic and public metadata to Claude",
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
        config = Path.home() / ".config/research-library/config.yaml"
        require(config.is_file() and not config.is_symlink(), "missing_private_config")
        lib = Library(load_config(config))
        if args.action == "serve":
            daemon(lib)
            return
        if args.action == "health":
            print(
                json.dumps(
                    dict(
                        protocol=PROTOCOL,
                        pump_running=connected(lib),
                        pending=len(pending(lib)),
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
                                "SELECT r.id,r.state FROM runs r JOIN events e ON e.run=r.id WHERE e.kind='owner_enrolled'"
                            )
                        ]
                    )
                )
            return
        if args.action == "cancel":
            print(json.dumps(dict(reconcile=host.cancel(lib, args.run))))
            return
        if args.action == "start":
            queries = list(dict.fromkeys(args.public_arxiv))
            for q in queries:
                provider.Route(task_id="check", query=q)
            require(connected(lib), "pump_offline")
            spec = ledger.Scope(
                project=args.project,
                workflow=args.workflow,
                question=args.topic,
                cutoff=date.today().isoformat(),
                providers=["arxiv"] if queries else [],
            )
            b = enroll(lib, spec, queries)
            print(json.dumps(dict(run=b.run)), flush=True)
        else:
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
