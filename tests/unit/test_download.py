from __future__ import annotations

import hashlib
import re
import stat
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path

import httpx
import pytest
import respx

from agent_native_research_library.download import (
    DownloadError,
    DownloadResult,
    download_pdf,
)
from agent_native_research_library.security import UrlPolicy

PUBLIC = "93.184.216.34"
URL = "https://example.com/paper.pdf"
PDF = b"%PDF-1.7\n" + b"1 0 obj\n<< >>\nendobj\n" * 20 + b"%%EOF\n"


def public_resolver(host: str, port: int) -> list[str]:
    if host == "internal.example.org":
        return ["10.1.2.3"]
    return [PUBLIC]


@pytest.fixture
def policy() -> UrlPolicy:
    return UrlPolicy(resolver=public_resolver)


@pytest.fixture
def tmp_dir(tmp_path: Path) -> Path:
    d = tmp_path / "dl"
    d.mkdir()
    return d


@pytest.fixture
def mock() -> Iterator[respx.MockRouter]:
    with respx.mock(assert_all_called=False) as router:
        yield router


def run(tmp_dir: Path, policy: UrlPolicy, url: str = URL, **kw) -> DownloadResult:
    return download_pdf(url, tmp_dir=tmp_dir, policy=policy, **kw)


def fail(tmp_dir: Path, policy: UrlPolicy, url: str = URL, **kw) -> DownloadError:
    with pytest.raises(DownloadError) as ei:
        run(tmp_dir, policy, url, **kw)
    assert list(tmp_dir.iterdir()) == [], "temp file leaked"
    return ei.value


# ------------------------------------------------------------------ success


def test_happy_path(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get(URL).respond(200, content=PDF, headers={"content-type": "application/pdf"})
    res = run(tmp_dir, policy)
    assert res.path.parent == tmp_dir
    assert res.path.read_bytes() == PDF
    assert res.size == len(PDF)
    assert res.digest == hashlib.blake2b(PDF, digest_size=32).hexdigest()
    assert len(res.digest) == 64
    assert res.source_url == URL
    assert res.final_url == URL
    assert res.content_type == "application/pdf"
    assert res.redirects == []
    assert res.warnings == []
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", res.retrieved_at)
    assert stat.S_IMODE(res.path.stat().st_mode) == 0o600
    assert list(tmp_dir.iterdir()) == [res.path]


def test_user_agent_sent(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    route = mock.get(URL).respond(200, content=PDF)
    run(tmp_dir, policy, user_agent="custom-agent/9")
    assert route.calls.last.request.headers["user-agent"] == "custom-agent/9"


def test_pdf_header_not_at_offset_zero_but_within_1024(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    body = b"\n\n  junk " + PDF
    mock.get(URL).respond(200, content=body, headers={"content-type": "text/plain"})
    res = run(tmp_dir, policy)
    assert res.size == len(body)


def test_content_type_not_trusted_for_acceptance(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).respond(200, content=PDF, headers={"content-type": "text/html"})
    assert run(tmp_dir, policy).content_type == "text/html"


def test_large_chunked_body_digest(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    body = PDF[:-6] + b"x" * 300_000 + b"\n%%EOF\n"

    def chunks() -> Iterator[bytes]:
        for i in range(0, len(body), 7001):
            yield body[i : i + 7001]

    mock.get(URL).mock(return_value=httpx.Response(200, content=chunks()))
    res = run(tmp_dir, policy)
    assert res.digest == hashlib.blake2b(body, digest_size=32).hexdigest()
    assert res.path.read_bytes() == body
    assert res.warnings == []


def test_exactly_max_bytes_allowed(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).respond(200, content=PDF)
    assert run(tmp_dir, policy, max_bytes=len(PDF)).size == len(PDF)


def test_missing_eof_warns_not_fails(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).respond(200, content=b"%PDF-1.4\n" + b"x" * 5000)
    res = run(tmp_dir, policy)
    assert len(res.warnings) == 1
    assert "%%EOF" in res.warnings[0]
    assert res.path.exists()


def test_eof_marker_followed_by_trailing_junk_ok(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).respond(200, content=PDF + b"\x00" * 1000)
    assert run(tmp_dir, policy).warnings == []


def test_tiny_pdf_header_only_chunk_boundary(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    # Header check happens across chunk boundaries (first chunk smaller than 1024).
    body = b"%PDF-1.4\n%%EOF"
    mock.get(URL).mock(
        return_value=httpx.Response(200, content=iter([body[:3], body[3:6], body[6:]]))
    )
    res = run(tmp_dir, policy)
    assert res.path.read_bytes() == body


def test_gzip_body_decoded_and_hashed(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    import gzip

    mock.get(URL).respond(200, content=gzip.compress(PDF), headers={"content-encoding": "gzip"})
    res = run(tmp_dir, policy)
    assert res.path.read_bytes() == PDF


def test_provided_client_used_and_not_closed(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).respond(200, content=PDF)
    with httpx.Client() as client:
        run(tmp_dir, policy, client=client)
        assert not client.is_closed


# ------------------------------------------------------------------ not a pdf / empty


def test_html_200_rejected(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get(URL).respond(
        200,
        content=b"<html><body>Please log in</body></html>" * 100,
        headers={"content-type": "application/pdf"},
    )
    err = fail(tmp_dir, policy)
    assert err.code == "not_pdf"
    assert err.retryable is False


def test_short_non_pdf_rejected(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get(URL).respond(200, content=b"<html>")
    assert fail(tmp_dir, policy).code == "not_pdf"


def test_pdf_marker_after_1024_bytes_rejected(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).respond(200, content=b"x" * 1024 + PDF)
    assert fail(tmp_dir, policy).code == "not_pdf"


def test_empty_body(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get(URL).respond(200, content=b"")
    err = fail(tmp_dir, policy)
    assert err.code == "empty"
    assert err.retryable is False


def test_204_is_empty(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get(URL).respond(204)
    assert fail(tmp_dir, policy).code == "empty"


# ------------------------------------------------------------------ size limits


def test_oversize_streaming_no_content_length(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    def chunks() -> Iterator[bytes]:
        yield b"%PDF-1.4\n"
        for _ in range(100):
            yield b"x" * 1000

    mock.get(URL).mock(return_value=httpx.Response(200, content=chunks()))
    err = fail(tmp_dir, policy, max_bytes=10_000)
    assert err.code == "too_large"
    assert err.retryable is False


def test_oversize_via_content_length_rejected_early(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    consumed: list[int] = []

    def chunks() -> Iterator[bytes]:
        consumed.append(1)
        yield PDF

    mock.get(URL).mock(
        return_value=httpx.Response(200, content=chunks(), headers={"content-length": "999999"})
    )
    err = fail(tmp_dir, policy, max_bytes=1000)
    assert err.code == "too_large"
    assert consumed == []


def test_oversize_declared_small_but_actually_large(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).mock(
        return_value=httpx.Response(
            200, content=PDF + b"x" * 5000, headers={"content-length": "10"}
        )
    )
    # A lying Content-Length must not bypass the streaming cap.
    with pytest.raises((DownloadError, httpx.HTTPError)):
        run(tmp_dir, policy, max_bytes=1000)
    assert list(tmp_dir.iterdir()) == []


# ------------------------------------------------------------------ redirects


def test_redirect_chain_ok(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get("https://example.com/a").respond(
        302, headers={"location": "https://cdn.example.net/b"}
    )
    mock.get("https://cdn.example.net/b").respond(301, headers={"location": "/c.pdf?token=abc"})
    mock.get("https://cdn.example.net/c.pdf?token=abc").respond(200, content=PDF)
    res = run(tmp_dir, policy, "https://example.com/a")
    assert res.source_url == "https://example.com/a"
    assert res.final_url == "https://cdn.example.net/c.pdf?token=abc"
    assert res.redirects == [
        "https://cdn.example.net/b",
        "https://cdn.example.net/c.pdf?token=abc",
    ]
    assert res.path.read_bytes() == PDF


def test_redirect_to_private_ip_literal_rejected(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).respond(302, headers={"location": "https://169.254.169.254/latest/meta-data/"})
    err = fail(tmp_dir, policy)
    assert err.code == "unsafe_url"
    assert err.retryable is False


def test_redirect_to_hostname_resolving_private_rejected(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).respond(302, headers={"location": "https://internal.example.org/x.pdf"})
    assert fail(tmp_dir, policy).code == "unsafe_url"


@pytest.mark.parametrize(
    "location",
    ["file:///etc/passwd", "ftp://example.com/x", "http://example.com/x", "gopher://x/"],
)
def test_redirect_to_bad_scheme_rejected(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy, location: str
) -> None:
    mock.get(URL).respond(302, headers={"location": location})
    assert fail(tmp_dir, policy).code == "unsafe_url"


def test_redirect_without_location(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).respond(302)
    err = fail(tmp_dir, policy)
    assert err.code == "http_error"
    assert err.status == 302


def test_too_many_redirects(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get(re.compile(r"https://example\.com/r\d+")).mock(
        side_effect=lambda req: httpx.Response(
            302, headers={"location": f"/r{int(req.url.path[2:]) + 1}"}
        )
    )
    err = fail(
        tmp_dir, UrlPolicy(resolver=public_resolver, max_redirects=3), "https://example.com/r0"
    )
    assert err.code == "too_many_redirects"
    assert err.retryable is False


def test_redirect_loop(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get("https://example.com/a").respond(302, headers={"location": "/b"})
    mock.get("https://example.com/b").respond(302, headers={"location": "/a"})
    err = fail(tmp_dir, policy, "https://example.com/a")
    assert err.code == "too_many_redirects"
    assert err.retryable is False


def test_zero_redirects_policy(mock: respx.MockRouter, tmp_dir: Path) -> None:
    mock.get(URL).respond(302, headers={"location": "/x"})
    err = fail(tmp_dir, UrlPolicy(resolver=public_resolver, max_redirects=0))
    assert err.code == "too_many_redirects"


def test_redirects_not_followed_by_client(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    # Even a caller-supplied client that would follow redirects must not do so.
    first = mock.get(URL).respond(302, headers={"location": "https://example.com/final.pdf"})
    second = mock.get("https://example.com/final.pdf").respond(200, content=PDF)
    with httpx.Client(follow_redirects=True) as client:
        res = run(tmp_dir, policy, client=client)
    assert first.call_count == 1 and second.call_count == 1
    assert res.redirects == ["https://example.com/final.pdf"]


# ------------------------------------------------------------------ initial URL checks


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "https://127.0.0.1/x.pdf",
        "https://localhost/x.pdf",
        "https://internal.example.org/x.pdf",
        "https://user:pw@example.com/x.pdf",
        "http://example.com/x.pdf",
    ],
)
def test_initial_unsafe_url(tmp_dir: Path, policy: UrlPolicy, url: str) -> None:
    err = fail(tmp_dir, policy, url)
    assert err.code == "unsafe_url"
    assert err.retryable is False


def test_unresolvable_host_is_retryable_network_error(tmp_dir: Path) -> None:
    p = UrlPolicy(resolver=lambda host, port: [])
    err = fail(tmp_dir, p)
    assert err.code == "network_error"
    assert err.retryable is True


# ------------------------------------------------------------------ HTTP status


def test_404_not_retryable(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get(URL).respond(404)
    err = fail(tmp_dir, policy)
    assert (err.code, err.status, err.retryable, err.retry_after) == (
        "http_error",
        404,
        False,
        None,
    )


@pytest.mark.parametrize("status", [400, 401, 403, 410, 451])
def test_other_4xx_not_retryable(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy, status: int
) -> None:
    mock.get(URL).respond(status, headers={"retry-after": "5"})
    err = fail(tmp_dir, policy)
    assert err.status == status
    assert err.retryable is False


def test_429_retry_after_seconds(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get(URL).respond(429, headers={"retry-after": "17"})
    err = fail(tmp_dir, policy)
    assert err.code == "http_error"
    assert err.status == 429
    assert err.retryable is True
    assert err.retry_after == 17.0


def test_429_retry_after_http_date(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    when = datetime.now(UTC) + timedelta(seconds=120)
    mock.get(URL).respond(429, headers={"retry-after": format_datetime(when, usegmt=True)})
    err = fail(tmp_dir, policy)
    assert err.retryable is True
    assert err.retry_after is not None
    assert 100 < err.retry_after <= 121


def test_retry_after_past_date_clamped_to_zero(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).respond(429, headers={"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"})
    assert fail(tmp_dir, policy).retry_after == 0.0


@pytest.mark.parametrize("value", ["soon", "", "nan", "inf"])
def test_retry_after_garbage_ignored(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy, value: str
) -> None:
    mock.get(URL).respond(429, headers={"retry-after": value})
    err = fail(tmp_dir, policy)
    assert err.retryable is True
    assert err.retry_after is None


@pytest.mark.parametrize("status", [500, 502, 503, 504])
def test_5xx_retryable(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy, status: int
) -> None:
    mock.get(URL).respond(status, headers={"retry-after": "3"})
    err = fail(tmp_dir, policy)
    assert err.status == status
    assert err.retryable is True
    assert err.retry_after == 3.0


def test_5xx_without_retry_after(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get(URL).respond(503)
    err = fail(tmp_dir, policy)
    assert err.retryable is True
    assert err.retry_after is None


# ------------------------------------------------------------------ transport errors


def test_timeout_retryable(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    mock.get(URL).mock(side_effect=httpx.ReadTimeout("slow"))
    err = fail(tmp_dir, policy)
    assert err.code == "timeout"
    assert err.retryable is True
    assert err.status is None


def test_connect_timeout_retryable(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).mock(side_effect=httpx.ConnectTimeout("slow"))
    assert fail(tmp_dir, policy).code == "timeout"


def test_connection_error_retryable(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).mock(side_effect=httpx.ConnectError("refused"))
    err = fail(tmp_dir, policy)
    assert err.code == "network_error"
    assert err.retryable is True


def test_midstream_failure_cleans_temp_file(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    def chunks() -> Iterator[bytes]:
        yield PDF[:200]
        raise httpx.ReadError("connection reset")

    mock.get(URL).mock(return_value=httpx.Response(200, content=chunks()))
    err = fail(tmp_dir, policy)
    assert err.code == "network_error"
    assert err.retryable is True


def test_midstream_timeout_cleans_temp_file(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    def chunks() -> Iterator[bytes]:
        yield PDF[:200]
        raise httpx.ReadTimeout("stalled")

    mock.get(URL).mock(return_value=httpx.Response(200, content=chunks()))
    assert fail(tmp_dir, policy).code == "timeout"


def test_peer_ip_check_failure(mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy) -> None:
    class Stream:
        def get_extra_info(self, name: str) -> object:
            return ("10.0.0.9", 443)

    mock.get(URL).mock(
        return_value=httpx.Response(200, content=PDF, extensions={"network_stream": Stream()})
    )
    assert fail(tmp_dir, policy).code == "unsafe_url"


# ------------------------------------------------------------------ message hygiene


def test_error_messages_do_not_leak_query_secrets(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    secret_url = "https://example.com/p.pdf?api_key=TOPSECRET&token=TOPSECRET2"
    mock.get(secret_url).respond(500)
    err = fail(tmp_dir, policy, secret_url)
    assert "TOPSECRET" not in str(err)

    mock.get(secret_url).mock(side_effect=httpx.ConnectError("boom"))
    err = fail(tmp_dir, policy, secret_url)
    assert "TOPSECRET" not in str(err)

    err = fail(tmp_dir, policy, "https://127.0.0.1/p.pdf?api_key=TOPSECRET")
    assert "TOPSECRET" not in str(err)


def test_download_error_attributes() -> None:
    e = DownloadError("x Bearer abcdef", code="timeout", retryable=True, status=None, retry_after=2)
    assert (e.code, e.retryable, e.status, e.retry_after) == ("timeout", True, None, 2)
    assert "abcdef" not in str(e)


def test_tmp_dir_unchanged_across_many_failures(
    mock: respx.MockRouter, tmp_dir: Path, policy: UrlPolicy
) -> None:
    mock.get(URL).respond(200, content=b"<html>" * 500)
    for _ in range(3):
        fail(tmp_dir, policy)
