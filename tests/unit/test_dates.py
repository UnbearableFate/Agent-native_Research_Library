"""First public date and version dates (ADR 0009, decision 8)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest
import respx

from agent_native_research_library.dates import latest_possible, normalise_date, pick_first_public
from agent_native_research_library.library import Library
from agent_native_research_library.registry import Registry
from agent_native_research_library.schemas import (
    Namespace,
    PaperDate,
    PaperIdentifier,
    PaperRecord,
)
from agent_native_research_library.search.arxiv import ArxivProvider
from agent_native_research_library.search.base import ProviderError


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2018-02-26T19:36:41Z", ("2018-02-26", "day")),
        ("2018-02-26", ("2018-02-26", "day")),
        ("Mon, 26 Feb 2018 19:36:41 GMT", ("2018-02-26", "day")),
        ("2018-05", ("2018-05", "month")),
        ("2018", ("2018", "year")),
        (1519673801000, ("2018-02-26", "day")),  # epoch ms (OpenReview)
        (1519673801, ("2018-02-26", "day")),  # epoch s
        ("0001-01-01", None),  # placeholder years are rejected
        ("2018-13-01", None),
        ("2018-02-30", None),
        ("", None),
        (None, None),
        (True, None),
        ("not a date", None),
    ],
)
def test_normalise_date(raw: object, expected: tuple[str, str] | None) -> None:
    assert normalise_date(raw) == expected


def test_latest_possible() -> None:
    assert latest_possible("2018-02-26", "day") == "2018-02-26"
    assert latest_possible("2020-02", "month") == "2020-02-29"
    assert latest_possible("2018", "year") == "2018-12-31"


def _row(kind: str, date: str, precision: str = "day", source: str = "s") -> dict[str, str]:
    return {"kind": kind, "date": date, "precision": precision, "source": source}


def test_first_public_prefers_the_tightest_upper_bound() -> None:
    day = _row("preprint_v1", "2018-02-26", source="arxiv")
    # a year-only 2017 date means the paper was public by the end of 2017: it beats 2018-02-26
    best = pick_first_public([day, _row("publication", "2017", "year", "crossref")])
    assert best is not None and best["date"] == "2017"
    # but a year-only 2018 date is a looser bound than the arXiv day
    assert pick_first_public([_row("publication", "2018", "year", "crossref"), day]) == day
    # equal end dates: higher precision wins
    tie = pick_first_public(
        [_row("publication", "2018-02", "month"), _row("publication", "2018-02-28")]
    )
    assert tie is not None and tie["precision"] == "day"


def test_first_public_ignores_non_public_kinds() -> None:
    """An OpenReview ``cdate`` (submission created, possibly private) never counts."""
    rows = [
        _row("submitted", "2015-01-01", source="openreview"),
        _row("arxiv_version", "2016-01-01"),
    ]
    assert pick_first_public(rows) is None
    best = pick_first_public([*rows, _row("publication", "2019-06-01")])
    assert best is not None and best["date"] == "2019-06-01"


def _record(**kw: object) -> PaperRecord:
    return PaperRecord(
        identifiers=[PaperIdentifier(namespace=Namespace.ARXIV, value="2402.12345")],
        source="arxiv",
        title="T",
        **kw,  # type: ignore[arg-type]
    )


def test_registry_stores_dates_and_first_public(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "r.sqlite3")
    out = reg.upsert_paper(
        _record(
            dates=[
                PaperDate(kind="preprint_v1", value="2024-02-19T00:00:00Z"),
                PaperDate(kind="arxiv_version", value="2024-03-01T12:30:00Z", detail="v2"),
            ]
        ),
        "t",
    )
    p = reg.get_paper(out.paper_id)
    assert p is not None
    assert (p["first_public_date"], p["first_public_precision"]) == ("2024-02-19", "day")
    assert p["first_public_source"] == "arxiv:preprint_v1"
    assert {(d["kind"], d["detail"]) for d in p["dates"]} == {
        ("preprint_v1", ""),
        ("arxiv_version", "v2"),
    }

    # a later source with an earlier public year tightens the bound, and is remembered
    reg.record_dates(
        out.paper_id, "crossref", [PaperDate(kind="publication", value="2023", detail="issued")]
    )
    p = reg.get_paper(out.paper_id)
    assert p is not None and p["first_public_date"] == "2023"
    assert p["first_public_source"] == "crossref:publication"


def test_unusable_dates_are_dropped_and_do_not_clear_the_known_one(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "r.sqlite3")
    pid = reg.upsert_paper(
        _record(dates=[PaperDate(kind="preprint_v1", value="2024-02-19")]), "t"
    ).paper_id
    assert reg.record_dates(pid, "s2", [PaperDate(kind="publication", value="0001-01-01")]) == 0
    p = reg.get_paper(pid)
    assert p is not None and p["first_public_date"] == "2024-02-19"


def test_bare_published_counts_as_publication(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "r.sqlite3")
    pid = reg.upsert_paper(_record(published="2020-05-01"), "t").paper_id
    p = reg.get_paper(pid)
    assert p is not None and p["first_public_date"] == "2020-05-01"


def test_latest_report_of_one_source_wins(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "r.sqlite3")
    pid = reg.upsert_paper(
        _record(dates=[PaperDate(kind="publication", value="2021-01-01")]), "t"
    ).paper_id
    reg.record_dates(pid, "arxiv", [PaperDate(kind="publication", value="2021-06-01")])
    p = reg.get_paper(pid)
    assert p is not None and p["first_public_date"] == "2021-06-01"
    assert len(p["dates"]) == 1


def test_version_date_comes_from_the_source_version(tmp_path: Path) -> None:
    reg = Registry(tmp_path / "r.sqlite3")
    pid = reg.upsert_paper(
        _record(
            dates=[
                PaperDate(kind="preprint_v1", value="2024-02-19"),
                PaperDate(kind="arxiv_version", value="2024-03-01", detail="v2"),
            ]
        ),
        "t",
    ).paper_id
    for label in ("v1", "v2", "v3"):
        reg.ensure_pending_version(pid, "arxiv", label, None, {})
    p = reg.get_paper(pid)
    assert p is not None
    by_label = {v["version_label"]: v["version_date"] for v in p["versions"]}
    assert by_label["v1"]["date"] == "2024-02-19"  # from preprint_v1
    assert by_label["v2"]["date"] == "2024-03-01"
    assert by_label["v3"] is None  # unknown stays unknown


OAI = """<?xml version="1.0" encoding="UTF-8"?>
<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><GetRecord><record><metadata>
<arXivRaw xmlns="http://arxiv.org/OAI/arXivRaw/"><id>1802.09568</id>
<version version="v1"><date>Mon, 26 Feb 2018 19:36:41 GMT</date></version>
<version version="v2"><date>Fri, 02 Mar 2018 00:12:58 GMT</date></version>
</arXivRaw></metadata></record></GetRecord></OAI-PMH>"""


@respx.mock
async def test_arxiv_oai_version_dates() -> None:
    route = respx.get("https://oaipmh.arxiv.org/oai").mock(
        return_value=httpx.Response(200, content=OAI)
    )
    prov = ArxivProvider()
    dates = await prov.version_dates(PaperIdentifier(namespace=Namespace.ARXIV, value="1802.09568"))
    await prov.aclose()
    assert [(d.detail, d.kind) for d in dates] == [("v1", "arxiv_version"), ("v2", "arxiv_version")]
    assert normalise_date(dates[0].value) == ("2018-02-26", "day")
    q = route.calls[0].request.url.params
    assert q["identifier"] == "oai:arXiv.org:1802.09568" and q["metadataPrefix"] == "arXivRaw"


@respx.mock
async def test_arxiv_oai_unknown_id_is_not_found() -> None:
    body = (
        '<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'
        '<error code="idDoesNotExist"/></OAI-PMH>'
    )
    respx.get("https://oaipmh.arxiv.org/oai").mock(return_value=httpx.Response(200, content=body))
    prov = ArxivProvider()
    with pytest.raises(ProviderError) as e:
        await prov.version_dates(PaperIdentifier(namespace=Namespace.ARXIV, value="1802.09568"))
    await prov.aclose()
    assert e.value.code == "not_found"


def test_provider_records_carry_typed_dates() -> None:
    from agent_native_research_library.search import (
        crossref,
        openalex,
        openreview,
        semantic_scholar,
    )

    cr = crossref.item_to_record(
        {
            "DOI": "10.1234/x",
            "title": ["T"],
            "issued": {"date-parts": [[2019, 5]]},
            "posted": {"date-parts": [[2018]]},
        }
    )
    assert cr is not None
    assert {(d.detail, d.value) for d in cr.dates} == {("issued", "2019-05"), ("posted", "2018")}

    orr = openreview.note_to_record(
        {
            "id": "f",
            "forum": "f",
            "pdate": 1519673801000,
            "cdate": 1500000000000,
            "content": {"title": {"value": "T"}},
        }
    )
    assert orr is not None
    assert {d.kind for d in orr.dates} == {"publication", "submitted"}

    s2 = semantic_scholar.paper_to_record(
        {"paperId": "a" * 40, "title": "T", "publicationDate": "2020-01-02", "externalIds": {}}
    )
    assert s2 is not None and [d.kind for d in s2.dates] == ["publication"]
    oa = openalex.work_to_record(
        {"id": "https://openalex.org/W1", "title": "T", "publication_date": "2021-03-04"}
    )
    assert oa is not None and [d.value for d in oa.dates] == ["2021-03-04"]


def test_search_results_report_first_public_date(lib: Library) -> None:
    from agent_native_research_library import service

    rec = _record(dates=[PaperDate(kind="preprint_v1", value="2024-02-19")])
    results = [rec.model_dump(mode="json")]
    service._annotate_and_cache(lib, results, "run1")
    assert results[0]["first_public_date"] == "2024-02-19"
    # a second search (paper now known) from another source still teaches the registry a date
    again = _record(dates=[PaperDate(kind="publication", value="2023-12-01")])
    again = again.model_copy(update={"source": "openalex"})
    results2 = [again.model_dump(mode="json")]
    service._annotate_and_cache(lib, results2, "run2")
    assert results2[0]["first_public_date"] == "2023-12-01"
