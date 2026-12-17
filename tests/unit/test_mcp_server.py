from __future__ import annotations

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from agent_native_research_library import mcp_server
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
    "submit_survey",
    "get_survey_status",
    "get_dossier",
    "list_dossiers",
    "read_paper",
    "get_paper",
    "get_ingestion_status",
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
        names = {t.name for t in await c.list_tools()}
    assert names == EXPECTED
    # destructive / maintenance operations are deliberately not exposed to agents
    assert not {n for n in names if "retry" in n or "delete" in n or "backup" in n}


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
