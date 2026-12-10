from __future__ import annotations

import httpx
import pytest
import respx

from agent_native_research_library.schemas import Namespace, PaperIdentifier, SearchFilters
from agent_native_research_library.search.arxiv import ArxivProvider
from agent_native_research_library.search.base import (
    ProviderError,
    SharedIntervalLimiter,
    parse_retry_after,
)

FEED = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
 xmlns:arxiv="http://arxiv.org/schemas/atom">
 <opensearch:totalResults>25</opensearch:totalResults>
 <entry><id>http://arxiv.org/abs/hep-th/9901001v2</id>
  <title>  Old   style
   title </title><summary>S</summary><published>1999-01-01T00:00:00Z</published>
  <author><name>A B</name></author><arxiv:doi>10.1000/XYZ.1</arxiv:doi>
  <arxiv:journal_ref>J. Phys. 1 (1999)</arxiv:journal_ref></entry>
 <entry><id>http://arxiv.org/api/errors#x</id><title>Error</title><summary>bad</summary></entry>
</feed>"""


@respx.mock
async def test_parse_normalises_and_skips_error_entries() -> None:
    respx.get("https://export.arxiv.org/api/query").mock(
        return_value=httpx.Response(200, content=FEED)
    )
    p = ArxivProvider()
    page = await p.search("x", SearchFilters(), limit=10, cursor=None)
    await p.aclose()
    assert len(page.records) == 1 and page.total == 25 and page.next_cursor == "1"
    r = page.records[0]
    assert r.title == "Old style title" and r.version == "v2" and r.year == 1999
    assert {(i.namespace, i.value) for i in r.identifiers} == {
        (Namespace.ARXIV, "hep-th/9901001"),
        (Namespace.DOI, "10.1000/xyz.1"),
    }
    assert r.venue == "J. Phys. 1 (1999)" and r.license is None  # never invented


@respx.mock
async def test_rate_limit_is_retried_with_retry_after_then_gives_up() -> None:
    sleeps: list[float] = []

    async def fake_sleep(d: float) -> None:
        sleeps.append(d)

    respx.get("https://export.arxiv.org/api/query").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "2"})
    )
    p = ArxivProvider(sleep=fake_sleep)
    with pytest.raises(ProviderError) as ei:
        await p.search("x", SearchFilters(), 5, None)
    await p.aclose()
    assert ei.value.code == "rate_limited" and ei.value.retryable
    assert len(sleeps) == 2 and all(s >= 2 for s in sleeps)  # honoured Retry-After, bounded tries


@respx.mock
async def test_resolve_unknown_and_wrong_namespace() -> None:
    respx.get("https://export.arxiv.org/api/query").mock(
        return_value=httpx.Response(200, content='<feed xmlns="http://www.w3.org/2005/Atom"/>')
    )
    p = ArxivProvider()
    with pytest.raises(ProviderError) as ei:
        await p.resolve(PaperIdentifier(namespace=Namespace.ARXIV, value="2402.99999"))
    assert ei.value.code == "not_found"
    with pytest.raises(ProviderError) as ej:
        await p.resolve(PaperIdentifier(namespace=Namespace.DOI, value="10.1/x"))
    assert ej.value.code == "unsupported_identifier"
    await p.aclose()


def test_query_building_and_unsupported_filters_are_reported() -> None:
    q, unsup = ArxivProvider.build_query(
        "muon optimizer", SearchFilters(year_from=2024, publication_status="published")
    )
    assert "submittedDate:[202401010000" in q and q.startswith("(all:(muon optimizer))")
    assert unsup and "publication_status" in unsup[0]


async def test_min_interval_limiter_spaces_request_starts(tmp_path) -> None:  # type: ignore[no-untyped-def]
    t = [1000.0]
    slept: list[float] = []

    async def sleep(d: float) -> None:
        slept.append(d)
        t[0] += d

    lim = SharedIntervalLimiter("arxiv", 3.0, clock=lambda: t[0], sleep=sleep, state_dir=tmp_path)
    for _ in range(3):
        async with lim:
            pass
    assert slept == [3.0, 3.0]


def test_parse_retry_after_forms() -> None:
    assert parse_retry_after("5") == 5.0 and parse_retry_after(None) is None
    assert parse_retry_after("garbage") is None
