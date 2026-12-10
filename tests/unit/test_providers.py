"""P2 providers against payloads shaped like the real APIs (probed 2026-12-09), mocked."""

from __future__ import annotations

import httpx
import pytest
import respx

from agent_native_research_library.schemas import Namespace, PaperIdentifier, SearchFilters
from agent_native_research_library.search.base import ProviderError, SharedIntervalLimiter
from agent_native_research_library.search.crossref import CrossrefProvider
from agent_native_research_library.search.openalex import (
    OpenAlexProvider,
    abstract_from_inverted,
)
from agent_native_research_library.search.openreview import OpenReviewProvider
from agent_native_research_library.search.semantic_scholar import SemanticScholarProvider
from agent_native_research_library.search.unpaywall import best_oa_pdf

NOWAIT = SharedIntervalLimiter("test-nowait", 0.0)


async def nosleep(_: float) -> None:
    return None


def ident(ns: Namespace, v: str) -> PaperIdentifier:
    return PaperIdentifier(namespace=ns, value=v)


OA_WORK = {
    "id": "https://openalex.org/W2788190072",
    "doi": "https://doi.org/10.48550/arxiv.1802.09568",
    "title": "Shampoo: Preconditioned Stochastic Tensor Optimization",
    "publication_year": 2018,
    "publication_date": "2018-02-26",
    "abstract_inverted_index": {"Preconditioned": [0], "gradient": [1], "methods": [2]},
    "authorships": [{"author": {"display_name": "Vineet Gupta"}}],
    "primary_location": {
        "landing_page_url": "http://proceedings.mlr.press/v80/gupta18a/gupta18a.pdf",
        "pdf_url": None,
        "source": {"display_name": "International Conference on Machine Learning"},
        "license": None,
        "version": "publishedVersion",
    },
    "best_oa_location": {
        "pdf_url": "https://example.org/a.pdf",
        "license": "cc-by",
        "version": "publishedVersion",
    },
    "open_access": {"is_oa": True, "oa_status": "green"},
    "type": "article",
    "cited_by_count": 12,
}


def test_abstract_reconstruction_orders_by_position() -> None:
    assert abstract_from_inverted({"b": [1], "a": [0, 2]}) == "a b a"
    assert abstract_from_inverted(None) is None and abstract_from_inverted({}) is None


@respx.mock
async def test_openalex_maps_arxiv_doi_to_arxiv_alias_and_keeps_unknowns_none() -> None:
    respx.get("https://api.openalex.org/works").mock(
        return_value=httpx.Response(200, json={"meta": {"count": 1}, "results": [OA_WORK]})
    )
    p = OpenAlexProvider(limiter=NOWAIT, sleep=nosleep)
    page = await p.search("shampoo", SearchFilters(year_from=2018), 5, None)
    await p.aclose()
    r = page.records[0]
    ids = {(i.namespace, i.value) for i in r.identifiers}
    assert (Namespace.OPENALEX, "W2788190072") in ids and (Namespace.ARXIV, "1802.09568") in ids
    assert (
        r.abstract == "Preconditioned gradient methods" and r.pdf_url == "https://example.org/a.pdf"
    )
    assert r.license == "cc-by" and r.venue == "International Conference on Machine Learning"
    assert respx.calls[0].request.url.params["filter"] == "from_publication_date:2018-01-01"


@respx.mock
async def test_openalex_closed_work_has_no_pdf_url() -> None:
    w = {**OA_WORK, "open_access": {"is_oa": False}}
    respx.get("https://api.openalex.org/works/doi:10.1/x").mock(
        return_value=httpx.Response(200, json=w)
    )
    p = OpenAlexProvider(limiter=NOWAIT, sleep=nosleep)
    r = await p.resolve(ident(Namespace.DOI, "10.1/x"))
    await p.aclose()
    assert r.pdf_url is None  # never offer a PDF for non-OA works


@respx.mock
async def test_openalex_budget_and_not_found_are_distinct_errors() -> None:
    respx.get("https://api.openalex.org/works/doi:10.1/x").mock(return_value=httpx.Response(404))
    p = OpenAlexProvider(limiter=NOWAIT, sleep=nosleep)
    with pytest.raises(ProviderError) as e1:
        await p.resolve(ident(Namespace.DOI, "10.1/x"))
    assert e1.value.code == "not_found"
    respx.get("https://api.openalex.org/works").mock(return_value=httpx.Response(402))
    with pytest.raises(ProviderError) as e2:
        await p.search("q", SearchFilters(), 5, None)
    assert e2.value.code == "budget_exhausted"
    await p.aclose()


@respx.mock
async def test_openalex_related_uses_cites_filters() -> None:
    respx.get("https://api.openalex.org/works/doi:10.48550/arxiv.1802.09568").mock(
        return_value=httpx.Response(200, json=OA_WORK)
    )
    route = respx.get("https://api.openalex.org/works").mock(
        return_value=httpx.Response(200, json={"meta": {"count": 1}, "results": [OA_WORK]})
    )
    p = OpenAlexProvider(limiter=NOWAIT, sleep=nosleep)
    page = await p.related(ident(Namespace.ARXIV, "1802.09568"), "citations", 5)
    await p.aclose()
    assert route.calls[0].request.url.params["filter"] == "cites:W2788190072"
    assert len(page.records) == 1


S2_PAPER = {
    "paperId": "a" * 40,
    "externalIds": {"ArXiv": "1802.09568", "DOI": "10.1000/ABC"},
    "title": "Shampoo",
    "abstract": None,
    "year": 2018,
    "venue": "",
    "authors": [{"name": "V. Gupta"}],
    "openAccessPdf": {"url": "https://arxiv.org/pdf/1802.09568", "license": "other-oa"},
}


@respx.mock
async def test_s2_search_and_429_reporting() -> None:
    respx.get("https://api.semanticscholar.org/graph/v1/paper/search").mock(
        return_value=httpx.Response(
            200, json={"total": 1, "next": 1, "data": [S2_PAPER, {"paperId": "bad"}]}
        )
    )
    p = SemanticScholarProvider(limiter=NOWAIT, sleep=nosleep)
    page = await p.search("shampoo", SearchFilters(year_from=2018), 5, None)
    r = page.records[0]
    assert len(page.records) == 1  # malformed ids are dropped, not guessed
    assert r.venue is None and r.abstract is None  # empty/unknown stays unknown
    assert (Namespace.DOI, "10.1000/abc") in {(i.namespace, i.value) for i in r.identifiers}
    assert page.next_cursor == "1"
    respx.get("https://api.semanticscholar.org/graph/v1/paper/search").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "1"})
    )
    with pytest.raises(ProviderError) as e:
        await p.search("x", SearchFilters(), 5, None)
    await p.aclose()
    assert e.value.code == "rate_limited" and e.value.retryable


@respx.mock
async def test_s2_related_references_unwraps_cited_paper() -> None:
    respx.get(
        url__regex=r"https://api\.semanticscholar\.org/graph/v1/paper/ARXIV:1802\.09568/references.*"
    ).mock(return_value=httpx.Response(200, json={"data": [{"citedPaper": S2_PAPER}]}))
    p = SemanticScholarProvider(limiter=NOWAIT, sleep=nosleep)
    page = await p.related(ident(Namespace.ARXIV, "1802.09568"), "references", 5)
    await p.aclose()
    assert page.records[0].title == "Shampoo"
    with pytest.raises(ProviderError):
        await SemanticScholarProvider(limiter=NOWAIT).related(
            ident(Namespace.ARXIV, "1802.09568"), "similar", 5
        )


CR_ITEM = {
    "DOI": "10.1145/3593013.3594088",
    "title": ["A Title"],
    "container-title": ["FAccT"],
    "issued": {"date-parts": [[2023, 6, 12]]},
    "author": [{"given": "A", "family": "B"}, {"name": "Org"}],
    "abstract": "<jats:p>Hello <jats:italic>world</jats:italic></jats:p>",
    "license": [
        {"URL": "https://doi.org/10.1080/policies-text-data-mining"},
        {"URL": "https://creativecommons.org/licenses/by/4.0/"},
    ],
    "type": "proceedings-article",
}


@respx.mock
async def test_crossref_resolve_strips_markup_and_gives_no_pdf() -> None:
    respx.get("https://api.crossref.org/works/10.1145/3593013.3594088").mock(
        return_value=httpx.Response(200, json={"message": CR_ITEM})
    )
    p = CrossrefProvider(contact="ops@example.org", limiter=NOWAIT, sleep=nosleep)
    r = await p.resolve(ident(Namespace.DOI, "10.1145/3593013.3594088"))
    await p.aclose()
    assert r.title == "A Title" and r.year == 2023 and r.authors == ["A B", "Org"]
    assert r.abstract == "Hello world" and r.pdf_url is None
    assert r.license == "https://creativecommons.org/licenses/by/4.0/"  # TDM policy ignored
    assert "mailto:ops@example.org" in respx.calls[0].request.headers["user-agent"]


@respx.mock
async def test_crossref_search_flags_non_semantic_relevance() -> None:
    respx.get("https://api.crossref.org/works").mock(
        return_value=httpx.Response(200, json={"message": {"total-results": 5, "items": [CR_ITEM]}})
    )
    p = CrossrefProvider(limiter=NOWAIT, sleep=nosleep)
    page = await p.search("q", SearchFilters(year_to=2024), 1, None)
    await p.aclose()
    assert page.next_cursor == "1" and "bibliographic" in page.unsupported_filters[0]


OR_NOTE = {
    "id": "abc123",
    "forum": "abc123",
    "cdate": 1700000000000,
    "content": {
        "title": {"value": "Muon"},
        "authors": {"value": ["A"]},
        "abstract": {"value": "abs"},
        "venue": {"value": "ICLR 2024"},
        "pdf": {"value": "/pdf/x.pdf"},
    },
}


@respx.mock
async def test_openreview_only_submissions_not_reviews() -> None:
    review = {**OR_NOTE, "id": "rev1"}  # id != forum => a reply, not a submission
    respx.get("https://api2.openreview.net/notes/search").mock(
        return_value=httpx.Response(200, json={"count": 2, "notes": [OR_NOTE, review]})
    )
    p = OpenReviewProvider(limiter=NOWAIT, sleep=nosleep)
    page = await p.search("muon", SearchFilters(year_from=2030), 5, None)
    assert page.records == []  # year filter applied client-side and disclosed
    assert page.unsupported_filters
    page = await p.search("muon", SearchFilters(), 5, None)
    await p.aclose()
    assert [r.identifiers[0].value for r in page.records] == ["abc123"]
    assert page.records[0].pdf_url == "https://openreview.net/pdf?id=abc123"
    assert "term=muon" in str(respx.calls[-1].request.url)


@respx.mock
async def test_openreview_authors_may_be_objects_as_on_the_real_api() -> None:
    """Real notes (e.g. journal submissions) carry authors as {fullname, username, ...} objects;
    this made the whole OpenReview source fail with a ValidationError in the first live run."""
    note = {
        **OR_NOTE,
        "content": {
            **OR_NOTE["content"],
            "authors": {
                "value": [
                    {"fullname": "Ada Lovelace", "username": "~Ada_Lovelace1"},
                    {"username": "~Alan_Turing1"},
                    "Plain String",
                    {"fullname": ""},  # unusable: dropped, not fatal
                ]
            },
        },
    }
    respx.get("https://api2.openreview.net/notes/search").mock(
        return_value=httpx.Response(200, json={"count": 1, "notes": [note]})
    )
    p = OpenReviewProvider(limiter=NOWAIT, sleep=nosleep)
    page = await p.search("q", SearchFilters(), 5, None)
    await p.aclose()
    assert page.records[0].authors == ["Ada Lovelace", "~Alan_Turing1", "Plain String"]


@respx.mock
async def test_one_malformed_record_is_skipped_and_counted_not_fatal() -> None:
    bad = {
        **OR_NOTE,
        "id": "bad1",
        "forum": "bad1",
        "content": {"title": {"value": "T"}, "authors": {"value": [[1, 2]]}},
    }
    respx.get("https://api2.openreview.net/notes/search").mock(
        return_value=httpx.Response(200, json={"count": 2, "notes": [bad, OR_NOTE]})
    )
    p = OpenReviewProvider(limiter=NOWAIT, sleep=nosleep)
    page = await p.search("q", SearchFilters(), 5, None)
    await p.aclose()
    assert [r.identifiers[0].value for r in page.records] == ["abc123"]
    assert page.skipped_records == 1


def test_convert_records_skips_bad_items_and_counts_them() -> None:
    from agent_native_research_library.search.base import convert_records

    def conv(x: object) -> object:
        if x == "reject":
            return None  # deliberate rejection: not an error
        if x == "boom":
            raise ValueError("schema drift")
        return x

    out, skipped = convert_records(["a", "reject", "boom", "b"], conv)
    assert out == ["a", "b"] and skipped == 1


@respx.mock
async def test_unpaywall_returns_legal_oa_only() -> None:
    respx.get("https://api.unpaywall.org/v2/10.1/x").mock(
        return_value=httpx.Response(
            200,
            json={
                "best_oa_location": {"url_for_pdf": "https://repo.org/x.pdf", "license": "cc-by"}
            },
        )
    )
    assert await best_oa_pdf("10.1/x", "ops@example.org", sleep=nosleep) == (
        "https://repo.org/x.pdf",
        "cc-by",
    )
    respx.get("https://api.unpaywall.org/v2/10.1234/closed").mock(
        return_value=httpx.Response(200, json={"best_oa_location": None})
    )
    assert await best_oa_pdf("10.1234/closed", "ops@example.org") == (None, None)
    respx.get("https://api.unpaywall.org/v2/10.1/none").mock(return_value=httpx.Response(404))
    assert await best_oa_pdf("10.1/none", "ops@example.org") == (None, None)


@respx.mock
async def test_crossref_publisher_terms_are_not_reported_as_a_license() -> None:
    item = {**CR_ITEM, "license": [{"URL": "https://doi.org/10.1080/policies-text-data-mining"}]}
    respx.get("https://api.crossref.org/works/10.1145/3593013.3594088").mock(
        return_value=httpx.Response(200, json={"message": item})
    )
    p = CrossrefProvider(limiter=NOWAIT, sleep=nosleep)
    r = await p.resolve(ident(Namespace.DOI, "10.1145/3593013.3594088"))
    await p.aclose()
    assert r.license is None


def _crossref_item(doi: str) -> dict[str, object]:
    return {"DOI": doi, "title": [f"Title {doi}"], "issued": {"date-parts": [[2024]]},
            "author": [{"given": "A", "family": "B"}]}  # fmt: skip


@respx.mock
async def test_crossref_cursor_advances_by_items_returned_even_when_some_are_skipped() -> None:
    items = [_crossref_item("10.1234/a"), {"DOI": None}, _crossref_item("10.1234/c")]
    respx.get("https://api.crossref.org/works").mock(
        return_value=httpx.Response(200, json={"message": {"items": items, "total-results": 7}})
    )
    p = CrossrefProvider(limiter=NOWAIT, sleep=nosleep)
    page = await p.search("q", SearchFilters(), 3, None)
    assert len(page.records) == 2
    assert page.next_cursor == "3"  # not "2": the skipped record would otherwise be served again
    # a page in which nothing converts still continues while results remain
    respx.get("https://api.crossref.org/works").mock(
        return_value=httpx.Response(
            200, json={"message": {"items": [{"DOI": None}] * 3, "total-results": 10}}
        )
    )
    page2 = await p.search("q", SearchFilters(), 3, "3")
    await p.aclose()
    assert page2.records == [] and page2.next_cursor == "6"


@respx.mock
async def test_openalex_pagination_continues_past_a_page_where_every_record_is_skipped() -> None:
    respx.get("https://api.openalex.org/works").mock(
        return_value=httpx.Response(
            200, json={"meta": {"count": 9}, "results": [{"id": None}, {"id": None}, {"id": None}]}
        )
    )
    p = OpenAlexProvider(limiter=NOWAIT, sleep=nosleep)
    page = await p.search("q", SearchFilters(), 3, None)
    await p.aclose()
    assert page.records == [] and page.next_cursor == "3"
