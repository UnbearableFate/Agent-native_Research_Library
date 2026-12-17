"""Switch matched release bundles in a disposable HOME; never use an operator's registry."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport


async def check(transport):
    async with Client(transport) as client:
        names = {tool.name for tool in await client.list_tools()}
        await client.call_tool("search_local", dict(query="rollback", local_only=True))
        return names


def rehearse(home: Path, baseline: Path, candidate: Path) -> None:
    os.chdir(home)
    os.environ.clear()
    os.environ.update(HOME=str(home), PATH="/usr/bin:/bin", LANG="C.UTF-8")
    config = home / ".config/research-library/config.yaml"
    config.parent.mkdir(parents=True)
    current = home / "current"
    config.symlink_to(current / "config.yaml")
    for directory, rev, bin_dir in [("before", "9cc5949", baseline), ("after", "HEAD", candidate)]:
        bundle = home / directory
        bundle.mkdir(mode=0o700)
        (bundle / "bin").symlink_to(bin_dir)
        settings = {"library": {"home": str(home / "isolated")}}
        if directory == "after":
            settings["agents"] = {"scout": {"max_parallel": 0}}
            settings["grants"] = {
                "library_id": "not-this-library",
                "projects": ["fixture"],
                "cache": False,
            }
        (bundle / "config.yaml").write_text(json.dumps(settings))
        (bundle / "config.yaml").chmod(0o600)
        for file in (
            "integrations/research-library.md",
            *(
                f"skills/{s}/SKILL.md"
                for s in (
                    "deep-research",
                    "ordinary-research-survey",
                    "novelty-check",
                    "research-prefill",
                )
            ),
        ):
            target = bundle / file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(
                subprocess.check_output(
                    [
                        "git",
                        "-C",
                        str(Path(__file__).resolve().parents[2]),
                        "show",
                        rev + ":" + file,
                    ]
                )
            )
    for profile in ("claude", "codex", "pi"):
        for skill in (home / "after/skills").iterdir():
            link = home / profile / "skills" / skill.name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(current / "skills" / skill.name)
    initial = None
    for directory in ("before", "after", "before"):
        staging = home / "switch"
        staging.symlink_to(home / directory)
        staging.replace(current)
        links = list(home.glob("*/skills/*"))
        clients = [link for link in links if link.is_symlink()]
        assert len(clients) == 12 and all(
            (link / "SKILL.md").resolve(strict=True).is_relative_to(home / directory)
            for link in clients
        )
        assert config.resolve() == home / directory / "config.yaml"
        transport = StdioTransport(
            str(current / "bin/research-library-mcp"), [], env=dict(os.environ)
        )
        names = asyncio.run(check(transport))
        if directory == "before":
            assert "acquisition" not in names
            if initial is None:
                initial = names
            assert names == initial
        else:
            assert names == initial | {"acquisition"}
        print(directory, len(names), "tools, 12 skill links, local lookup ok")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        rehearse(Path(tmp), Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
