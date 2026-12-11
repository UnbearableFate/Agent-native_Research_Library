"""Search provider interface and shared HTTP plumbing (rate limit shared across processes, retry,
backoff)."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import email.utils
import fcntl
import os
import random
import threading
import time
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any, Protocol

import httpx

from ..schemas import PaperIdentifier, PaperRecord, SearchFilters, SearchPage

USER_AGENT_BASE = "agent-native-research-library/0.1"
REQUEST_TIMEOUT_S = 20.0  # httpx timeout of a provider request (per phase), unless configured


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
        self.message = message
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after


class SearchProvider(Protocol):
    name: str

    async def search(
        self, query: str, filters: SearchFilters, limit: int, cursor: str | None
    ) -> SearchPage: ...

    async def resolve(self, identifier: PaperIdentifier) -> PaperRecord: ...


RATE_LIMIT_DIR: Path | None = None  # None: rate_limit_dir() below; tests point this elsewhere
MAX_AHEAD_S = 600.0  # the longest pause a 429 stores for every process
# A stored time further ahead than this is clock skew and is reset. It leaves room for a queue of
# slots behind a full-length pause, which must not read as skew and erase the pause.
SKEW_S = 2 * MAX_AHEAD_S
_PROCESS_LOCKS: dict[str, threading.Lock] = {}
_PROCESS_LOCKS_GUARD = threading.Lock()
_LIMITERS: dict[str, SharedIntervalLimiter] = {}
_OVERRIDES: dict[str, float] = {}  # search.min_interval_s of this process's config
_DEADLINE: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "provider_wait_deadline", default=None
)


@contextlib.contextmanager
def wait_deadline(seconds: float) -> Iterator[None]:
    """Within this block, and in the tasks started inside it, a provider request does not wait
    past ``seconds`` from now: not for its turn in the shared queue, not out a 429 or a back-off.
    A wait that would end later fails at once with the reason, and a queue slot it would not reach
    in time is left free.

    This is the one statement of who waits how long (ADR 0011 D10). Inside such a block: agent
    calls (``search_online`` and ``get_related_papers``, through ``service._bounded``, 60 s) and
    the worker's DOI / OpenAlex / S2 metadata resolution (``ingest.RESOLVE_WAIT_S``, 60 s; a
    paused OpenAlex then becomes an outage). Outside it a request waits out a pause already
    stored, up to ``MAX_AHEAD_S``: the worker's arXiv resolve (direct, and through a DOI's arXiv
    alias; arXiv has no other source to fall over to), its arXiv version dates and its Unpaywall
    lookup, and the ``audit`` and ``maintenance`` lookups."""
    token = _DEADLINE.set(time.time() + seconds)
    try:
        yield
    finally:
        _DEADLINE.reset(token)


class SlotTooLate(Exception):  # noqa: N818 - a condition, not a failure of the limiter
    """The next free slot starts after the caller's deadline; ``wait_s`` is how far ahead it is."""

    def __init__(self, wait_s: float) -> None:
        super().__init__(f"next free slot in {wait_s:.0f} s")
        self.wait_s = wait_s


def rate_limit_dir() -> Path:
    """Per user, not per library home: a provider's limit belongs to the key (or the client), so
    every library of this user (production, test libraries, gates) shares one state."""
    if RATE_LIMIT_DIR is not None:
        return RATE_LIMIT_DIR
    base = os.environ.get("XDG_CACHE_HOME") or "~/.cache"
    return Path(base).expanduser() / "research-library" / "rate-limits"


class SharedIntervalLimiter:
    """Spaces the *starts* of requests to one provider at least ``min_interval_s`` apart across
    every process of this user (ADR 0011 D10): MCP servers of all agent sessions, the worker, CLI
    commands and live gates.

    One small file per provider under ``~/.cache/research-library/rate-limits/`` keeps two wall
    clock times: the next free start and the start of the latest request reserved by any process.
    A process holds the file lock only to reserve its slot and waits outside the lock. Its slot
    starts no earlier than the next free start and no earlier than its own interval after the
    latest request: processes whose libraries configure different intervals each keep their own
    spacing from everyone's requests. ``push`` moves the next free start after a refusal (429), so
    the other processes wait too; an interval of 0 still honours it. A stored time implausibly far
    ahead (clock skew, more than ``SKEW_S``) is reset. The file lock is ``flock``; on NFS it is a whole-file POSIX lock,
    which does not exclude threads of one process, so a per-file thread lock is held around it.
    """

    def __init__(
        self,
        name: str,
        min_interval_s: float,
        *,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        state_dir: Path | None = None,
    ) -> None:
        self.name = name
        self.min_interval_s = min_interval_s
        self._clock = clock
        self._sleep = sleep
        self._state_dir = state_dir

    def path(self) -> Path:
        return (self._state_dir or rate_limit_dir()) / f"{self.name}.next"

    @contextlib.contextmanager
    def _locked(self) -> Iterator[int]:
        path = self.path()
        with _PROCESS_LOCKS_GUARD:
            plock = _PROCESS_LOCKS.setdefault(str(path), threading.Lock())
        with plock:
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                yield fd
            finally:
                os.close(fd)  # releases the lock, also when the process is killed

    def _stored(self, fd: int, now: float) -> tuple[float, float | None]:
        """(next free start, start of the latest request or None)."""
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            values = [float(v) for v in os.read(fd, 128).decode("ascii").split()]
        except (UnicodeDecodeError, ValueError):
            values = []  # torn file
        if not values or max(values) > now + SKEW_S:
            return now, None  # empty, torn or skewed
        return values[0], values[1] if len(values) > 1 else None

    @staticmethod
    def _store(fd: int, nxt: float, last: float | None) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, f"{nxt:.6f} {'' if last is None else f'{last:.6f}'}\n".encode("ascii"))

    def reserve(self, latest: float | None = None) -> float:
        """Take the next free slot; returns when it starts (wall clock). With ``latest`` (wall
        clock), a slot starting after it is not taken: ``SlotTooLate`` says how far ahead it is."""
        with self._locked() as fd:
            now = self._clock()
            nxt, last = self._stored(fd, now)
            interval = max(self.min_interval_s, 0.0)
            start = max(now, nxt, last + interval if last is not None else now)
            if latest is not None and start > latest:
                raise SlotTooLate(start - now)
            self._store(fd, start + interval, start)
        return start

    def push(self, delay_s: float) -> None:
        """No request to this provider starts before ``now + delay_s`` (a 429's wait)."""
        if delay_s <= 0:
            return
        with self._locked() as fd:
            now = self._clock()
            nxt, last = self._stored(fd, now)
            self._store(fd, max(nxt, now + min(delay_s, MAX_AHEAD_S)), last)

    async def acquire(self, latest: float | None = None) -> None:
        """Wait for this request's slot; ``latest`` as in ``reserve``."""
        start = await asyncio.to_thread(self.reserve, latest)
        wait = start - self._clock()
        if wait > 0:
            await self._sleep(wait)

    async def __aenter__(self) -> None:
        await self.acquire()

    async def __aexit__(self, *exc: object) -> None:
        return None


def shared_limiter(name: str, default_interval_s: float) -> SharedIntervalLimiter:
    """The process-wide limiter of a provider (one per name), sharing state with other processes."""
    lim = _LIMITERS.get(name)
    if lim is None:
        lim = _LIMITERS[name] = SharedIntervalLimiter(
            name, _OVERRIDES.get(name, default_interval_s)
        )
    return lim


def configure_intervals(overrides: dict[str, float]) -> None:
    """Apply ``search.min_interval_s``: only the providers named there change, whether their
    module was imported before or after."""
    for name, value in overrides.items():
        _OVERRIDES[name] = float(value)
        if name in _LIMITERS:
            _LIMITERS[name].min_interval_s = float(value)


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
    limiter: SharedIntervalLimiter | None = None,
    attempts: int = 3,
    base_delay_s: float = 1.0,
    max_delay_s: float = 30.0,
    max_retry_after_s: float = 120.0,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    """GET with bounded retries: 429/5xx/transport errors back off with jitter and honour
    ``Retry-After``; other 4xx fail immediately. Never retries forever. Every attempt takes a slot
    of ``limiter``; before waiting out a 429 the shared next slot is moved by that wait, so the
    other processes using this provider wait too. Inside ``wait_deadline`` no wait (for a slot, a
    429 or a back-off) runs past the deadline: the request fails at once and says why."""
    deadline = _DEADLINE.get()
    last: ProviderError | None = None
    for attempt in range(attempts):
        if deadline is not None and time.time() > deadline:  # spent by the earlier requests
            raise ProviderError(
                provider,
                "timeout",
                "not sent: this call's time limit passed during its earlier requests",
                retryable=True,
            ) from last
        try:
            if limiter is not None:
                await limiter.acquire(deadline)
            r = await client.get(url, params=params, headers=headers)
        except SlotTooLate as e:
            raise ProviderError(
                provider,
                "rate_limited",
                f"not sent: the shared queue for this source is {e.wait_s:.0f} s long "
                "(an earlier refusal or other requests), past this call's time limit",
                retryable=True,
                retry_after=e.wait_s,
            ) from (last if last is not None else e)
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
                f"HTTP {r.status_code}" + (f", Retry-After {ra:.0f} s" if ra is not None else ""),
                retryable=retryable,
                status=r.status_code,
                retry_after=ra,
            )
            if not retryable:
                raise last
        if last.retry_after is not None:
            if last.retry_after > max_retry_after_s:
                if limiter is not None and last.status == 429:  # every process pauses
                    await asyncio.to_thread(limiter.push, last.retry_after)
                raise last  # the server asked for a long pause: report it, do not spin
            delay = last.retry_after  # honour it fully; retrying earlier is just rude
        else:
            delay = min(max_delay_s, base_delay_s * (2**attempt))
        delay += random.uniform(0, 0.25 * max(delay, 0.1))  # noqa: S311
        if limiter is not None and last.status == 429:  # also the refusal that ends the request
            await asyncio.to_thread(limiter.push, delay)
        if attempt + 1 == attempts:
            break
        if deadline is not None and time.time() + delay > deadline:
            raise ProviderError(
                provider,
                last.code,
                f"{last.message}; not retried: waiting {delay:.0f} s passes this call's time limit",
                retryable=True,
                status=last.status,
                retry_after=last.retry_after,
            ) from last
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
