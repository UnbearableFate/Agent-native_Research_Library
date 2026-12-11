"""arXiv API provider (Atom). https://info.arxiv.org/help/api/index.html

Terms of use observed: one request at a time, >= 3 s between requests, identifying
User-Agent, bounded retries. Only the public query (or public arXiv ids) leaves the host.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable
from datetime import date

import httpx
from defusedxml import ElementTree as ET

from ..identifiers import InvalidIdentifier, normalize_arxiv
from ..schemas import (
    Namespace,
    PaperDate,
    PaperIdentifier,
    PaperRecord,
    SearchFilters,
    SearchPage,
)
from .base import (
    REQUEST_TIMEOUT_S,
    USER_AGENT_BASE,
    ProviderError,
    SharedIntervalLimiter,
    get_with_retry,
    shared_limiter,
)

API_URL = "https://export.arxiv.org/api/query"
# OAI-PMH ``arXivRaw`` lists every version with its date (the Atom API only knows the latest).
# export.arxiv.org/oai2 redirects here; the final host is called directly.
OAI_URL = "https://oaipmh.arxiv.org/oai"
_OAI = {"o": "http://www.openarchives.org/OAI/2.0/", "r": "http://arxiv.org/OAI/arXivRaw/"}
# arXiv asks for >= 3 s between requests; shared by every provider instance in the process.
ARXIV_LIMITER = shared_limiter("arxiv", 3.0)
DEFAULT_SLEEP: Callable[[float], Awaitable[None]] = asyncio.sleep  # tests replace this
NS = {
    "a": "http://www.w3.org/2005/Atom",
    "x": "http://arxiv.org/schemas/atom",
    "o": "http://a9.com/-/spec/opensearch/1.1/",
}
_WS = re.compile(r"\s+")
_ABS = re.compile(r"/abs/(?P<id>.+?)(?P<v>v\d+)?$")


def _entry_dates(
    published: str | None, updated: str | None, version: str | None
) -> list[PaperDate]:
    """``published`` is the date of version 1; ``updated`` the date of the version the entry is."""
    out: list[PaperDate] = []
    if published:
        out.append(PaperDate(kind="preprint_v1", value=published))
    if updated and version:
        out.append(PaperDate(kind="arxiv_version", value=updated, detail=version))
    return out


def _clean(s: str | None) -> str | None:
    if s is None:
        return None
    s = _WS.sub(" ", s).strip()
    return s or None


class ArxivProvider:
    name = "arxiv"

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        contact: str | None = None,
        limiter: SharedIntervalLimiter | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        timeout: float = REQUEST_TIMEOUT_S,
    ) -> None:
        ua = USER_AGENT_BASE + (f" (mailto:{contact})" if contact else "")
        self._client = client or httpx.AsyncClient(timeout=timeout, headers={"User-Agent": ua})
        self._limiter = limiter or ARXIV_LIMITER
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    # -- query construction ----------------------------------------------------
    @staticmethod
    def build_query(query: str, filters: SearchFilters) -> tuple[str, list[str]]:
        unsupported: list[str] = []
        q = query.strip()
        if not re.search(r"\b(all|ti|abs|au|cat|id):", q):
            q = f"all:{q}" if " " not in q else "all:(" + q + ")"
        if filters.year_from or filters.year_to:
            lo = date(filters.year_from or 1991, 1, 1).strftime("%Y%m%d") + "0000"
            hi = date(filters.year_to or date.today().year, 12, 31).strftime("%Y%m%d") + "2359"
            q = f"({q}) AND submittedDate:[{lo} TO {hi}]"
        if filters.publication_status == "published":
            unsupported.append("publication_status=published (arXiv API has no such filter)")
        return q, unsupported

    # -- provider interface ------------------------------------------------------
    async def search(
        self, query: str, filters: SearchFilters, limit: int, cursor: str | None
    ) -> SearchPage:
        q, unsupported = self.build_query(query, filters)
        start = int(cursor) if cursor else 0
        params = {
            "search_query": q,
            "start": start,
            "max_results": min(limit, 100),
            "sortBy": "relevance",
            "sortOrder": "descending",
        }
        feed = await self._fetch(params)
        records, total = self._parse(feed)
        nxt = (
            str(start + len(records))
            if total is not None and start + len(records) < total and records
            else None
        )
        return SearchPage(
            provider=self.name,
            query=query,
            records=records,
            next_cursor=nxt,
            total=total,
            unsupported_filters=unsupported,
        )

    async def resolve(self, identifier: PaperIdentifier) -> PaperRecord:
        if identifier.namespace is not Namespace.ARXIV:
            raise ProviderError(
                self.name,
                "unsupported_identifier",
                f"arXiv cannot resolve {identifier.namespace.value}",
            )
        arxiv_id = identifier.value + (identifier.version or "")
        feed = await self._fetch({"id_list": arxiv_id, "max_results": 1})
        records, _ = self._parse(feed)
        if not records:
            raise ProviderError(self.name, "not_found", f"no arXiv record for {arxiv_id}")
        return records[0]

    async def version_dates(self, identifier: PaperIdentifier) -> list[PaperDate]:
        """Date of every version of an arXiv paper (OAI-PMH ``arXivRaw``).

        Raises ``ProviderError``; callers treat a failure as "dates unknown", never as fatal.
        """
        if identifier.namespace is not Namespace.ARXIV:
            raise ProviderError(self.name, "unsupported_identifier", "not an arXiv identifier")
        r = await get_with_retry(
            self._client,
            OAI_URL,
            provider=self.name,
            params={
                "verb": "GetRecord",
                "identifier": f"oai:arXiv.org:{identifier.value}",
                "metadataPrefix": "arXivRaw",
            },
            limiter=self._limiter,
            sleep=self._sleep or DEFAULT_SLEEP,
        )
        try:
            root = ET.fromstring(r.content)
        except ET.ParseError as e:
            raise ProviderError(self.name, "bad_response", "unparseable OAI-PMH response") from e
        err = root.find("o:error", _OAI)
        if err is not None:
            code = "not_found" if err.get("code") == "idDoesNotExist" else "bad_response"
            raise ProviderError(self.name, code, f"OAI-PMH: {err.get('code')}")
        out: list[PaperDate] = []
        for v in root.iter(f"{{{_OAI['r']}}}version"):
            label = v.get("version")
            when = _clean(v.findtext("r:date", namespaces=_OAI))
            if label and when:
                out.append(PaperDate(kind="arxiv_version", value=when, detail=label))
        return out

    # -- internals ---------------------------------------------------------------
    async def _fetch(self, params: dict) -> bytes:
        r = await get_with_retry(
            self._client,
            API_URL,
            provider=self.name,
            params=params,
            limiter=self._limiter,
            sleep=self._sleep or DEFAULT_SLEEP,
        )
        return r.content

    def _parse(self, xml: bytes) -> tuple[list[PaperRecord], int | None]:
        try:
            root = ET.fromstring(xml)
        except ET.ParseError as e:
            raise ProviderError(self.name, "bad_response", "unparseable Atom feed") from e
        total_el = root.find("o:totalResults", NS)
        total = int(total_el.text) if total_el is not None and total_el.text else None
        out: list[PaperRecord] = []
        for entry in root.findall("a:entry", NS):
            rec = self._entry(entry)
            if rec is not None:
                out.append(rec)
        return out, total

    def _entry(self, e) -> PaperRecord | None:  # type: ignore[no-untyped-def]
        raw_id = (e.findtext("a:id", default="", namespaces=NS) or "").strip()
        m = _ABS.search(raw_id)
        title = _clean(e.findtext("a:title", namespaces=NS))
        if not m or title == "Error":  # arXiv reports API errors as a feed entry titled "Error"
            return None
        try:
            base, version = normalize_arxiv(m.group("id") + (m.group("v") or ""))
        except InvalidIdentifier:
            return None
        idents = [PaperIdentifier(namespace=Namespace.ARXIV, value=base)]
        doi = _clean(e.findtext("x:doi", namespaces=NS))
        if doi:
            try:
                from ..identifiers import normalize_doi

                idents.append(PaperIdentifier(namespace=Namespace.DOI, value=normalize_doi(doi)))
            except InvalidIdentifier:
                pass
        published = _clean(e.findtext("a:published", namespaces=NS))
        pdf = None
        for ln in e.findall("a:link", NS):
            if ln.get("title") == "pdf" and ln.get("href"):
                pdf = ln.get("href")
        year = int(published[:4]) if published and published[:4].isdigit() else None
        label = version or ""
        pdf = pdf or f"https://arxiv.org/pdf/{base}{label}"
        return PaperRecord(
            identifiers=idents,
            title=title,
            authors=[
                n
                for a in e.findall("a:author", NS)
                if (n := _clean(a.findtext("a:name", namespaces=NS)))
            ],
            abstract=_clean(e.findtext("a:summary", namespaces=NS)),
            year=year,
            venue=_clean(e.findtext("x:journal_ref", namespaces=NS)),
            published=published,
            dates=_entry_dates(published, _clean(e.findtext("a:updated", namespaces=NS)), version),
            source_url=f"https://arxiv.org/abs/{base}{label}",
            pdf_url=pdf,
            license=None,
            source=self.name,
            version=version,
            extra={
                "primary_category": (
                    e.find("x:primary_category", NS).get("term")
                    if e.find("x:primary_category", NS) is not None
                    else None
                ),
                "updated": _clean(e.findtext("a:updated", namespaces=NS)),
            },
        )
