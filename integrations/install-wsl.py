"""Install a single-user WSL deployment with a Windows DirectML helper and Codex stdio."""

import argparse
import json
import os
import pwd
import shutil
import subprocess
import tomllib
from pathlib import Path

import yaml

from agent_native_research_library.config import load_config

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / ".venv/bin"
HOME = Path.home()


def run(*args: str | Path) -> str:
    return subprocess.check_output(args, text=True).strip()  # noqa: S603 - no shell


def register(path: Path, config: Path) -> None:
    login = pwd.getpwuid(os.getuid()).pw_name
    args = [
        "--distribution",
        os.environ["WSL_DISTRO_NAME"],
        "--user",
        login,
        "--cd",
        "~",
        "--exec",
        "/usr/bin/env",
        f"RESEARCH_LIBRARY_CONFIG={config}",
        str(BIN / "research-library-mcp"),
    ]
    old = path.read_bytes() if path.exists() else b""
    entry = tomllib.loads(old.decode()).get("mcp_servers", {}).get("research-library")
    if entry is not None:
        if entry.get("command") == "wsl.exe" and entry.get("args") == args:
            return
        raise SystemExit(f"Existing research-library registration differs in {path}")
    addition = (
        '\n[mcp_servers.research-library]\ncommand = "wsl.exe"\nargs = '
        + json.dumps(args, ensure_ascii=False)
        + "\nstartup_timeout_sec = 45\n"
    )
    tomllib.loads(old.decode() + addition)
    path.parent.mkdir(parents=True, exist_ok=True)
    if old:
        with path.with_suffix(".toml.before-anrl").open("xb") as backup:
            backup.write(old)
    with path.open("ab") as f:
        f.write(addition.encode())


def install_service(config: Path) -> None:
    units = HOME / ".config/systemd/user"
    units.mkdir(parents=True, exist_ok=True)
    unit = units / "anrl-wsl-worker.service"
    if unit.exists() and not unit.read_text().startswith("# Managed by install-wsl.py"):
        raise SystemExit(f"Refusing to replace {unit}")
    env = json.dumps(f"RESEARCH_LIBRARY_CONFIG={config}", ensure_ascii=False).replace("%", "%%")
    exe = json.dumps(str(BIN / "research-library"), ensure_ascii=False).replace("%", "%%")
    unit.write_text(f"""# Managed by install-wsl.py
[Unit]
Description=Research Library WSL worker
StartLimitIntervalSec=0

[Service]
UMask=0077
Environment={env}
ExecStart=:{exe} worker
Restart=on-failure
RestartSec=10
TimeoutStopSec=180

[Install]
WantedBy=default.target
""")


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=HOME / ".config/research-library/config.yaml"
    )
    parser.add_argument("--home", type=Path, default=HOME / ".local/share/anrl/library")
    parser.add_argument("--windows-dir", type=Path)
    parser.add_argument("--codex-config", type=Path)
    ns = parser.parse_args()
    user = Path(
        run("wslpath", "-u", run("powershell.exe", "-NoProfile", "-Command", "$env:USERPROFILE"))
    )
    dest = (ns.windows_dir or user / "AppData/Local/anrl").absolute()
    config = ns.config.absolute()
    dest.mkdir(parents=True, exist_ok=True)
    uv = dest / "uv.exe"
    if not uv.exists():
        uv = Path(shutil.which("uv.exe") or uv)
    if not uv.is_file():
        raise SystemExit("Install Windows uv.exe on PATH or in --windows-dir")
    python = dest / "venv/Scripts/python.exe"

    def win(path: Path) -> str:
        return run("wslpath", "-w", path.absolute())

    if not python.exists():
        run(uv, "venv", "--python", "3.12", win(dest / "venv"))
    source = ROOT / "services/directml"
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
    script = dest / "ocr.py"
    if not config.exists():
        config.parent.mkdir(parents=True, exist_ok=True)
        inbox = user / "ANRL-Inbox"
        inbox.mkdir(exist_ok=True)
        with config.open("x") as f:
            yaml.safe_dump(
                {
                    "library": {"home": str(ns.home.absolute()), "import_dirs": [str(inbox)]},
                    "ragflow": {"enabled": False},
                    "native": {
                        "directml_python": str(python),
                        "directml_script": win(script),
                        "timeout_s": 600,
                        "memory_mb": 4096,
                    },
                },
                f,
            )
    cfg = load_config(config)
    if cfg.native.directml_python != python or cfg.native.directml_script != win(script):
        raise SystemExit(f"Align DirectML paths in {config} with {dest} first")
    print(run(python, "-I", win(source / "ocr.py"), "--probe", str(cfg.native.directml_device)))
    shutil.copyfile(source / "ocr.py", script.with_suffix(".new"))
    script.with_suffix(".new").replace(script)
    install_service(config)
    run("systemctl", "--user", "daemon-reload")
    run("systemctl", "--user", "enable", "anrl-wsl-worker.service")
    run("systemctl", "--user", "restart", "anrl-wsl-worker.service")
    register(ns.codex_config or user / ".codex/config.toml", config)
    print(f"Installed {config}. Restart Windows Codex.")


if __name__ == "__main__":
    main()
