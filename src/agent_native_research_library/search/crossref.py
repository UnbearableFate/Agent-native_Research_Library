"""Crossref REST API: DOI resolution and bibliographic validation (not semantic search)."""

from __future__ import annotations

import re
from typing import Any

import httpx

from ..identifiers import InvalidIdentifier, normalize_doi, parse_identifier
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
    convert_records,
    get_with_retry,
    shared_limiter,
)

API = "https://api.crossref.org"
CROSSREF_LIMITER = shared_limiter("crossref", 0.2)
_TAGS = re.compile(r"<[^>]+>")


_OPEN_LICENSE = re.compile(
    r"^https?://(?:creativecommons\.org/(?:licenses|publicdomain)/|opensource\.org/licenses?/)",
    re.IGNORECASE,
)


def _open_license(entries: list[dict[str, Any]] | None) -> str | None:
    """Only a recognised open licence URL counts. Crossref also lists publisher terms and
    text-mining policies under ``license``; those are not licences to redistribute."""
    for e in entries or []:
        url = str(e.get("URL") or "")
        if _OPEN_LICENSE.match(url):
            return url
    return None


def _date_parts_text(obj: dict[str, Any] | None) -> str | None:
    """Crossref ``date-parts`` ([[2020, 5, 17]], possibly partial) as ``YYYY[-MM[-DD]]``."""
    parts = ((obj or {}).get("date-parts") or [[]])[0]
    if not parts or not isinstance(parts[0], int):
        return None
    nums = [p for p in parts[:3] if isinstance(p, int)]
    return "-".join(f"{n:04d}" if i == 0 else f"{n:02d}" for i, n in enumerate(nums))


def item_to_record(it: dict[str, Any]) -> PaperRecord | None:
    try:
        doi = normalize_doi(it["DOI"])
    except (KeyError, InvalidIdentifier):
        return None
    idents = [PaperIdentifier(namespace=Namespace.DOI, value=doi)]
    try:
        d = parse_identifier(doi)
        if d.namespace is Namespace.ARXIV:
            idents.insert(0, d)
    except InvalidIdentifier:
        pass
    parts = ((it.get("issued") or {}).get("date-parts") or [[None]])[0]
    year = parts[0] if parts and isinstance(parts[0], int) else None
    title = (it.get("title") or [None])[0]
    authors = []
    for a in it.get("author") or []:
        name = " ".join(x for x in (a.get("given"), a.get("family")) if x) or a.get("name")
        if name:
            authors.append(name)
    abstract = _TAGS.sub("", it["abstract"]).strip() if it.get("abstract") else None
    dates = [
        PaperDate(kind="publication", detail=field, value=txt)
        for field in ("issued", "posted")
        if (txt := _date_parts_text(it.get(field)))
    ]
    lic = _open_license(it.get("license"))
    return PaperRecord(
        identifiers=idents,
        title=title,
        authors=authors,
        abstract=abstract,
        year=year,
        venue=(it.get("container-title") or [None])[0],
        source_url=f"https://doi.org/{doi}",
        pdf_url=None,  # Crossref gives no legal OA PDF guarantee; resolved separately
        license=lic,
        dates=dates,
        source="crossref",
        extra={"type": it.get("type")},
    )


class CrossrefProvider:
    name = "crossref"

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        contact: str | None = None,
        limiter: SharedIntervalLimiter | None = None,
        sleep: Any = None,
        timeout: float = REQUEST_TIMEOUT_S,
    ) -> None:
        ua = USER_AGENT_BASE + (f" (mailto:{contact})" if contact else "")
        self._client = client or httpx.AsyncClient(timeout=timeout, headers={"User-Agent": ua})
        self._limiter = limiter or CROSSREF_LIMITER
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        kw: dict[str, Any] = {"sleep": self._sleep} if self._sleep else {}
        r = await get_with_retry(
            self._client, API + path, provider=self.name, params=params, limiter=self._limiter, **kw
        )
        return r.json()["message"]

    async def search(
        self, query: str, filters: SearchFilters, limit: int, cursor: str | None
    ) -> SearchPage:
        params: dict[str, Any] = {
            "query.bibliographic": query,
            "rows": min(limit, 100),
            "offset": int(cursor) if cursor else 0,
        }
        flt = []
        if filters.year_from:
            flt.append(f"from-pub-date:{filters.year_from}")
        if filters.year_to:
            flt.append(f"until-pub-date:{filters.year_to}")
        if flt:
            params["filter"] = ",".join(flt)
        unsupported = ["relevance is bibliographic matching, not semantic search"]
        msg = await self._get("/works", params)
        items = msg.get("items", [])
        recs, skipped = convert_records(items, item_to_record)
        # advance by what the provider *returned* (consumed), not by what converted: a skipped
        # record must neither be served again on the next page nor end pagination early
        off = params["offset"] + len(items)
        return SearchPage(
            provider=self.name,
            query=query,
            records=recs,
            total=msg.get("total-results"),
            skipped_records=skipped,
            next_cursor=str(off) if items and off < (msg.get("total-results") or 0) else None,
            unsupported_filters=unsupported,
        )

    async def resolve(self, identifier: PaperIdentifier) -> PaperRecord:
        if identifier.namespace is Namespace.ARXIV:
            doi = f"10.48550/arxiv.{identifier.value}"
        elif identifier.namespace is Namespace.DOI:
            doi = identifier.value
        else:
            raise ProviderError(self.name, "unsupported_identifier", identifier.namespace.value)
        try:
            msg = await self._get(f"/works/{doi}")
        except ProviderError as e:
            if e.status == 404:
                raise ProviderError(self.name, "not_found", doi, status=404) from e
            raise
        rec = item_to_record(msg)
        if rec is None:
            raise ProviderError(self.name, "bad_response", "unparseable Crossref item")
        return rec
