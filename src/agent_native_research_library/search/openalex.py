"""OpenAlex works provider. https://docs.openalex.org/

Optional ``OPENALEX_API_KEY`` (env) raises the free budget; without it the shared anonymous
budget applies and a 429/402 is reported as a failed source, not hidden.
"""

from __future__ import annotations

import os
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

API = "https://api.openalex.org"
SELECT = (
    "id,doi,title,publication_year,publication_date,authorships,abstract_inverted_index,"
    "primary_location,best_oa_location,open_access,type,cited_by_count,referenced_works_count"
)
OPENALEX_LIMITER = shared_limiter("openalex", 0.25)


def abstract_from_inverted(inv: dict[str, list[int]] | None) -> str | None:
    if not inv:
        return None
    words: dict[int, str] = {}
    for word, positions in inv.items():
        for p in positions:
            words[p] = word
    return " ".join(words[i] for i in sorted(words)) or None


def work_to_record(w: dict[str, Any]) -> PaperRecord | None:
    oa_id = (w.get("id") or "").rsplit("/", 1)[-1]
    if not oa_id.startswith("W"):
        return None
    idents = [PaperIdentifier(namespace=Namespace.OPENALEX, value=oa_id)]
    if w.get("doi"):
        try:
            d = parse_identifier(w["doi"])  # maps 10.48550/arXiv.* to the arXiv namespace
            idents.append(d)
            if d.namespace is Namespace.ARXIV:
                idents.append(
                    PaperIdentifier(namespace=Namespace.DOI, value=normalize_doi(w["doi"]))
                )
        except InvalidIdentifier:
            pass
    loc = w.get("best_oa_location") or w.get("primary_location") or {}
    prim = w.get("primary_location") or {}
    src = (prim.get("source") or {}).get("display_name")
    return PaperRecord(
        identifiers=idents,
        title=w.get("title"),
        authors=[
            a["author"]["display_name"]
            for a in w.get("authorships") or []
            if (a.get("author") or {}).get("display_name")
        ],
        abstract=abstract_from_inverted(w.get("abstract_inverted_index")),
        year=w.get("publication_year"),
        venue=src,
        published=w.get("publication_date"),
        dates=(
            [PaperDate(kind="publication", value=w["publication_date"])]
            if w.get("publication_date")
            else []
        ),
        source_url=prim.get("landing_page_url") or w.get("doi"),
        pdf_url=loc.get("pdf_url") if (w.get("open_access") or {}).get("is_oa") else None,
        license=loc.get("license"),
        source="openalex",
        version=None,
        extra={
            "type": w.get("type"),
            "cited_by_count": w.get("cited_by_count"),
            "oa_status": (w.get("open_access") or {}).get("oa_status"),
            "version": loc.get("version"),
        },
    )


class OpenAlexProvider:
    name = "openalex"

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        contact: str | None = None,
        limiter: SharedIntervalLimiter | None = None,
        sleep: Any = None,
        timeout: float = REQUEST_TIMEOUT_S,
    ) -> None:
        self._client = client or httpx.AsyncClient(
            timeout=timeout, headers={"User-Agent": USER_AGENT_BASE}
        )
        self._contact = contact
        self._limiter = limiter or OPENALEX_LIMITER
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    def _params(self, extra: dict[str, Any]) -> dict[str, Any]:
        p = {"select": SELECT, **extra}
        if key := os.environ.get("OPENALEX_API_KEY"):
            p["api_key"] = key
        if self._contact:  # polite pool; only if the owner configured a contact
            p["mailto"] = self._contact
        return p

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        kw: dict[str, Any] = {"sleep": self._sleep} if self._sleep else {}
        try:
            r = await get_with_retry(
                self._client,
                API + path,
                provider=self.name,
                params=self._params(params),
                limiter=self._limiter,
                **kw,
            )
        except ProviderError as e:
            if e.status == 402:
                raise ProviderError(
                    self.name,
                    "budget_exhausted",
                    "OpenAlex budget exhausted; set OPENALEX_API_KEY",
                    status=402,
                ) from e
            raise
        return r.json()

    async def search(
        self, query: str, filters: SearchFilters, limit: int, cursor: str | None
    ) -> SearchPage:
        flt: list[str] = []
        unsupported: list[str] = []
        if filters.year_from:
            flt.append(f"from_publication_date:{filters.year_from}-01-01")
        if filters.year_to:
            flt.append(f"to_publication_date:{filters.year_to}-12-31")
        if filters.publication_status == "preprint":
            flt.append("type:preprint")
        elif filters.publication_status == "published":
            flt.append("type:article|proceedings-article|book-chapter")
        # cursor is an *offset* like every other provider; OpenAlex wants page numbers
        per_page = min(limit, 100)
        offset = int(cursor) if cursor else 0
        page_no = offset // per_page + 1
        skip = offset - (page_no - 1) * per_page
        params: dict[str, Any] = {"search": query, "per-page": per_page, "page": page_no}
        if flt:
            params["filter"] = ",".join(flt)
        body = await self._get("/works", params)
        results = body.get("results", [])
        recs, skipped = convert_records(results[skip:], work_to_record)
        meta = body.get("meta") or {}
        consumed = offset + max(0, len(results) - skip)
        nxt = str(consumed) if results[skip:] and consumed < (meta.get("count") or 0) else None
        return SearchPage(
            provider=self.name,
            query=query,
            records=recs,
            next_cursor=nxt,
            total=meta.get("count"),
            unsupported_filters=unsupported,
            skipped_records=skipped,
        )

    async def resolve(self, identifier: PaperIdentifier) -> PaperRecord:
        if identifier.namespace is Namespace.OPENALEX:
            path = f"/works/{identifier.value}"
        elif identifier.namespace is Namespace.DOI:
            path = f"/works/doi:{identifier.value}"
        elif identifier.namespace is Namespace.ARXIV:
            path = f"/works/doi:10.48550/arxiv.{identifier.value}"
        else:
            raise ProviderError(self.name, "unsupported_identifier", identifier.namespace.value)
        try:
            body = await self._get(path, {})
        except ProviderError as e:
            if e.status == 404:
                raise ProviderError(self.name, "not_found", str(identifier), status=404) from e
            raise
        rec = work_to_record(body)
        if rec is None:
            raise ProviderError(self.name, "bad_response", "no work in response")
        return rec

    async def related(self, identifier: PaperIdentifier, relation: str, limit: int) -> SearchPage:
        """``references`` (works this paper cites) or ``citations`` (works citing it); depth 1."""
        if relation not in ("references", "citations"):
            raise ProviderError(self.name, "invalid_relation", relation)
        rec = await self.resolve(identifier)
        oa = next(i.value for i in rec.identifiers if i.namespace is Namespace.OPENALEX)
        flt = f"cited_by:{oa}" if relation == "references" else f"cites:{oa}"
        body = await self._get(
            "/works", {"filter": flt, "per-page": min(limit, 50), "sort": "cited_by_count:desc"}
        )
        recs, skipped = convert_records(body.get("results", []), work_to_record)
        return SearchPage(
            provider=self.name,
            query=f"{relation}:{oa}",
            records=recs,
            total=(body.get("meta") or {}).get("count"),
            skipped_records=skipped,
        )
