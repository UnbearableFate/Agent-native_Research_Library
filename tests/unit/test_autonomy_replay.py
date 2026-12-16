"""Deterministic transport replay; this does not simulate an LLM's answer."""

import json
from pathlib import Path

from fastmcp import Client

from agent_native_research_library import mcp_server
from tests.unit.test_outline import observations
from tests.unit.test_text_snapshots import import_snapshot

FIXTURE = Path(__file__).parents[1] / "scenarios/autonomy.json"


async def test_trial_replay(lib, tmp_path, monkeypatch):
    scenario = json.loads(FIXTURE.read_text())
    sources = scenario["sources"]
    pins = {rev: import_snapshot(lib, tmp_path, text, rev) for rev, text in sources.items()}
    monkeypatch.setattr(mcp_server, "_lib", lib)
    before = observations(lib)
    async with Client(mcp_server.create_server(["core"])) as client:
        hits = await client.call_tool("search_local", {"query": "Trial", "local_only": True})
        pid, vid = pins["r2"]
        assert any(hit["version_id"] == vid for hit in hits.data["results"])
        pin = {"paper_id": pid, "version_id": vid}
        await client.call_tool("read_paper", {**pin, "outline": True})
        assert observations(lib) == before
        result = await client.call_tool("read_paper", {**pin, "line_start": 2, "line_end": 4})
        assert result.data["locator"] == "L2-L4"
        assert result.data["text"].splitlines() == sources["r2"].splitlines()[1:]
        assert observations(lib) == before + 1
