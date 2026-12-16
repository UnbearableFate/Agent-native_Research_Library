"""Deterministic transport replay; this does not simulate an LLM's answer."""

from fastmcp import Client

from agent_native_research_library import mcp_server
from tests.scenarios.replay_autonomy import DATA, REPLAY, ColdOverlap, Replay
from tests.unit.test_outline import observations
from tests.unit.test_text_snapshots import import_snapshot


def test_offline_scenarios_are_closed_and_replayable():
    assert {row["id"] for row in DATA["cases"]} <= REPLAY["cases"].keys()
    for key in REPLAY["cases"]:
        host = Replay(key)
        assert host.case["turn"] and host.case["expect"]
        assert bool(host.case["allowed_questions"]) == (key == "limits")
        for response in host.case["tools"]:
            name, args, expected = REPLAY["responses"][response]
            assert host.call(name, args) == expected
        assert host.trace == [REPLAY["responses"][r] for r in host.case["tools"]]
    assert Replay("private").call("search_local", {"query": "Trial"}) == {"error": "unavailable"}
    assert Replay("pause").call("search_local", {"query": "Trial"}) == {"error": "unavailable"}
    screen = Replay("quick")
    assert screen.call("save_assessment", {}) == {"error": "unavailable"}
    assert screen.case["assessment"]["revision"] == 1


def test_cold_overlap_counts_calls_not_assignments():
    provider = ColdOverlap()
    editions = set()
    for route, query in DATA["overlap"]["assignments"]:
        editions.update(provider.search(route, query))
    for edition in editions:
        assert provider.extract(provider.download(edition)) == DATA["sources"][edition]
    assert len(provider.routes) == 3 and len(set(provider.routes)) == 2
    assert provider.downloads == 1 and provider.extracted_bytes == len(
        DATA["sources"]["r2"].encode()
    )


async def test_trial_replay(lib, tmp_path, monkeypatch):
    sources = DATA["sources"]
    pins = {rev: import_snapshot(lib, tmp_path, text, rev) for rev, text in sources.items()}
    monkeypatch.setattr(mcp_server, "_lib", lib)
    before = observations(lib)
    async with Client(mcp_server.create_server(["core"])) as client:
        hits = await client.call_tool("search_local", {"query": "Trial", "local_only": True})
        pid, vid = pins["r2"]
        assert any(hit["version_id"] == vid for hit in hits.data["results"])
        pin = {"paper_id": pid, "version_id": vid, "project": "survey"}
        await client.call_tool("read_paper", {**pin, "outline": True})
        assert observations(lib) == before
        result = await client.call_tool("read_paper", {**pin, "line_start": 2, "line_end": 4})
        assert result.data["locator"] == "L2-L4"
        expected = REPLAY["responses"]["read"][2]
        assert result.data["text"].splitlines() == expected["text"].splitlines()
        assert result.data["read_scope"] == expected["read_scope"]
        assert observations(lib) == before + 1
        with lib.registry.read() as conn:
            rows = conn.execute(
                "SELECT project,read_scope,locator FROM observations WHERE action='read' "
                "AND version_id=? AND event_id LIKE 'read:%'",
                (vid,),
            ).fetchall()
        assert [tuple(row) for row in rows] == [("survey", "sections", "L2-L4")]
