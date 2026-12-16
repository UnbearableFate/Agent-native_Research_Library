"""Host-side arXiv adapter. No model URL, credential forwarding or automatic redirects."""

import fcntl
import json
import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx
from defusedxml import ElementTree
from pydantic import Field

from ..autonomy import Strict, digest, require
from ..errors import LibraryError
from ..identifiers import parse_identifier
from ..library import Library
from ..search_receipts import SearchReceipt, record
from .ledger import access, log, transaction
from .policy import root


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
def request(
    lib: Library,
    run: str,
    mode: str,
    url: str,
    transport: httpx.BaseTransport | None,
    *,
    work_key: str | None = None,
    route_key: str | None = None,
) -> Iterator[httpx.Response]:
    with lock(lib, "provider:arxiv"):
        with transaction(lib) as c:
            r = access(lib, c, run, mode)
            require("arxiv" in r["scope"].providers and r["local"], "provider_denied")
            previous = c.execute("SELECT until,delay FROM pacing WHERE provider='arxiv'").fetchone()
            start = time.time()
            require(not previous or previous[0] <= start, "cooldown")
            delay = previous[1] if previous else 3.0
            c.execute("INSERT OR REPLACE INTO pacing VALUES('arxiv',?,?)", (start + delay, delay))
            if work_key:
                require(
                    not c.execute(
                        "SELECT 1 FROM decisions WHERE run=? AND id=? AND withdrawn=1",
                        (run, work_key),
                    ).fetchone(),
                    "withdrawn",
                )
                c.execute(
                    "UPDATE works SET state='active',attempt=attempt+1 WHERE run=? AND id=?",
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
                provider="arxiv",
                mode=mode,
                work_key=work_key,
                route_key=route_key,
            )
        wait = 0.0
        ok = False
        try:
            with (
                httpx.Client(
                    timeout=45,
                    trust_env=False,
                    transport=transport,
                    headers={"Accept-Encoding": "identity"},
                ) as client,
                client.stream("GET", url) as response,
            ):
                wait = retry(response.headers.get("retry-after", ""))
                require(not response.is_redirect, "redirect_denied")
                require(response.status_code not in (401, 403, 404, 410, 451), "unavailable")
                require(response.status_code == 200, "provider_outage")
                yield response
                ok = True
        except httpx.HTTPError as e:
            raise LibraryError("provider_outage", "Check provider health") from e
        finally:
            elapsed = time.time() - start
            delay = (
                max(3.0, delay * 0.8, min(60.0, elapsed / 2))
                if ok
                else min(900.0, delay * 2 + secrets.randbelow(4))
            )
            with transaction(lib) as c:
                c.execute(
                    "UPDATE pacing SET until=?,delay=? WHERE provider='arxiv'",
                    (max(start + delay, time.time() + wait), delay),
                )


def download(
    lib: Library, run: str, identifier: str, target: Path, transport: httpx.BaseTransport | None
) -> None:
    ident = parse_identifier(identifier)
    require(ident.namespace == "arxiv" and ident.version, "edition_required")
    url = f"https://arxiv.org/pdf/{ident.value}{ident.version}"
    with (
        request(lib, run, "transfer", url, transport, work_key=digest(str(ident))) as response,
        target.open("xb") as out,
    ):
        require(
            response.headers.get("content-type", "").split(";")[0] == "application/pdf", "not_pdf"
        )
        size = response.headers.get("content-length", "")
        require(size.isdigit() and len(size) < 20 and int(size) > 0, "unknown_extent")
        require(int(size) <= lib.cfg.library.max_pdf_bytes, "too_large")
        for block in response.iter_bytes(65536):
            require(out.tell() + len(block) <= int(size), "incomplete")
            out.write(block)
        require(out.tell() == int(size), "incomplete")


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
