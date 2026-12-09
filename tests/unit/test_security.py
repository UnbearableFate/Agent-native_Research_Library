from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest

from agent_native_research_library.security import (
    UnresolvableHost,
    UnsafePath,
    UnsafeUrl,
    UrlPolicy,
    check_peer_ip,
    contain_path,
    is_public_ip,
    redact,
    sanitize_download_filename,
    validate_url,
)

PUBLIC = "93.184.216.34"


def resolver_for(*ips: str):
    def _resolve(host: str, port: int) -> list[str]:
        return list(ips)

    return _resolve


def policy(**kw) -> UrlPolicy:
    kw.setdefault("resolver", resolver_for(PUBLIC))
    return UrlPolicy(**kw)


# ------------------------------------------------------------------ is_public_ip


@pytest.mark.parametrize(
    "ip",
    [
        "8.8.8.8",
        "93.184.216.34",
        "1.1.1.1",
        "2606:4700:4700::1111",
        "2001:4860:4860::8888",
        "::ffff:8.8.8.8",
        "2002:0808:0808::1",  # 6to4 wrapping 8.8.8.8
        "64:ff9b::808:808",  # NAT64 wrapping 8.8.8.8
    ],
)
def test_public_ips(ip: str) -> None:
    assert is_public_ip(ip)


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "127.255.255.254",
        "10.0.0.1",
        "172.16.5.4",
        "172.31.255.255",
        "192.168.1.1",
        "169.254.169.254",
        "169.254.1.1",
        "100.64.0.1",
        "100.127.255.254",
        "0.0.0.0",
        "0.1.2.3",
        "224.0.0.1",
        "239.255.255.250",
        "240.0.0.1",
        "255.255.255.255",
        "198.18.0.1",
        "198.19.255.255",
        "192.0.2.1",
        "192.88.99.1",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "fd12:3456::1",
        "fd00:ec2::254",
        "ff02::1",
        "2001:db8::1",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.1",
        "::ffff:169.254.169.254",
        "2002:7f00:0001::1",  # 6to4 wrapping 127.0.0.1
        "2002:0a00:0001::1",  # 6to4 wrapping 10.0.0.1
        "64:ff9b::7f00:1",  # NAT64 wrapping 127.0.0.1
        "64:ff9b::a9fe:a9fe",  # NAT64 wrapping metadata
        "64:ff9b:1::1",
        "2001:0:4136:e378:8000:63bf:3fff:fdd2",  # Teredo, client 192.0.2.45
        "garbage",
        "",
        "fe80::1%eth0",
    ],
)
def test_non_public_ips(ip: str) -> None:
    assert not is_public_ip(ip)


def test_teredo_with_private_client_rejected() -> None:
    # Teredo server 65.54.227.120, client obfuscated 127.0.0.1 -> ~0x7f000001 = 0x80ffff fe
    assert not is_public_ip("2001:0:4136:e378:8000:63bf:80ff:fffe")


def test_is_public_ip_accepts_address_objects() -> None:
    import ipaddress

    assert is_public_ip(ipaddress.ip_address("8.8.8.8"))
    assert not is_public_ip(ipaddress.ip_address("10.1.1.1"))


# ------------------------------------------------------------------ validate_url


def test_valid_url_returns_normalised_and_ips() -> None:
    url, ips = validate_url("HTTPS://Example.COM/a/b.pdf?x=1#frag", policy())
    assert url == "https://example.com/a/b.pdf?x=1"
    assert ips == [PUBLIC]


def test_empty_path_normalised() -> None:
    assert validate_url("https://example.com", policy())[0] == "https://example.com/"


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "data:text/html,<script>1</script>",
        "ftp://example.com/x.pdf",
        "javascript:alert(1)",
        "gopher://example.com/",
        "http://example.com/x.pdf",
        "//example.com/x",
        "example.com/x",
        "",
    ],
)
def test_bad_scheme_rejected(url: str) -> None:
    with pytest.raises(UnsafeUrl):
        validate_url(url, policy())


def test_http_allowed_only_when_explicit() -> None:
    p = policy(allowed_schemes=frozenset({"https", "http"}))
    assert validate_url("http://example.com/x", p)[0] == "http://example.com/x"
    with pytest.raises(UnsafeUrl):
        validate_url("http://example.com:8080/x", p)


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pw@example.com/",
        "https://user@example.com/",
        "https://:pw@example.com/",
    ],
)
def test_credentials_rejected(url: str) -> None:
    with pytest.raises(UnsafeUrl):
        validate_url(url, policy())


@pytest.mark.parametrize("url", ["https:///path", "https://", "https://:443/x"])
def test_missing_host_rejected(url: str) -> None:
    with pytest.raises(UnsafeUrl):
        validate_url(url, policy())


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/",
        "https://10.0.0.5/",
        "https://169.254.169.254/latest/meta-data/",
        "https://[::1]/",
        "https://[fd00:ec2::254]/",
        "https://[::ffff:127.0.0.1]/",
        "https://[fe80::1%25eth0]/",
        "https://100.64.0.1/",
        "https://0.0.0.0/",
    ],
)
def test_private_ip_literals_rejected(url: str) -> None:
    with pytest.raises(UnsafeUrl):
        validate_url(url, policy())


@pytest.mark.parametrize(
    "url",
    [
        "https://2130706433/",  # decimal 127.0.0.1
        "https://0x7f000001/",
        "https://0x7f.1/",
        "https://0177.0.0.1/",  # octal
        "https://127.1/",
        "https://017700000001/",
        "https://0x7f.0.0.0x1/",
        "https://134744072/",  # decimal 8.8.8.8: obfuscated, rejected even if public
    ],
)
def test_numeric_ip_spellings_rejected(url: str) -> None:
    with pytest.raises(UnsafeUrl):
        validate_url(url, policy())


def test_public_ip_literal_allowed_without_resolver_call() -> None:
    def boom(host: str, port: int) -> list[str]:
        raise AssertionError("resolver must not be called")

    url, ips = validate_url("https://8.8.8.8/x", UrlPolicy(resolver=boom))
    assert url == "https://8.8.8.8/x"
    assert ips == ["8.8.8.8"]


def test_public_ipv6_literal_normalised() -> None:
    url, ips = validate_url("https://[2606:4700:4700:0:0:0:0:1111]/x", policy())
    assert url == "https://[2606:4700:4700::1111]/x"
    assert ips == ["2606:4700:4700::1111"]


@pytest.mark.parametrize(
    "host",
    [
        "localhost",
        "LOCALHOST",
        "localhost.",
        "foo.localhost",
        "printer.local",
        "metadata.google.internal",
        "db.internal",
        "intranet",
    ],
)
def test_internal_hostnames_rejected(host: str) -> None:
    with pytest.raises(UnsafeUrl):
        validate_url(f"https://{host}/", policy())


@pytest.mark.parametrize("port", [22, 8443, 80, 6379])
def test_disallowed_ports(port: int) -> None:
    with pytest.raises(UnsafeUrl):
        validate_url(f"https://example.com:{port}/", policy())


def test_explicit_allowed_port_kept() -> None:
    p = policy(allowed_ports=frozenset({443, 8443}))
    assert validate_url("https://example.com:8443/x", p)[0] == "https://example.com:8443/x"
    assert validate_url("https://example.com:443/x", p)[0] == "https://example.com/x"


def test_invalid_port_rejected() -> None:
    with pytest.raises(UnsafeUrl):
        validate_url("https://example.com:99999/", policy())
    with pytest.raises(UnsafeUrl):
        validate_url("https://example.com:abc/", policy())


@pytest.mark.parametrize(
    "url",
    ["https://example.com/a b", "https://example.com/\x00", "https://example.com\\@evil.com/"],
)
def test_control_chars_and_backslash_rejected(url: str) -> None:
    with pytest.raises(UnsafeUrl):
        validate_url(url, policy())


def test_allowlist_exact_and_wildcard() -> None:
    p = policy(allowed_hosts=frozenset({"arxiv.org", "*.semanticscholar.org"}))
    validate_url("https://arxiv.org/pdf/1", p)
    validate_url("https://api.semanticscholar.org/x", p)
    validate_url("https://a.b.semanticscholar.org/x", p)
    for bad in (
        "https://semanticscholar.org/x",  # wildcard does not match the apex
        "https://www.arxiv.org/pdf/1",
        "https://evilarxiv.org/",
        "https://arxiv.org.evil.com/",
        "https://evilsemanticscholar.org/",
    ):
        with pytest.raises(UnsafeUrl):
            validate_url(bad, p)


def test_dns_rebinding_to_private_ip_rejected() -> None:
    with pytest.raises(UnsafeUrl):
        validate_url("https://example.com/", policy(resolver=resolver_for("10.0.0.7")))


def test_dns_to_metadata_and_ipv6_rejected() -> None:
    for ip in ("169.254.169.254", "::1", "fd00:ec2::254", "::ffff:192.168.0.1"):
        with pytest.raises(UnsafeUrl):
            validate_url("https://example.com/", policy(resolver=resolver_for(ip)))


def test_mixed_public_and_private_rejected() -> None:
    with pytest.raises(UnsafeUrl):
        validate_url("https://example.com/", policy(resolver=resolver_for(PUBLIC, "127.0.0.1")))
    with pytest.raises(UnsafeUrl):
        validate_url("https://example.com/", policy(resolver=resolver_for("127.0.0.1", PUBLIC)))


def test_empty_resolution_is_unresolvable() -> None:
    with pytest.raises(UnresolvableHost):
        validate_url("https://example.com/", policy(resolver=resolver_for()))


def test_resolver_receives_host_and_port() -> None:
    seen: list[tuple[str, int]] = []

    def resolver(host: str, port: int) -> list[str]:
        seen.append((host, port))
        return [PUBLIC]

    validate_url("https://Example.com/x", UrlPolicy(resolver=resolver))
    assert seen == [("example.com", 443)]


def test_error_message_does_not_leak_query_or_credentials() -> None:
    with pytest.raises(UnsafeUrl) as ei:
        validate_url("https://u:secretpw@example.com/?api_key=TOPSECRET", policy())
    assert "TOPSECRET" not in str(ei.value)
    assert "secretpw" not in str(ei.value)


# ------------------------------------------------------------------ check_peer_ip


class _FakeStream:
    def __init__(self, addr: object) -> None:
        self._addr = addr

    def get_extra_info(self, name: str) -> object:
        assert name == "server_addr"
        return self._addr


def _resp(stream: object | None) -> httpx.Response:
    ext = {} if stream is None else {"network_stream": stream}
    return httpx.Response(200, extensions=ext)


def test_check_peer_ip_noop_without_extension() -> None:
    check_peer_ip(_resp(None))


def test_check_peer_ip_noop_when_addr_unknown() -> None:
    check_peer_ip(_resp(_FakeStream(None)))


def test_check_peer_ip_public_ok() -> None:
    check_peer_ip(_resp(_FakeStream(("8.8.8.8", 443))))
    check_peer_ip(_resp(_FakeStream(("2606:4700:4700::1111", 443, 0, 0))))


@pytest.mark.parametrize("addr", ["127.0.0.1", "10.1.2.3", "::1", "::ffff:10.0.0.1"])
def test_check_peer_ip_private_rejected(addr: str) -> None:
    with pytest.raises(UnsafeUrl):
        check_peer_ip(_resp(_FakeStream((addr, 443))))


# ------------------------------------------------------------------ contain_path


@pytest.fixture
def base(tmp_path: Path) -> Path:
    b = tmp_path / "base"
    (b / "sub").mkdir(parents=True)
    (b / "sub" / "f.txt").write_text("x")
    (tmp_path / "outside").mkdir()
    (tmp_path / "outside" / "secret.txt").write_text("s")
    return b


def test_contain_relative_and_absolute(base: Path) -> None:
    assert contain_path(base, "sub/f.txt") == (base / "sub" / "f.txt").resolve()
    assert contain_path(base, base / "sub" / "f.txt") == (base / "sub" / "f.txt").resolve()


def test_contain_base_itself(base: Path) -> None:
    assert contain_path(base, base) == base.resolve()
    assert contain_path(base, ".") == base.resolve()
    assert contain_path(base, "sub/..") == base.resolve()


def test_contain_dotdot_escape(base: Path) -> None:
    with pytest.raises(UnsafePath):
        contain_path(base, "../outside/secret.txt")
    with pytest.raises(UnsafePath):
        contain_path(base, "sub/../../outside/secret.txt")


def test_contain_absolute_escape(base: Path) -> None:
    with pytest.raises(UnsafePath):
        contain_path(base, "/etc/passwd")
    with pytest.raises(UnsafePath):
        contain_path(base, base.parent / "outside" / "secret.txt")


def test_contain_sibling_prefix_not_confused(base: Path) -> None:
    sibling = base.parent / "base-evil"
    sibling.mkdir()
    with pytest.raises(UnsafePath):
        contain_path(base, sibling)


def test_contain_symlink_escape_file(base: Path) -> None:
    os.symlink(base.parent / "outside" / "secret.txt", base / "link.txt")
    with pytest.raises(UnsafePath):
        contain_path(base, "link.txt")


def test_contain_symlink_escape_dir(base: Path) -> None:
    os.symlink(base.parent / "outside", base / "dirlink")
    with pytest.raises(UnsafePath):
        contain_path(base, "dirlink/secret.txt")
    with pytest.raises(UnsafePath):
        contain_path(base, "dirlink/new.txt", must_exist=False)


def test_contain_symlink_escape_and_back_in(base: Path) -> None:
    # dirlink -> outside, and outside/back -> base/sub : resolves inside but goes via outside
    os.symlink(base.parent / "outside", base / "dirlink")
    os.symlink(base / "sub", base.parent / "outside" / "back")
    with pytest.raises(UnsafePath):
        contain_path(base, "dirlink/back/f.txt")


def test_contain_internal_symlink_ok(base: Path) -> None:
    os.symlink(base / "sub", base / "alias")
    assert contain_path(base, "alias/f.txt") == (base / "sub" / "f.txt").resolve()


def test_contain_nul_rejected(base: Path) -> None:
    with pytest.raises(UnsafePath):
        contain_path(base, "sub/f.txt\x00.png")


def test_contain_must_exist(base: Path) -> None:
    with pytest.raises(FileNotFoundError):
        contain_path(base, "sub/missing.txt")
    assert (
        contain_path(base, "sub/missing.txt", must_exist=False)
        == (base / "sub" / "missing.txt").resolve()
    )
    with pytest.raises(UnsafePath):
        contain_path(base, "../nope", must_exist=False)


def test_contain_symlink_loop(base: Path) -> None:
    os.symlink(base / "loop2", base / "loop1")
    os.symlink(base / "loop1", base / "loop2")
    with pytest.raises((UnsafePath, FileNotFoundError)):
        contain_path(base, "loop1")
    with pytest.raises(UnsafePath):
        contain_path(base, "loop1", must_exist=False)


# ------------------------------------------------------------------ filenames


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("paper.pdf", "paper.pdf"),
        ("../../etc/passwd", "passwd"),
        ("..\\..\\windows\\system32\\evil.pdf", "evil.pdf"),
        (".bashrc", "bashrc"),
        ("...hidden.pdf", "hidden.pdf"),
        ("a\x00b\x1f\x7fc.pdf", "abc.pdf"),
        ("evil‮gnp.pdf", "evilgnp.pdf"),
        ("/abs/path/file.pdf", "file.pdf"),
        ("", "download"),
        ("..", "download"),
        ("   ", "download"),
        ("dir/", "download"),
        ("\x00\x01", "download"),
        ("name. ", "name"),
    ],
)
def test_sanitize_filename(raw: str, expected: str) -> None:
    assert sanitize_download_filename(raw) == expected


def test_sanitize_filename_long_keeps_extension() -> None:
    out = sanitize_download_filename("a" * 500 + ".pdf")
    assert len(out) == 120
    assert out.endswith(".pdf")


def test_sanitize_filename_long_no_extension() -> None:
    assert len(sanitize_download_filename("b" * 500)) == 120


def test_sanitize_filename_never_contains_separators() -> None:
    out = sanitize_download_filename("a/b\\c:d.pdf")
    assert "/" not in out and "\\" not in out and ":" not in out


# ------------------------------------------------------------------ redact


def test_redact_bearer() -> None:
    out = redact("failed with Bearer abc.DEF-123_xyz== here")
    assert "abc.DEF" not in out
    assert "Bearer" in out


def test_redact_authorization_header() -> None:
    out = redact("Authorization: Basic dXNlcjpwYXNz\nnext line")
    assert "dXNlcjpwYXNz" not in out
    assert "next line" in out
    out2 = redact("{'Authorization': 'Bearer sk-123456'}")
    assert "sk-123456" not in out2


@pytest.mark.parametrize(
    "text",
    ["https://x/y?api_key=SECRET1&q=1", "?apikey=SECRET1", "token=SECRET1", "password=SECRET1"],
)
def test_redact_params(text: str) -> None:
    out = redact(text)
    assert "SECRET1" not in out


def test_redact_keeps_other_params() -> None:
    out = redact("https://x/y?q=hello&api_key=SECRET1&page=2")
    assert "q=hello" in out
    assert "page=2" in out
    assert "SECRET1" not in out


def test_redact_json_style() -> None:
    out = redact('{"password": "hunter2", "name": "bob"}')
    assert "hunter2" not in out
    assert "bob" in out


def test_redact_ragflow_key() -> None:
    key = "ragflow-AbCdEf0123456789_-XyZ"
    out = redact(f"using key {key} for request")
    assert key not in out
    assert "ragflow-" in out
    # Too short to be a key: untouched.
    assert redact("ragflow-short") == "ragflow-short"


def test_redact_url_userinfo() -> None:
    out = redact("https://user:pw123@example.com/x")
    assert "pw123" not in out
    assert "example.com" in out


def test_redact_plain_text_unchanged() -> None:
    s = "nothing secret here: 42 tokens used"
    assert redact(s) == s
