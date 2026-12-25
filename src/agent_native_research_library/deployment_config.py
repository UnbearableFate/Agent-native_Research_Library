"""Resolve trusted installation settings only for the explicit deploy command."""

from __future__ import annotations

import os
import pwd
import re
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from .settings import parse

ROOT = Path(__file__).resolve().parents[2]
Auto = Literal["auto"] | bool
Device = Literal["auto"] | Annotated[int, Field(ge=0)]
Port = Annotated[int, Field(ge=1, le=65535)]
Positive = Annotated[int, Field(gt=0)]
Host = Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")]
Login = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9._-]*$")]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class Deployment(Model):
    docker: Literal["user", "sudo", "wsl-root"]
    mode: Literal["linux", "wsl", "auto"]
    hostname: Host
    username: Login
    distribution: str
    worker: bool
    unit: Annotated[str, Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]*$")]


class Paths(Model):
    library: str
    registry: str | None
    stack: str
    models: str
    mineru: str
    model_env: str
    imports: list[str] | str
    backup: str
    config: str
    secrets: str
    personal: str
    compose_env: str
    bin: str
    units: str
    wsl_lib: str
    windows_home: str
    windows_helper: str
    windows_inbox: str | None
    windows_uv: str
    codex_config: str
    claude: str


class GPU(Model):
    vendor: Literal["auto", "amd", "nvidia", "cpu"]
    device: Device
    directml: Auto
    directml_device: Device


class Ragflow(Model):
    port: Port
    admin_port: Port
    web_port: Port
    email: str
    dataset: Annotated[str, Field(min_length=1)]
    memory_mb: Positive
    max_in_flight: Positive


class Embedding(Model):
    port: Port
    dtype: Literal["bfloat16", "float32"]
    batch_size: Positive


class MinerU(Model):
    window: Positive


class Services(Model):
    semantic: bool
    project: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")]
    startup_timeout: Positive
    ragflow: Ragflow
    embedding: Embedding
    mineru: MinerU


class Clients(Model):
    codex: Auto
    claude: Auto


class Remote(Model):
    enabled: bool
    hostname: Host | None
    username: Login | None
    root: str | None
    config: str | None
    group: Login | None
    backups_env: str | None


class Plan(Model):
    deployment: Deployment
    paths: Paths
    gpu: GPU
    services: Services
    clients: Clients
    remote: Remote

    @property
    def accelerator(self) -> str:
        if self.gpu.vendor == "amd":
            return "rocm-wsl" if self.deployment.mode == "wsl" else "rocm"
        return self.gpu.vendor


def merge(base: dict, overlay: dict) -> dict:
    result = base.copy()
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            value = merge(base[key], value)
        result[key] = value
    return result


def output(*args: str | Path, **kwargs: Any) -> str:
    return subprocess.check_output(args, text=True, timeout=30, **kwargs).strip()  # noqa: S603


def windows_home() -> str:
    path = output(
        "powershell.exe",
        "-NoProfile",
        "-Command",
        "[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); $env:USERPROFILE",
    )
    return output("wslpath", "-u", path)


def resolve_paths(paths: Paths, deployment: Deployment, backend: str, *, remote: bool) -> Paths:
    values = paths.model_dump()
    wsl = deployment.mode == "wsl" and not remote
    if not wsl:
        for key in values:
            if key.startswith("windows_"):
                values[key] = None if key == "windows_inbox" else "auto"
    elif values["windows_home"] == "auto":
        values["windows_home"] = windows_home()
    if values["codex_config"] == "auto":
        values["codex_config"] = (
            "${paths.windows_home}/.codex/config.toml" if wsl else "~/.codex/config.toml"
        )
    if values["claude"] == "auto":
        values["claude"] = shutil.which("claude") or "~/.local/bin/claude"
    refs = {
        "repo": str(ROOT),
        "backend": backend,
        "deployment.username": deployment.username,
        "deployment.hostname": deployment.hostname,
    }

    def expand(value: str, seen: tuple[str, ...] = ()) -> str:
        def replace(match: re.Match[str]) -> str:
            key = match[1]
            if key in refs:
                return refs[key]
            name = key.removeprefix("paths.")
            item = values.get(name)
            if not key.startswith("paths.") or not isinstance(item, str) or item == "auto":
                raise ValueError(f"Unknown path reference {key}")
            if key in seen:
                raise ValueError(f"Cyclic path reference {key}")
            return expand(item, (*seen, key))

        path = re.sub(r"\$\{([^{}]+)\}", replace, value)
        path = os.path.expanduser(path)
        if not os.path.isabs(path) or any(c in path for c in ("\n", "\r", "\0", "${")):
            raise ValueError(f"Expected an absolute deployment path, got {value!r}")
        return os.path.normpath(path)

    for key, value in values.items():
        if key == "imports":
            values[key] = [expand(item) for item in ([value] if isinstance(value, str) else value)]
        elif value is not None and not (key.startswith("windows_") and value == "auto"):
            values[key] = expand(value)
    if wsl and values["windows_inbox"] and values["windows_inbox"] not in values["imports"]:
        values["imports"].append(values["windows_inbox"])
    files = [
        values[key]
        for key in ("config", "registry", "secrets", "personal", "compose_env", "codex_config")
        if values[key]
    ]
    if len(set(files)) != len(files):
        raise ValueError("Configuration, database and credential paths must be distinct")
    return Paths.model_validate(values)


def plan(source: Path | None = None) -> Plan:
    folder = ROOT / "config"
    local = source or folder / "deployment.local.yaml"
    overrides = parse(local.read_bytes()) if source or local.exists() else {}
    defaults = parse((folder / "default.yaml").read_bytes())
    raw = merge(defaults, overrides)
    deploy = Deployment.model_validate(raw["deployment"])
    remote = Remote.model_validate(raw["remote"])
    gpu = GPU.model_validate(raw["gpu"])
    paths = Paths.model_validate(raw["paths"])
    for attr, actual in (
        ("hostname", socket.gethostname()),
        ("username", pwd.getpwuid(os.getuid()).pw_name),
    ):
        expected = getattr(deploy, attr)
        if expected != "auto" and expected != actual:
            raise ValueError(f"Wrong deployment {attr}, expected {expected}")
        setattr(deploy, attr, actual)
    if deploy.distribution == "auto":
        deploy.distribution = os.environ.get("WSL_DISTRO_NAME", "")
    if deploy.mode == "auto":
        deploy.mode = "wsl" if deploy.distribution else "linux"
    wsl = deploy.mode == "wsl"
    actual_distro = os.environ.get("WSL_DISTRO_NAME")
    if wsl and actual_distro and deploy.distribution != actual_distro and not remote.enabled:
        raise ValueError("deployment.distribution differs from the current WSL distribution")
    if deploy.docker == "wsl-root" and not wsl:
        raise ValueError("wsl-root requires WSL")
    if wsl and not deploy.distribution and not remote.enabled:
        raise ValueError("Set deployment.distribution for WSL")
    if deploy.unit == "auto":
        deploy.unit = "anrl-wsl-worker.service" if wsl else "anrl-worker.service"
    if not deploy.unit.endswith(".service"):
        raise ValueError("deployment.unit must end in .service")
    if remote.enabled:
        if not remote.hostname or not remote.root or not remote.config:
            raise ValueError("Remote deployment needs a hostname, root and config")
        if re.fullmatch(r"[0-9.]+", remote.hostname):
            raise ValueError("remote.hostname is a name; put its address into ~/.ssh/config")
        for path in (remote.root, remote.config, remote.backups_env):
            if path is not None and not re.fullmatch(r"/[a-zA-Z0-9._/-]+", path):
                raise ValueError("Expected an absolute remote path without special characters")
    if gpu.vendor == "auto":
        detected = (
            "cpu"
            if remote.enabled
            else output(
                "bash",
                ROOT / "scripts/accelerator.sh",
                env={
                    **os.environ,
                    "LIB_ACCELERATOR": "auto",
                    "LIB_WSL_LIB": os.path.expanduser(paths.wsl_lib),
                },
            )
        )
        if detected in ("rocm", "rocm-wsl"):
            gpu.vendor = "amd"
        elif detected == "nvidia":
            gpu.vendor = "nvidia"
        elif detected == "cpu":
            gpu.vendor = "cpu"
        else:
            raise ValueError("Unexpected accelerator detection result")
    if gpu.device == "auto":
        gpu.device = 0
    if gpu.directml == "auto":
        gpu.directml = wsl and gpu.vendor != "cpu" and not remote.enabled
    if gpu.directml and not wsl:
        raise ValueError("DirectML needs WSL")
    backend = "rocm" if gpu.vendor == "amd" else gpu.vendor
    profile = parse((folder / "profiles" / f"{gpu.vendor}.yaml").read_bytes())
    cfg = Plan.model_validate(merge(merge(defaults, profile), overrides))
    cfg.deployment, cfg.gpu = deploy, gpu
    cfg.paths = resolve_paths(paths, deploy, backend, remote=remote.enabled)
    if cfg.clients.codex == "auto":
        cfg.clients.codex = (
            Path(cfg.paths.codex_config).exists()
            or (wsl and not remote.enabled and shutil.which("codex.exe") is not None)
            or ((not wsl or remote.enabled) and shutil.which("codex") is not None)
        )
    if cfg.clients.claude == "auto":
        cfg.clients.claude = os.access(cfg.paths.claude, os.X_OK)
    rf = cfg.services.ragflow
    if len({rf.port, rf.admin_port, rf.web_port, cfg.services.embedding.port}) != 4:
        raise ValueError("Published service ports must be distinct")
    return cfg
