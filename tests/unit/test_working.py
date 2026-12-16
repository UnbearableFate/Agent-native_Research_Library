import json

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from agent_native_research_library import autonomy
from agent_native_research_library import draft_ops as d
from agent_native_research_library import mcp_server as mcp
from tests.unit.test_save_pair import LABEL, SURVEY, inventory_of


@pytest.fixture
def operator(lib, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(mcp, "_lib", lib)
    path = tmp_path / ".config/research-library/autonomy.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            dict(
                library_id=lib.registry.library_id(),
                projects=["survey"],
                drafts=True,
                working=True,
                cache=True,
            )
        )
    )
    return path


async def test_live_grant(lib, operator):
    target = dict(library_id=lib.registry.library_id(), project="survey")
    with lib.registry.read() as c:
        assert not d.installed(c)
    d.install(lib, target["library_id"])
    server = mcp.create_server(["full", "dossier-write"])
    async with Client(server, mode="legacy") as a, Client(server, mode="legacy") as b:
        assert "stage_dossier" not in mcp._groups["research"]

        async def stage(role, text):
            result = (
                await a.call_tool("stage_dossier", dict(target=target, role=role, text=text))
            ).data
            return {k: result[k] for k in ["handle", "digest"]}

        survey = await stage("survey", SURVEY)
        assert (await a.call_tool("audit_dossier", dict(label=LABEL, text=SURVEY))).data[
            "digest"
        ] == survey["digest"]
        inventory = await stage("inventory", inventory_of(SURVEY))
        request = dict(
            **target,
            task_id="base",
            operation_id="one",
            label=LABEL,
            survey=survey,
            inventory=inventory,
            expected_inventory=0,
            expected_survey=0,
            cutoff_date="2026-01-01",
        )
        with pytest.raises(ToolError, match="invalid_stage"):
            await b.call_tool("save_draft_pair", dict(request=request))
        result = (await a.call_tool("save_draft_pair", dict(request=request))).data
        assert not result["inventory"]["confirmed"]
        d._stages.clear()
        assert (await b.call_tool("draft_receipt", dict(target=target, operation_id="one"))).data[
            "receipt"
        ] == result
        assert (await a.call_tool("save_draft_pair", dict(request=request))).data == result
        operator.write_text("{")
        assert autonomy.load(lib)[0] == "invalid"
        with pytest.raises(ToolError, match="not_authorized"):
            await a.call_tool("save_draft_pair", dict(request=request))
