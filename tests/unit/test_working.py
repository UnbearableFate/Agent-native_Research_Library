import json

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from agent_native_research_library import draft_ops as d
from agent_native_research_library import mcp_server as mcp
from agent_native_research_library.registry import Registry
from tests.unit.test_save_pair import LABEL, SURVEY, inventory_of


@pytest.fixture
def operator(lib, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(mcp, "_lib", lib)
    path = tmp_path / ".config/research-library/config.yaml"
    lib.cfg._source = path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            dict(
                library=lib.cfg.library.model_dump(mode="json"),
            )
        )
    )
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("existing", [False, True])
def test_upgrade_working_receipts(tmp_path, existing, monkeypatch):
    from pathlib import Path

    from agent_native_research_library import registry as module

    previous = tmp_path / "previous/migrations"
    previous.mkdir(parents=True)
    for sql in Path(module.__file__).with_name("migrations").glob("*.sql"):
        if int(sql.name[:4]) < 16:
            (previous / sql.name).symlink_to(sql)
    path = tmp_path / "registry.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(module.resources, "files", lambda _: previous.parent)
        old = Registry(path)
    target = d.Target(library_id=old.library_id())
    with old.write() as c:
        if existing:
            c.execute(
                "CREATE TABLE autonomy_v1(library, project, kind, op, fingerprint, payload, PRIMARY KEY(library,project,kind,op))"
            )
            c.execute(
                "INSERT INTO autonomy_v1 VALUES(?,?,?,?,?,?)",
                (target.library_id, target.project, "draft", "one", "digest", '{"revision":4}'),
            )
    with pytest.raises(module.LibraryError, match="previous_uid"):
        Registry(path)
    registry = Registry(path, previous_uid=old.actor_uid)
    with registry.read() as c:
        assert d.lookup(c, target, "draft", "one", "digest") == (
            {"revision": 4} if existing else None
        )
        assert c.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


async def test_untrusted_hints_are_not_defaults(lib, operator):
    lib.cfg.agents.scout.models = ["custom"]
    operator.chmod(0o644)
    async with Client(mcp.create_server(["full"])) as client:
        result = (
            await client.call_tool(
                "get_research_policy", dict(main_model="test", workflow="deep-research")
            )
        ).data
    assert result["acquisition"]["hints"] == "startup_only_not_authorized"
    assert not result["review"]["allow_scout"]
    assert result["scout"]["models"] == ["custom"] and not result["scout"]["max_parallel"]
    assert lib.cfg.agents.review.allow_scout


async def test_capabilities(lib, operator):
    for profiles, mode, available in [
        (["full"], "legacy", False),
        (["full", "dossier-write"], "legacy", True),
        (["full", "dossier-write"], "2026-07-28", False),
    ]:
        async with Client(mcp.create_server(profiles), mode=mode) as client:
            result = (
                await client.call_tool(
                    "get_research_policy", dict(main_model="test", workflow="deep-research")
                )
            ).data
            assert result["staging_available"] == available
            assert ("stage_dossier" in result["supported"]) == available


async def test_without_grants(lib, operator):
    target = dict(library_id=lib.registry.library_id(), project="survey")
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
        with pytest.raises(ToolError, match="wrong_library"):
            await a.call_tool("save_draft_pair", dict(request=request | {"library_id": "wrong"}))
