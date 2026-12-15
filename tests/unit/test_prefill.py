"""Offline host traces. No real searches or model calls."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from pydantic import ValidationError

from agent_native_research_library import mcp_server, prefill, search_receipts, survey_intake
from agent_native_research_library.config import load_config
from agent_native_research_library.research_policy import research_policy
from agent_native_research_library.worker import Worker
from tests.conftest import make_pdf

NOW = datetime(2025, 1, 2, tzinfo=UTC)
ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ["ordinary-research-survey", "research-prefill", "deep-research", "novelty-check"]


@pytest.mark.parametrize("explicit", [None, 3, 5, 18])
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


async def test_policy_mcp(lib, monkeypatch):
    monkeypatch.setattr(mcp_server, "_lib", lib)
    async with Client(mcp_server.mcp) as client:
        for w in WORKFLOWS:
            res = await client.call_tool("get_research_policy", dict(main_model="gpt", workflow=w))
            assert res.data["workflow"] == w and res.data["scout"]["max_parallel"] == (
                5 if w == WORKFLOWS[0] else 16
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
