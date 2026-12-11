"""Semantic Scholar Graph API provider. https://www.semanticscholar.org/product/api

Unauthenticated access shares a small pool and frequently returns 429; set ``S2_API_KEY``
(env) for a dedicated limit. A throttled call is reported as a failed source.
"""

from __future__ import annotations

import contextlib
import os
from typing import Any

import httpx

from ..identifiers import InvalidIdentifier, normalize_arxiv, normalize_doi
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

API = "https://api.semanticscholar.org/graph/v1"
FIELDS = "paperId,externalIds,title,abstract,year,venue,authors,openAccessPdf,publicationTypes,publicationDate,citationCount"
# 1 request/s per API key, cumulative across endpoints; 1.1 s is the margin. Shared by every
# library process of this user (ADR 0011 D10).
S2_LIMITER = shared_limiter("semantic_scholar", 1.1)


def paper_to_record(p: dict[str, Any]) -> PaperRecord | None:
    pid = (p.get("paperId") or "").lower()
    if len(pid) != 40:
        return None
    idents = [PaperIdentifier(namespace=Namespace.S2, value=pid)]
    ext = p.get("externalIds") or {}
    if ext.get("ArXiv"):
        try:
            base, _ = normalize_arxiv(ext["ArXiv"])
            idents.append(PaperIdentifier(namespace=Namespace.ARXIV, value=base))
        except InvalidIdentifier:
            pass
    if ext.get("DOI"):
        with contextlib.suppress(InvalidIdentifier):
            idents.append(PaperIdentifier(namespace=Namespace.DOI, value=normalize_doi(ext["DOI"])))
    oa = (p.get("openAccessPdf") or {}).get("url")
    return PaperRecord(
        identifiers=idents,
        title=p.get("title"),
        authors=[a["name"] for a in p.get("authors") or [] if a.get("name")],
        abstract=p.get("abstract"),
        year=p.get("year"),
        venue=p.get("venue") or None,
        published=p.get("publicationDate"),
        dates=(
            [PaperDate(kind="publication", value=p["publicationDate"])]
            if p.get("publicationDate")
            else []
        ),
        source_url=f"https://www.semanticscholar.org/paper/{pid}",
        pdf_url=oa,
        license=(p.get("openAccessPdf") or {}).get("license"),
        source="semantic_scholar",
        extra={
            "citation_count": p.get("citationCount"),
            "publication_types": p.get("publicationTypes"),
        },
    )


class SemanticScholarProvider:
    name = "semantic_scholar"

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        limiter: SharedIntervalLimiter | None = None,
        sleep: Any = None,
        timeout: float = REQUEST_TIMEOUT_S,
    ) -> None:
        headers = {"User-Agent": USER_AGENT_BASE}
        if key := os.environ.get("S2_API_KEY"):
            headers["x-api-key"] = key
        self._client = client or httpx.AsyncClient(timeout=timeout, headers=headers)
        self._limiter = limiter or S2_LIMITER
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        kw: dict[str, Any] = {"sleep": self._sleep} if self._sleep else {}
        r = await get_with_retry(
            self._client,
            API + path,
            provider=self.name,
            params=params,
            limiter=self._limiter,
            attempts=3,
            base_delay_s=2.0,
            **kw,
        )
        return r.json()

    async def search(
        self, query: str, filters: SearchFilters, limit: int, cursor: str | None
    ) -> SearchPage:
        params: dict[str, Any] = {
            "query": query,
            "fields": FIELDS,
            "limit": min(limit, 100),
            "offset": int(cursor) if cursor else 0,
        }
        unsupported: list[str] = []
        if filters.year_from or filters.year_to:
            params["year"] = f"{filters.year_from or ''}-{filters.year_to or ''}"
        if filters.publication_status != "any":
            unsupported.append(f"publication_status={filters.publication_status} (approximate)")
        body = await self._get("/paper/search", params)
        recs, skipped = convert_records(body.get("data", []), paper_to_record)
        nxt = str(body["next"]) if body.get("next") is not None else None
        return SearchPage(
            provider=self.name,
            query=query,
            records=recs,
            next_cursor=nxt,
            total=body.get("total"),
            unsupported_filters=unsupported,
            skipped_records=skipped,
        )

    @staticmethod
    def _ref(identifier: PaperIdentifier) -> str:
        return {
            Namespace.S2: identifier.value,
            Namespace.ARXIV: f"ARXIV:{identifier.value}",
            Namespace.DOI: f"DOI:{identifier.value}",
        }.get(identifier.namespace, "")

    async def resolve(self, identifier: PaperIdentifier) -> PaperRecord:
        ref = self._ref(identifier)
        if not ref:
            raise ProviderError(self.name, "unsupported_identifier", identifier.namespace.value)
        try:
            body = await self._get(f"/paper/{ref}", {"fields": FIELDS})
        except ProviderError as e:
            if e.status == 404:
                raise ProviderError(self.name, "not_found", str(identifier), status=404) from e
            raise
        rec = paper_to_record(body)
        if rec is None:
            raise ProviderError(self.name, "bad_response", "no paper in response")
        return rec

    async def related(self, identifier: PaperIdentifier, relation: str, limit: int) -> SearchPage:
        if relation not in ("references", "citations"):
            raise ProviderError(self.name, "invalid_relation", relation)
        ref = self._ref(identifier)
        if not ref:
            raise ProviderError(self.name, "unsupported_identifier", identifier.namespace.value)
        key = "citedPaper" if relation == "references" else "citingPaper"
        body = await self._get(
            f"/paper/{ref}/{relation}",
            {"fields": ",".join(f"{key}.{f}" for f in FIELDS.split(",")), "limit": min(limit, 50)},
        )
        recs, skipped = convert_records(
            [item.get(key) or {} for item in body.get("data", [])], paper_to_record
        )
        return SearchPage(
            provider=self.name, query=f"{relation}:{ref}", records=recs, skipped_records=skipped
        )
