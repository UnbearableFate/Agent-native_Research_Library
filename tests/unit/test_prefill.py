"""Offline host traces. No real searches or model calls."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

from agent_native_research_library import (
    mcp_server,
    novelty,
    prefill,
    search_receipts,
    survey_intake,
)
from agent_native_research_library.config import AgentsConfig, load_config
from agent_native_research_library.research_policy import research_policy
from agent_native_research_library.worker import Worker
from scripts.check_scout_trace import audit
from tests.conftest import make_pdf

NOW = datetime(2025, 1, 2, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ["ordinary-research-survey", "research-prefill", "deep-research", "novelty-check"]


@pytest.mark.parametrize("workflow", WORKFLOWS)
@pytest.mark.parametrize("capacity", [0, 1, 3, 5, 16, 24])
def test_trace_auditor(workflow, capacity):
    limit = min(capacity, 5 if workflow == WORKFLOWS[0] else 16)

    def event(i, action):
        return dict(id=str(i), action=action, caller="main", at=NOW.isoformat())

    log = [event(i, "launch") for i in range(limit)]
    if limit:
        log.append(event(0, "timeout"))
    log.append(event(limit, "wait"))
    with pytest.raises(ValueError, match="capacity"):
        audit([*log, event(limit, "launch")], workflow, capacity, AgentsConfig())
    if limit:
        log.extend([event(0, "cancelled"), event(limit, "launch")])
        log.extend(event(i, "completed") for i in range(1, limit + 1))
    result = audit(log, workflow, capacity, AgentsConfig())
    assert result["peak"].get("main", 0) == limit and not result["unresolved"]


@pytest.mark.parametrize("bad", [0, -1, True, "5"])
def test_invalid_cap(bad):
    with pytest.raises(ValidationError):
        AgentsConfig.model_validate({"scout": {"max_parallel": bad}})


@pytest.mark.parametrize("explicit", [None, 1, 3, 5, 18])
def test_yaml_policy(tmp_path, explicit):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "agents:\n  scout: {models: [demo]"
        + (f", max_parallel: {explicit}" if explicit else "")
        + "}\n"
    )
    agents = load_config(cfg).agents
    for w in WORKFLOWS:
        result = research_policy(agents, "gpt", w)
        assert result["scout"]["max_parallel"] == (explicit or (5 if w == WORKFLOWS[0] else 16))
        assert result["scout_limit_source"] == (
            "explicit_config" if explicit else "workflow_default"
        )
        assert result["scout"]["models"] == ["demo"]
    assert research_policy(agents, "gpt")["scout"]["max_parallel"] == (explicit or 5)
    with pytest.raises(ValueError):
        research_policy(agents, "gpt", "Deep")


@pytest.mark.parametrize("cap", [None, 1, 3, 5])
async def test_policy_mcp(lib, monkeypatch, cap):
    if cap:
        monkeypatch.setattr(
            lib.cfg, "agents", AgentsConfig.model_validate({"scout": {"max_parallel": cap}})
        )
    monkeypatch.setattr(mcp_server, "_lib", lib)
    async with Client(mcp_server.mcp) as client:
        legacy = await client.call_tool("get_research_policy", dict(main_model="gpt"))
        assert legacy.data["scout"]["max_parallel"] == (cap or 5)
        for w in WORKFLOWS:
            res = await client.call_tool("get_research_policy", dict(main_model="gpt", workflow=w))
            assert res.data["workflow"] == w and res.data["scout"]["max_parallel"] == (
                cap or (5 if w == WORKFLOWS[0] else 16)
            )
        with pytest.raises(ToolError):
            await client.call_tool("get_research_policy", dict(main_model="gpt", workflow="bad"))


def start(n=2):
    return dict(
        op="start",
        scope="matrix optimizers",
        exclusions="private material",
        domain="demo",
        cutoff="2025-01-01",
        deadline="2025-01-03T00:00:00Z",
        budget=dict(
            queries=40,
            candidates=100,
            files=4,
            bytes=5000,
            tokens=500,
            retries=2,
            scouts=20,
            downloads=2,
            min_free=1,
            low=2,
            high=5,
            provider_seconds={f"p{i}": 1 for i in range(n)},
        ),
        routes=[
            dict(id=f"r{i}", family="ABC"[i % 3], provider=f"p{i}", query=f"fixture {i}")
            for i in range(n)
        ],
    )


def reserve(i=0, **kw):
    return (
        dict(
            op="reserve",
            id=f"g{i}",
            actor="fixture",
            provider=f"p{i}",
            route=f"r{i}",
            scout=True,
            tokens=10,
            candidates=3,
        )
        | kw
    )


def lead(i=0, v=1, **kw):
    return (
        dict(
            title="Same title",
            source_url=f"https://arxiv.org/abs/2401.{10000 + i}v{v}",
            version_label=f"v{v}",
            abstract="Original abstract",
            tier="core",
            reason="Target mechanism",
            retrieved_at="2025-01-02",
        )
        | kw
    )


def finish(i=0, leads=None, **kw):
    return (
        dict(
            op="finish",
            id=f"g{i}",
            outcome="ok",
            count=len(leads or []),
            leads=leads or [],
            detail="fixture",
            tokens=5,
        )
        | kw
    )


@pytest.fixture
def run(tmp_path, lib):
    root = tmp_path / "runs"
    root.mkdir()

    def call(cmd, run="R", t=0):
        if isinstance(cmd, str):
            cmd = dict(op=cmd, reason="test")
        return prefill.apply(
            lib, root, run, json.dumps(cmd).encode(), now=NOW + timedelta(seconds=t)
        )

    call.root = root
    call.state = lambda: json.loads((root / "R/run.json").read_text())
    call.view = lambda n=1, **kw: prefill.inspect(lib, root, "R", n, **kw)
    return call


def test_parent_gap_and_refresh_recovery(run, lib):
    run(start())
    run(reserve())
    run(finish())
    run("snapshot")
    cmd = start() | dict(parent=dict(run="R", number=1), mode="expand", gap="Prior implementations")
    with pytest.raises(ValueError, match="fresh route"):
        run(cmd, "exp")
    run(cmd | dict(routes=[cmd["routes"][0] | dict(id="extra")]), "exp")
    with pytest.raises(ValueError, match="duplicate route"):
        run(dict(op="extend", reason="repeat", routes=cmd["routes"]), "exp")
    run("snapshot", "exp")
    run(
        start()
        | dict(mode="refresh", parent=dict(run="exp", number=1), routes=[], cutoff="2025-01-02"),
        "fresh",
    )
    run("snapshot", "fresh")
    page = prefill.inspect(lib, run.root, "fresh", 1, section="routes")
    assert {r["id"]: r["since"] for r in page["items"]} == dict(
        r0="2025-01-01", r1=None, extra=None
    )
    assert len(page["parents"]) == 2
    (run.root / "link").symlink_to(run.root / "R")
    with pytest.raises(ValueError, match="symlink"):
        prefill.inspect(lib, run.root, "link", 1)


def test_changed_staging_after_crash(run, lib, monkeypatch):
    run(start())
    run(reserve())
    run(finish(leads=[lead()]))
    run(reserve(1, route=None, candidate="c1", bytes=500, candidates=0))
    path = lib.cfg.library.import_dirs[0] / "stage.pdf"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(make_pdf())

    def crash(*a, **kw):
        raise RuntimeError("before submit")

    with monkeypatch.context() as m:
        m.setattr(survey_intake, "_accept", crash)
        with pytest.raises(RuntimeError):
            run(finish(1, count=None, path=str(path)))
    path.write_bytes(make_pdf("changed"))
    assert run("resume")["counts"]["rejected"] == 1
    intent = run.state()["candidates"]["c1"]["intents"][0]
    assert intent["error"] == "changed_file"
    assert not survey_intake.get_survey_status(lib, intent["submission_id"])["items"]


def test_host_trace(run, lib):
    run(start(18))
    with ThreadPoolExecutor(max_workers=6) as pool:
        assert len(list(pool.map(run, [reserve(i) for i in range(16)]))) == 16
    for i in [16, 17]:
        with pytest.raises(ValueError, match="slot"):
            run(reserve(i))
    assert len(run("resume")["live"]) == 16
    run(finish(0, count=None, outcome="cancelled"))
    run(reserve(16))
    run(finish(16))
    run("pause")
    with pytest.raises(ValueError, match="closed"):
        run(reserve(17))
    run("resume")
    assert run("snapshot")["coverage"]["executed"] == ["r16"]
    run("stop")
    with pytest.raises(ValueError, match="closed"):
        run(reserve(17))
    assert run.view()["counts"] == {}
    assert len(search_receipts.history(lib, "prefill.demo", "R/")["receipts"]) == 2


def test_missing_conflicts_receipts_and_parents(run, lib):
    run(start())
    run(reserve(candidates=60))
    with pytest.raises(ValidationError):
        run(finish(leads=[lead(abstract=None, missing="not supplied")]))
    run(
        finish(
            leads=[lead(i) for i in range(51)]
            + [lead(v=2), lead(55, abstract=None, tier="uncertain", missing="unknown")]
        )
    )
    run(reserve(1))
    run(finish(1, [lead(tier="excluded")]))
    first = run("snapshot")
    assert first["candidates"] == 53 and first["counts"]["uncertain"] == 2
    assert len(run.view(section="grants")["items"][0]["receipt"]["hits"]) == 50
    assert len(run.view(family="B")["items"][0]["screenings"]) == 2
    assert run.view(limit=1)["next_offset"] == 1
    assert len(run.view(offset=1, tier="uncertain")["items"]) == 1
    child = start() | dict(
        mode="refresh", parent=dict(run="R", number=1), routes=[], cutoff="2025-01-02"
    )
    with pytest.raises(ValueError, match="scope"):
        run(child | dict(scope="other"), "new")
    run(child, "new")
    run("snapshot", "new")
    assert (
        prefill.inspect(lib, run.root, "new", 1, section="routes")["items"][0]["since"]
        == "2025-01-01"
    )
    assert len(prefill.listing(lib, run.root)["items"]) == 2
    with pytest.raises(ValidationError):
        prefill.inspect(lib, run.root, "../R", 1)
    (run.root / "R/snapshots/1/run.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="invalid snapshot"):
        prefill.inspect(lib, run.root, "new", 1)


def test_promotion_resume_and_reuse(run, lib, monkeypatch):
    run(start())
    run(reserve())
    run(finish(leads=[lead(), lead(1, tier="uncertain", abstract=None, missing="no abstract")]))
    real = survey_intake._accept

    def crash(*a, **kw):
        real(*a, **kw)
        raise RuntimeError("lost acknowledgement")

    with monkeypatch.context() as m:
        m.setattr(survey_intake, "_accept", crash)
        with pytest.raises(RuntimeError):
            run(dict(op="metadata", candidate="c1", reason="no access"))
    run("resume")
    run(dict(op="metadata", candidate="c2", reason="deferred"))
    for c in run.state()["candidates"].values():
        assert Worker(lib).run_once([c["intents"][0]["job_id"]])
    assert run("snapshot")["counts"]["metadata_only"] == 2
    path = lib.cfg.library.import_dirs[0] / "demo.pdf"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(make_pdf())
    download = reserve(1, route=None, candidate="c1", bytes=500, candidates=0)
    run(download)
    run(finish(1, path=str(path), count=None))
    job = run.state()["candidates"]["c1"]["intents"][1]["job_id"]
    assert Worker(lib).run_once([job])
    assert run("snapshot")["counts"]["archived"] == 1
    assert run.view()["counts"]["metadata_only"] == 2
    assert "reused" in run(download | dict(id="another"), t=2)
    assert run("snapshot")["counts"]["reused"] == 1
    for c in run.view(3)["items"]:
        saved = c["intents"][0]["progress"]
        reads = [
            o["read_scope"]
            for o in lib.registry.observations_for(saved["paper_id"])
            if o["action"] == "read"
        ]
        assert reads == (["abstract_only"] if c["id"] == "c1" else [])
        assert all("note" not in i["payload"] for i in c["intents"])


def test_nine_cells_and_recovered_receipt(run, lib, monkeypatch):
    cmd = start(9)
    for i, r in enumerate(cmd["routes"]):
        r.update(
            provider=f"p{i % 3}", family="AAB BCC CBA".replace(" ", "")[i], query=f"public {i}"
        )
    run(cmd)
    real = search_receipts.record

    def lose(*a):
        real(*a)
        raise RuntimeError("lost")

    for i in range(9):
        run(reserve(i, provider=f"p{i % 3}", actor=f"s{i % 3 if i < 6 else (i + 1) % 3}"), t=i)
        if i == 0:
            with monkeypatch.context() as m:
                m.setattr(search_receipts, "record", lose)
                with pytest.raises(RuntimeError):
                    run(finish(i, [lead()]), t=i)
            run("resume", t=i)
        else:
            run(
                finish(
                    i,
                    **(
                        {"outcome": "not_run", "count": None, "detail": "unavailable"}
                        if i % 3 == 2
                        else {}
                    ),
                ),
                t=i,
            )
    state = run("snapshot", t=10)
    assert state["coverage"]["missing"] == ["r2", "r5", "r8"]
    assert len(search_receipts.history(lib, "prefill.demo", "R/")["receipts"]) == 9
    project = "prefill.demo"
    novelty.save_claims(
        lib,
        project,
        [dict(claim_id="H1.C1", kind="mechanism", text="Private idea", conditions=["condition"])],
        proposal_id="H1",
    )
    result = novelty.save_assessment(
        lib,
        project=project,
        claim_id="H1.C1",
        verdict="no_equivalent_found",
        cutoff_date="2025-01-01",
    )
    assert any("no online search" in w for w in result["warnings"])
    assert "Private idea" not in json.dumps(run.state())


def test_pressure_and_denied_budget_dont_issue_grants(run, lib, monkeypatch):
    run(start())
    run(reserve())
    run(finish(leads=[lead()]))
    cmd = reserve(1, route=None, candidate="c1", bytes=500, candidates=0)
    for n in (5, 2):
        monkeypatch.setattr(lib.registry, "jobs_summary", lambda n=n: {"by_state": {"queued": n}})
        with pytest.raises(ValueError, match="backlog"):
            run(cmd)
        with pytest.raises(ValueError, match="budget"):
            run(reserve(1, tokens=9999))
        assert "g1" not in run.state()["grants"]
    monkeypatch.setattr(lib.registry, "jobs_summary", lambda: {"by_state": {"queued": 1}})
    assert run(cmd)["granted"] == "g1"


def test_trace_review_requires_permission_and_closed_main():
    main = dict(at=NOW.isoformat(), caller="main", id="m", action="launch")
    review = main | dict(caller="reviewer", id="r")
    closed = [main, main | dict(action="completed"), review, review | dict(action="completed")]
    for workflow in ["deep-research", "novelty-check"]:
        for events, agents in [
            ([main, review], AgentsConfig()),
            (closed, AgentsConfig.model_validate({"review": {"allow_scout": False}})),
        ]:
            with pytest.raises(ValueError, match="reviewer"):
                audit(events, workflow, 1, agents)
        assert audit(closed, workflow, 1, AgentsConfig())["peak"] == {"main": 1, "reviewer": 1}


def test_overrun_is_charged_and_closes_admission(run):
    run(start())
    run(reserve())
    result = run(finish(tokens=50))
    assert result["stopped"] and result["overruns"] == {"g0": {"tokens": 40}}
    assert not result["live"] and result["used_or_reserved"]["tokens"] == 50
    with pytest.raises(ValueError, match="closed"):
        run(reserve(1))


@pytest.mark.parametrize("stopped", [True, False])
def test_late_transfer_needs_explicit_drain(run, lib, stopped):
    run(start())
    run(reserve())
    run(finish(leads=[lead()]))
    run(reserve(1, route=None, candidate="c1", bytes=500, candidates=0))
    path = lib.cfg.library.import_dirs[0] / "late.pdf"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(make_pdf())
    with pytest.raises(ValueError, match="closed run"):
        run("drain")
    if stopped:
        run("stop")
    t = 3 if stopped else 86400
    result = run(finish(1, count=None, path=str(path)), t=t)
    assert result["pending_files"] == ["c1"] and not result["live"]
    assert run("snapshot", t=t)["counts"]["pending"] == 1
    result = run("drain", t=t)
    assert not result["pending_files"] and result["counts"]["accepted"] == 1
    assert run("drain", t=t)["used_or_reserved"] == result["used_or_reserved"]
    with pytest.raises(ValueError, match="closed"):
        run(reserve(2), t=t)


def test_conflicting_screen_during_transfer(run, lib):
    run(start())
    run(reserve())
    run(finish(leads=[lead()]))
    run(reserve(2, provider="p0", route=None, candidate="c1", bytes=500, candidates=0), t=2)
    run(reserve(1), t=2)
    run(finish(1, [lead(tier="related")]), t=2)
    result = run(finish(2, count=None, path="/staged/test.pdf"), t=3)
    assert result["deferred_files"] == ["g2"] and result["used_or_reserved"]["bytes"] == 500
    assert not result["live"] and not run.state()["candidates"]["c1"]["intents"]
    assert run.state()["grants"]["g2"]["outcome"] == "ok"


def test_page_quarantine_and_title_only_sightings(run):
    cmd = start()
    cmd["budget"]["retries"] = 0
    run(cmd)
    with pytest.raises(ValueError, match="unknown route"):
        run(reserve(route="unknown"))
    run(reserve())
    title = lead(abstract=None, missing="not provided", tier="uncertain")
    run(finish(leads=[lead(), title | dict(source_url=lead(1)["source_url"])]))
    run(reserve(id="page2", page_after="g0"), t=5)
    bad = lead(2, identifiers=["10.1109/conf.2024.1", "10.1109/journal.2025.2"])
    result = run(finish(id="page2", leads=[title, bad, lead(1)]), t=5)
    assert result["quarantined"] == 1 and not result["live"]
    assert result["used_or_reserved"]["retries"] == 0
    assert run("snapshot", t=6)["counts"]["core"] == 2
    assert run.view(section="grants")["items"][1]["quarantine"][0]["lead"]["title"] == bad["title"]


def test_reserve_does_not_replay_unrelated_pending_work(run, monkeypatch):
    run(start())
    run(reserve())
    run(finish(leads=[lead()]))

    def boom(*a, **kw):
        raise RuntimeError("unavailable")

    with monkeypatch.context() as m:
        m.setattr(survey_intake, "_accept", boom)
        with pytest.raises(RuntimeError, match="metadata committed"):
            run(dict(op="metadata", candidate="c1", reason="pending"))
        assert run(reserve(1))["granted"] == "g1"
    assert run("resume")["counts"]["accepted"] == 1


def test_deadline_budget_and_provider(run):
    cmd = start()
    cmd["budget"]["tokens"] = 15
    run(cmd)
    run(reserve())
    with pytest.raises(ValueError, match="budget"):
        run(reserve(1))
    run(finish(cooldown=10))
    with pytest.raises(ValueError, match="provider"):
        run(reserve(id="again", retry_after="g0"), t=5)
    assert run(reserve(id="again", retry_after="g0"), t=11)["used_or_reserved"]["tokens"] == 15
    assert run("resume", t=86400)["live"] == ["again"]
    with pytest.raises(ValueError, match="expired"):
        run(reserve(1), t=86400)
