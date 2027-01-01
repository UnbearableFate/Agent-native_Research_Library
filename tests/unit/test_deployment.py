import json
import os
import runpy
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from agent_native_research_library import cli, deployment, deployment_config, deployment_stack
from agent_native_research_library.deployment_config import plan
from scripts import site_guard

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    source = tmp_path / "site.yaml"

    def config(**overrides):
        raw = {
            "deployment": {"worker": False},
            "gpu": {"vendor": "cpu"},
            "clients": {"codex": False, "claude": False},
            "services": {"semantic": False},
        }
        source.write_text(yaml.safe_dump(deployment_config.merge(raw, overrides)))
        return source

    return config


def apply(source, dry=False):
    return deployment.deploy(source, dry_run=dry, publish=False, refresh=False)


@pytest.mark.parametrize(
    "vendor,mode,backend,dtype",
    [
        ("amd", "linux", "rocm", "bfloat16"),
        ("amd", "wsl", "rocm-wsl", "bfloat16"),
        ("nvidia", "linux", "nvidia", "bfloat16"),
        ("cpu", "linux", "cpu", "float32"),
    ],
)
def test_profiles(site, vendor, mode, backend, dtype, tmp_path):
    cfg = plan(
        site(
            deployment={"mode": mode, "distribution": "demo distro"},
            gpu={"vendor": vendor, "device": 2},
            paths={
                "stack": "~/my stack",
                "windows_home": "~/Windows user",
                "models": "${paths.stack}/weights",
            },
            services={"ragflow": {"port": 19777}, "embedding": {"batch_size": 5}},
        )
    )
    env = deployment_stack.stack_settings(cfg)
    assert env["LIB_ACCELERATOR"] == backend and env["LIB_GPU_ID"] == "2"
    assert env["LIB_EMBED_DTYPE"] == dtype and env["LIB_EMBED_BATCH_SIZE"] == "5"
    assert env["LIB_RAGFLOW_API"] == "http://127.0.0.1:19777/api/v1"
    assert cfg.paths.models == str(tmp_path / "my stack/weights")
    assert cfg.gpu.directml == (mode == "wsl")


def test_auto_detection(site, monkeypatch):
    monkeypatch.setattr(deployment_config, "output", lambda *args, **kwargs: "rocm-wsl")
    monkeypatch.setenv("WSL_DISTRO_NAME", "Lab")
    monkeypatch.setattr(deployment_config, "windows_home", lambda: "/windows/profile")
    cfg = plan(site(gpu={"vendor": "auto"}))
    assert cfg.accelerator == "rocm-wsl"
    assert cfg.paths.windows_helper == "/windows/profile/AppData/Local/anrl"
    assert cfg.paths.imports[-1] == "/windows/profile/ANRL-Inbox"


@pytest.mark.parametrize(
    "section",
    [
        {"deployment": {"hostname": "wrong.example.invalid"}},
        {"deployment": {"username": "not_the_operator"}},
        {"paths": {"stack": "relative"}},
        {"paths": {"models": "${paths.stack}", "stack": "${paths.models}"}},
        {"paths": {"models": "${paths.unknown}"}},
        {"services": {"ragflow": {"port": 8610}}},
        {"services": {"embedding": {"port": 65536}}},
        {"gpu": {"device": -1}},
        {"gpu": {"unknown": 1}},
        {"remote": {"enabled": True}},
        {"remote": {"enabled": True, "hostname": "-oProxyCommand=bad"}},
        {"remote": {"enabled": True, "hostname": "192.0.2.1", "root": "/a", "config": "/b"}},
    ],
)
def test_invalid_before_write(site, section, tmp_path):
    with pytest.raises(ValueError):
        apply(site(**section))
    assert not (tmp_path / ".config").exists()


def test_dry_and_apply(site, tmp_path):
    src = site(
        paths={
            "library": "~/My Library",
            "imports": "~/Input",
            "config": "~/settings/host.yaml",
            "backup": "~/copies",
            "secrets": "~/settings/private.env",
            "personal": "~/settings/user.yaml",
        },
        clients={"codex": True},
    )
    result = CliRunner().invoke(
        cli.app, ["deploy", "--deployment-config", str(src), "--dry-run", "--json"]
    )
    assert result.exit_code == 0 and json.loads(result.stdout)["dry_run"]
    assert sorted(tmp_path.iterdir()) == [src]
    apply(src)
    host = tmp_path / "settings/host.yaml"
    assert host.stat().st_mode & 0o777 == 0o600
    assert yaml.safe_load(host.read_text())["library"]["import_dirs"] == [str(tmp_path / "Input")]
    launcher = tmp_path / ".local/bin/research-library"
    text = launcher.read_text()
    assert "RESEARCH_LIBRARY_SECRETS=" in text and "RESEARCH_LIBRARY_PERSONAL=" in text
    # The CLI honors explicit overrides, including a missing config. MCP stays pinned.
    wrong = subprocess.run(
        [launcher, "backup", "--json"],
        capture_output=True,
        env={**os.environ, "RESEARCH_LIBRARY_CONFIG": str(tmp_path / "missing.yaml")},
    )
    assert wrong.returncode == 1 and b"missing.yaml" in wrong.stderr
    env = {
        key: value for key, value in os.environ.items() if not key.startswith("RESEARCH_LIBRARY_")
    }
    backup = json.loads(subprocess.check_output([launcher, "backup", "--json"], env=env))
    assert Path(backup["path"]).parent == tmp_path / "copies"
    toml = tmp_path / ".codex/config.toml"
    old = toml.read_bytes()
    apply(src)
    assert toml.read_bytes() == old
    with pytest.raises(ValueError, match="library.home"):
        apply(site(paths={"config": "~/settings/host.yaml"}))


def test_windows_move_keeps_other_entries(site, tmp_path):
    src = site(
        deployment={"mode": "wsl", "distribution": "Lab"},
        paths={"windows_home": "~/Windows", "codex_config": "~/client.toml"},
        clients={"codex": True},
    )
    path = tmp_path / "client.toml"
    path.write_text('# keep\n[mcp_servers.other]\ncommand = "test"\n')
    apply(src)
    before = path.read_text()
    src.write_text(src.read_text().replace("Lab", "NewDistro"))
    apply(src)
    assert "# keep" in path.read_text()
    servers = tomllib.loads(path.read_text())["mcp_servers"]
    assert servers["other"]["command"] == "test"
    assert servers["research-library"]["args"][1] == "NewDistro"
    assert "NewDistro" not in before
    path.write_text('[mcp_servers.research-library]\ncommand = "custom"\n')
    with pytest.raises(ValueError, match="Unmanaged"):
        apply(src)


@pytest.mark.parametrize("dry", [True, False])
def test_publish_reports_installer_and_runs_preflight(site, monkeypatch, dry):
    cfg = site(remote=dict(enabled=True, hostname="archive", root="/opt/team", config="/etc/team"))
    calls = []
    monkeypatch.setattr(deployment, "run", lambda *args, **kwargs: calls.append(args))
    result = deployment.deploy(cfg, dry_run=dry, publish=True, refresh=False)
    assert calls == [(ROOT / "scripts/release_site.sh", *(("--check",) if dry else ()))]
    assert result["status"] == ("preflight" if dry else "published")
    assert result["installer"] == "/opt/team/current/SETUP.pyz"


def test_guarded_client(site, monkeypatch, tmp_path):
    monkeypatch.setattr(site_guard, "HOST", "")
    with pytest.raises(RuntimeError, match="ANRL_HOST"):
        site_guard.preflight()
    monkeypatch.setattr(site_guard, "PROFILE", tmp_path / "storage.json")
    with pytest.raises(FileNotFoundError):
        site_guard.storage()
    cfg = site(
        remote={
            "enabled": True,
            "hostname": "archive.example",
            "username": "reader",
            "root": "/srv/release",
            "config": "/etc/site/library.yaml",
        }
    )
    settings = tmp_path / ".config/research-library/client.toml"
    report = apply(cfg, dry=True)
    assert report["client_settings"] == {"path": str(settings), "kept": False}
    assert not settings.parent.exists()
    apply(cfg)
    assert sorted(p.name for p in settings.parent.iterdir()) == ["client.toml"]
    launcher = tmp_path / ".local/bin/research-library-mcp"
    assert launcher.with_name("anrl").read_bytes() == launcher.read_bytes()
    assert launcher.stat().st_mode & 0o777 == 0o700
    commands = []
    monkeypatch.setattr(sys, "argv", ["research-library-mcp"])
    monkeypatch.setattr(os, "execv", lambda path, argv: commands.append(argv))
    runpy.run_path(str(launcher))["main"]()
    assert commands[0][-2] == "reader@archive.example"
    assert "ANRL_ROOT=/srv/release" in commands[0][-1]
    assert "RESEARCH_LIBRARY_CONFIG=/etc/site/library.yaml" in commands[0][-1]
    # A later deploy updates an older launcher and keeps the user's choice of host.
    settings.write_text('host = "elsewhere"\n')
    launcher.write_text(launcher.read_text() + "# older\n")
    assert apply(cfg)["client_settings"]["kept"]
    runpy.run_path(str(launcher))["main"]()
    assert commands[1][-2] == "elsewhere" and "# older" not in launcher.read_text()
    launcher.write_text("unmanaged")
    with pytest.raises(ValueError, match="Unmanaged launcher"):
        apply(cfg)


def test_registration_is_closed_on_bootstrap_failure(site, monkeypatch):
    cfg = plan(site(services={"semantic": True}))
    steps = []

    def run(*args, env):
        if str(args[-1]) == "up":
            steps.append((env["LIB_ENABLE_REGISTER"], env["LIB_EMBED_GOLDEN_WRITE"]))
        if str(args[-1]).endswith("bootstrap_ragflow.py"):
            raise RuntimeError("bootstrap failed")

    monkeypatch.setattr(deployment_stack, "run", run)
    monkeypatch.setattr(deployment_stack, "output", lambda *args, **kwargs: "")
    monkeypatch.setattr(deployment_stack, "wait_ready", lambda *_: None)
    with pytest.raises(RuntimeError, match="bootstrap failed"):
        deployment_stack.configure_stack(cfg, False)
    assert steps == [("1", "1"), ("0", "0")]


def test_registry_configuration_and_safety(site, tmp_path):
    with pytest.raises(ValueError, match="distinct"):
        apply(site(paths={"registry": "${paths.secrets}"}))
    src = site(paths={"registry": "~/db/registry.sqlite3"})
    apply(src)
    host = tmp_path / ".config/research-library/config.yaml"
    assert yaml.safe_load(host.read_text())["library"]["registry_path"] == str(
        tmp_path / "db/registry.sqlite3"
    )
    with pytest.raises(ValueError, match="registry_path"):
        apply(site(paths={"registry": "~/other/registry.sqlite3"}))


def test_no_credential_replacement_on_existing_project(site, monkeypatch):
    cfg = plan(site(services={"semantic": True}))
    calls = []
    monkeypatch.setattr(deployment_stack, "run", lambda *args, **kwargs: calls.append(args))
    monkeypatch.setattr(deployment_stack, "output", lambda *args, **kwargs: "existing-volume")
    with pytest.raises(ValueError, match="Existing Compose volumes"):
        deployment_stack.configure_stack(cfg, False)
    assert all("init" not in call for call in calls)


def test_a_deployment_drops_no_approved_import_directory(site, tmp_path):
    source = site()
    apply(source)
    host = tmp_path / ".config/research-library/config.yaml"
    raw = yaml.safe_load(host.read_text())
    raw["library"]["import_dirs"].append(str(tmp_path / "approved by hand"))
    host.write_text(yaml.safe_dump(raw))
    with pytest.raises(ValueError, match="approved by hand.*paths.imports"):
        apply(source)
    assert yaml.safe_load(host.read_text()) == raw


def test_the_installer_registers_claude_code(tmp_path):
    """`claude mcp add` takes every word after --env as another variable."""
    checkout, calls = tmp_path / "checkout", tmp_path / "calls"
    for name in ("integrations", "skills"):
        shutil.copytree(ROOT / name, checkout / name)
    server = checkout / ".venv/bin/research-library-mcp"
    fake = tmp_path / "bin/claude"
    stub = f'[ "$2" = get ] && exit 1\nprintf "%s\\n" "$@" > {calls}\n'
    for path, body in ((server, ""), (fake, stub)):
        path.parent.mkdir(parents=True)
        path.write_text("#!/bin/sh\n" + body)
        path.chmod(0o755)
    config = tmp_path / "config.yaml"
    config.write_text("{}")
    subprocess.run(  # noqa: S603 -- the shipped installer with a stub on PATH
        [checkout / "integrations/install.sh", "--claude"],
        env={
            "HOME": str(tmp_path),
            "PATH": f"{fake.parent}:/usr/bin:/bin",
            "RESEARCH_LIBRARY_CONFIG": str(config),
        },
        check=True,
        capture_output=True,
    )
    args = calls.read_text().splitlines()
    assert args[:3] == ["mcp", "add", "research-library"]
    assert args[args.index("--env") + 1 :] == [
        f"RESEARCH_LIBRARY_CONFIG={config}",
        "--",
        str(server),
    ]


@pytest.mark.parametrize("unit", sorted((ROOT / "ops/site").glob("*.*")), ids=lambda p: p.name)
def test_units_accept_the_short_and_the_full_host_name(unit):
    lines = [x for x in unit.read_text().splitlines() if x.startswith("ConditionHost=")]
    assert sorted(lines) == ["ConditionHost=|@HOST@", "ConditionHost=|@HOST@.*"]


def test_service_keys_are_no_process_arguments(tmp_path):
    """Any local account can read the arguments of a process, but not its environment."""

    class Compose(yaml.SafeLoader):
        pass

    Compose.add_constructor("!override", lambda loader, node: loader.construct_sequence(node))
    overlay = (ROOT / "compose/docker-compose.override.yml").read_text()
    services = yaml.load(overlay, Compose)["services"]  # noqa: S506 - a safe loader
    for name in ("embedding", "mineru"):
        assert "KEY" not in " ".join(services[name]["command"][3:])
        assert any("API_KEY=${" in line for line in services[name]["environment"])
    server = tmp_path / "mineru/kit/commands/api_server.py"  # shows how MinerU is started
    server.parent.mkdir(parents=True)
    server.write_text(
        "import os, pathlib, sys\n"
        "def main():\n"
        "    raw = pathlib.Path('/proc/self/cmdline').read_text()\n"
        "    print(sys.argv[1:], 'secret' in raw, 'MINERU_API_KEY' in os.environ)\n"
    )
    _, *command = services["mineru"]["command"]
    result = subprocess.run(  # noqa: S603
        [sys.executable, *command[:4]],
        env={"PYTHONPATH": str(tmp_path), "MINERU_API_KEY": "secret"},
        capture_output=True,
        text=True,
        check=True,
    )
    assert result.stdout.strip() == "['--host', '0.0.0.0', '--api-key', 'secret'] False False"
