"""Pure normalisation and parsing of scholarly identifiers.

Nothing here touches the network or the filesystem. Identity is decided only from
well-formed identifiers; titles are never matched, and different namespaces are never
merged here (alias resolution needs source metadata and lives elsewhere).
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

from agent_native_research_library.schemas import Namespace, PaperIdentifier

__all__ = [
    "MAX_INPUT_LEN",
    "InvalidIdentifier",
    "arxiv_number",
    "canonical_url",
    "edition_order",
    "identity_key",
    "normalize_arxiv",
    "normalize_doi",
    "parse_identifier",
    "parse_openreview",
    "safe_filename_component",
]

MAX_INPUT_LEN = 2048

# Unicode categories that never belong in an identifier: control, format (RTL/LTR marks,
# zero-width characters, ...), surrogates, line/paragraph separators.
_BAD_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})


class InvalidIdentifier(ValueError):
    """Raised when text is not a well-formed, supported scholarly identifier."""


# --------------------------------------------------------------------------- helpers


def _reject_bad_chars(s: str) -> None:
    for ch in s:
        if unicodedata.category(ch) in _BAD_CATEGORIES:
            raise InvalidIdentifier(f"identifier contains a disallowed character: U+{ord(ch):04X}")


def _clean(text: str) -> str:
    """Validate raw input and return it stripped. Rejects empty, overlong, odd characters."""
    if not isinstance(text, str):
        raise InvalidIdentifier("identifier must be a string")
    if len(text) > MAX_INPUT_LEN:
        raise InvalidIdentifier(f"identifier longer than {MAX_INPUT_LEN} characters")
    s = text.strip()
    if not s:
        raise InvalidIdentifier("empty identifier")
    _reject_bad_chars(s)
    return s


def _split_http(s: str) -> tuple[str, str, str, str]:
    """Split an http(s) URL into (host, path, query, scheme); reject credentials."""
    try:
        parts = urlsplit(s)
        host = parts.hostname
    except ValueError as exc:
        raise InvalidIdentifier(f"malformed URL: {exc}") from exc
    if parts.scheme.lower() not in ("http", "https"):
        raise InvalidIdentifier(f"unsupported URL scheme: {parts.scheme!r}")
    if "@" in parts.netloc:
        raise InvalidIdentifier("URLs with embedded credentials are not allowed")
    if not host:
        raise InvalidIdentifier("URL has no host")
    return host.lower(), parts.path, parts.query, parts.scheme.lower()


# ----------------------------------------------------------------------------- DOI

_DOI_PREFIX_RE = re.compile(
    r"^(?:(?:https?://)?(?:(?:dx|www)\.)?doi\.org/|doi\s*:\s*)", re.IGNORECASE
)
_DOI_RE = re.compile(r"^10\.\d{4,9}/\S+$")
_CLOSERS = {")": "(", "]": "[", "}": "{", ">": "<"}


def _strip_trailing_punct(doi: str) -> str:
    while doi:
        last = doi[-1]
        if last in ".,;:\"'":
            doi = doi[:-1]
        elif last in _CLOSERS and doi.count(last) > doi.count(_CLOSERS[last]):
            doi = doi[:-1]  # unbalanced closer: sentence punctuation, not DOI syntax
        else:
            break
    return doi


def normalize_doi(text: str) -> str:
    """Return the canonical (lowercase, prefix-free) DOI, e.g. ``10.1000/xyz123``."""
    s = _clean(text)
    s = _DOI_PREFIX_RE.sub("", s, count=1).strip()
    s = unquote(s)  # exactly once
    _reject_bad_chars(s)
    s = _strip_trailing_punct(s.lower())
    if not _DOI_RE.match(s):
        raise InvalidIdentifier(f"not a valid DOI: {text[:80]!r}")
    return s


# --------------------------------------------------------------------------- arXiv

_ARXIV_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.|export\.)?arxiv\.org/(?:abs|pdf|html)/(?P<rest>.+)$", re.IGNORECASE
)
_ARXIV_PREFIX_RE = re.compile(r"^arxiv\s*:\s*", re.IGNORECASE)
_ARXIV_NEW_RE = re.compile(r"^(?P<yy>\d{2})(?P<mm>\d{2})\.(?P<num>\d{4,5})(?:[vV](?P<ver>\d+))?$")
_ARXIV_OLD_RE = re.compile(
    r"^(?P<arch>[A-Za-z]+(?:-[A-Za-z]+)*)(?P<cls>\.[A-Za-z]{2})?/"
    r"(?P<yy>\d{2})(?P<mm>\d{2})(?P<num>\d{3})(?:[vV](?P<ver>\d+))?$"
)
# Loose shapes used only to route bare strings to the arXiv parser (which then validates).
_ARXIV_LOOSE_NEW_RE = re.compile(r"^\d{4}\.\d{4,5}(?:[vV]\d+)?(?:\.pdf)?$", re.IGNORECASE)
_ARXIV_LOOSE_OLD_RE = re.compile(
    r"^[A-Za-z]+(?:-[A-Za-z]+)*(?:\.[A-Za-z]{2})?/\d{7}(?:[vV]\d+)?(?:\.pdf)?$", re.IGNORECASE
)
_ARXIV_OLD_ARCHIVES = frozenset(
    {
        "acc-phys", "adap-org", "alg-geom", "ao-sci", "astro-ph", "atom-ph", "bayes-an",
        "chao-dyn", "chem-ph", "cmp-lg", "comp-gas", "cond-mat", "cs", "dg-ga", "funct-an",
        "gr-qc", "hep-ex", "hep-lat", "hep-ph", "hep-th", "math", "math-ph", "mtrl-th",
        "nlin", "nucl-ex", "nucl-th", "patt-sol", "physics", "plasm-ph", "q-alg", "q-bio",
        "q-fin", "quant-ph", "solv-int", "stat", "supr-con",
    }
)  # fmt: skip


def _arxiv_version(raw: str | None) -> str | None:
    if raw is None:
        return None
    if raw.startswith("0") or int(raw) < 1:
        raise InvalidIdentifier("arXiv version must be v1 or higher")
    return f"v{int(raw)}"


def arxiv_number(label: str | None) -> int | None:
    """N of an arXiv version label ``vN``."""
    m = re.fullmatch(r"v(\d+)", label or "")
    return int(m.group(1)) if m else None


def edition_order(versions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """A paper's versions, oldest edition first. The input is in archive order, which is kept
    except among arXiv versions: they follow their numbers, because an older one is archived
    late whenever a task with an earlier cut-off asks for it."""

    def number(v: dict[str, Any]) -> int | None:
        return arxiv_number(v["version_label"]) if v["source"] == "arxiv" else None

    ordered = iter(sorted((v for v in versions if number(v) is not None), key=number))  # type: ignore[arg-type]
    return [v if number(v) is None else next(ordered) for v in versions]


def normalize_arxiv(text: str) -> tuple[str, str | None]:
    """Return ``(base_id, version)`` for an arXiv id or URL; version is e.g. ``"v2"`` or None."""
    s = _clean(text)
    m = _ARXIV_URL_RE.match(s)
    if m:
        rest = re.split(r"[?#]", m.group("rest"), maxsplit=1)[0].rstrip("/")
    else:
        rest = _ARXIV_PREFIX_RE.sub("", s, count=1)
    if rest.lower().endswith(".pdf"):
        rest = rest[:-4]

    new = _ARXIV_NEW_RE.match(rest)
    if new:
        if not 1 <= int(new["mm"]) <= 12:
            raise InvalidIdentifier(f"invalid arXiv month in {text[:80]!r}")
        return f"{new['yy']}{new['mm']}.{new['num']}", _arxiv_version(new["ver"])

    old = _ARXIV_OLD_RE.match(rest)
    if old:
        archive = old["arch"].lower()
        if archive not in _ARXIV_OLD_ARCHIVES:
            raise InvalidIdentifier(f"unknown arXiv archive {old['arch']!r}")
        if not 1 <= int(old["mm"]) <= 12:
            raise InvalidIdentifier(f"invalid arXiv month in {text[:80]!r}")
        cls = old["cls"] or ""
        return f"{archive}{cls}/{old['yy']}{old['mm']}{old['num']}", _arxiv_version(old["ver"])

    raise InvalidIdentifier(f"not a valid arXiv identifier: {text[:80]!r}")


# ----------------------------------------------------------------------- OpenReview

_OPENREVIEW_HOSTS = frozenset({"openreview.net", "www.openreview.net"})
_OPENREVIEW_PATHS = frozenset({"/forum", "/pdf"})
_OPENREVIEW_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")


def parse_openreview(text: str) -> tuple[str, str | None]:
    """Return ``(forum_id, revision_id | None)`` from an OpenReview forum/pdf URL.

    ``noteId`` (a reply within the forum) and ``referrer`` are ignored. Ids keep their case.
    """
    s = _clean(text)
    if "://" not in s and s.lower().startswith(("openreview.net/", "www.openreview.net/")):
        s = "https://" + s
    host, path, query, _ = _split_http(s)
    if host not in _OPENREVIEW_HOSTS:
        raise InvalidIdentifier(f"not an OpenReview URL: {text[:80]!r}")
    if path.rstrip("/") not in _OPENREVIEW_PATHS:
        raise InvalidIdentifier(f"not an OpenReview forum/pdf URL: {text[:80]!r}")
    qs = parse_qs(query)
    ids = set(qs.get("id", []))
    if len(ids) != 1:
        raise InvalidIdentifier("OpenReview URL must carry exactly one id parameter")
    forum_id = ids.pop()
    if not _OPENREVIEW_ID_RE.match(forum_id):
        raise InvalidIdentifier("malformed OpenReview id")
    revs = set(qs.get("rev", []))
    if len(revs) > 1:
        raise InvalidIdentifier("OpenReview URL carries several rev parameters")
    revision = revs.pop() if revs else None
    if revision is not None and not _OPENREVIEW_ID_RE.match(revision):
        raise InvalidIdentifier("malformed OpenReview revision id")
    return forum_id, revision


# ------------------------------------------------------------------------------- URL

_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
_PCT_RE = re.compile(r"%([0-9A-Fa-f]{2})")
_PATH_SAFE = "/:@!$&'()*+,;=-._~"
_QUERY_SAFE = "/:@!$&'()*+,;=-._~?"
_DEFAULT_PORTS = {"http": 80, "https": 443}
_HOST_RE = re.compile(r"^[a-z0-9_](?:[a-z0-9_.-]*[a-z0-9_.])?$")


def _encode_component(raw: str, safe: str) -> str:
    """Percent-encode unsafe characters, keeping valid ``%XX`` escapes (idempotent).

    Escapes of unreserved characters are decoded and remaining hex is upper-cased; a lone
    ``%`` becomes ``%25``.
    """
    out: list[str] = []
    pos = 0
    for m in _PCT_RE.finditer(raw):
        out.append(quote(raw[pos : m.start()], safe=safe))
        ch = chr(int(m.group(1), 16))
        out.append(ch if ch in _UNRESERVED else "%" + m.group(1).upper())
        pos = m.end()
    out.append(quote(raw[pos:], safe=safe))
    return "".join(out)


def _is_tracking_param(segment: str) -> bool:
    key = unquote(segment.split("=", 1)[0]).lower()
    return key.startswith("utm_") or key in ("fbclid", "gclid")


def canonical_url(url: str) -> str:
    """Canonical form of an http(s) URL; idempotent. Credentials are rejected, not stripped."""
    s = _clean(url)
    try:
        parts = urlsplit(s)
        port = parts.port
        raw_host = parts.hostname
    except ValueError as exc:
        raise InvalidIdentifier(f"malformed URL: {exc}") from exc
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        raise InvalidIdentifier(f"unsupported URL scheme: {parts.scheme!r}")
    if "@" in parts.netloc:
        raise InvalidIdentifier("URLs with embedded credentials are not allowed")
    if not raw_host:
        raise InvalidIdentifier("URL has no host")

    host = raw_host.lower()
    if ":" in host:
        try:
            host = f"[{ipaddress.ip_address(host.split('%', 1)[0])}]"
        except ValueError as exc:
            raise InvalidIdentifier("malformed IPv6 host") from exc
    else:
        try:
            host = host.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise InvalidIdentifier(f"invalid host name: {raw_host[:80]!r}") from exc
        if not _HOST_RE.match(host):
            raise InvalidIdentifier(f"invalid host name: {raw_host[:80]!r}")

    netloc = host if port is None or port == _DEFAULT_PORTS[scheme] else f"{host}:{port}"
    path = _encode_component(parts.path, _PATH_SAFE) or "/"
    segments = [seg for seg in parts.query.split("&") if not _is_tracking_param(seg)]
    query = _encode_component("&".join(segments), _QUERY_SAFE)
    return f"{scheme}://{netloc}{path}" + (f"?{query}" if query else "")


# ------------------------------------------------------------------ S2 / OpenAlex

_S2_HOSTS = frozenset({"semanticscholar.org", "www.semanticscholar.org"})
_S2_PREFIX_RE = re.compile(r"^s2\s*:\s*", re.IGNORECASE)
_HEX40_RE = re.compile(r"^[0-9a-fA-F]{40}$")
_OPENALEX_HOSTS = frozenset({"openalex.org", "www.openalex.org", "api.openalex.org"})
_OPENALEX_ID_RE = re.compile(r"^[Ww]\d{1,15}$")
_KNOWN_HOST_RE = re.compile(
    r"^(?:www\.|export\.|api\.)?(?:arxiv\.org|openreview\.net|semanticscholar\.org|openalex\.org)"
    r"(?:/|$)",
    re.IGNORECASE,
)
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")
_CANON_OPENREVIEW_RE = re.compile(r"^openreview\s*:(?!//)\s*", re.IGNORECASE)
_CANON_LOCAL_RE = re.compile(r"^local\s*:\s*([0-9a-f]{64})$", re.IGNORECASE)
_CANON_OPENALEX_RE = re.compile(r"^openalex\s*:(?!//)\s*", re.IGNORECASE)
_CANON_URL_RE = re.compile(r"^url\s*:(?=\s*https?://)\s*", re.IGNORECASE)


def _segments(path: str) -> list[str]:
    return [unquote(p) for p in path.split("/") if p]


def _ident(namespace: Namespace, value: str, version: str | None = None) -> PaperIdentifier:
    return PaperIdentifier(namespace=namespace, value=value, version=version)


def _doi_identifier(s: str) -> PaperIdentifier:
    doi = normalize_doi(s)
    arxiv_prefix = "10.48550/arxiv."
    if doi.startswith(arxiv_prefix):
        base, version = normalize_arxiv(doi[len(arxiv_prefix) :])
        return _ident(Namespace.ARXIV, base, version)
    return _ident(Namespace.DOI, doi)


def parse_identifier(text: str) -> PaperIdentifier:
    """Parse any supported identifier string or URL into a :class:`PaperIdentifier`.

    Titles and other free text are rejected; there is no fuzzy matching.
    """
    s = _clean(text)

    if _DOI_PREFIX_RE.match(s) or re.match(r"^10\.\d{4,9}/", s):
        return _doi_identifier(s)

    if (
        _ARXIV_PREFIX_RE.match(s)
        or _ARXIV_URL_RE.match(s)
        or _ARXIV_LOOSE_NEW_RE.match(s)
        or _ARXIV_LOOSE_OLD_RE.match(s)
    ):
        base, version = normalize_arxiv(s)
        return _ident(Namespace.ARXIV, base, version)

    # canonical forms emitted in receipts/observations (str(PaperIdentifier)) must round-trip
    if (m := _CANON_OPENREVIEW_RE.match(s)) is not None:
        fid, _, rev = s[m.end() :].strip().partition("@")
        if not _OPENREVIEW_ID_RE.match(fid) or (rev and not _OPENREVIEW_ID_RE.match(rev)):
            raise InvalidIdentifier("invalid openreview: identifier")
        return _ident(Namespace.OPENREVIEW, fid, rev or None)
    if (m := _CANON_LOCAL_RE.match(s)) is not None:
        return _ident(Namespace.LOCAL, m.group(1).lower())
    if (m := _CANON_OPENALEX_RE.match(s)) is not None:
        wid = s[m.end() :].strip()
        if not _OPENALEX_ID_RE.match(wid):
            raise InvalidIdentifier("invalid openalex: identifier")
        return _ident(Namespace.OPENALEX, wid.upper())
    if (m := _CANON_URL_RE.match(s)) is not None:
        return parse_identifier(s[m.end() :].strip())

    if _S2_PREFIX_RE.match(s):
        value = _S2_PREFIX_RE.sub("", s, count=1)
        if not _HEX40_RE.match(value):
            raise InvalidIdentifier("s2: identifiers must be 40 hex characters")
        return _ident(Namespace.S2, value.lower())

    if _OPENALEX_ID_RE.match(s):
        return _ident(Namespace.OPENALEX, s.upper())

    if "://" not in s and _KNOWN_HOST_RE.match(s):
        s = "https://" + s
    scheme = _SCHEME_RE.match(s)
    if scheme is None:
        raise InvalidIdentifier(f"unrecognised identifier: {text[:80]!r}")
    if scheme.group(1).lower() not in ("http", "https"):
        raise InvalidIdentifier(f"unsupported scheme: {scheme.group(1)!r}")

    host, path, _query, _ = _split_http(s)
    segs = _segments(path)

    if host in _OPENREVIEW_HOSTS and path.rstrip("/") in _OPENREVIEW_PATHS:
        forum_id, revision = parse_openreview(s)
        return _ident(Namespace.OPENREVIEW, forum_id, revision)

    if host in _S2_HOSTS and len(segs) >= 2 and segs[0] == "paper" and _HEX40_RE.match(segs[-1]):
        return _ident(Namespace.S2, segs[-1].lower())

    if (
        host in _OPENALEX_HOSTS
        and segs
        and _OPENALEX_ID_RE.match(segs[-1])
        and segs[:-1] in ([], ["works"])
    ):
        return _ident(Namespace.OPENALEX, segs[-1].upper())

    return _ident(Namespace.URL, canonical_url(s))


# -------------------------------------------------------------------- keys / compare


def identity_key(ident: PaperIdentifier) -> str:
    """Stable ``"<namespace>:<value>"`` key naming the paper (version excluded)."""
    return f"{ident.namespace.value}:{ident.value}"


# ------------------------------------------------------------------------ filenames

_FILENAME_UNSAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def safe_filename_component(s: str, max_len: int = 80) -> str:
    """Sanitise ``s`` for use inside a filename: ``[A-Za-z0-9._-]`` only, never empty."""
    out = _FILENAME_UNSAFE_RE.sub("_", s)
    out = re.sub(r"\.{2,}", ".", out)
    out = re.sub(r"_{2,}", "_", out)
    out = out.lstrip(".")
    out = out[: max(1, max_len)].lstrip(".")
    return out or "_"


# -- identifiers written in text (reconcile, capture, audit) ------------------------------------
# A DOI may hold parentheses, in pairs: 10.1016/0893-6080(89)90020-8.
_DOI_CHAR = r"(?:\([^\s()<>\"']*\)|[^\s()\[\]\"'<>,;])"
TEXT_ID_RE = re.compile(
    r"https?://(?:www\.)?arxiv\.org/(?:abs|pdf|html)/[A-Za-z0-9./_-]+"
    rf"|https?://(?:dx\.)?doi\.org/10\.\d{{4,9}}/{_DOI_CHAR}+"
    r"|https?://(?:www\.)?openreview\.net/(?:forum|pdf)\?id=[A-Za-z0-9_.-]+"
    r"|(?<![\w/.])arXiv:\s?(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[a-z]{2})?/\d{7})(?:v\d+)?"
    r"|(?<![\w/.])openreview:[A-Za-z0-9_.-]+"
    rf"|https?://[^\s)\]\"'<>]+?/10\.\d{{4,9}}/{_DOI_CHAR}{{3,}}"
    rf"|(?<![\w/.])10\.\d{{4,9}}/{_DOI_CHAR}{{3,}}",
    re.IGNORECASE,
)
"""Strict patterns for paper identifiers in free text: arXiv (abs, pdf, html), DOI and OpenReview
URLs, ``arXiv:`` and ``openreview:`` ids, bare DOIs, and any URL whose path contains a DOI (a
publisher page such as ``/doi/10.…`` or ``/article/10.…``)."""

_DOI_IN_PATH = re.compile(r"/(10\.\d{4,9}/[^\s?#]+)")
_RXIV_PAGE = re.compile(r"https?://(?:www\.)?(?:bio|med)rxiv\.org/", re.IGNORECASE)

TEXT_ID_NAMESPACES = (Namespace.ARXIV, Namespace.DOI, Namespace.OPENREVIEW)


def paper_identifier(text: str) -> PaperIdentifier | None:
    """The paper identifier a ``TEXT_ID_RE`` match names, or None. Markdown emphasis around it is
    ignored; a publisher URL names the DOI in its path."""
    s = text.strip().lstrip("*_")
    # an OpenReview id may end in "_"; elsewhere a final one is emphasis
    s = s.rstrip(".,;*" if "openreview" in s.lower() else ".,;*_")
    try:
        ident: PaperIdentifier | None = parse_identifier(s)
    except (InvalidIdentifier, ValueError):
        ident = None
    if ident is not None and ident.namespace in TEXT_ID_NAMESPACES:
        return ident
    if s.lower().startswith(("http://", "https://")) and (m := _DOI_IN_PATH.search(s)):
        doi = re.sub(r"\.pdf$", "", m.group(1), flags=re.IGNORECASE)
        if _RXIV_PAGE.match(s):  # the page names its edition: 10.1101/2020.01.01.123456v1.full
            doi = re.sub(r"v\d+(?:\.full(?:-text)?)?$", "", doi, flags=re.IGNORECASE)
        try:
            ident = parse_identifier(doi)
        except (InvalidIdentifier, ValueError):
            return None
        return ident if ident.namespace is Namespace.DOI else None
    return None
