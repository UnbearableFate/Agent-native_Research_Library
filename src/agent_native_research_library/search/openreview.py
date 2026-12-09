"""OpenReview API v2 provider (public notes only). https://docs.openreview.net/"""

from __future__ import annotations

from typing import Any

import httpx

from ..schemas import Namespace, PaperIdentifier, PaperRecord, SearchFilters, SearchPage
from .base import USER_AGENT_BASE, MinIntervalLimiter, ProviderError, get_with_retry

API = "https://api2.openreview.net"
OPENREVIEW_LIMITER = MinIntervalLimiter(0.3)


def _val(content: dict[str, Any], key: str) -> Any:
    v = content.get(key)
    return v.get("value") if isinstance(v, dict) else v


def note_to_record(n: dict[str, Any]) -> PaperRecord | None:
    forum = n.get("forum") or n.get("id")
    c = n.get("content") or {}
    title = _val(c, "title")
    if not forum or not title or n.get("id") != forum:  # submissions only, not reviews/comments
        return None
    pdf = _val(c, "pdf")
    published = n.get("pdate") or n.get("cdate")
    year = None
    if isinstance(published, int):
        from datetime import UTC, datetime

        year = datetime.fromtimestamp(published / 1000, UTC).year
    return PaperRecord(
        identifiers=[PaperIdentifier(namespace=Namespace.OPENREVIEW, value=forum)],
        title=title,
        authors=list(_val(c, "authors") or []),
        abstract=_val(c, "abstract"),
        year=year,
        venue=_val(c, "venue"),
        source_url=f"https://openreview.net/forum?id={forum}",
        pdf_url=f"https://openreview.net/pdf?id={forum}" if pdf else None,
        license=None,
        source="openreview",
        extra={"venueid": _val(c, "venueid")},
    )


class OpenReviewProvider:
    name = "openreview"

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        limiter: MinIntervalLimiter | None = None,
        sleep: Any = None,
    ) -> None:
        self._client = client or httpx.AsyncClient(
            timeout=20, headers={"User-Agent": USER_AGENT_BASE}
        )
        self._limiter = limiter or OPENREVIEW_LIMITER
        self._sleep = sleep

    async def aclose(self) -> None:
        await self._client.aclose()

    async def search(
        self, query: str, filters: SearchFilters, limit: int, cursor: str | None
    ) -> SearchPage:
        offset = int(cursor) if cursor else 0
        params = {
            "term": query,
            "type": "terms",
            "content": "all",
            "source": "forum",
            "limit": min(limit, 100),
            "offset": offset,
        }
        kw: dict[str, Any] = {"sleep": self._sleep} if self._sleep else {}
        r = await get_with_retry(
            self._client,
            API + "/notes/search",
            provider=self.name,
            params=params,
            limiter=self._limiter,
            **kw,
        )
        body = r.json()
        recs = [x for n in body.get("notes", []) if (x := note_to_record(n))]
        if filters.year_from or filters.year_to:  # applied client-side on reported year
            recs = [
                x
                for x in recs
                if x.year is None
                or (
                    (not filters.year_from or x.year >= filters.year_from)
                    and (not filters.year_to or x.year <= filters.year_to)
                )
            ]
        return SearchPage(
            provider=self.name,
            query=query,
            records=recs,
            total=body.get("count"),
            next_cursor=str(offset + len(body.get("notes", []))) if body.get("notes") else None,
            unsupported_filters=["year filter applied after retrieval (approximate)"]
            if (filters.year_from or filters.year_to)
            else [],
        )

    async def resolve(self, identifier: PaperIdentifier) -> PaperRecord:
        if identifier.namespace is not Namespace.OPENREVIEW:
            raise ProviderError(self.name, "unsupported_identifier", identifier.namespace.value)
        kw: dict[str, Any] = {"sleep": self._sleep} if self._sleep else {}
        r = await get_with_retry(
            self._client,
            API + "/notes",
            provider=self.name,
            params={"id": identifier.value},
            limiter=self._limiter,
            **kw,
        )
        notes = r.json().get("notes") or []
        rec = note_to_record(notes[0]) if notes else None
        if rec is None:
            raise ProviderError(self.name, "not_found", identifier.value)
        return rec
