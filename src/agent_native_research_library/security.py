"""Security helpers: SSRF-safe URL validation, path containment, log redaction.

Threat model: every web page, PDF and metadata record is untrusted, URLs come from
agents or users, and the library host lives on a private network. Nothing in this
module performs network I/O except the default DNS resolver.
"""

from __future__ import annotations

import ipaddress
import re
import socket
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

import httpx

__all__ = [
    "UnresolvableHost",
    "UnsafePath",
    "UnsafeUrl",
    "UrlPolicy",
    "check_peer_ip",
    "contain_path",
    "is_public_ip",
    "redact",
    "sanitize_download_filename",
    "validate_url",
]

IPAddress = ipaddress.IPv4Address | ipaddress.IPv6Address


class UnsafeUrl(ValueError):
    """The URL (or the address it resolves to) is not allowed to be fetched."""


class UnresolvableHost(UnsafeUrl):
    """DNS resolution failed or returned nothing (usually transient, not malicious)."""


class UnsafePath(ValueError):
    """A path escapes its base directory or is otherwise malformed."""


# --------------------------------------------------------------------------- IPs

_BLOCKED_V4 = tuple(
    ipaddress.ip_network(n)
    for n in (
        "0.0.0.0/8",
        "10.0.0.0/8",
        "100.64.0.0/10",  # CGNAT
        "127.0.0.0/8",
        "169.254.0.0/16",  # link-local incl. cloud metadata
        "172.16.0.0/12",
        "192.0.0.0/24",
        "192.0.2.0/24",
        "192.88.99.0/24",  # 6to4 relay anycast
        "192.168.0.0/16",
        "198.18.0.0/15",  # benchmarking
        "198.51.100.0/24",
        "203.0.113.0/24",
        "224.0.0.0/4",
        "240.0.0.0/4",
        "255.255.255.255/32",
    )
)
_BLOCKED_V6 = tuple(
    ipaddress.ip_network(n)
    for n in (
        "::/128",
        "::1/128",
        "::/96",  # IPv4-compatible (deprecated)
        "64:ff9b:1::/48",  # local-use NAT64
        "100::/64",  # discard-only
        "2001:db8::/32",  # documentation
        "fc00::/7",  # ULA (incl. fd00:ec2::254 metadata)
        "fe80::/10",
        "fec0::/10",  # deprecated site-local
        "ff00::/8",
    )
)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_METADATA = frozenset(
    {ipaddress.ip_address("169.254.169.254"), ipaddress.ip_address("fd00:ec2::254")}
)


def is_public_ip(ip: str | IPAddress) -> bool:
    """True only for globally routable unicast addresses.

    IPv6 forms that wrap an IPv4 address (mapped, 6to4, Teredo, NAT64) are public only
    when every embedded IPv4 address is public.
    """
    if isinstance(ip, str):
        try:
            addr: IPAddress = ipaddress.ip_address(ip.strip())
        except ValueError:
            return False
    else:
        addr = ip
    if addr in _METADATA:
        return False
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return is_public_ip(addr.ipv4_mapped)
        if addr.sixtofour is not None:
            return is_public_ip(addr.sixtofour)
        if addr.teredo is not None:
            server, client = addr.teredo
            return is_public_ip(server) and is_public_ip(client)
        if addr in _NAT64:
            return is_public_ip(ipaddress.IPv4Address(int(addr) & 0xFFFFFFFF))
        if any(addr in net for net in _BLOCKED_V6):
            return False
    elif any(addr in net for net in _BLOCKED_V4):
        return False
    return (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


# --------------------------------------------------------------------------- URLs


def _default_resolver(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError, OSError) as exc:
        raise UnresolvableHost(f"cannot resolve host {host!r}") from exc
    return [str(info[4][0]) for info in infos]


@dataclass(frozen=True)
class UrlPolicy:
    """What a fetch is allowed to touch."""

    allowed_schemes: frozenset[str] = frozenset({"https"})
    allowed_hosts: frozenset[str] | None = None
    max_redirects: int = 5
    resolver: Callable[[str, int], list[str]] | None = field(default=None, compare=False)
    allowed_ports: frozenset[int] = frozenset({443})

    def effective_ports(self) -> frozenset[int]:
        if "http" in {s.lower() for s in self.allowed_schemes}:
            return self.allowed_ports | {80}
        return self.allowed_ports


_NUMERIC_HOST = re.compile(r"^(?:0x[0-9a-f]*|\d+)(?:\.(?:0x[0-9a-f]*|\d+)){0,3}$", re.IGNORECASE)
_BLOCKED_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".lan",
    ".intranet",
    ".home.arpa",
)
_DEFAULT_PORTS = {"https": 443, "http": 80}


def _host_allowed(host: str, allowed: frozenset[str]) -> bool:
    for entry in allowed:
        pattern = entry.strip().lower().rstrip(".")
        if pattern.startswith("*."):
            if host.endswith(pattern[1:]) and len(host) > len(pattern) - 1:
                return True
        elif host == pattern:
            return True
    return False


def validate_url(url: str, policy: UrlPolicy) -> tuple[str, list[str]]:
    """Validate ``url`` against ``policy`` and return ``(normalised_url, resolved_ips)``.

    Raises :class:`UnsafeUrl` on any violation. Error messages never echo the query
    string or credentials.
    """
    url = url.strip()
    if any(ord(c) <= 0x20 or ord(c) == 0x7F or c == "\\" for c in url):
        raise UnsafeUrl("URL contains whitespace, control characters or backslashes")
    try:
        parts = urlsplit(url)
        port = parts.port
        hostname = parts.hostname
    except ValueError as exc:
        raise UnsafeUrl("malformed URL") from exc

    scheme = parts.scheme.lower()
    allowed_schemes = {s.lower() for s in policy.allowed_schemes}
    if scheme not in allowed_schemes:
        raise UnsafeUrl(f"scheme {scheme!r} is not allowed")
    if parts.username is not None or parts.password is not None or "@" in parts.netloc:
        raise UnsafeUrl("URL must not contain credentials")
    if not hostname:
        raise UnsafeUrl("URL has no host")

    default_port = _DEFAULT_PORTS.get(scheme)
    effective_port = port if port is not None else default_port
    if effective_port is None or effective_port not in policy.effective_ports():
        raise UnsafeUrl(f"port {effective_port} is not allowed")

    host = hostname.lower().rstrip(".")
    if not host or "%" in host:
        raise UnsafeUrl("invalid host")

    literal: IPAddress | None = None
    if ":" in host:
        try:
            literal = ipaddress.IPv6Address(host)
        except ValueError as exc:
            raise UnsafeUrl("invalid IPv6 literal") from exc
    elif _NUMERIC_HOST.match(host):
        # Dotted quad, or an obfuscated spelling (decimal / octal / hex / short form).
        try:
            literal = ipaddress.IPv4Address(host)
        except ValueError as exc:
            raise UnsafeUrl("numeric host spelling is not allowed") from exc
    if literal is not None:
        if not is_public_ip(literal):
            raise UnsafeUrl("host is a non-public IP address")
        host = str(literal)
    else:
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError as exc:
            raise UnsafeUrl("invalid host name") from exc
        if host == "localhost" or host.endswith(_BLOCKED_SUFFIXES):
            raise UnsafeUrl(f"host {host!r} is not allowed")
        if "." not in host:
            raise UnsafeUrl(f"single-label host {host!r} is not allowed")

    if policy.allowed_hosts is not None and not _host_allowed(host, policy.allowed_hosts):
        raise UnsafeUrl(f"host {host!r} is not in the allow-list")

    if literal is not None:
        ips = [str(literal)]
    else:
        resolver = policy.resolver or _default_resolver
        resolved = resolver(host, effective_port)
        ips = list(dict.fromkeys(resolved))
        if not ips:
            raise UnresolvableHost(f"host {host!r} did not resolve")
        bad = [ip for ip in ips if not is_public_ip(ip)]
        if bad:
            raise UnsafeUrl(f"host {host!r} resolves to a non-public address")

    netloc = f"[{host}]" if literal is not None and literal.version == 6 else host
    if port is not None and port != default_port:
        netloc = f"{netloc}:{port}"
    normalised = urlunsplit((scheme, netloc, parts.path or "/", parts.query, ""))
    return normalised, ips


def check_peer_ip(response: httpx.Response) -> None:
    """Reject a response whose connected peer is non-public (post-connect rebinding guard).

    A no-op when the transport does not expose the socket (e.g. mock transports).
    """
    stream = response.extensions.get("network_stream")
    if stream is None:
        return
    try:
        addr = stream.get_extra_info("server_addr")
    except Exception:  # noqa: BLE001 - transport-specific; absence means "unknown"
        return
    if addr is None:
        return
    ip = addr[0] if isinstance(addr, tuple | list) and addr else addr
    if not isinstance(ip, str) or not is_public_ip(ip):
        raise UnsafeUrl("connection was made to a non-public address")


# --------------------------------------------------------------------------- paths


def contain_path(base: Path, candidate: str | Path, *, must_exist: bool = True) -> Path:
    """Resolve ``candidate`` and require it to lie inside ``base``.

    Relative candidates are interpreted relative to ``base``. Symlinks and ``..`` are
    resolved; any symlink along the way that points outside ``base`` is rejected.
    Raises :class:`UnsafePath` on escape or NUL bytes, ``FileNotFoundError`` when
    ``must_exist`` and the target is missing.
    """
    if "\x00" in str(candidate) or "\x00" in str(base):
        raise UnsafePath("path contains a NUL byte")
    try:
        base_resolved = Path(base).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise UnsafePath("base directory is not usable") from exc

    raw = Path(candidate)
    if not raw.is_absolute():
        raw = base_resolved / raw
    try:
        resolved = raw.resolve(strict=must_exist)
    except FileNotFoundError:
        raise
    except (OSError, RuntimeError) as exc:
        raise UnsafePath("path cannot be resolved") from exc
    if not resolved.is_relative_to(base_resolved):
        raise UnsafePath("path escapes the base directory")

    # Check every intermediate symlink individually (lexical walk from the base).
    lexical = Path(raw)
    try:
        rel = Path(lexical.absolute()).relative_to(base_resolved)
    except ValueError:
        rel = None
    if rel is not None:
        cur = base_resolved
        for part in rel.parts:
            cur = cur / part
            if cur.is_symlink():
                try:
                    try:
                        target = cur.resolve(strict=True)
                    except FileNotFoundError:  # dangling link: judge by its target
                        target = cur.resolve(strict=False)
                except (OSError, RuntimeError) as exc:  # e.g. symlink loop
                    raise UnsafePath("path cannot be resolved") from exc
                if not target.is_relative_to(base_resolved):
                    raise UnsafePath("symlink points outside the base directory")
    return resolved


_MAX_FILENAME = 120


def sanitize_download_filename(name: str) -> str:
    """Return a safe basename: no separators, control chars or leading dots, <= 120 chars."""
    name = name.replace("\x00", "")
    name = re.split(r"[\\/]", name)[-1]
    name = "".join(c for c in name if unicodedata.category(c) not in {"Cc", "Cf", "Cs", "Co", "Cn"})
    name = name.replace(":", "_").strip().lstrip(".").rstrip(". ")
    if len(name) > _MAX_FILENAME:
        stem, dot, ext = name.rpartition(".")
        if dot and 0 < len(ext) <= 16 and stem:
            name = stem[: _MAX_FILENAME - len(ext) - 1] + "." + ext
        else:
            name = name[:_MAX_FILENAME]
    return name or "download"


# --------------------------------------------------------------------------- redact

_REDACTED = "[REDACTED]"
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?)[^\r\n\"']+"),
        rf"\1{_REDACTED}",
    ),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+"), rf"\1{_REDACTED}"),
    (
        re.compile(
            r"(?i)(?<![A-Za-z0-9])((?:api[_-]?key|access[_-]?token|token|password|passwd|secret)"
            r"(?:=|[\"']\s*:\s*[\"']))[^\s&\"',;]+"
        ),
        rf"\1{_REDACTED}",
    ),
    (re.compile(r"ragflow-[A-Za-z0-9_-]{16,}"), "ragflow-" + _REDACTED),
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]*@"), rf"\1{_REDACTED}@"),
)


def redact(text: str) -> str:
    """Mask secrets so the text is safe for logs and error messages."""
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text
