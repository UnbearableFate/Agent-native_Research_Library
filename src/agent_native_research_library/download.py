"""Hardened PDF download: the only place the library fetches PDFs from the network.

Redirects are followed manually so every hop is validated; the body is streamed with a
hard byte cap; the content must look like a PDF; temp files never outlive a failure.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import secrets
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

from agent_native_research_library.security import (
    UnresolvableHost,
    UnsafeUrl,
    UrlPolicy,
    check_peer_ip,
    redact,
    validate_url,
)

__all__ = ["DownloadError", "DownloadResult", "download_pdf"]

_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_HEAD_BYTES = 1024
_TAIL_BYTES = 2048


class DownloadError(Exception):
    """A download failed. ``code`` is machine-readable; ``retryable`` guides callers."""

    def __init__(
        self,
        message: str,
        *,
        code: str,
        retryable: bool = False,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(redact(message))
        self.code = code
        self.retryable = retryable
        self.status = status
        self.retry_after = retry_after


@dataclass
class DownloadResult:
    path: Path
    size: int
    digest: str  # blake2b-256 hex of the bytes
    source_url: str
    final_url: str
    content_type: str | None
    retrieved_at: str
    redirects: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _display_url(url: str) -> str:
    """URL for messages: no query, fragment or credentials."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if ":" in host:
            host = f"[{host}]"
        netloc = host + (f":{parts.port}" if parts.port else "")
        return redact(urlunsplit((parts.scheme, netloc, parts.path, "", "")))
    except ValueError:
        return "<invalid url>"


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    value = value.strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        return max(0.0, (when - datetime.now(UTC)).total_seconds())
    if seconds != seconds or seconds in (float("inf"), float("-inf")):  # NaN / inf
        return None
    return max(0.0, seconds)


def _http_error(response: httpx.Response, url: str) -> DownloadError:
    status = response.status_code
    retry_after = _parse_retry_after(response.headers.get("retry-after"))
    retryable = status == 429 or status >= 500
    return DownloadError(
        f"HTTP {status} from {_display_url(url)}",
        code="http_error",
        retryable=retryable,
        status=status,
        retry_after=retry_after if retryable else None,
    )


def _validate(url: str, policy: UrlPolicy) -> str:
    try:
        return validate_url(url, policy)[0]
    except UnresolvableHost as exc:
        raise DownloadError(str(exc), code="network_error", retryable=True) from exc
    except UnsafeUrl as exc:
        raise DownloadError(f"unsafe URL: {exc}", code="unsafe_url") from exc


def _open_temp(tmp_dir: Path) -> tuple[int, Path]:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    for _ in range(10):
        path = tmp_dir / f"download-{secrets.token_hex(12)}.pdf.part"
        try:
            return os.open(path, flags, 0o600), path
        except FileExistsError:
            continue
    raise FileExistsError("could not create a unique temp file")


def _stream_to_file(
    response: httpx.Response,
    tmp_dir: Path,
    max_bytes: int,
    url: str,
    deadline: float | None = None,
) -> tuple[Path, int, str, list[str]]:
    """Write the body to a fresh temp file. Deletes the file on any failure."""
    fd, path = _open_temp(tmp_dir)
    try:
        digest = hashlib.blake2b(digest_size=32)
        head = bytearray()
        tail = b""
        total = 0
        head_checked = False
        with os.fdopen(fd, "wb") as fh:
            for chunk in response.iter_bytes():
                if deadline is not None and time.monotonic() > deadline:
                    raise DownloadError(
                        f"download from {_display_url(url)} exceeded its total time limit",
                        code="timeout",
                        retryable=True,
                    )
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise DownloadError(
                        f"body from {_display_url(url)} exceeds {max_bytes} bytes",
                        code="too_large",
                    )
                if len(head) < _HEAD_BYTES:
                    head += chunk[: _HEAD_BYTES - len(head)]
                if not head_checked and len(head) >= _HEAD_BYTES:
                    head_checked = True
                    if b"%PDF-" not in head:
                        raise DownloadError(
                            f"{_display_url(url)} is not a PDF", code="not_pdf", status=None
                        )
                digest.update(chunk)
                fh.write(chunk)
                tail = (tail + chunk)[-_TAIL_BYTES:]
        if total == 0:
            raise DownloadError(f"empty body from {_display_url(url)}", code="empty")
        if not head_checked and b"%PDF-" not in head:
            raise DownloadError(f"{_display_url(url)} is not a PDF", code="not_pdf")
        warnings: list[str] = []
        if b"%%EOF" not in tail:
            warnings.append("missing %%EOF marker in last 2048 bytes (possibly truncated PDF)")
        return path, total, digest.hexdigest(), warnings
    except BaseException:
        with contextlib.suppress(OSError):
            os.close(fd)
        with contextlib.suppress(OSError):
            path.unlink()
        raise


def download_pdf(
    url: str,
    *,
    tmp_dir: Path,
    policy: UrlPolicy,
    max_bytes: int = 64 * 1024 * 1024,
    timeout: float = 60.0,
    total_timeout: float = 300.0,
    client: httpx.Client | None = None,
    user_agent: str = "agent-native-research-library/0.1",
) -> DownloadResult:
    """Download a PDF to a 0600 temp file under ``tmp_dir``.

    Redirects are followed manually and each hop is validated against ``policy``.
    Raises :class:`DownloadError` on every failure; no temp file is left behind.
    """
    owns_client = client is None
    http = client if client is not None else httpx.Client(trust_env=False, follow_redirects=False)
    headers = {"User-Agent": user_agent, "Accept": "application/pdf,*/*;q=0.5"}
    deadline = (
        time.monotonic() + total_timeout
    )  # per-op timeouts alone let a slow-drip server hold us
    try:
        current = _validate(url, policy)
        redirects: list[str] = []
        seen = {current}
        while True:
            if time.monotonic() > deadline:
                raise DownloadError(
                    "download exceeded its total time limit", code="timeout", retryable=True
                )
            try:
                with http.stream(
                    "GET", current, headers=headers, timeout=timeout, follow_redirects=False
                ) as response:
                    try:
                        check_peer_ip(response)
                    except UnsafeUrl as exc:
                        raise DownloadError(f"unsafe URL: {exc}", code="unsafe_url") from exc
                    status = response.status_code
                    if status in _REDIRECT_STATUSES:
                        location = response.headers.get("location")
                        if not location:
                            raise _http_error(response, current)
                        if len(redirects) >= policy.max_redirects:
                            raise DownloadError(
                                f"more than {policy.max_redirects} redirects",
                                code="too_many_redirects",
                                status=status,
                            )
                        nxt = _validate(urljoin(current, location), policy)
                        if nxt in seen:
                            raise DownloadError(
                                "redirect loop", code="too_many_redirects", status=status
                            )
                        seen.add(nxt)
                        redirects.append(nxt)
                        current = nxt
                        continue
                    if not 200 <= status < 300:
                        raise _http_error(response, current)
                    declared = response.headers.get("content-length")
                    if (
                        declared is not None
                        and declared.strip().isdigit()
                        and int(declared) > max_bytes
                    ):
                        raise DownloadError(
                            f"Content-Length {declared} exceeds {max_bytes} bytes",
                            code="too_large",
                            status=status,
                        )
                    path, size, digest, warnings = _stream_to_file(
                        response, tmp_dir, max_bytes, current, deadline
                    )
                    return DownloadResult(
                        path=path,
                        size=size,
                        digest=digest,
                        source_url=url,
                        final_url=current,
                        content_type=response.headers.get("content-type"),
                        retrieved_at=datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                        redirects=redirects,
                        warnings=warnings,
                    )
            except httpx.TimeoutException as exc:
                raise DownloadError(
                    f"timeout fetching {_display_url(current)}", code="timeout", retryable=True
                ) from exc
            except httpx.DecodingError as exc:
                raise DownloadError(
                    f"undecodable body from {_display_url(current)}", code="http_error"
                ) from exc
            except httpx.InvalidURL as exc:
                raise DownloadError("unsafe URL: invalid URL", code="unsafe_url") from exc
            except httpx.HTTPError as exc:
                raise DownloadError(
                    f"network error fetching {_display_url(current)}: {type(exc).__name__}",
                    code="network_error",
                    retryable=True,
                ) from exc
    finally:
        if owns_client:
            http.close()
