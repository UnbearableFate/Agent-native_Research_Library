import os
import pwd
import sys

import pytest
from fastmcp import Client
from typer.testing import CliRunner

from agent_native_research_library import cli, mcp_server, service
from agent_native_research_library.config import Config
from agent_native_research_library.library import Library, LibraryError


async def test_actor_is_the_login_on_the_executing_host(lib: Library, monkeypatch) -> None:
    monkeypatch.setenv("USER", "not-the-caller")
    monkeypatch.setattr(mcp_server, "_lib", lib)
    expected = {"uid": os.getuid(), "login": pwd.getpwuid(os.getuid()).pw_name}
    checks = service.doctor(lib)["checks"]
    assert next(c for c in checks if c["check"] == "library")["actor"] == expected
    async with Client(mcp_server.create_server(["research"])) as client:
        policy = await client.call_tool(
            "get_research_policy", {"main_model": "test", "workflow": "deep-research"}
        )
        assert policy.data["actor"] == expected

    def unknown(uid):
        raise KeyError(uid)

    monkeypatch.setattr(pwd, "getpwuid", unknown)
    assert lib.actor() == {"uid": os.getuid(), "login": None}


def test_mismatched_uids_rejected_before_initialization(tmp_path, monkeypatch, capsys) -> None:
    home = tmp_path / "unopened"
    cfg = Config.model_validate({"library": {"home": home}})
    monkeypatch.setattr(os, "geteuid", lambda: os.getuid() + 1)
    with pytest.raises(LibraryError) as exc:
        Library(cfg)
    assert exc.value.code == "uid_mismatch" and not home.exists()
    result = CliRunner().invoke(cli.app, ["doctor"])
    assert result.exit_code and "uid_mismatch" in result.stderr
    monkeypatch.setattr(sys, "argv", ["research-library-mcp"])
    with pytest.raises(SystemExit, match="2"):
        mcp_server.main()
    assert "uid_mismatch" in capsys.readouterr().err
