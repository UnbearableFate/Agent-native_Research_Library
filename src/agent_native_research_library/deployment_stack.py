"""Prepare pinned model services and bootstrap a private, loopback-only stack."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx

from .deployment_config import ROOT, Plan, output


def write(path: Path, body: str, mode: int = 0o600) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing to replace symlink {path}")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=path.parent) as directory:
        tmp = Path(directory) / "new"
        tmp.write_text(body)
        tmp.chmod(mode)
        tmp.replace(path)


def run(*args: str | Path, env: dict[str, str] | None = None) -> None:
    subprocess.run(args, check=True, env=env, cwd=ROOT, stdout=sys.stderr)  # noqa: S603


def stack_settings(cfg: Plan) -> dict[str, str]:
    p, svc = cfg.paths, cfg.services
    rf = svc.ragflow
    return dict(
        RAGFLOW_STACK_DIR=p.stack,
        RESEARCH_LIBRARY_SECRETS=p.secrets,
        LIB_COMPOSE_ENV=p.compose_env,
        LIB_COMPOSE_PROJECT=svc.project,
        LIB_ACCELERATOR=cfg.accelerator,
        LIB_GPU_ID=str(cfg.gpu.device),
        LIB_WSL_LIB=p.wsl_lib,
        LIB_MODEL_ENV=p.model_env,
        LIB_MODELS_DIR=p.models,
        LIB_MINERU_HOME=p.mineru,
        LIB_RAGFLOW_API_PORT=str(rf.port),
        LIB_RAGFLOW_ADMIN_PORT=str(rf.admin_port),
        LIB_RAGFLOW_WEB_PORT=str(rf.web_port),
        LIB_RAGFLOW_EMAIL=rf.email,
        LIB_RAGFLOW_API=f"http://127.0.0.1:{rf.port}/api/v1",
        LIB_EMBED_PORT=str(svc.embedding.port),
        LIB_EMBED_DTYPE=svc.embedding.dtype,
        LIB_EMBED_BATCH_SIZE=str(svc.embedding.batch_size),
        LIB_MINERU_WINDOW=str(svc.mineru.window),
        MEM_LIMIT=str(rf.memory_mb * 1024**2),
    )


def ready(cfg: Plan) -> bool:
    svc = cfg.services
    try:
        with httpx.Client(timeout=5, trust_env=False) as http:
            info = http.get(f"http://127.0.0.1:{svc.embedding.port}/healthz").json()
            if info["status"] != "ok" or info["golden"]["status"] != "ok":
                return False
            runtime = info["runtime"]
            vendor = (
                "cpu"
                if info["device"] == "cpu"
                else ("amd" if "rocm" in runtime["torch"] else "nvidia")
            )
            if vendor != cfg.gpu.vendor or info["fingerprint"]["dtype"] != svc.embedding.dtype:
                return False
            return http.get(f"http://127.0.0.1:{svc.ragflow.port}/api/v1/system/version").is_success
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return False


def wait_ready(cfg: Plan) -> None:
    deadline = time.monotonic() + cfg.services.startup_timeout
    while not ready(cfg):
        if time.monotonic() >= deadline:
            raise RuntimeError("RAGFlow or the selected embedding runtime failed its health check")
        time.sleep(4)


def configure_stack(cfg: Plan, refresh: bool) -> str:
    paths = cfg.paths
    stack = Path(paths.stack)
    marker = stack / "deployment.json"
    settings = stack_settings(cfg)
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("LIB_", "COMPOSE_"))
        and k not in {"EMBED_API_KEY", "MINERU_API_KEY", "RAGFLOW_API_KEY", "DEVICE", "DOC_ENGINE"}
    }
    env.update(settings, LIB_ENABLE_REGISTER="0", LIB_EMBED_GOLDEN_WRITE="0")
    env["ANRL_STACK_ENV"] = os.devnull  # the profile alone places this stack, not the host file
    env.update(ANRL_DOCKER=cfg.deployment.docker, ANRL_DISTRO=cfg.deployment.distribution)
    docker = ROOT / "scripts/docker.sh"
    stack_cmd = ROOT / "scripts/stack.sh"
    bootstrap = (sys.executable, ROOT / "scripts/bootstrap_ragflow.py")
    golden = stack / "embedding-golden/specter3-golden.json"
    secrets = Path(paths.secrets)
    has_key = secrets.exists() and any(
        line.startswith("RAGFLOW_API_KEY=") and line.partition("=")[2].strip()
        for line in secrets.read_text().splitlines()
    )
    if marker.exists() and json.loads(marker.read_text()) != settings and not refresh:
        raise ValueError("Stack configuration changed. Use --refresh-stack during maintenance")
    if cfg.accelerator == "rocm":
        env["LIB_KFD_GID"] = str(Path("/dev/kfd").stat().st_gid)
        env["LIB_DRI_GID"] = str(next(Path("/dev/dri").glob("renderD*")).stat().st_gid)
    if not refresh and has_key and golden.exists() and ready(cfg):
        running = output(
            docker,
            "ps",
            "--filter",
            f"label=com.docker.compose.project={cfg.services.project}",
            "--format",
            '{{.Label "com.docker.compose.service"}}',
            env=env,
        )
        if not {"ragflow-cpu", "mineru", "embedding"} <= set(running.splitlines()):
            raise RuntimeError(
                "Expected model services are missing. Check the Compose project and use --refresh-stack"
            )
        run(*bootstrap, "--check", env=env)
        if not marker.exists():
            write(marker, json.dumps(settings, indent=2))
        return "verified"
    run(docker, "info", "--format", "{{.ServerVersion}}", env=env)
    run(docker, "compose", "version", env=env)
    if not has_key and not golden.exists():
        volumes = output(
            docker,
            "volume",
            "ls",
            "--filter",
            f"label=com.docker.compose.project={cfg.services.project}",
            "--quiet",
            env=env,
        )
        if volumes:
            raise ValueError(
                "Existing Compose volumes found without credentials or golden vectors. Restore the stack settings or select a fresh project"
            )
    if has_key and not golden.exists():
        raise ValueError("Restore the existing golden vectors before reusing an index")
    if not has_key and marker.exists():
        raise ValueError("Missing API key for an existing stack. Restore the secrets file")
    run(stack_cmd, "init", env=env)
    if (
        not golden.exists()
        or not Path(paths.model_env).exists()
        or not (Path(paths.models) / "specter3-base/REVISION").exists()
        or not (Path(paths.mineru) / "models").exists()
    ):
        if cfg.accelerator != "nvidia" and (
            not golden.exists() or not Path(paths.model_env).exists()
        ):
            run(ROOT / "services/rocm/install.sh", env=env)
        run(ROOT / "scripts/download_models.sh", env=env)
    if not (stack / "embedding-src/agent_native_research_library/embedding/server.py").exists():
        run(stack_cmd, "freeze-embedding", env=env)
    if not has_key:
        try:
            run(
                stack_cmd,
                "up",
                env={
                    **env,
                    "LIB_ENABLE_REGISTER": "1",
                    "LIB_EMBED_GOLDEN_WRITE": "0" if golden.exists() else "1",
                },
            )
            wait_ready(cfg)
            run(*bootstrap, env=env)
        finally:
            # Registration is open only for the first account. Always remount golden read-only.
            run(stack_cmd, "up", env=env)
    else:
        run(stack_cmd, "up", env=env)
    wait_ready(cfg)
    if has_key:
        run(*bootstrap, env=env)
    run(*bootstrap, "--check", env=env)
    write(marker, json.dumps(settings, indent=2))
    return "configured"
