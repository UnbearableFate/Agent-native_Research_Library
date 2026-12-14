"""The read-only refresh plan (plan item 3): exact-query lineages, retries only discharged by an
equivalent answer, a continuous frontier, valid receipt templates with attempt numbers past
every occupied suffix, and a plan id that covers every input."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from fastmcp import Client
from typer.testing import CliRunner

from agent_native_research_library import cli, dossiers, mcp_server, refresh, search_receipts
from agent_native_research_library.library import Library, LibraryError
from tests import native_fixtures as F
from tests.unit.test_native_evidence import ARX, cite
from tests.unit.test_native_extraction import ingest

LABEL = "domain-b.refresh"
C1 = "2025-06-30"
C2 = "2026-12-01"
SURVEY = "# Survey\n\nRQ1.\n"
runner = CliRunner()


def confirmed_pair(
    lib: Library, task: str | None = "R1/survey", survey: str = SURVEY, cutoff: str = C1
) -> None:
    s = dossiers.save_dossier(
        lib,
        LABEL,
        "survey",
        survey,
        cutoff_date=cutoff,
        confirmed=True,
        checkpoint=True,
        project=LABEL,
        task_id=task,
    )
    inv = f"Base survey: {LABEL} {s['digest']}\n\n# Inventory\n\nP01.\n"
    dossiers.save_dossier(
        lib,
        LABEL,
        "problem_inventory",
        inv,
        cutoff_date=cutoff,
        confirmed=True,
        checkpoint=True,
        base_survey=f"{s['revision']}:{s['digest']}",
        project=LABEL,
        task_id=task,
    )


def rec(rid: str, task: str, status: str = "ok", wf: int | None = None, wt: int | None = None,
        cutoff: str = C1, query: str = "Muon optimizer", source: str = "arxiv") -> dict[str, Any]:  # fmt: skip
    body: dict[str, Any] = {
        "receipt_id": rid, "task_id": task, "query": query, "source": source,
        "purpose": "survey", "cutoff_date": cutoff, "window_from": wf, "window_to": wt,
        "status": status,
    }  # fmt: skip
    if status == "ok":
        body.update(count=3, hits=["arxiv:2402.00001"])
    else:
        body["detail"] = "source unavailable"
    return body


def record(lib: Library, *receipts: dict[str, Any]) -> None:
    out = search_receipts.record_many(lib, LABEL, list(receipts))
    assert all(r.get("ok", True) and "error" not in r for r in out["results"]), out


def windows(p: dict[str, Any]) -> list[tuple[str, list[str], int | None, int]]:
    return [
        (
            i["receipt"]["query"],
            i["reasons"],
            i["receipt"]["window_from"],
            i["receipt"]["window_to"],
        )
        for i in p["items"]
    ]


def make(lib: Library, **kw: Any) -> dict[str, Any]:
    kw.setdefault("run", "R2")
    kw.setdefault("cutoff_date", C2)
    return refresh.plan(lib, LABEL, **kw)


def test_answered_searches_replay_from_their_boundary_and_templates_record(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    confirmed_pair(lib)
    record(lib, rec("a1", "R1/RQ1/main"))  # open window up to C1
    p = make(lib)
    [item] = p["items"]
    assert item["reasons"] == ["replay"] and item["status"] == "pending"
    r = item["receipt"]
    assert (r["task_id"], r["window_from"], r["window_to"], r["cutoff_date"]) == (
        "R2/RQ1/main",
        2025,
        2026,
        C2,
    )
    assert r["receipt_id"] == f"R2/{item['item_id']}/1"
    assert [o["receipt_id"] for o in item["origins"]] == ["a1"]
    filled = {**r, "status": "ok", "count": 0, "hits": []}
    monkeypatch.setattr(mcp_server, "lib", lambda: lib)

    async def go() -> Any:
        async with Client(mcp_server.mcp) as c:
            args = {"project": LABEL, "receipts": [filled]}
            return (await c.call_tool("record_search_receipts", args)).data

    out = asyncio.run(go())
    assert "error" not in out["results"][0], out
    again = make(lib)
    assert again["plan_id"] == p["plan_id"]  # status is not an input of the plan
    [item2] = again["items"]
    assert item2["item_id"] == item["item_id"] and item2["status"] == "answered"
    assert item2["receipt"]["receipt_id"].endswith("/2")


def test_a_wider_answer_does_not_discharge_a_narrower_failure(lib: Library) -> None:
    confirmed_pair(lib)
    record(
        lib,
        rec("f1", "R1/RQ2/neg", "failed", 2016, 2017),
        rec("o1", "R2/RQ2/neg", "ok", 2010, 2025),
    )
    got = windows(make(lib, run="R3", from_runs=["R2"]))
    assert ("Muon optimizer", ["retry"], 2016, 2017) in got
    assert ("Muon optimizer", ["replay"], 2025, 2026) in got


def test_an_equivalent_answer_discharges_only_when_it_is_not_older(lib: Library) -> None:
    confirmed_pair(lib)
    record(
        lib,
        rec("f1", "R1/RQ2/neg", "failed", 2016, 2017, cutoff="2025-01-01"),
        rec("o1", "R1/RQ2/neg", "ok", 2016, 2017, cutoff="2025-03-01"),  # discharges f1
        rec("o2", "R1/RQ3/neg", "ok", 2016, 2017, cutoff="2025-01-01", query="q3"),
        rec("f2", "R1/RQ3/neg", "failed", 2016, 2017, cutoff="2025-03-01", query="q3"),
    )
    got = windows(make(lib))
    assert ("Muon optimizer", ["retry"], 2016, 2017) not in got
    assert ("q3", ["retry"], 2016, 2017) in got
    assert make(lib)["bounded"] and {b["query"] for b in make(lib)["bounded"]} == {
        "Muon optimizer",
        "q3",
    }  # answered 2016-2017 only: deliberately bounded, not replayed


def test_the_frontier_never_jumps_a_gap_and_open_failures_are_frozen(lib: Library) -> None:
    confirmed_pair(lib)
    record(
        lib,
        rec("o1", "R1/RQ1/main", "ok", cutoff="2020-12-31"),  # through 2020
        rec("o2", "R2/RQ1/main", "ok", 2024, 2024, cutoff="2025-05-31"),  # 2024 only
        rec("f1", "R1/RQ4/main", "failed", 2020, None, cutoff="2025-06-30", query="q4"),
    )
    got = windows(make(lib, run="R3", from_runs=["R2"]))
    assert ("Muon optimizer", ["replay"], 2020, 2026) in got  # 2021-2023 are searched
    assert ("q4", ["retry"], 2020, 2025) in got  # not widened to the new cut-off


def test_identical_requests_coalesce_and_variants_stay_apart(lib: Library) -> None:
    confirmed_pair(lib)
    record(
        lib,
        rec("o1", "R1/RQ1/main", "ok"),  # covered through 2025: replay 2025-2026
        rec("f1", "R1/RQ1/main", "failed", 2025, 2026, cutoff="2026-01-15"),  # retry 2025-2026
        rec("o2", "R1/RQ1/main", "ok", query="muon  Optimizer"),
        rec("x1", "R10/RQ1/main", "ok", query="other run"),  # R10 is not R1
        rec("late", "R1/RQ1/main", "ok", cutoff="2026-12-10", query="late"),
    )
    p = make(lib)
    got = windows(p)
    assert ("Muon optimizer", ["replay", "retry"], 2025, 2026) in got
    assert ("muon  Optimizer", ["replay"], 2025, 2026) in got
    assert all(q not in ("other run", "late") for q, *_ in got)
    assert p["scope"]["ignored"]["later_cutoff"] == 1


def test_attempt_numbers_skip_occupied_ids_and_conflicts_are_listed(lib: Library) -> None:
    confirmed_pair(lib)
    record(lib, rec("a1", "R1/RQ1/main"))
    [item] = make(lib)["items"]
    occupied = {**item["receipt"], "query": "something else", "status": "ok", "count": 1,
                "hits": []}  # fmt: skip
    record(lib, occupied)
    [item] = make(lib)["items"]
    assert item["status"] == "pending" and item["conflicts"] == [occupied["receipt_id"]]
    assert item["receipt"]["receipt_id"].endswith("/2")
    failed = {**item["receipt"], "status": "failed", "detail": "rate limited"}
    record(lib, failed)
    record(lib, failed)  # a lost acknowledgement: the identical resend is a duplicate
    [item] = make(lib)["items"]
    assert item["status"] == "failed" and len(item["attempts"]) == 1
    assert item["receipt"]["receipt_id"].endswith("/3")  # a re-execution is a new attempt


def test_ids_that_cannot_fit_block_before_anything_runs(lib: Library) -> None:
    confirmed_pair(lib)
    record(lib, rec("a1", "R1/RQ1/main"))
    ok = make(lib, run="R" * 104)
    assert ok["items"] and not ok["errors"]
    blocked = make(lib, run="R" * 105)
    assert not blocked["items"] and blocked["errors"][0]["reasons"] == ["replay"]
    for bad in ("R2/x", "R1"):
        with pytest.raises(LibraryError) as e:
            make(lib, run=bad)
        assert e.value.code == "invalid_argument"
    with pytest.raises(LibraryError) as e:
        make(lib, cutoff_date="2025-01-01")  # earlier than the pair's cut-off
    assert e.value.code == "invalid_argument"


def test_a_pair_without_task_ids_needs_a_base_run(lib: Library) -> None:
    confirmed_pair(lib, task=None)
    record(lib, rec("a1", "R1/RQ1/main"))
    p = make(lib)
    assert p["needs_from_run"] and p["items"] == [] and p["base_runs"] == []
    assert make(lib, from_runs=["R1"])["items"]


def test_cited_versions_order_numerically_and_change_the_plan_id(lib: Library) -> None:
    ingest(lib, F.paper_pdf("v1"), f"{ARX}v1")
    confirmed_pair(lib, survey=cite(F.PRESENT[1][0], f"{ARX}v1"))
    record(lib, rec("a1", "R1/RQ1/main"))
    before = make(lib)
    [paper] = before["cited_versions"]
    assert paper["newest_archived_label"] == "v1" and not paper["newer_archived"]
    ingest(lib, F.paper_pdf("v3"), f"{ARX}v10")
    ingest(lib, F.lines_pdf([["another edition of the paper text, archived last"]]), f"{ARX}v9")
    after = make(lib)
    [paper] = after["cited_versions"]
    assert paper["archived_arxiv_labels"] == ["v1", "v9", "v10"]
    assert paper["newest_archived_label"] == "v10" and paper["newer_archived"]
    assert [p["label"] for p in paper["pinned"]] == ["v1"]
    assert after["plan_id"] != before["plan_id"]  # no receipt changed


def test_the_plan_is_read_only(lib: Library, monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:  # type: ignore[no-untyped-def]
    confirmed_pair(lib)
    record(lib, rec("a1", "R1/RQ1/main"))

    def forbidden(*a: Any, **k: Any) -> Any:
        raise AssertionError("the refresh plan wrote or went remote")

    monkeypatch.setattr(type(lib.registry), "write", forbidden)
    monkeypatch.setattr(Library, "ragflow", forbidden)
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    out = tmp_path / "plan.json"
    res = runner.invoke(
        cli.app,
        ["refresh", "plan", LABEL, "--run", "R2", "--cutoff", C2, "--out", str(out), "--json"],
    )
    assert res.exit_code == 0, res.output
    assert out.is_file() and '"plan_id"' in out.read_text()
