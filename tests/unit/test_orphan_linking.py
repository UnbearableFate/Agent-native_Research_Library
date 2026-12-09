"""Observations that name a paper before it exists are linked by a keyed lookup, so the number of
unlinkable orphans (WebSearch discoveries, citations of papers never fetched) cannot disable it.
Round-3 review finding: the old scan looked at the oldest 2,000 orphans only."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_native_research_library.registry import Registry, _backfill_ident_keys, ident_key
from agent_native_research_library.schemas import Namespace, PaperIdentifier, PaperRecord


@pytest.fixture
def reg(tmp_path: Path) -> Registry:
    return Registry(tmp_path / "r.sqlite3", journal_mode="WAL")


def paper(reg: Registry, arxiv: str) -> str:
    rec = PaperRecord(
        identifiers=[PaperIdentifier(namespace=Namespace.ARXIV, value=arxiv)],
        title="T",
        authors=["A B"],
        year=2024,
        source="test",
    )
    return reg.upsert_paper(rec, "test").paper_id


def paper_of(reg: Registry, event: str) -> str | None:
    with reg.read() as c:
        return c.execute("SELECT paper_id FROM observations WHERE event_id=?", (event,)).fetchone()[
            0
        ]


def test_linking_still_works_after_thousands_of_unlinkable_orphans(reg: Registry) -> None:
    for i in range(2100):  # papers nobody ever fetches: they stay orphans forever
        reg.record_observation(f"d{i}", action="discovered", identifier=f"arxiv:2301.{i:05d}")
    reg.record_observation("late", action="read", identifier="https://arxiv.org/abs/2402.99999v3")
    pid = paper(reg, "2402.99999")
    assert paper_of(reg, "late") == pid
    assert paper_of(reg, "d5") is None  # unrelated orphans untouched


def test_an_observation_recorded_after_the_paper_exists_is_resolved_at_once(reg: Registry) -> None:
    """Closes the window where the paper commits just before the observation is written."""
    pid = paper(reg, "2402.12345")
    reg.record_observation("e1", action="cited", identifier="arXiv:2402.12345v2")
    assert paper_of(reg, "e1") == pid
    reg.record_observation("e2", action="cited", identifier="not an identifier")
    assert paper_of(reg, "e2") is None


def test_ident_key_normalises_urls_versions_and_rejects_junk() -> None:
    assert ident_key("https://arxiv.org/pdf/2402.12345v2") == "arxiv:2402.12345"
    assert ident_key("arXiv:2402.12345") == "arxiv:2402.12345"
    assert ident_key("") is None and ident_key(None) is None and ident_key("???") is None


def test_backfill_links_rows_written_before_the_column_existed(reg: Registry) -> None:
    pid = paper(reg, "2402.12345")
    with reg.write() as c:  # simulate rows from a registry migrated from 0003
        c.execute(
            "INSERT INTO observations (event_id,identifier,action,read_scope,observed_at,created_at)"
            " VALUES ('old','arxiv:2402.12345','read','unknown','2026-01-01T00:00:00Z',"
            "'2026-01-01T00:00:00Z')"
        )
        c.execute(
            "INSERT INTO observations (event_id,identifier,action,read_scope,observed_at,created_at)"
            " VALUES ('junk','zzz','read','unknown','2026-01-01T00:00:00Z','2026-01-01T00:00:00Z')"
        )
    with reg.write() as c:
        _backfill_ident_keys(c)
    assert paper_of(reg, "old") == pid and paper_of(reg, "junk") is None


def test_the_link_statement_uses_the_partial_index_not_a_scan_of_all_orphans(reg: Registry) -> None:
    """Without ANALYZE statistics the planner picks observations_paper and walks every orphan
    (10 ms per upsert at 100k orphans, against 0.3 ms through the index)."""
    from agent_native_research_library.registry import _LINK_ORPHANS_SQL

    with reg.read() as c:
        plan = " ".join(
            r[3]
            for r in c.execute("EXPLAIN QUERY PLAN " + _LINK_ORPHANS_SQL, ("p", "p")).fetchall()
        )
    assert "observations_orphans" in plan
