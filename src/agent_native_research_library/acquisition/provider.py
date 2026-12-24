"""Host-side requests to literature sources: one paced connection per provider, and redirects only
to listed hosts. No model URL is fetched as given; no credential leaves the source it is for.
Also the operator's arXiv discovery routes."""

import fcntl
import json
import secrets
import sqlite3
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from defusedxml import ElementTree
from pydantic import Field

from .. import BUILD
from ..autonomy import Strict, digest, require
from ..errors import LibraryError
from ..identifiers import parse_identifier
from ..library import Library
from ..search_receipts import SearchReceipt, record
from .ledger import access, log, transaction
from .policy import root

USER_AGENT = f"research-library/{BUILD}"
MIN_DELAY = {"arxiv": 3.0}  # seconds between two requests to one provider
DEFAULT_DELAY = 1.0  # the same for providers not listed
MAX_WAIT = 15.0  # a follow-up request sleeps this long for its turn; a longer wait defers it

Hosts = Mapping[str, str]  # host -> the path prefix it may be asked for

ARXIV_HOSTS: Hosts = {
    "arxiv.org": "/pdf/",
    "export.arxiv.org": "/api/query",
    "oaipmh.arxiv.org": "/oai",
}


class Cooldown(LibraryError):
    def __init__(self, until: float) -> None:
        super().__init__("cooldown", "The provider asked for a pause")
        self.until = until


def allowed(url: str, hosts: Hosts) -> bool:
    """Whether ``url`` is plain HTTPS to a listed host under its path prefix."""
    try:
        u = httpx.URL(url)
    except httpx.InvalidURL:
        return False
    return (
        u.scheme == "https"
        and u.port in (None, 443)
        and not u.userinfo
        and u.host in hosts
        and u.path.startswith(hosts[u.host])
        and "/../" not in u.path + "/"
    )


class Route(Strict):
    task_id: str
    query: str = Field(min_length=1, max_length=1500)
    purpose: str = "survey"
    claim_id: str | None = None
    claim_revision: int | None = None
    window_from: int | None = None
    window_to: int | None = None
    facet: str = "general"
    cursor: int = Field(default=0, ge=0)
    retry_of: str | None = None


@contextmanager
def lock(lib: Library, key: str) -> Iterator[None]:
    """Local-kernel fence. A stalled owner is not replaced by lease expiry."""
    with (root(lib) / ("lock-" + digest(key))).open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as e:
            raise LibraryError("busy", "Attempt still running") from e
        yield


def retry(value: str) -> float:
    if value.isdecimal() and len(value) < 15:
        return float(value)
    try:
        return max(0.0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError, OverflowError):
        return 0.0


@contextmanager
def paced(
    lib: Library,
    provider: str,
    url: str,
    transport: httpx.BaseTransport | None = None,
    *,
    hosts: Hosts,
    headers: Mapping[str, str] | None = None,
    follow: bool = True,
    wait: bool = False,
    before: Callable[[sqlite3.Connection], None] | None = None,
) -> Iterator[httpx.Response]:
    """One GET on the provider's single connection, after its pacing delay. The caller reads
    the status (``check``). ``before`` runs in the ledger transaction that claims the turn;
    ``wait`` sleeps for a turn that is at most ``MAX_WAIT`` away instead of raising."""
    require(allowed(url, hosts), "redirect_denied")
    floor = MIN_DELAY.get(provider, DEFAULT_DELAY)
    with lock(lib, "provider:" + provider):
        while True:
            with transaction(lib) as c:
                previous = c.execute(
                    "SELECT until,delay FROM pacing WHERE provider=?", (provider,)
                ).fetchone()
                start = time.time()
                left = previous[0] - start if previous else 0.0
                if left <= 0:
                    if before:
                        before(c)
                    delay = previous[1] if previous else floor
                    c.execute(
                        "INSERT OR REPLACE INTO pacing VALUES(?,?,?)",
                        (provider, start + delay, delay),
                    )
                    break
            if not wait or left > MAX_WAIT:
                raise Cooldown(previous[0])
            time.sleep(left)
        pause = 0.0
        overloaded = False
        try:
            with httpx.Client(
                timeout=60,
                trust_env=False,
                transport=transport,
                headers={
                    "Accept-Encoding": "identity",
                    "User-Agent": USER_AGENT,
                    **(headers or {}),
                },
            ) as client:
                for _ in range(6):
                    response = client.send(client.build_request("GET", url), stream=True)
                    try:
                        if response.is_redirect:
                            require(follow, "redirect_denied")
                            url = str(response.url.join(response.headers.get("location", "")))
                            require(allowed(url, hosts), "redirect_denied")
                            continue
                        pause = retry(response.headers.get("retry-after", ""))
                        overloaded = response.status_code == 429 or response.status_code >= 500
                        yield response
                        return
                    finally:
                        response.close()
                raise LibraryError("redirect_denied", "Too many redirects")
        except httpx.HTTPError as e:
            overloaded = True
            raise LibraryError("provider_outage", "Check provider health") from e
        finally:
            elapsed = time.time() - start
            delay = (
                min(900.0, delay * 2 + secrets.randbelow(4))
                if overloaded
                else max(floor, delay * 0.8, min(60.0, elapsed / 2))
            )
            with transaction(lib) as c:
                c.execute(
                    "UPDATE pacing SET until=?,delay=? WHERE provider=?",
                    (max(start + delay, time.time() + pause), delay, provider),
                )


def check(response: httpx.Response) -> None:
    """The error code of a response that is not the asked-for content. A bot check is reported,
    never solved or evaded."""
    headers = response.headers
    require("cf-mitigated" not in headers and "x-amzn-waf-action" not in headers, "challenge")
    require(response.status_code not in (404, 410), "not_found")
    require(response.status_code not in (401, 403, 451), "forbidden")
    require(response.status_code == 200, "provider_outage")


@contextmanager
def request(
    lib: Library,
    run: str,
    mode: str,
    url: str,
    transport: httpx.BaseTransport | None,
    *,
    source: str = "arxiv",
    provider: str | None = None,
    hosts: Hosts = ARXIV_HOSTS,
    headers: Mapping[str, str] | None = None,
    follow: bool = False,
    wait: bool = False,
    work_key: str | None = None,
    route_key: str | None = None,
) -> Iterator[httpx.Response]:
    """A request a task makes, within its authority: the delivery ``source`` must be one of the
    task's, and local holdings must have been checked."""
    provider = provider or source

    def before(c: sqlite3.Connection) -> None:
        r = access(lib, c, run, mode)
        require(source in r["scope"].providers and r["local"], "provider_denied")
        if work_key:
            require(
                not c.execute(
                    "SELECT 1 FROM decisions WHERE run=? AND id=? AND withdrawn=1",
                    (run, work_key),
                ).fetchone(),
                "withdrawn",
            )
            c.execute(
                "UPDATE works SET attempt=attempt+(state!='active'),state='active' "
                "WHERE run=? AND id=?",
                (run, work_key),
            )
        if route_key:
            require(
                c.execute(
                    "UPDATE routes SET state='active' WHERE run=? AND id=? AND state='pending'",
                    (run, route_key),
                ).rowcount,
                "stale_route",
            )
        log(
            c,
            run,
            "dispatch",
            provider=provider,
            mode=mode,
            work_key=work_key,
            route_key=route_key,
        )

    with paced(
        lib,
        provider,
        url,
        transport,
        hosts=hosts,
        headers=headers,
        follow=follow,
        wait=wait,
        before=before,
    ) as response:
        yield response


def enqueue(lib: Library, run: str, route: Route) -> str:
    with transaction(lib) as c:
        r = access(lib, c, run, "explore")
        require(r["local"] and "arxiv" in r["scope"].providers, "local_or_provider_missing")
        key = digest([run, route.model_dump()])
        template(route, r["scope"].cutoff, key)
        if route.retry_of:
            old = c.execute(
                "SELECT receipt,spec FROM routes WHERE run=? AND id=?", (run, route.retry_of)
            ).fetchone()
            require(
                old
                and old[0]
                and json.loads(old[0])["status"] == "failed"
                and Route.model_validate_json(old[1]).model_copy(
                    update={"retry_of": route.retry_of}
                )
                == route,
                "invalid_retry",
            )
        c.execute(
            "INSERT OR IGNORE INTO routes(run,id,spec,state) VALUES(?,?,?,'pending')",
            (run, key, route.model_dump_json()),
        )
        return key


def template(route: Route, cutoff: str, key: str) -> SearchReceipt:
    return SearchReceipt(
        **route.model_dump(exclude={"facet", "cursor", "retry_of"}),
        receipt_id="aq-" + key,
        source="arxiv",
        cutoff_date=cutoff,
        status="failed",
        detail="outcome_unknown",
    )


def fetch(
    lib: Library, run: str, route: Route, transport: httpx.BaseTransport | None, key: str
) -> dict[str, Any]:
    url = "https://export.arxiv.org/api/query?" + str(
        httpx.QueryParams(search_query=route.query, start=route.cursor, max_results=50)
    )
    with request(lib, run, "explore", url, transport, route_key=key) as response:
        check(response)
        data = bytearray()
        for block in response.iter_bytes(65536):
            data.extend(block)
            require(len(data) <= 8 * 1024**2, "invalid_page")
    try:
        feed = ElementTree.fromstring(bytes(data))
        total = int(feed.findtext("{*}totalResults") or "")
        start = int(feed.findtext("{*}startIndex") or "")
        require(start == route.cursor and total >= 0, "invalid_page")
        hits = []
        for entry in feed.findall("{*}entry"):
            ident = parse_identifier(entry.findtext("{*}id") or "")
            require(ident.namespace == "arxiv" and ident.version, "invalid_page")
            hits.append(
                dict(
                    identifier=str(ident),
                    title=entry.findtext("{*}title"),
                    abstract=entry.findtext("{*}summary"),
                    author=entry.findtext("{*}author/{*}name"),
                    published=entry.findtext("{*}published"),
                )
            )
        after = start + len(hits)
        return dict(
            hits=hits,
            reported_total=total,
            depth=after,
            ranked=True,
            truncated=not hits and after < total,
            next_cursor=after if hits and after < total else None,
        )
    except (ValueError, TypeError, ElementTree.ParseError) as exc:
        raise LibraryError("invalid_page", "Malformed metadata page") from exc


def execute(
    lib: Library, run: str, key: str, transport: httpx.BaseTransport | None = None
) -> dict[str, Any]:
    """One physical attempt per key; active after owner death means uncertain, never auto-replay."""
    with lock(lib, "route:" + key):
        with transaction(lib) as c:
            row = c.execute("SELECT * FROM routes WHERE run=? AND id=?", (run, key)).fetchone()
            require(row, "missing_route")
            state = row["state"]
            r = access(lib, c, run, "explore" if state == "pending" else "reconcile")
            route = Route.model_validate_json(row["spec"])
            receipt = template(route, r["scope"].cutoff, key)

        result = {}
        if state == "pending":
            try:
                result = fetch(lib, run, route, transport, key)
                for hit in result["hits"]:
                    date = hit["published"]
                    hit["cutoff_status"] = (
                        "unknown"
                        if not date
                        else ("later" if date[:10] > r["scope"].cutoff else "eligible")
                    )
                receipt = receipt.model_copy(
                    update=dict(
                        status="ok",
                        detail=f"ranked offset {route.cursor}",
                        count=len(result["hits"]),
                        hits=[h["identifier"] for h in result["hits"][:50]],
                    )
                )
            except LibraryError as e:
                with transaction(lib) as c:
                    if (
                        c.execute("SELECT state FROM routes WHERE id=?", (key,)).fetchone()[0]
                        == "pending"
                    ):
                        raise
                receipt.detail = e.code
        if row["receipt"]:
            receipt = SearchReceipt.model_validate_json(row["receipt"])
            result = json.loads(row["result"])
        else:
            with transaction(lib) as c:
                access(lib, c, run, "reconcile")
                c.execute(
                    "UPDATE routes SET receipt=?,result=?,state='ready' WHERE id=?",
                    (receipt.model_dump_json(), json.dumps(result), key),
                )
                log(c, run, "page", key=key, status=receipt.status, count=receipt.count)

        if state != "projected":
            record(lib, r["scope"].project, receipt)
            with transaction(lib) as c:
                c.execute("UPDATE routes SET state='projected' WHERE id=?", (key,))
        return result | dict(receipt=receipt.model_dump())
