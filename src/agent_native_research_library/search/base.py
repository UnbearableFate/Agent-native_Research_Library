"""Search provider interface and shared HTTP plumbing (rate limit, retry, backoff)."""

from __future__ import annotations

import asyncio
import email.utils
import random
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import httpx

from ..schemas import PaperIdentifier, PaperRecord, SearchFilters, SearchPage

USER_AGENT_BASE = "agent-native-research-library/0.1"


class ProviderError(Exception):
    """A provider call failed. Carries enough structure for honest per-source status."""

    def __init__(
        self,
        provider: str,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(f"{provider}: {code}: {message}")
        self.provider = provider
        self.code = code
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after


class SearchProvider(Protocol):
    name: str

    async def search(
        self, query: str, filters: SearchFilters, limit: int, cursor: str | None
    ) -> SearchPage: ...

    async def resolve(self, identifier: PaperIdentifier) -> PaperRecord: ...


class MinIntervalLimiter:
    """Spaces request *starts* at least ``min_interval_s`` apart, process-wide.

    Reservation based and loop-independent (a ``threading.Lock`` guards only the slot
    arithmetic), so one instance can be shared by short-lived event loops.
    """

    def __init__(
        self,
        min_interval_s: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.min_interval_s = min_interval_s
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._next_free = float("-inf")

    async def __aenter__(self) -> None:
        with self._lock:
            now = self._clock()
            start = max(now, self._next_free)
            self._next_free = start + self.min_interval_s
        if start > now:
            await self._sleep(start - now)

    async def __aexit__(self, *exc: object) -> None:
        return None


def parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        dt = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, dt.timestamp() - time.time())


async def get_with_retry(
    client: httpx.AsyncClient,
    url: str,
    *,
    provider: str,
    params: dict | None = None,
    limiter: MinIntervalLimiter | None = None,
    attempts: int = 3,
    base_delay_s: float = 1.0,
    max_delay_s: float = 30.0,
    max_retry_after_s: float = 120.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """GET with bounded retries: 429/5xx/transport errors back off with jitter and honour
    ``Retry-After``; other 4xx fail immediately. Never retries forever."""
    last: ProviderError | None = None
    for attempt in range(attempts):
        try:
            if limiter is not None:
                async with limiter:
                    r = await client.get(url, params=params, headers=headers)
            else:
                r = await client.get(url, params=params, headers=headers)
        except httpx.TimeoutException as e:
            last = ProviderError(provider, "timeout", type(e).__name__, retryable=True)
        except httpx.TransportError as e:
            last = ProviderError(provider, "network_error", type(e).__name__, retryable=True)
        else:
            if r.status_code < 400:
                return r
            ra = parse_retry_after(r.headers.get("Retry-After"))
            retryable = r.status_code == 429 or r.status_code >= 500
            last = ProviderError(
                provider,
                "rate_limited" if r.status_code == 429 else "http_error",
                f"HTTP {r.status_code}",
                retryable=retryable,
                status=r.status_code,
                retry_after=ra,
            )
            if not retryable:
                raise last
        if attempt + 1 < attempts:
            if last.retry_after is not None:
                if last.retry_after > max_retry_after_s:
                    raise last  # the server asked for a long pause: report it, do not spin
                delay = last.retry_after  # honour it fully; retrying earlier is just rude
            else:
                delay = min(max_delay_s, base_delay_s * (2**attempt))
            delay += random.uniform(0, 0.25 * max(delay, 0.1))  # noqa: S311
            await sleep(delay)
    assert last is not None
    raise last


def convert_records(items: list[Any], convert: Callable[[Any], Any]) -> tuple[list[Any], int]:
    """Normalise provider items one by one: a malformed record is skipped and counted, it does
    not fail the page. Items the converter deliberately rejects (``None``) are not errors."""
    out: list[Any] = []
    skipped = 0
    for item in items:
        try:
            rec = convert(item)
        except (ValueError, TypeError, KeyError, AttributeError):  # pydantic errors are ValueErrors
            skipped += 1
            continue
        if rec is not None:
            out.append(rec)
    return out, skipped
