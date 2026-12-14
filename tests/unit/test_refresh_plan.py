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


def test_status_matches_fields_and_numbers_order_numerically(lib: Library) -> None:
    confirmed_pair(lib)
    record(lib, rec("a1", "R1/RQ1/main"))
    [item] = make(lib)["items"]
    req = {k: v for k, v in item["receipt"].items() if k != "receipt_id"}
    prefix = item["receipt"]["receipt_id"][:-1]
    record(lib, {**req, "receipt_id": f"{prefix}9", "status": "failed", "detail": "x"})
    [item] = make(lib)["items"]
    assert item["receipt"]["receipt_id"] == f"{prefix}10"  # 10 follows 9, not "1" + "0"
    record(lib, {**req, "receipt_id": f"{prefix}10", "status": "failed", "detail": "y"})
    record(lib, {**req, "receipt_id": f"{prefix}3", "status": "failed", "detail": "z"})  # late
    [item] = make(lib)["items"]
    assert item["receipt"]["receipt_id"] == f"{prefix}11" and len(item["attempts"]) == 3
    record(lib, {**req, "receipt_id": "host-chosen-id", "status": "ok", "count": 0, "hits": []})
    [item] = make(lib)["items"]
    assert item["status"] == "answered"  # matched by its request fields, not its id
    assert item["receipt"]["receipt_id"] == f"{prefix}11"


def test_zero_counts_disjoint_failures_and_order_independence(lib: Library) -> None:
    confirmed_pair(lib)
    batch = [
        rec("f1", "R1/RQ2/neg", "failed", 2010, 2012),
        rec("f2", "R1/RQ2/neg", "not_run", 2018, 2019),
        rec("f3", "R1/RQ2/neg", "failed", 2014, 2015),
        {**rec("z1", "R1/RQ2/neg", "ok", 2014, 2015), "count": 0, "hits": []},  # discharges f3
        rec("o1", "R1/RQ2/neg", "ok", 2020, None),
    ]
    record(lib, *batch)
    first = make(lib)
    assert windows(first) == [
        ("Muon optimizer", ["retry"], 2010, 2012),
        ("Muon optimizer", ["retry"], 2018, 2019),
        ("Muon optimizer", ["replay"], 2025, 2026),
    ]
    other = make(lib)  # the same inputs: the same ids
    assert other["plan_id"] == first["plan_id"]
    assert [i["item_id"] for i in other["items"]] == [i["item_id"] for i in first["items"]]


def test_reversed_recording_order_gives_the_same_items(lib: Library, tmp_path) -> None:  # type: ignore[no-untyped-def]
    from agent_native_research_library.config import Config

    batch = [
        rec("f1", "R1/RQ2/neg", "failed", 2010, 2012),
        rec("o1", "R1/RQ2/neg", "ok", 2020, None),
        rec("o2", "R1/RQ2/neg", "ok", 2015, 2021),
    ]
    confirmed_pair(lib)
    record(lib, *batch)
    lib2 = Library(Config.model_validate({"library": {"home": str(tmp_path / "h2")}}))
    confirmed_pair(lib2)
    for b in reversed(batch):
        search_receipts.record_many(lib2, LABEL, [b])
    a, b2 = make(lib), refresh.plan(lib2, LABEL, run="R2", cutoff_date=C2)
    assert [i["item_id"] for i in a["items"]] == [i["item_id"] for i in b2["items"]]
    assert windows(a) == [
        ("Muon optimizer", ["retry"], 2010, 2012),
        ("Muon optimizer", ["replay"], 2025, 2026),
    ]


def test_a_cutoff_change_within_a_year_is_a_new_item(lib: Library) -> None:
    confirmed_pair(lib)
    record(lib, rec("a1", "R1/RQ1/main"))
    a, b = make(lib, cutoff_date="2026-11-01"), make(lib)
    assert windows(a) == windows(b)
    assert a["items"][0]["item_id"] != b["items"][0]["item_id"] and a["plan_id"] != b["plan_id"]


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
    assert [p["label"] for p in paper["pins"]] == ["v1"] and paper["highest_pinned_label"] == "v1"
    assert after["plan_id"] != before["plan_id"]  # no receipt changed
    ingest(lib, F.lines_pdf([["a conflicting copy of version nine, other bytes"]]), f"{ARX}v9")
    conflict = make(lib)
    assert conflict["cited_versions"][0]["conflicting_labels"] == ["v9"]
    assert conflict["plan_id"] != after["plan_id"]


def test_written_pins_and_fallback_selections_stay_apart(lib: Library) -> None:
    ingest(lib, F.paper_pdf("v1"), f"{ARX}v1")
    text = f"We build on {ARX}v9 and on {ARX}.\n"  # v9 is not archived; the bare id falls back
    confirmed_pair(lib, survey=text)
    record(lib, rec("a1", "R1/RQ1/main"))
    ingest(lib, F.paper_pdf("v3"), f"{ARX}v3")
    [paper] = make(lib)["cited_versions"]
    [pin] = paper["pins"]
    assert (pin["label"], pin["version_id"], pin["error"]) == ("v9", None, "version_not_archived")
    [fallback] = paper["unpinned"]
    assert fallback["selection_reason"] == "latest_archived" and fallback["version_id"]
    assert paper["highest_pinned_label"] == "v9" and paper["newer_archived"] is False
    assert paper["archived_arxiv_labels"] == ["v1", "v3"]


def test_both_documents_keep_their_own_resolution(lib: Library) -> None:
    ingest(lib, F.paper_pdf("v1"), f"{ARX}v1")
    text = f"We build on {ARX} and on {ARX}v3.\n"
    s = dossiers.save_dossier(
        lib,
        LABEL,
        "survey",
        text,
        cutoff_date=C1,
        confirmed=True,
        checkpoint=True,
        project=LABEL,
        task_id="R1/survey",
    )  # v3 is not archived yet: the bare id falls back to v1, the v3 pin is unresolved
    v3 = ingest(lib, F.paper_pdf("v3"), f"{ARX}v3")
    inv = f"Base survey: {LABEL} {s['digest']}\n\n# Inventory\n\n{text}"
    dossiers.save_dossier(
        lib,
        LABEL,
        "problem_inventory",
        inv,
        cutoff_date=C1,
        confirmed=True,
        checkpoint=True,
        base_survey=f"{s['revision']}:{s['digest']}",
        project=LABEL,
        task_id="R1/survey",
    )  # the same selectors now resolve to v3
    record(lib, rec("a1", "R1/RQ1/main"))
    first = make(lib)
    [paper] = first["cited_versions"]
    pins = {(p["in"][0], p["version_id"], p["error"]) for p in paper["pins"]}
    assert pins == {("survey", None, "version_not_archived"), ("inventory", v3["version_id"], None)}
    assert sorted(u["in"][0] for u in paper["unpinned"]) == ["inventory", "survey"]
    assert len({u["version_id"] for u in paper["unpinned"]}) == 2  # v1 and v3 selections
    assert all(len(x["in"]) == 1 for x in paper["pins"] + paper["unpinned"])
    assert paper["highest_pinned_label"] == "v3" and paper["newer_archived"] is False
    assert make(lib) == first  # stable on repeat


def test_an_arxiv_alias_registered_later_lists_the_paper(lib: Library) -> None:
    from agent_native_research_library.schemas import Namespace, PaperIdentifier, PaperRecord

    doi = "10.5555/refresh.alias"
    rec_ = PaperRecord(
        identifiers=[PaperIdentifier(namespace=Namespace.DOI, value=doi)], source="crossref"
    )
    pid = lib.registry.upsert_paper(rec_, "t").paper_id
    confirmed_pair(lib, survey=f"We build on doi:{doi}.\n")
    record(lib, rec("a1", "R1/RQ1/main"))
    before = make(lib)
    assert before["cited_versions"] == []
    both = PaperRecord(
        identifiers=[
            PaperIdentifier(namespace=Namespace.DOI, value=doi),
            PaperIdentifier(namespace=Namespace.ARXIV, value="2402.54321"),
        ],
        source="crossref",
    )
    assert lib.registry.upsert_paper(both, "t").paper_id == pid
    after = make(lib)
    [paper] = after["cited_versions"]
    assert paper["paper_id"] == pid and paper["arxiv_ids"] == ["2402.54321"]
    assert paper["newer_archived"] is None and after["plan_id"] != before["plan_id"]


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
