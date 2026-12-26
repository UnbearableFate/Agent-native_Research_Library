"""Which edition of a work the host fetches, and from where
(docs/design/doing/acquisition-resolver.md).

Every URL is built from an identifier or a recognised venue address, or comes from OpenAlex, and
is fetched only from the hosts listed here. A source that says a work is withdrawn ends the attempt
with ``Withdrawn``."""

import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

import httpx
from defusedxml import ElementTree

from ..autonomy import require
from ..errors import LibraryError
from ..identifiers import parse_identifier
from ..library import Library
from ..schemas import Namespace, PaperIdentifier
from . import facts, openreview, provider
from .facts import SourceFacts
from .ledger import access, log, transaction

# Open-access publishers whose PDF or landing page the host may ask for.
PUBLISHERS: provider.Hosts = {
    "aclanthology.org": "/",
    "proceedings.mlr.press": "/",
    "raw.githubusercontent.com": "/mlresearch/",  # where PMLR keeps its files
    "proceedings.neurips.cc": "/",
    "papers.nips.cc": "/",
    "openaccess.thecvf.com": "/",
    "ojs.aaai.org": "/",
    "www.ijcai.org": "/",
    "jmlr.org": "/",
    "www.jmlr.org": "/",
    "jair.org": "/",
    "www.jair.org": "/",
    "vldb.org": "/",
    "www.vldb.org": "/",
    "www.usenix.org": "/",
    "www.ndss-symposium.org": "/",
    "www.isca-archive.org": "/",
    "drops.dagstuhl.de": "/",
    "ceur-ws.org": "/",
    "link.springer.com": "/",
    "www.nature.com": "/",
    "elifesciences.org": "/",
    "cdn.elifesciences.org": "/",
    "peerj.com": "/",
    "www.mdpi.com": "/",
    "mdpi-res.com": "/",
    "www.frontiersin.org": "/",
    "zenodo.org": "/",
    "www.researchsquare.com": "/article/",
    "assets-eu.researchsquare.com": "/files/",
    "assets.researchsquare.com": "/files/",
}
ZENODO: provider.Hosts = {"zenodo.org": "/api/records/"}
OPENALEX: provider.Hosts = {"api.openalex.org": "/works/"}
# Words left out of a title search. arXiv indexes no English stop word, so asking for one matches
# nothing (words under three letters are dropped anyway); the last four only narrow nothing.
STOP_WORDS = frozenset(
    {"and", "are", "but", "for", "into", "not", "such", "that", "the", "their", "then"}
    | {"there", "these", "they", "this", "was", "will", "with"}
    | {"based", "from", "towards", "using"}
)
# arXiv's own words for a paper it took down; authors' withdrawals leave an empty version
REMOVED = re.compile(
    r"\b(removed|withdrawn) by arxiv\b|arxiv admin note:[^.]*\b(has been|was) (removed|withdrawn)\b",
    re.IGNORECASE,
)


# The venue addresses that name one edition, as (host, path pattern, canonical path)
VENUES = (
    (
        "aclanthology.org",
        r"/(\d{4}\.[a-z0-9]+(?:-[a-z0-9]+)*\.\d+|[A-Za-z]\d{2}-\d{4})(?:\.pdf|/)?",
        "/{}.pdf",
    ),
    *(
        (host, pattern, "{}")
        for host in ("proceedings.neurips.cc", "papers.nips.cc")
        for pattern in (
            r"(/paper(?:_files/paper)?/\d{4}/hash/[0-9a-f]{32}-Abstract(?:-\w+)?\.html)",
            r"(/paper(?:_files/paper)?/\d{4}/file/[0-9a-f]{32}-Paper(?:-\w+)?\.pdf)",
        )
    ),
    ("papers.nips.cc", r"(/paper/\d+-[\w\-]+?)(?:\.pdf)?", "{}.pdf"),
    ("proceedings.mlr.press", r"(/v\d+/([\w\-]+)(?:\.html|/\2\.pdf))", "{}"),
    ("openaccess.thecvf.com", r"(/content(?:[_/]\w+)*/html/[\w.\-]+\.html)", "{}"),
    ("openaccess.thecvf.com", r"(/content(?:[_/]\w+)*/papers/[\w.\-]+\.pdf)", "{}"),
)


class Ineligible(LibraryError):
    """A source disproved this request (not merely a missing file or failed lookup)."""


class Withdrawn(LibraryError):
    """A source says the work is withdrawn or retracted: the paper itself, or (``paper`` False)
    only this submission of it."""

    def __init__(self, reason: str, *, paper: bool = True) -> None:
        super().__init__("withdrawn", reason)
        self.paper = paper


def venue_url(url: str) -> str | None:
    """A paper's page or file on a venue that names editions by address, rebuilt from its parts;
    None for any other address."""
    try:
        u = httpx.URL(url)
    except httpx.InvalidURL:
        return None
    if u.scheme not in ("http", "https") or u.userinfo or u.port not in (None, 80, 443):
        return None
    path = u.raw_path.split(b"?")[0].decode("ascii")
    for host, pattern, canonical in VENUES:
        if u.host == host and (m := re.fullmatch(pattern, path)):
            name = m[1]
            if host == "aclanthology.org" and "-" in name[:4]:  # the old letter-year form
                name = name[0].upper() + name[1:]
            return f"https://{host}{canonical.format(name)}"
    return None


def source_of(ident: PaperIdentifier) -> str | None:
    """The delivery source (``research.providers``) that fetches this identifier, if any does."""
    ns = ident.namespace
    if ns == Namespace.ARXIV:
        return "arxiv"
    if ns in (Namespace.DOI, Namespace.OPENALEX):
        return "doi"
    if ns == Namespace.OPENREVIEW:
        return None if ident.version else "openreview"  # a pinned revision has no route
    if ns == Namespace.URL and venue_url(ident.value):
        return "doi"
    return None


def landing(ident: PaperIdentifier) -> str | None:
    """The page a person opens for this identifier."""
    value = ident.value
    return {
        Namespace.ARXIV: f"https://arxiv.org/abs/{value}{ident.version or ''}",
        Namespace.DOI: "https://doi.org/" + quote(value, safe="/"),
        Namespace.OPENREVIEW: f"https://openreview.net/forum?id={value}",
        Namespace.OPENALEX: f"https://openalex.org/{value}",
        Namespace.S2: f"https://www.semanticscholar.org/paper/{value}",
        Namespace.URL: value,
    }.get(ident.namespace)


def publisher_url(url: str | None, *, query: bool = False) -> str | None:
    """``url`` as a plain HTTPS address on a listed publisher; None for any other."""
    try:
        u = httpx.URL(url or "")
        require(u.scheme in ("http", "https"), "no_route")
        clean = u.copy_with(scheme="https", port=None, userinfo=b"", fragment=None)
        if not query:
            clean = clean.copy_with(query=None)
    except (httpx.InvalidURL, LibraryError):
        return None
    return str(clean) if provider.allowed(str(clean), PUBLISHERS) else None


class Requests:
    """The requests made for one work, within the task's authority. The first one of an attempt
    yields to the provider's pacing; follow-ups wait their turn."""

    def __init__(
        self,
        lib: Library,
        run: str,
        key: str,
        transport: httpx.BaseTransport | None,
        guard: Callable[[sqlite3.Connection], None],
    ) -> None:
        self.lib, self.run, self.key, self.transport = lib, run, key, transport
        self.guard = guard  # the work's own check, made as each request is sent
        self.started = False

    @contextmanager
    def get(
        self,
        url: str,
        *,
        source: str,
        pace: str | None = None,
        hosts: provider.Hosts,
        headers: dict[str, str] | None = None,
        follow: bool = True,
        mode: str = "transfer",
    ) -> Iterator[httpx.Response]:
        with provider.request(
            self.lib,
            self.run,
            mode,
            url,
            self.transport,
            source=source,
            provider=pace,
            hosts=hosts,
            headers=headers,
            follow=follow,
            wait=self.started,
            work_key=self.key,
            guard=self.guard,
        ) as response:
            self.started = True
            yield response

    def may_explore(self) -> bool:
        """Whether the task still looks for new material: running and within its budget."""
        with transaction(self.lib) as c:
            try:
                access(self.lib, c, self.run, "explore")
            except LibraryError as exc:
                if exc.code not in ("budget_reached", "not_running"):
                    raise
                return False
        return True

    def note(self, kind: str, **facts: Any) -> None:
        """Record a fact about this work's requests."""
        with transaction(self.lib) as c:
            log(c, self.run, kind, key=self.key, **facts)

    def noted(self, kind: str) -> bool:
        with transaction(self.lib) as c:
            return bool(
                c.execute(
                    "SELECT 1 FROM events WHERE run=? AND kind=? "
                    "AND json_extract(payload,'$.key')=?",
                    (self.run, kind, self.key),
                ).fetchone()
            )

    def read(self, url: str, *, limit: int, **kw: Any) -> bytes:
        with self.get(url, **kw) as response:
            provider.check(response)
            data = bytearray()
            for block in response.iter_bytes(65536):
                data.extend(block)
                require(len(data) <= limit, "too_large")
        return bytes(data)

    def save(
        self,
        url: str,
        target: Path,
        *,
        check: Callable[[httpx.Response], None] = provider.check,
        **kw: Any,
    ) -> None:
        """Download a file into ``target``; its bytes are checked afterwards."""
        limit = self.lib.cfg.library.max_pdf_bytes
        with self.get(url, **kw) as response:
            check(response)
            kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
            require(kind != "text/html", "not_pdf")
            size = response.headers.get("content-length", "")
            if size:
                require(size.isdigit() and len(size) < 20 and int(size) > 0, "unknown_extent")
                require(int(size) <= limit, "too_large")
            with target.open("xb") as out:
                for block in response.iter_bytes(65536):
                    require(out.tell() + len(block) <= limit, "too_large")
                    out.write(block)
                require(out.tell() > 0 and (not size or out.tell() == int(size)), "incomplete")


@dataclass(frozen=True)
class Plan:
    """The edition to fetch and the addresses to try, best first."""

    edition: str
    attempts: list[Callable[[Path], None]]
    date: str | None = None  # the day of that version, when the source dates it
    facts: SourceFacts | None = None
    unavailable: str = "not_open"  # why an otherwise valid record has no legal attempts


def plan(requests: Requests, ident: PaperIdentifier, cutoff: str) -> Plan:
    source = source_of(ident)
    if source == "arxiv":
        return _arxiv(requests, ident, cutoff)
    if source == "openreview":
        return _openreview(requests, ident)
    require(source == "doi", "no_route")
    if ident.namespace == Namespace.URL:
        return Plan(str(ident), [_publisher(requests, str(venue_url(ident.value)))])
    return _doi(requests, ident)


# -- arXiv ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class History:
    versions: tuple[tuple[str, str, int], ...]  # (label, day submitted, size in kB), oldest first
    note: str  # the comment on the latest version
    facts: SourceFacts

    def withdrawal(self) -> str | None:
        note = self.note[:300]
        if self.versions[-1][2] == 0:
            return "arXiv: the latest version is withdrawn" + (f" ({note})" if note else "")
        return f"arXiv: {note}" if REMOVED.search(self.note) else None

    def choose(self, wanted: str | None, cutoff: str) -> str:
        """The asked-for version, else the newest one submitted by the cutoff."""
        if wanted:
            found = [size for label, _, size in self.versions if label == wanted]
            if not found:
                raise Ineligible("not_found", "No such version in the submission history")
            if not found[0]:
                raise Ineligible("version_withdrawn", "Version was withdrawn")
            require(self.day(wanted) <= cutoff, "outside_cutoff")
            return wanted
        usable = [label for label, day, size in self.versions if size and day <= cutoff]
        require(usable, "outside_cutoff")
        return usable[-1]

    def day(self, label: str) -> str:
        return next(day for found, day, _ in self.versions if found == label)


def history_url(base: str) -> str:
    query = dict(verb="GetRecord", identifier=f"oai:arXiv.org:{base}", metadataPrefix="arXivRaw")
    return str(httpx.URL("https://oaipmh.arxiv.org/oai", params=query))


def history(requests: Requests, base: str) -> History:
    data = requests.read(
        history_url(base),
        limit=1024**2,
        source="arxiv",
        pace="arxiv",
        hosts=provider.ARXIV_HOSTS,
        follow=False,
    )
    record = parse_history(data)
    require(record.facts.edition == f"arxiv:{base}{record.versions[-1][0]}", "metadata_conflict")
    return record


def _arxiv_authors(raw: str) -> list[str]:
    # Raw OAI names are free text, often followed by numbered affiliations.
    # Remove balanced annotations before splitting, never split commas in an affiliation.
    names = []
    depth = 0
    for char in raw:
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth < 0:
                return []
        elif depth == 0:
            names.append(char)
    line = "".join(names).strip()
    if depth or re.search(r"\bet al\b", line, re.I):
        return []
    return facts.authors(re.split(r"\s*[,;]\s*(?:and\s+)?|\s+and\s+", line))


def parse_history(data: bytes) -> History:
    try:
        root = ElementTree.fromstring(data)
        if (error := root.find("{*}error")) is not None:
            if error.get("code") == "idDoesNotExist":
                raise Ineligible("not_found", "Identifier is absent from arXiv")
            raise ValueError(error.get("code"))
        raw = root.find(".//{*}arXivRaw")
        if raw is None:
            raise ValueError("no record")
        versions: list[tuple[str, str, int]] = []
        for v in raw.findall("{*}version"):
            submitted = parsedate_to_datetime(str(v.findtext("{*}date"))).astimezone(UTC)
            size = int(str(v.findtext("{*}size")).strip().removesuffix("kb"))
            label = str(v.get("version"))
            require(label == f"v{len(versions) + 1}" and size >= 0, "invalid_page")
            versions.append((label, submitted.date().isoformat(), size))
        require(versions, "invalid_page")
        base = parse_identifier("arxiv:" + (raw.findtext("{*}id") or "").strip()).value
        observed = SourceFacts(
            source=history_url(base),
            edition=f"arxiv:{base}{versions[-1][0]}",
            title=facts.text(raw.findtext("{*}title"), 1000),
            authors=_arxiv_authors(raw.findtext("{*}authors") or ""),
            abstract=facts.text(raw.findtext("{*}abstract"), 32000),
            published=versions[0][1],
            date_kind="preprint_v1",
        )
        return History(
            tuple(versions), " ".join((raw.findtext("{*}comments") or "").split()), observed
        )
    except (ValueError, TypeError, ElementTree.ParseError) as exc:
        raise LibraryError("invalid_page", "Malformed arXiv record") from exc


def _arxiv(requests: Requests, ident: PaperIdentifier, cutoff: str) -> Plan:
    record = history(requests, ident.value)
    if reason := record.withdrawal():
        raise Withdrawn(reason)
    label = record.choose(ident.version, cutoff)
    url = f"https://arxiv.org/pdf/{ident.value}{label}"

    def pdf(target: Path) -> None:
        requests.save(
            url,
            target,
            source="arxiv",
            pace="arxiv",
            hosts=provider.ARXIV_HOSTS,
            follow=False,
        )

    return Plan(f"arxiv:{ident.value}{label}", [pdf], record.day(label), record.facts)


# -- DOI and publisher pages ----------------------------------------------------------------


def openalex(
    requests: Requests, ident: PaperIdentifier, *, mode: str = "transfer"
) -> dict[str, Any] | None:
    """OpenAlex's record of a DOI or OpenAlex work (a free lookup); None when it has none."""
    name = (
        "doi:" + quote(ident.value, safe="/():;,.-_") if ident.namespace == "doi" else ident.value
    )
    fields = (
        "id,doi,is_retracted,locations,title,authorships,publication_date,publication_year,"
        "abstract_inverted_index"
    )
    url = f"https://api.openalex.org/works/{name}?select={fields}"
    try:
        data = requests.read(
            url, limit=4 * 1024**2, source="doi", pace="openalex", hosts=OPENALEX, mode=mode
        )
    except LibraryError as exc:
        if exc.code == "challenge":
            requests.note("openalex_challenged")  # not asked again for this work
        if exc.code != "not_found":
            raise
        return None
    try:
        record = dict(json.loads(data))
    except (ValueError, TypeError) as exc:
        raise LibraryError("invalid_page", "Malformed OpenAlex record") from exc
    key = "doi" if ident.namespace == Namespace.DOI else "id"
    try:
        observed = parse_identifier(record.get(key) or "")
    except ValueError as exc:
        raise LibraryError("metadata_conflict", "Unidentified OpenAlex result") from exc
    require(observed == ident, "metadata_conflict")
    if record.get("is_retracted") is True:
        raise Withdrawn("OpenAlex marks the work as retracted")
    require(record.get("is_retracted") is False, "invalid_page")
    return record


def _abstract(index: Any) -> str | None:
    """Decode the public inverted index only when the complete sequence is present."""
    if not isinstance(index, dict) or not index:
        return None
    words: dict[int, str] = {}
    for word, positions in index.items():
        if not isinstance(positions, list) or not facts.text(word, 32000):
            return None
        for pos in positions:
            if type(pos) is not int or not 0 <= pos < 32000 or pos in words:
                return None
            words[pos] = word
    if not words or max(words) != len(words) - 1 or sum(map(len, words.values())) > 32000:
        return None
    return facts.text(" ".join(words[i] for i in range(len(words))), 32000)


def openalex_facts(record: dict[str, Any], ident: PaperIdentifier) -> SourceFacts:
    authorships = record.get("authorships")
    names: list[Any] = []
    if isinstance(authorships, list) and not record.get("is_authors_truncated"):
        for entry in authorships:
            if not isinstance(entry, dict) or not isinstance(entry.get("author"), dict):
                names.clear()
                break
            names.append(entry["author"].get("display_name") or entry.get("raw_author_name"))
    date = record.get("publication_date")
    published = facts.day(date) if isinstance(date, str) else None
    year = str(record.get("publication_year"))
    if not published and re.fullmatch(r"\d{4}", year):
        published = facts.day(year)
    return SourceFacts(
        source="https://api.openalex.org/works/"
        + quote(str(ident).removeprefix("openalex:"), safe="/:"),
        edition=str(ident),
        title=facts.text(record.get("title"), 1000),
        authors=facts.authors(names),
        abstract=_abstract(record.get("abstract_inverted_index")),
        published=published,
    )


def venue_urls(doi: str) -> list[str]:
    """PDF addresses a venue's own DOI scheme names."""
    if m := re.fullmatch(r"10\.18653/(?:v1/)?([\w.\-]+)", doi):
        anthology = m[1]
        if re.fullmatch(r"[a-z]\d{2}-\d{4}", anthology):  # the old letter-year form
            anthology = anthology[0].upper() + anthology[1:]
        return [f"https://aclanthology.org/{anthology}.pdf"]
    if m := re.fullmatch(r"10\.21203/rs\.3\.(rs-\d+)/(v\d+)", doi):
        return [f"https://www.researchsquare.com/article/{m[1]}/{m[2]}.pdf"]
    return []


def _doi(requests: Requests, ident: PaperIdentifier) -> Plan:
    record = openalex(requests, ident) or {}
    direct: list[str] = []
    pages: list[str] = []
    attempts: list[Callable[[Path], None]] = []
    if ident.namespace == Namespace.DOI:
        direct += venue_urls(ident.value)
        if m := re.fullmatch(r"10\.5281/zenodo\.(\d+)", ident.value):
            attempts.append(_zenodo(requests, m[1]))
    for where in record.get("locations") or []:
        if where.get("version") != "publishedVersion":
            continue
        if url := publisher_url(where.get("pdf_url"), query=True):
            direct.append(url)
        elif url := publisher_url(where.get("landing_page_url"), query=True):
            pages.append(url)
    attempts += [_pdf(requests, url) for url in dict.fromkeys(direct)]
    attempts += [_publisher(requests, url) for url in dict.fromkeys(pages)]
    return Plan(str(ident), attempts[:3], facts=openalex_facts(record, ident) if record else None)


def _pdf(requests: Requests, url: str) -> Callable[[Path], None]:
    return lambda target: requests.save(url, target, source="doi", hosts=PUBLISHERS)


def _zenodo(requests: Requests, record: str) -> Callable[[Path], None]:
    def pdf(target: Path) -> None:
        data = requests.read(
            f"https://zenodo.org/api/records/{record}",
            limit=4 * 1024**2,
            source="doi",
            hosts=ZENODO,
        )
        try:
            found = json.loads(data)
            open_ = found.get("metadata", {}).get("access_right") in (None, "open")
            files = [f for f in found.get("files") or [] if str(f["key"]).lower().endswith(".pdf")]
            require(open_ and files, "not_open")
            url = publisher_url(max(files, key=lambda f: f.get("size") or 0)["links"]["self"])
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise LibraryError("invalid_page", "Malformed Zenodo record") from exc
        require(url, "not_open")
        requests.save(str(url), target, source="doi", hosts=PUBLISHERS)

    return pdf


class _PdfMeta(HTMLParser):
    """The ``citation_pdf_url`` a landing page declares for indexers."""

    url: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = dict(attrs)
        if tag == "meta" and (a.get("name") or "").lower() == "citation_pdf_url":
            self.url = self.url or a.get("content")


def _publisher(requests: Requests, url: str) -> Callable[[Path], None]:
    """A publisher address: the file itself, or a landing page that declares where it is."""
    u = httpx.URL(url)
    if u.host == "aclanthology.org" and (name := u.path.strip("/").removesuffix(".pdf")):
        return _pdf(requests, f"https://aclanthology.org/{name}.pdf")
    if u.path.lower().endswith(".pdf"):
        return _pdf(requests, url)

    def pdf(target: Path) -> None:
        page = requests.read(url, limit=4 * 1024**2, source="doi", hosts=PUBLISHERS)
        meta = _PdfMeta()
        meta.feed(page.decode("utf-8", "replace"))
        found = publisher_url(urljoin(url, meta.url), query=True) if meta.url else None
        require(found, "not_open")
        requests.save(str(found), target, source="doi", hosts=PUBLISHERS)

    return pdf


# -- OpenReview ----------------------------------------------------------------------------


def _openreview(requests: Requests, ident: PaperIdentifier) -> Plan:
    current = openreview.session()
    if not current:
        raise LibraryError("login_required", "Sign in: research-library openreview login")
    requests.note("login_used", cause=f"login:{current[1]}")  # only a newer one retries
    auth = openreview.headers(current[0])
    how: dict[str, Any] = dict(
        source="openreview", pace="openreview", hosts=openreview.HOSTS, headers=auth
    )
    note = None
    for api in (openreview.API, openreview.API_V1):
        with requests.get(f"{api}/notes?id={quote(ident.value)}", **how) as response:
            note = openreview.note_of(response)
        if note:
            break
    if not note:
        raise LibraryError("not_found", "OpenReview has no such submission")
    require(note.get("id") == ident.value, "metadata_conflict")
    require(openreview.visible(note), "not_public")
    if openreview.withdrawn(note):
        # one submission, not the paper: an arXiv or published edition stands on its own
        raise Withdrawn("OpenReview: the submission is withdrawn", paper=False)
    observed = openreview_facts(note, ident)
    if not openreview.public(note):
        return Plan(str(ident), [], facts=observed, unavailable="not_public")
    if not openreview.field(note, "pdf"):
        return Plan(str(ident), [], facts=observed)
    url = f"{api}/pdf?id={quote(ident.value)}"

    def pdf(target: Path) -> None:
        requests.save(url, target, check=openreview.check_session, **how)

    return Plan(str(ident), [pdf], facts=observed)


def openreview_facts(note: dict[str, Any], ident: PaperIdentifier) -> SourceFacts:
    require(note.get("id") == ident.value, "metadata_conflict")
    require(openreview.visible(note), "not_public")
    # A public reply may contain a review rather than the submitted paper.
    require(not note.get("replyto") and note.get("forum", ident.value) == ident.value, "not_public")
    return SourceFacts(
        source=f"https://openreview.net/forum?id={ident.value}",
        edition=str(ident),
        title=facts.text(openreview.field(note, "title"), 1000),
        authors=facts.authors(openreview.field(note, "authors")),
        abstract=facts.text(openreview.field(note, "abstract"), 32000),
        published=facts.day(openreview.field(note, "pdate")),
    )


# -- preprints and titles -------------------------------------------------------------------


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"\w+", text.casefold()) if len(w) > 1}


def _plain(title: str) -> str:
    return re.sub(r"\W+", "", unicodedata.normalize("NFKC", title).casefold())


def _arxiv_id(url: str | None) -> str | None:
    try:
        ident = parse_identifier(url or "")
    except ValueError:
        return None
    return ident.value if ident.namespace == Namespace.ARXIV else None


def preprint(
    requests: Requests, ident: PaperIdentifier, title: str, author: str, providers: list[str]
) -> tuple[str | None, str | None]:
    """The arXiv identifier (without version) of a preprint of this work, if one is found: by the
    library's own aliases, then OpenAlex's locations, then an arXiv search for the same title. The
    second value says why the title search was not made."""
    reg = requests.lib.registry
    if pid := reg.resolve_paper(ident.namespace.value, ident.value):
        paper = reg.get_paper(pid) or {}
        if known := paper.get("identifiers", {}).get("arxiv"):
            return str(known[0]), None
    if (
        ident.namespace in (Namespace.DOI, Namespace.OPENALEX)
        and "doi" in providers
        and not requests.noted("openalex_challenged")
    ):
        try:
            record = openalex(requests, ident, mode="explore") or {}
        except LibraryError as exc:
            if exc.code != "challenge":
                raise
            record = {}  # the title search is a route of its own
        observed = facts.text(record.get("title"), 1000)
        require(not observed or not title or _plain(observed) == _plain(title), "metadata_conflict")
        for where in record.get("locations") or []:
            for url in (where.get("landing_page_url"), where.get("pdf_url")):
                if url and "arxiv.org/" in url and (base := _arxiv_id(url)):
                    return base, None
    if not requests.may_explore():
        return None, "exploration_ended"
    return _search(requests, title, author), None


def _search(requests: Requests, title: str, author: str) -> str | None:
    words = [
        w for w in re.findall(r"[A-Za-z0-9]+", title) if len(w) > 2 and w.lower() not in STOP_WORDS
    ][:8]
    if len(words) < 2:
        return None
    query = dict(search_query=" AND ".join(f"ti:{w}" for w in words), max_results=10)
    data = requests.read(
        str(httpx.URL("https://export.arxiv.org/api/query", params=query)),
        limit=8 * 1024**2,
        source="arxiv",
        pace="arxiv",
        hosts=provider.ARXIV_HOSTS,
        follow=False,
        mode="explore",
    )
    try:
        feed = ElementTree.fromstring(data)
    except ElementTree.ParseError as exc:
        raise LibraryError("invalid_page", "Malformed metadata page") from exc
    for entry in feed.findall("{*}entry"):
        if _plain(entry.findtext("{*}title") or "") != _plain(title):
            continue
        names = " ".join(e.text or "" for e in entry.findall("{*}author/{*}name"))
        if author and not _words(author) & _words(names):
            continue
        if base := _arxiv_id(entry.findtext("{*}id")):
            return base
    return None


def title_on(pages: list[str], title: str) -> bool | None:
    """Whether the words of the title are on these first pages; None without a text layer."""
    text = unicodedata.normalize("NFKC", "\n".join(pages)).casefold()
    if not text.strip():
        return None
    text = re.sub(r"-[ \t]*\n\s*", "", text)
    body, joined = set(re.findall(r"\w+", text)), "".join(re.findall(r"\w+", text))
    plain = unicodedata.normalize("NFKC", re.sub(r"\\[A-Za-z]+", " ", title)).casefold()
    words = re.findall(r"\w+", plain)
    if not words:
        return None
    found = sum(w in body or (len(w) >= 5 and w in joined) for w in words)
    return found >= 0.8 * len(words)
