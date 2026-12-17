import asyncio
import os
import sys
from pathlib import Path

import pytest
from fastmcp import Client

from agent_native_research_library import mcp_server
from agent_native_research_library.acquisition import binding, ledger, supervisor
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
    with pytest.raises(LibraryError, match="project denied"):
        binding.bind(lib, installed, {"other"})
    with pytest.raises(LibraryError, match="explicit prefill"):
        binding.bind(lib, installed.model_copy(update={"workflow": "research-prefill"}), {"demo"})
    one = binding.bind(lib, installed, {"demo"})
    assert not one["providers"]
    yesterday = installed.model_copy(update={"cutoff": "2020-01-01", "topic": "other"})
    old = binding.bind(lib, yesterday, {"demo"})
    resumed = binding.bind(lib, yesterday.model_copy(update={"cutoff": None}), {"demo"})
    assert resumed["run"] == old["run"] and resumed["cutoff"] == "2020-01-01"
    with pytest.raises(LibraryError, match="binding too large"):
        binding.request(lib, installed.model_copy(update={"exclusions": ["a" * 34000]}))
    other = binding.bind(lib, installed.model_copy(update={"public_arxiv": True}), {"demo"})
    assert one["run"] != other["run"] and other["providers"] == ["arxiv"]
    b, _ = supervisor.attach(lib, one["run"])
    b.usage("a", "main", ledger.Usage(inputs=1001, outputs=0))
    assert binding.bind(lib, installed, {"demo"})["stop"] == "budget_reached"
    b.cancel()
    with pytest.raises(LibraryError, match="cancelled"):
        binding.bind(lib, installed, {"demo"})


@pytest.mark.asyncio
async def test_bind_across_clients(lib, installed):
    binary = Path(sys.executable).parent / "research-library-host"
    p = await asyncio.create_subprocess_exec(
        binary,
        "serve",
        "--skill-project",
        "demo",
        env={k: v for k, v in os.environ.items() if k != "RESEARCH_LIBRARY_CONFIG"},
    )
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
                assert info["host_connected"] and not info["scout_dispatch"]
                run = info["run"]
                await client.call_tool(
                    "acquisition", dict(run=run, command=dict(op="local", query="graph"))
                )
                status = (
                    await client.call_tool(
                        "acquisition", dict(run=run, command=dict(op="progress"))
                    )
                ).data
                assert status["local_checked"]
                return run, info["resumed"]

        results = await asyncio.gather(turn("full"), turn("full"), turn("research"))
        assert len({r for r, _ in results}) == 1 and sum(v for _, v in results) == 2
    finally:
        p.terminate()
        await asyncio.wait_for(p.wait(), 10)
