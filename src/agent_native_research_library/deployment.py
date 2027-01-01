"""Apply a deployment plan explicitly, without runtime discovery from a client's cwd."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import tomlkit
import yaml

from .config import DEFAULT_SECRETS, Config
from .deployment_config import ROOT, Plan, merge, output, plan
from .deployment_stack import configure_stack, run, write
from .settings import parse

BIN = Path(sys.executable).parent
MANAGED = "# Managed by research-library deploy"


def win(path: Path) -> str:
    return output("wslpath", "-w", path)


def directml(cfg: Plan) -> dict:
    dest = Path(cfg.paths.windows_helper)
    dest.mkdir(parents=True, exist_ok=True)
    python = dest / "venv/Scripts/python.exe"
    script = dest / "ocr.py"
    source = ROOT / "services/directml"
    if (
        not python.exists()
        or not script.exists()
        or script.read_bytes() != (source / "ocr.py").read_bytes()
    ):
        uv = Path(cfg.paths.windows_uv)
        if cfg.paths.windows_uv == "auto":
            uv = dest / "uv.exe"
            if not uv.exists():
                uv = Path(shutil.which("uv.exe") or uv)
        if not uv.is_file():
            raise ValueError("Set paths.windows_uv or install uv.exe on the Windows PATH")
        if not python.exists():
            run(uv, "venv", "--python", "3.12", win(dest / "venv"))
        run(
            uv,
            "pip",
            "install",
            "--python",
            win(python),
            "--no-deps",
            "-r",
            win(source / "requirements.txt"),
        )
        write(script, (source / "ocr.py").read_text())
    return json.loads(output(python, "-I", win(script), "--probe", str(cfg.gpu.directml_device)))[
        "selected"
    ]


def runtime(cfg: Plan) -> tuple[dict, bool]:
    p, svc = cfg.paths, cfg.services
    path = Path(p.config)
    if path.is_symlink() or (
        path.exists() and (path.stat().st_uid != os.getuid() or path.stat().st_mode & 0o022)
    ):
        raise ValueError(f"Expected a trusted, user-owned runtime configuration at {path}")
    old = parse(path.read_bytes()) if path.exists() else {}
    prior = Config.runtime(old, {})
    if path.exists():
        if prior.home != Path(p.library):
            raise ValueError(
                "Existing library.home differs. Select the matching library or migrate first"
            )
        if (
            prior.ragflow.enabled
            and svc.semantic
            and prior.ragflow.primary_dataset != svc.ragflow.dataset
        ):
            raise ValueError(
                "Existing primary dataset differs. Select the matching dataset or migrate first"
            )
        approved = {str(d.expanduser()) for d in prior.library.import_dirs}
        if dropped := sorted(approved.difference(p.imports)):
            raise ValueError(
                f"{path} approves import directories that paths.imports lacks: "
                f"{', '.join(dropped)}. List them in paths.imports or remove them there first"
            )
    native: dict[str, Any] = {}
    if cfg.gpu.directml:
        helper = Path(p.windows_helper)
        native.update(
            directml_python=str(helper / "venv/Scripts/python.exe"),
            directml_script=win(helper / "ocr.py"),
            directml_device=cfg.gpu.directml_device,
        )
        if not prior.native.directml_python:
            native.update(timeout_s=600, memory_mb=4096)
    elif prior.native.directml_python:
        native.update(directml_python=None, directml_script=None)
    library = dict(home=p.library, import_dirs=p.imports, backup_dir=p.backup)
    if p.registry:
        if path.exists() and prior.registry_file != Path(p.registry):
            raise ValueError("Existing registry_path differs. Migrate the registry first")
        library["registry_path"] = p.registry
    if Path(p.claude).exists() or prior.library.claude_binary:
        library["claude_binary"] = p.claude
    data = merge(old, dict(library=library, native=native, ragflow=dict(enabled=svc.semantic)))
    if svc.semantic:
        data = merge(
            data,
            dict(
                ragflow=dict(
                    base_url=f"http://127.0.0.1:{svc.ragflow.port}",
                    primary_dataset=svc.ragflow.dataset,
                    max_in_flight=svc.ragflow.max_in_flight,
                ),
                embedding=dict(base_url=f"http://127.0.0.1:{svc.embedding.port}"),
            ),
        )
    new = Config.runtime(data, {})
    exclude = {"library": {"backup_dir", "claude_binary"}}
    return data, prior.model_dump(exclude=exclude) != new.model_dump(exclude=exclude)


def environment(cfg: Plan) -> dict[str, str]:
    p = cfg.paths
    env = {"RESEARCH_LIBRARY_CONFIG": p.config}
    if Path(p.secrets) != DEFAULT_SECRETS.expanduser():
        env["RESEARCH_LIBRARY_SECRETS"] = p.secrets
    if Path(p.personal) != (Path.home() / ".config/research-library/user.yaml"):
        env["RESEARCH_LIBRARY_PERSONAL"] = p.personal
    return env


def worker(cfg: Plan, changed: bool) -> None:
    unit = Path(cfg.paths.units) / cfg.deployment.unit

    def quote(value: str) -> str:
        return json.dumps(value, ensure_ascii=False).replace("%", "%%")

    variables = "\n".join("Environment=" + quote(f"{k}={v}") for k, v in environment(cfg).items())
    exe = quote(str(BIN / "research-library"))
    body = f"""{MANAGED}
[Unit]
Description=Research Library worker
StartLimitIntervalSec=0

[Service]
UMask=0077
{variables}
ExecStart=:{exe} worker
Restart=on-failure
RestartSec=10
TimeoutStopSec=180

[Install]
WantedBy=default.target
"""
    previous = unit.read_text() if unit.exists() else ""
    systemctl = ("systemctl", "--user")
    if previous != body:
        changed |= previous.partition("[Service]")[2] != body.partition("[Service]")[2]
        write(unit, body)
        run(*systemctl, "daemon-reload")
    run(*systemctl, "enable", unit)
    run(*systemctl, "restart" if changed else "start", unit.name)
    run(*systemctl, "is-active", unit.name)


def launcher(cfg: Plan, name: str) -> tuple[Path, str]:
    path = Path(cfg.paths.bin) / name
    if cfg.remote.enabled:
        body = (ROOT / "integrations/site_launcher.py").read_text()
        marker = '#!/usr/bin/python3 -I\n"""ANRL site launcher.'
    else:
        marker = "#!/bin/sh\n" + MANAGED
        body = (
            marker
            + "\n"
            + "".join(
                (
                    f'if [ -z "${key}" ]; then export {key}={shlex.quote(value)}; fi\n'
                    if name == "research-library"
                    else f"export {key}={shlex.quote(value)}\n"
                )
                for key, value in environment(cfg).items()
            )
        )
        body += f'exec {shlex.quote(str(BIN / name))} "$@"\n'
    legacy = (
        '#!/bin/sh\nexport RESEARCH_LIBRARY_CONFIG="${RESEARCH_LIBRARY_CONFIG:-'
        + cfg.paths.config
        + '}"\n'
        + f'exec "{BIN / "research-library"}" "$@"\n'
    )
    if path.is_symlink() or (
        path.exists()
        and not path.read_text().startswith(marker)
        and not (name == "research-library" and path.read_text() == legacy)
    ):
        raise ValueError(f"Unmanaged launcher {path}")
    return path, body


def client_settings(cfg: Plan) -> tuple[Path, str]:
    """The user's choice of library host, which the installed site launcher reads."""
    site = cfg.remote
    values = dict(host=site.hostname, user=site.username, root=site.root, config=site.config)
    body = "".join(f'{key} = "{value}"\n' for key, value in values.items() if value)
    return Path("~/.config/research-library/client.toml").expanduser(), body


def registration(cfg: Plan) -> tuple[str, list[str]]:
    if cfg.deployment.mode == "wsl" and not cfg.remote.enabled:
        return "wsl.exe", [
            "--distribution",
            cfg.deployment.distribution,
            "--user",
            cfg.deployment.username,
            "--cd",
            "~",
            "--exec",
            "/usr/bin/env",
            *(f"{k}={v}" for k, v in environment(cfg).items()),
            str(BIN / "research-library-mcp"),
        ]
    return str(Path(cfg.paths.bin) / "research-library-mcp"), []


def codex(cfg: Plan) -> str | None:
    path = Path(cfg.paths.codex_config)
    command, args = registration(cfg)
    if path.is_symlink():
        raise ValueError(f"Refusing to replace symlink {path}")
    doc = tomlkit.parse(path.read_text() if path.exists() else "")
    servers = doc.setdefault("mcp_servers", {})
    entry = servers.get("research-library")
    if entry is not None:
        if entry.get("command") == command and entry.get("args", []) == args:
            return None
        if (
            entry.get("command") != "wsl.exe"
            or not entry.get("args", [])
            or not (
                str(entry["args"][-1]).endswith("/bin/research-library-mcp")
                and "--exec" in entry["args"]
                and any(str(v).startswith("RESEARCH_LIBRARY_CONFIG=") for v in entry["args"])
            )
        ):
            raise ValueError(f"Unmanaged research-library registration in {path}")
        entry.update(command=command, args=args)
    else:
        servers["research-library"] = dict(command=command, args=args, startup_timeout_sec=45)
    body = tomlkit.dumps(doc)
    tomlkit.parse(body)
    return body


def save(path: Path, body: str) -> None:
    if path.exists():
        old = path.read_text()
        if old == body:
            return
        backup = path.with_name(path.name + ".before-deploy")
        if not backup.exists():
            write(backup, old)
    write(path, body)


def deploy(source: Path | None, *, dry_run: bool, publish: bool, refresh: bool) -> dict:
    cfg = plan(source)
    p, remote = cfg.paths, cfg.remote
    report: dict[str, Any] = {
        "dry_run": dry_run,
        "deployment": cfg.deployment.model_dump(),
        "clients": cfg.clients.model_dump(),
    }
    if remote.enabled:
        report.update(remote=remote.model_dump(), publish=publish, bin=p.bin)
        if publish:
            env = {
                **os.environ,
                "ANRL_HOST": str(remote.hostname).split(".")[0],
                "ANRL_ROOT": str(remote.root),
                "ANRL_CONFIG": str(remote.config),
                "ANRL_UNITS": p.units,
            }
            if remote.group:
                env["ANRL_GROUP"] = remote.group
            if remote.backups_env:
                env["ANRL_BACKUPS_ENV"] = remote.backups_env
            run(ROOT / "scripts/release_site.sh", *(["--check"] if dry_run else []), env=env)
            report.update(
                status="preflight" if dry_run else "published",
                installer=f"{remote.root}/current/SETUP.pyz",
            )
            return report
        client, chosen = client_settings(cfg)
        report["client_settings"] = dict(path=str(client), kept=client.exists())
    elif publish:
        raise ValueError("--publish requires an explicit remote site")
    else:
        report.update(
            paths=p.model_dump(),
            gpu=cfg.gpu.model_dump(),
            accelerator=cfg.accelerator,
            services=cfg.services.model_dump(),
        )
        runtime(cfg)  # Validate the target before preparing services.
    launchers = [
        launcher(cfg, name)
        for name in ("anrl" if remote.enabled else "research-library", "research-library-mcp")
    ]
    if cfg.clients.codex:
        codex(cfg)  # Check for conflicts before expensive downloads.
    if not remote.enabled and cfg.deployment.worker:
        unit = Path(p.units) / cfg.deployment.unit
        if unit.is_symlink() or (
            unit.exists()
            and not unit.read_text().startswith((MANAGED, "# Managed by install-wsl.py"))
        ):
            raise ValueError(f"Unmanaged worker unit {unit}")
    if dry_run:
        return report
    if not remote.enabled:
        if cfg.deployment.worker:
            output("systemctl", "--user", "show", "--property=Version")
        if cfg.gpu.directml:
            report["directml"] = directml(cfg)
        if cfg.services.semantic:
            report["stack"] = configure_stack(cfg, refresh)
        data, changed = runtime(cfg)
        for path in [p.library, *p.imports]:
            Path(path).mkdir(mode=0o700, parents=True, exist_ok=True)
        path = Path(p.config)
        if not path.exists() or parse(path.read_bytes()) != data:
            save(path, yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
        if cfg.deployment.worker:
            worker(cfg, changed)
    if remote.enabled and not client.exists():  # An existing file is the user's choice.
        write(client, chosen)
    for path, body in launchers:
        if not path.exists() or path.read_text() != body:
            write(path, body, 0o700)
    if cfg.clients.codex and (toml := codex(cfg)) is not None:
        save(Path(p.codex_config), toml)
    if cfg.clients.claude:
        mcp = Path(p.bin) / "research-library-mcp"
        existing = subprocess.run(  # noqa: S603 - operator-configured CLI
            [p.claude, "mcp", "get", "research-library"], capture_output=True, text=True
        )
        if existing.returncode:
            run(p.claude, "mcp", "add", "--scope", "user", "research-library", "--", mcp)
        elif str(mcp) not in existing.stdout:
            raise ValueError("An existing Claude MCP registration differs")
    return report
