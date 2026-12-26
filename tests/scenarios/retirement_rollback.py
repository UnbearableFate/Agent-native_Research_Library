"""Offline matched-set switch: protocol 4 -> 5 -> restore -> roll forward.

Arguments: bin directories of the isolated baseline and candidate wheel environments.
Only the disposable original is restored. No post-switch work is created or discarded.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

ROOT = Path(__file__).resolve().parents[2]
BASELINE = "fbf21e8"


async def check(binary, protocol):
    async with Client(StdioTransport(str(binary), [], env=dict(os.environ))) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert len(names) == 32 and "acquisition" in names
        await client.call_tool("search_local", dict(query="rollback", local_only=True))
        hints = await client.call_tool(
            "get_research_policy", dict(main_model="fixture", workflow="research-prefill")
        )
        assert hints.data["acquisition"]["protocol"] == protocol
        return names


INIT = """
from agent_native_research_library.acquisition import ledger
from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library
lib=Library(load_config())
"""
OPEN = """
ledger.install(lib,lib.registry.library_id())
scope=ledger.Scope(project='demo',workflow='research-prefill',question='topic',cutoff='2025-01-01')
run=ledger.open_run(lib,'fixture','matched','task',scope)
ledger.observe(lib,run,'turn','main',None,17)
print(lib.registry.library_id())
"""
PROBE = """
with ledger.transaction(lib) as c:
    assert c.execute('SELECT estimated FROM accounts').fetchall()[0][0]==17
    assert c.execute('SELECT count(*) FROM runs').fetchone()[0]==1
"""


def python(binary, body):
    return subprocess.run(
        [str(binary / "python"), "-I", "-c", INIT + body],
        text=True,
        capture_output=True,
        timeout=60,
    )


def rehearse(home: Path, baseline: Path, candidate: Path) -> None:
    os.chdir(home)
    os.environ.clear()
    os.environ.update(HOME=str(home), PATH="/usr/bin:/bin", LANG="C.UTF-8")
    current = home / "current"
    config = current / "config.yaml"
    policy = home / ".config/research-library/user.yaml"
    policy.parent.mkdir(parents=True)
    policy.write_text(
        json.dumps(
            dict(
                agents=dict(scout=dict(max_parallel=1)),
                research=dict(
                    providers=[],
                    token_budget=1000,
                    workflows={"research-prefill": {"min_papers": 2}},
                ),
            )
        )
    )
    policy.chmod(0o600)
    for directory, bin_dir in [("before", baseline), ("after", candidate)]:
        bundle = home / directory
        bundle.mkdir(mode=0o700)
        (bundle / "bin").symlink_to(bin_dir)
        (bundle / "config.yaml").write_text(json.dumps({"library": {"home": str(bundle / "data")}}))
        (bundle / "config.yaml").chmod(0o600)
        for file in [
            Path("integrations/research-library.md"),
            *(p.relative_to(ROOT) for p in ROOT.glob("skills/*/*.md")),
        ]:
            dest = bundle / file
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(
                subprocess.check_output(["git", "-C", str(ROOT), "show", f"{BASELINE}:{file}"])
                if directory == "before"
                else (ROOT / file).read_bytes()
            )
    for profile in ("claude", "codex", "pi"):
        for skill in (home / "after/skills").iterdir():
            link = home / profile / "skills" / skill.name
            link.parent.mkdir(parents=True, exist_ok=True)
            link.symlink_to(current / "skills" / skill.name)
    initial = None
    for step, directory in enumerate(("before", "after", "before", "after")):
        staging = home / "switch"
        staging.symlink_to(home / directory)
        staging.replace(current)
        clients = [x for x in home.glob("*/skills/*") if x.is_symlink()]
        assert len(clients) == 12 and all(
            (link / "SKILL.md").resolve(strict=True).is_relative_to(home / directory)
            for link in clients
        )
        assert config.resolve() == home / directory / "config.yaml"
        os.environ["RESEARCH_LIBRARY_CONFIG"] = str(config.resolve(strict=True))
        protocol = 4 if directory == "before" else 5
        if step == 0:
            opened = python(baseline, OPEN)
            assert opened.returncode == 0, opened.stderr
            library_id = opened.stdout.strip()
            shutil.copytree(home / "before/data", home / "after/data")
        elif step == 1:
            assert "wrong installation" in python(candidate, PROBE).stderr
            subprocess.run(
                [
                    str(candidate / "research-library-host"),
                    "upgrade-ledger",
                    "--expected-library",
                    library_id,
                    "--offline",
                ],
                check=True,
                timeout=60,
            )
        result = python((current / "bin").resolve(strict=True), PROBE)
        assert result.returncode == 0, result.stderr
        mismatch = python(candidate if protocol == 4 else baseline, PROBE)
        assert mismatch.returncode and "wrong installation" in mismatch.stderr, mismatch.stderr
        names = asyncio.run(check(current / "bin/research-library-mcp", protocol))
        initial = initial or names
        assert names == initial
        print(
            directory,
            protocol,
            len(names),
            "tools, 12 skills, preserved task, mismatched writer denied",
        )


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        rehearse(Path(tmp), Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve())
