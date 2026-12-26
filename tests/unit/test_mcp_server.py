from __future__ import annotations

import json

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from typer.testing import CliRunner

from agent_native_research_library import cli, mcp_server
from agent_native_research_library.acquisition import binding
from agent_native_research_library.library import Library

EXPECTED = {
    "get_research_policy",
    "acquisition",
    "audit_dossier",
    "plan_refresh",
    "select_working_pair",
    "plan_working_refresh",
    "record_search_receipt",
    "record_search_receipts",
    "get_progress",
    "get_search_receipts",
    "search_local",
    "find_similar_papers",
    "submit_survey",
    "get_survey_status",
    "get_dossier",
    "list_dossiers",
    "read_paper",
    "get_paper",
    "get_ingestion_status",
    "retry_index",
    "record_access",
    "save_annotation",
    "search_annotations",
    "get_novelty_state",
    "save_claims",
    "save_evidence",
    "save_assessment",
    "save_review",
    "export_review_packet",
    "export_novelty_report",
    "record_research_review",
    "get_research_reviews",
}


@pytest.fixture
def server(lib: Library, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(mcp_server, "_lib", lib)
    return mcp_server.mcp


async def test_tool_discovery_matches_contract(server) -> None:
    async with Client(server) as c:
        tools = {t.name: t for t in await c.list_tools()}
        skipped = await c.call_tool("retry_index", {"version_ids": ["no-such-version"]})
    assert set(tools) == EXPECTED
    for name in ("save_evidence", "save_assessment"):
        assert "expected_claim_revision" in tools[name].input_schema["required"]
    # destructive / maintenance operations are deliberately not exposed to agents: the one retry
    # requeues failed index jobs and cannot force a job that is waiting or held
    assert not {n for n in tools if "delete" in n or "backup" in n}
    assert set(tools["retry_index"].input_schema["properties"]) == {"version_ids", "known_failures"}
    assert skipped.data == {
        "requeued": 0,
        "skipped": {"unknown_version": 1},
        "items": [{"version_id": "no-such-version", "job_id": None, "outcome": "unknown_version"}],
    }


async def test_receipts_advertise_string_hits_but_validate_each_item_independently(server):
    async with Client(server) as client:
        tools = {t.name: t.input_schema["properties"] for t in await client.list_tools()}
        batch = tools["record_search_receipts"]["receipts"]
        assert (batch["minItems"], batch["maxItems"]) == (1, 100)
        assert batch["items"] == tools["record_search_receipt"]["receipt"]
        hits = batch["items"]["properties"]["hits"]
        assert hits["items"]["type"] == "string" and hits["maxItems"] == 50
        good = dict(
            receipt_id="A",
            task_id="study/prefill/topic",
            source="fixture",
            query="Lumen Finch",
            purpose="survey",
            cutoff_date="2024-12-31",
            status="ok",
            count=2,
            hits=["arxiv:2102.09991v1"],
        )
        bad = dict(good, receipt_id="B", hits=[{"identifier": good["hits"][0]}])
        result = (await client.call_tool("record_search_receipts", {"receipts": [bad, good]})).data
        assert result["recorded"] == result["errors"] == 1
        error, success = result["results"]
        assert "hits.0" in error["error"] and "strings" in error["error"] and success["ok"]
        fixed = dict(bad, hits=good["hits"])
        replay = (
            await client.call_tool("record_search_receipts", {"receipts": [fixed, good]})
        ).data
        assert replay["recorded"] == replay["duplicates"] == 1 and not replay["errors"]
        history = (await client.call_tool("get_search_receipts", {"task_prefix": "study"})).data
        assert [r["receipt"]["hits"] for r in history["receipts"]] == [good["hits"]] * 2


async def test_acquisition_cli_and_mcp_share_the_same_protocol(server, lib, monkeypatch, tmp_path):
    runner = CliRunner()
    schema = json.loads(runner.invoke(cli.app, ["acquisition", "schema"]).stdout)
    assert schema["protocol"] == 5
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    calls = []

    def bind(library, spec):
        assert library is lib
        calls.append(spec)
        return {"protocol": spec.protocol, "resumed": spec.existing_only}

    monkeypatch.setattr(binding, "request", bind)
    spec = dict(op="bind", workflow="research-prefill", topic="demo", existing_only=True)
    path = tmp_path / "command.json"

    def apply(command):
        path.write_text(json.dumps(command))
        return runner.invoke(cli.app, ["acquisition", "apply", "auto", str(path), "--json"])

    async with Client(server) as client:
        tools = {t.name: t for t in await client.list_tools()}
        branches = tools["acquisition"].input_schema["properties"]["command"]["oneOf"]
        options = {b["properties"]["op"]["const"]: b for b in branches}
        assert set(options) == set(schema["command"]["discriminator"]["mapping"])
        assert "holdings" not in options
        assert "protocol" in options["bind"]["required"]
        assert set(options["screen"]["required"]) == {"op", "groups"}
        for command in (
            spec,
            dict(spec, protocol=4),
            {"op": "holdings"},
            {"op": "screen", "reason": "old", "work": {"identifier": "x", "title": "y"}},
        ):
            assert apply(command).exit_code == 1
            with pytest.raises(ToolError):
                await client.call_tool("acquisition", {"run": "auto", "command": command})
        valid = dict(spec, protocol=5)
        with pytest.raises(ToolError, match="bind_requires_auto"):
            await client.call_tool("acquisition", {"run": "aq-label", "command": valid})
        assert not calls
        result = await client.call_tool("acquisition", {"run": "auto", "command": valid})
        assert json.loads(apply(valid).stdout) == result.data == {"protocol": 5, "resumed": True}
        assert len(calls) == 2 and calls[0] == calls[1]


async def test_record_access_roundtrip_and_errors_are_structured(server) -> None:
    async with Client(server) as c:
        r = await c.call_tool(
            "record_access", {"event_id": "m1", "identifier": "arxiv:2402.12345", "action": "cited"}
        )
        assert r.data["recorded"] is True
        with pytest.raises(ToolError, match="invalid_argument"):
            await c.call_tool("record_access", {"event_id": "m2", "identifier": "x", "action": "?"})
        with pytest.raises(ToolError, match="not_found"):
            await c.call_tool("get_paper", {"id_or_alias": "arxiv:2402.99999"})
