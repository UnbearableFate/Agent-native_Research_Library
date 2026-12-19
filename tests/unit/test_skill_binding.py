import asyncio
import json
import sys
from datetime import date
from pathlib import Path

import pytest
import yaml
from fastmcp import Client

from agent_native_research_library import mcp_server
from agent_native_research_library.acquisition import binding, ledger, service, supervisor, transfer
from agent_native_research_library.errors import LibraryError
from tests.unit.test_acquisition import grant as grant


@pytest.fixture
def installed(lib, grant, monkeypatch):
    ledger.install(lib, lib.registry.library_id())
    monkeypatch.setattr(mcp_server, "_lib", lib)
    return binding.Bind(
        op="bind", workflow="deep-research", topic="graph clustering", project="demo"
    )


def test_fences(lib, installed):
    with pytest.raises(LibraryError, match="not reachable"):
        binding.request(lib, installed)
    default = binding.Bind(op="bind", workflow="deep-research", topic=installed.topic)
    assert binding.bind(lib, default)["run"] != binding.bind(lib, installed)["run"]
    with pytest.raises(LibraryError, match="not authorized"):
        binding.bind(lib, installed.model_copy(update={"workflow": "research-prefill"}))
    one = binding.bind(lib, installed)
    assert set(one) == {"protocol", "run", "resumed", "state", "stop", "scope", "delivery"} | {
        "local_checked"
    }
    assert one["delivery"] == ["arxiv"] and one["scope"] == dict(
        project="demo",
        workflow="deep-research",
        topic="graph clustering",
        cutoff=date.today().isoformat(),
        exclusions=[],
    )
    yesterday = installed.model_copy(update={"cutoff": "2020-01-01", "topic": "other"})
    old = binding.bind(lib, yesterday)
    resumed = binding.bind(lib, yesterday.model_copy(update={"cutoff": None}))
    assert resumed["run"] == old["run"] and resumed["scope"]["cutoff"] == "2020-01-01"
    with pytest.raises(LibraryError, match="binding too large"):
        binding.request(lib, installed.model_copy(update={"exclusions": ["a" * 34000]}))
    b, _ = supervisor.attach(lib, one["run"])
    b.usage("a", "main", ledger.Usage(inputs=1001, outputs=0))
    assert binding.bind(lib, installed)["stop"] == "budget_reached"
    b.cancel()
    with pytest.raises(LibraryError, match="cancelled"):
        binding.bind(lib, installed)


def settings_with(grant, sources):
    settings = yaml.safe_load(grant.read_text())
    settings["research"]["providers"] = sources
    grant.write_text(yaml.safe_dump(settings))


def test_delivery_follows_settings(lib, installed, grant):
    first = binding.bind(lib, installed)["run"]
    # A historical binding without an arXiv grant stored no delivery source.
    with ledger.transaction(lib) as c:
        c.execute(
            "UPDATE runs SET spec=json_set(spec,'$.providers',json('[]')) WHERE id=?", (first,)
        )
    embedded = ledger.open_run(
        lib,
        "trusted",
        "task",
        "q",
        ledger.Scope(workflow="deep-research", question="t", cutoff="2025-01-01"),
    )
    service.local(lib, first, "graph")
    work = service.Work(identifier="arxiv:2401.00001v1", title="Study")
    key = service.screen(lib, first, work, "relevant")
    transfer.update(lib, first, key, state="unavailable", error="provider_denied")
    settings_with(grant, ["doi"])
    supervisor.sync(lib)
    # Adding an unrelated source neither retries the arXiv denial nor touches embedded grants.
    assert service.progress(lib, first)["originals"] == dict(ready=0, waiting=0, unavailable=1)
    settings_with(grant, ["arxiv"])
    again = binding.bind(lib, installed)
    assert again["run"] == first and again["resumed"] and again["delivery"] == ["arxiv"]
    assert service.progress(lib, first)["originals"] == dict(ready=0, waiting=1, unavailable=0)
    with ledger.transaction(lib) as c:
        spec = c.execute("SELECT spec FROM runs WHERE id=?", (embedded,)).fetchone()[0]
    assert json.loads(spec)["providers"] == []
    settings_with(grant, ["arxiv", "doi"])
    assert binding.bind(lib, installed)["delivery"] == ["arxiv", "doi"]
    settings_with(grant, ["doi"])
    with pytest.raises(LibraryError, match="revoked"):
        service.progress(lib, first)
    supervisor.sync(lib)
    assert service.details(lib, first)["delivery"] == ["doi"]
    supervisor.attach(lib, first)[0].cancel()
    settings_with(grant, [])
    supervisor.sync(lib)
    with ledger.transaction(lib) as c:
        spec = c.execute("SELECT spec FROM runs WHERE id=?", (first,)).fetchone()[0]
    assert json.loads(spec)["providers"] == ["doi"]  # cancelled runs keep their sources
    with pytest.raises(LibraryError, match="revoked"):
        binding.bind(lib, installed)  # never a fresh run or budget
    with ledger.transaction(lib) as c:
        assert c.execute("SELECT count(*) FROM runs").fetchone()[0] == 2


def test_denial_after_source_added(lib, installed, grant, monkeypatch):
    settings_with(grant, [])
    run = binding.bind(lib, installed)["run"]
    service.local(lib, run, "graph")
    key = service.screen(
        lib, run, service.Work(identifier="arxiv:2401.00001v1", title="Study"), "relevant"
    )
    real = transfer.archived

    def owner_adds_arxiv(*args):
        settings_with(grant, ["arxiv"])
        supervisor.sync(lib)
        return real(*args)

    monkeypatch.setattr(transfer, "archived", owner_adds_arxiv)
    transfer.acquire(lib, run, key)  # read the scope before the source was added
    [item] = service.details(lib, run)["items"]
    assert (item["state"], item["error"]) == ("retry_wait", "provider_denied")
    assert service.progress(lib, run)["originals"]["waiting"] == 1


@pytest.mark.asyncio
async def test_bind_across_clients(lib, installed, monkeypatch):
    assert not binding.reachable(lib)
    binary = Path(sys.executable).parent / "research-library-host"
    p = await asyncio.create_subprocess_exec(binary, "serve")
    try:
        for _ in range(100):
            if supervisor.connected(lib):
                await asyncio.sleep(0.1)
                break
            assert p.returncode is None
            await asyncio.sleep(0.05)

        async def turn(profile):
            async with Client(mcp_server.create_server([profile])) as client:
                info = (
                    await client.call_tool(
                        "acquisition", dict(run="auto", command=installed.model_dump())
                    )
                ).data
                assert info["protocol"] == 4 and info["delivery"] == ["arxiv"]
                run = info["run"]
                await client.call_tool(
                    "acquisition", dict(run=run, command=dict(op="local", query="graph"))
                )
                ready = (
                    await client.call_tool(
                        "acquisition", dict(run=run, command=dict(op="progress"))
                    )
                ).data
                assert set(ready) == {"state", "stop", "ready", "originals"} | {
                    "intake",
                    "index",
                    "errors",
                    "retryable",
                    "next_action",
                }
                status = (
                    await client.call_tool("acquisition", dict(run=run, command=dict(op="details")))
                ).data
                assert status["local_checked"] and "events" not in status
                return run, info["resumed"]

        results = await asyncio.gather(turn("full"), turn("full"), turn("research"))
        assert len({r for r, _ in results}) == 1 and sum(v for _, v in results) == 2
        assert binding.reachable(lib)
        # A 4,000-character CJK topic is far beyond the old 4,096-byte reply buffer.
        wide = installed.model_copy(update={"topic": "混合专家" * 1000})
        assert binding.request(lib, wide)["scope"]["topic"] == wide.topic
        monkeypatch.setattr(binding, "REPLY_LIMIT", 64)
        with pytest.raises(LibraryError, match="binding reply truncated"):
            binding.request(lib, wide)
    finally:
        p.terminate()
        await asyncio.wait_for(p.wait(), 10)
