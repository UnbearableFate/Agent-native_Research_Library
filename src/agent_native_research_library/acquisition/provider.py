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
REDIRECT_WAIT = 60.0  # the longest pause a redirect may ask for before it is followed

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


def pause_asked(response: httpx.Response) -> float:
    """The pause a response asks for. Some rate limiters (Zenodo's) send Retry-After on every
    answer, naming when their window resets: with quota left that asks for nothing."""
    quota = response.headers.get("x-ratelimit-remaining", "0")
    if response.status_code not in (429, 503) and quota != "0":
        return 0.0
    return retry(response.headers.get("retry-after", ""))


def _claim(
    lib: Library,
    provider: str,
    floor: float,
    wait: bool,
    before: Callable[[sqlite3.Connection], None] | None,
) -> tuple[float, float]:
    """Take this provider's next turn: its start and the delay it leaves behind."""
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
                    "INSERT OR REPLACE INTO pacing VALUES(?,?,?)", (provider, start + delay, delay)
                )
                return start, delay
        if not wait or left > MAX_WAIT:
            raise Cooldown(previous[0])
        time.sleep(left)


def _settle(
    lib: Library, provider: str, floor: float, start: float, delay: float, status: int, pause: float
) -> None:
    """Set the provider's next turn from what it answered (``status`` 0: no answer)."""
    elapsed = time.time() - start
    delay = (
        min(900.0, delay * 2 + secrets.randbelow(4))
        if status == 0 or status == 429 or status >= 500
        else max(floor, delay * 0.8, min(60.0, elapsed / 2))
    )
    with transaction(lib) as c:
        c.execute(
            "UPDATE pacing SET until=?,delay=? WHERE provider=?",
            (max(start + delay, time.time() + pause), delay, provider),
        )


@contextmanager
def paced(
    lib: Library,
    provider: str | None,
    url: str,
    transport: httpx.BaseTransport | None = None,
    *,
    hosts: Hosts,
    headers: Mapping[str, str] | None = None,
    follow: bool = True,
    wait: bool = False,
    before: Callable[[sqlite3.Connection], None] | None = None,
) -> Iterator[httpx.Response]:
    """One GET, following its redirects. Every hop takes its own turn on the single connection of
    its provider (``provider``, or else its host) and passes ``before`` in the ledger transaction
    that claims the turn. The caller reads the status (``check``); a bot check is raised here,
    before any redirect. ``wait`` sleeps for a turn at most ``MAX_WAIT`` away instead of raising.
    A redirect is followed after the pause it asks for, up to ``REDIRECT_WAIT``."""
    require(allowed(url, hosts), "redirect_denied")
    hold = 0.0  # what a redirect asked us to wait before following it
    for hop in range(6):
        time.sleep(hold)
        name = provider or "host:" + httpx.URL(url).host
        floor = MIN_DELAY.get(name, DEFAULT_DELAY)
        with (
            lock(lib, "provider:" + name),
            httpx.Client(
                timeout=60,
                trust_env=False,
                transport=transport,
                headers={
                    "Accept-Encoding": "identity",
                    "User-Agent": USER_AGENT,
                    **(headers or {}),
                },
            ) as client,
        ):
            start, delay = _claim(lib, name, floor, wait or hop > 0, before)
            status, pause = 0, 0.0
            try:
                response = client.send(client.build_request("GET", url), stream=True)
                try:
                    status = response.status_code
                    if not response.is_redirect:  # a redirect's is about the next request only
                        pause = pause_asked(response)
                    require(not challenged(response), "challenge")
                    if response.is_redirect:
                        require(follow, "redirect_denied")
                        url = str(response.url.join(response.headers.get("location", "")))
                        require(allowed(url, hosts), "redirect_denied")
                        hold = pause_asked(response)
                        require(hold <= REDIRECT_WAIT, "redirect_deferred")
                        continue
                    yield response
                    return
                finally:
                    response.close()
            except httpx.HTTPError as e:
                status = 0
                raise LibraryError("provider_outage", "Check provider health") from e
            finally:
                _settle(lib, name, floor, start, delay, status, pause)
    raise LibraryError("redirect_denied", "Too many redirects")


def challenged(response: httpx.Response) -> bool:
    """Whether a bot check answered, whatever its status."""
    return "cf-mitigated" in response.headers or "x-amzn-waf-action" in response.headers


def check(response: httpx.Response) -> None:
    """The error code of a response that is not the asked-for content. A bot check is reported,
    never solved or evaded."""
    require(not challenged(response), "challenge")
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
    provider: str | None = "arxiv",
    hosts: Hosts = ARXIV_HOSTS,
    headers: Mapping[str, str] | None = None,
    follow: bool = False,
    wait: bool = False,
    work_key: str | None = None,
    guard: Callable[[sqlite3.Connection], None] | None = None,
    route_key: str | None = None,
) -> Iterator[httpx.Response]:
    """A request a task makes, within its authority: the delivery ``source`` must be one of the
    task's, local holdings must have been checked, and a request for a work must pass its
    ``guard``. Each redirect asks again. ``provider`` paces it (None: each host on its own)."""
    activated = False

    def authorized(c: sqlite3.Connection) -> None:
        r = access(lib, c, run, mode)
        require(r["local"], "local_required")
        require(source in r["scope"].providers, "source_not_configured")

    # A pacing delay is not an authorization result. Check before entering the queue,
    # then again in the transaction that records each actual dispatch.
    with transaction(lib) as c:
        authorized(c)

    def before(c: sqlite3.Connection) -> None:
        nonlocal activated
        authorized(c)
        if guard:
            guard(c)
        if route_key and not activated:
            require(
                c.execute(
                    "UPDATE routes SET state='active' WHERE run=? AND id=? AND state='pending'",
                    (run, route_key),
                ).rowcount,
                "stale_route",
            )
            activated = True
        log(
            c,
            run,
            "dispatch",
            provider=provider or source,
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
        require(r["local"], "local_required")
        require("arxiv" in r["scope"].providers, "source_not_configured")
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
