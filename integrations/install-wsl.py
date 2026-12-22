"""Compatibility entry point for a WSL native-only install. Prefer research-library deploy."""

import argparse
import os
import tempfile
from pathlib import Path

import yaml

from agent_native_research_library.deployment import deploy
from agent_native_research_library.deployment_config import ROOT
from agent_native_research_library.settings import parse


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--home", type=Path)
    parser.add_argument("--windows-dir", type=Path)
    parser.add_argument("--codex-config", type=Path)
    ns = parser.parse_args()
    if not os.environ.get("WSL_DISTRO_NAME"):
        parser.error("Run inside WSL")
    defaults = parse((ROOT / "config/default.yaml").read_bytes())
    paths = {
        key: str(value.absolute())
        for key, value in {
            "config": ns.config,
            "library": ns.home,
            "windows_helper": ns.windows_dir,
            "codex_config": ns.codex_config,
        }.items()
        if value
    }
    host = Path(paths.get("config", defaults["paths"]["config"])).expanduser()
    if host.exists():
        current = parse(host.read_bytes())
        if current.get("ragflow", {}).get("enabled", True):
            parser.error("For an existing semantic installation use research-library deploy")
        library = current.get("library", {})
        paths.setdefault("library", library.get("home", defaults["paths"]["library"]))
        paths["imports"] = library.get("import_dirs", [])
    settings = dict(
        paths=paths,
        services={"semantic": False},
        gpu={"directml": True},
        clients={"codex": True, "claude": False},
    )
    with tempfile.TemporaryDirectory() as directory:
        source = Path(directory) / "wsl.yaml"
        source.write_text(yaml.safe_dump(settings))
        deploy(source, dry_run=False, publish=False, refresh=False)
    print(f"Installed {host}. Restart Windows Codex.")


if __name__ == "__main__":
    main()
