"""Exercise the published artifact as a client with no checkout or installed library."""

import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.build_setup import build

REV = "01" * 20
HOST = socket.gethostname().split(".")[0]
CONFIG = "/etc/demo/library.yaml"


@pytest.fixture
def client(tmp_path):
    home = tmp_path / "user"
    home.mkdir()
    root = tmp_path / "site"
    current = root / "current"
    tools = current / "venv/bin"
    tools.mkdir(parents=True)
    (current / "REVISION").write_text(REV + "\n")
    app = current / "SETUP.pyz"
    build(app, HOST, str(root), CONFIG, REV, str(root / "bin"))
    (tools / "python").write_text("""#!/bin/sh
case "$2" in
  */site_guard.py) test "$3" = reader;;
  */research-library) test "$3 $4" = "doctor --json" || exit 4
    cat "$ANRL_ROOT/doctor.json"; exit "$(cat "$ANRL_ROOT/code")";;
  *) exit 5;;
esac
""")
    (tools / "python").chmod(0o700)
    data = {
        "status": "ok",
        "checks": [
            dict(
                check="library",
                level="ok",
                library_id="test",
                actor={"uid": os.getuid()},
                config_file=CONFIG,
            ),
            dict(check="registry", level="ok", detail="counts"),
        ],
    }
    # No real agent commands, credentials or network.
    for name in ("pi", "codex", "claude"):
        exe = tmp_path / name
        exe.write_text("""#!/bin/sh
set -eu
case "${0##*/}" in
  pi) mkdir -p "$HOME/.pi/agent"; config=$HOME/.pi/agent/mcp.json;;
  claude) test "$3 $4" = "--scope user"; shift 2; config=$HOME/.claude.json;;
  codex) mkdir -p "$HOME/.codex"
    printf '[mcp_servers.research-library]\\ncommand = "%s"\\n' "$5" > "$HOME/.codex/config.toml"
    exit;;
esac
test "$3 $4" = 'research-library --'
printf '{"mcpServers":{"research-library":{"command":"%s"}}}' "$5" > "$config"
""")
        exe.chmod(0o700)

    def run(*flags, agent="pi", code=0, doctor_code=0):
        (root / "doctor.json").write_text(json.dumps(data))
        (root / "code").write_text(str(doctor_code))
        result = subprocess.run(
            [sys.executable, "-I", app, "--agent", agent, *flags],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=30,
            env={
                "HOME": str(home),
                "PATH": f"{tmp_path}:/usr/bin:/bin",
            },
        )
        assert result.returncode == code, (result.stdout, result.stderr)
        return json.loads(result.stdout)

    run.home, run.current, run.data = home, current, data
    return run


@pytest.mark.parametrize("agent", ["pi", "codex", "claude"])
def test_published_setup(client, agent):
    plan = client("--policy", agent=agent)
    assert plan["status"] == "changes_needed" and len(plan["skills"]) == 4
    assert client("--check", "--policy", agent=agent, code=2) == plan
    assert not list(client.home.iterdir())
    result = client("--apply", "--policy", agent=agent)
    assert result["status"] == "configured" and result["connection"] == "not_tested"
    assert result["doctor"]["uid"] == os.getuid()
    target = client.home / (".claude" if agent == "claude" else ".agents") / "skills"
    assert (target / "ordinary-research-survey/acquisition.md").is_file()
    assert not (client.home / ".pi/agent/skills").exists()
    before = {p: p.stat().st_mtime_ns for p in client.home.rglob("*")}
    assert client("--check", "--policy", agent=agent)["status"] == "current"
    assert client("--apply", "--policy", agent=agent)["changes"] == []
    assert before == {p: p.stat().st_mtime_ns for p in client.home.rglob("*")}


@pytest.mark.parametrize("conflict", ["mcp", "site", "launcher", "policy", "skill", "link"])
def test_conflicts_block_before_writes(client, conflict):
    rel, body = {
        "mcp": (".pi/agent/mcp.json", '{"mcpServers":{"research-library":{"command":"other"}}}'),
        "site": (".config/research-library/client.toml", 'host = "other"'),
        "launcher": (".local/bin/anrl", "foreign"),
        "policy": (".pi/agent/AGENTS.md", "# Research Library\nlocal"),
        "link": (".pi/agent/AGENTS.md", ""),
        "skill": (".agents/skills/deep-research/SKILL.md", "foreign"),
    }[conflict]
    path = client.home / rel
    path.parent.mkdir(parents=True)
    if conflict == "link":
        path.symlink_to(client.home / "missing")
    else:
        path.write_text(body)
    before = list(client.home.rglob("*"))
    assert client("--apply", "--policy", code=1)["status"] == "blocked"
    assert list(client.home.rglob("*")) == before
    if conflict != "link":
        assert path.read_text() == body


def test_pi_preserves_split_server_and_backs_up_only_verified_copies(client):
    info = client("--apply")
    pi = client.home / ".pi/agent"
    assert not (pi / "AGENTS.md").exists()
    entries = json.loads((pi / "mcp.json").read_text())
    for profile in ("core", "intake", "research", "novelty"):
        suffix = "" if profile == "core" else "-" + profile
        entries["mcpServers"]["research-library" + suffix] = dict(
            command=info["mcp_command"], args=["--profile", profile]
        )
    (pi / "mcp.json").write_text(json.dumps(entries))
    old = pi / "skills/deep-research"
    shared = Path(info["destination"]) / old.name
    (shared / ".anrl-revision").write_text("a" * 40 + "\n")
    (shared / "SKILL.md").write_text("earlier release")
    shutil.copytree(shared, old)
    (old / "edited").touch()
    assert "conflicting Pi" in client("--apply", code=1)["error"]
    (old / "edited").unlink()
    report = client("--apply")
    assert (Path(report["backup"]) / old.name / "SKILL.md").read_text() == "earlier release"
    assert not old.exists() and (shared / "SKILL.md").read_text() != "earlier release"
    assert json.loads((pi / "mcp.json").read_text()) == entries
    assert client("--check")["status"] == "current"


def test_existing_site_launcher_on_host(client):
    info = client("--apply")
    shared = client.current.parent / "bin/research-library-mcp"
    shared.parent.mkdir()
    shutil.copy2(info["mcp_command"], shared)
    path = Path(info["registration"])
    path.write_text(path.read_text().replace(info["mcp_command"], str(shared)))
    assert client("--check")["mcp_command"] == str(shared)
    shared.write_text("unexpected")
    assert client("--apply", code=1)["status"] == "blocked"


def test_pi_detects_system_policy_and_refuses_drift(client):
    client("--apply", "--policy")
    pi = client.home / ".pi/agent"
    (pi / "AGENTS.md").rename(pi / "APPEND_SYSTEM.md")
    (pi / "AGENTS.md").write_text("personal instructions")
    assert client("--policy", "--check")["status"] == "current"
    (pi / "AGENTS.md").write_text("## Research Library\nkeep local instructions")
    assert "Duplicate" in client("--policy", "--apply", code=1)["error"]
    skill = client.home / ".agents/skills/research-prefill/SKILL.md"
    skill.write_text("edited")
    assert "changed copy" in client("--apply", code=1)["error"]
    assert skill.read_text() == "edited"


@pytest.mark.parametrize("issue", ["config", "uid", "stale", "disk", "keys"])
def test_access_and_release_gates(client, issue):
    lib = client.data["checks"][0]
    if issue == "uid":
        lib["actor"]["uid"] += 1
    elif issue == "config":
        lib["config_file"] = "/other"
    elif issue == "stale":
        (client.current / "REVISION").write_text("a" * 40 + "\n")
    else:
        check = "disk_free" if issue == "disk" else "secret:EMBED_API_KEY"
        client.data["checks"].append(dict(check=check, level="fail"))
        client.data["status"] = "fail"
    if issue == "keys":
        result = client("--apply", doctor_code=1)
        assert result["doctor"]["issues"] == {check: "fail"}
    else:
        assert client("--apply", code=1, doctor_code=int(issue == "disk"))["status"] == "blocked"
        assert not list(client.home.iterdir())
