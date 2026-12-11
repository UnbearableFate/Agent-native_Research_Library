"""First public date and version dates (ADR 0009, decision 8)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_native_research_library.dates import latest_possible, normalise_date, pick_first_public
from agent_native_research_library.registry import Registry
from agent_native_research_library.schemas import (
    Namespace,
    PaperDate,
    PaperIdentifier,
    PaperRecord,
)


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
