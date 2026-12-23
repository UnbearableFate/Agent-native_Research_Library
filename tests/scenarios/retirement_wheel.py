"""Run with an isolated wheel-only interpreter (-I). Stdio probes, not live clients."""

import asyncio
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from importlib.util import find_spec
from pathlib import Path

from fastmcp import Client
from fastmcp.client.transports import StdioTransport

from agent_native_research_library import PROTOCOL
from agent_native_research_library.acquisition import bridge, ledger, policy, transfer
from agent_native_research_library.config import load_config
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.library import Library
from agent_native_research_library.worker import Worker


async def probe(home, body):
    for old in ("novelty_import", "prefill", "foreground", "session_cache"):
        assert find_spec("agent_native_research_library." + old) is None
    os.chdir(home)
    os.environ.clear()
    os.environ.update(HOME=str(home), PATH="/usr/bin:/bin", LANG="C.UTF-8")
    bin = Path(sys.executable).parent
    cfg = home / "library.yaml"
    os.environ["RESEARCH_LIBRARY_CONFIG"] = str(cfg)
    settings = {
        "library": {
            "home": str(home / "library"),
            "import_dirs": [str(home / "library/acquisition-v2/staging")],
        },
    }
    cfg.write_text(json.dumps(settings))
    cfg.chmod(0o600)
    lib = Library(load_config())
    lid = lib.registry.library_id()
    cfg = home / ".config/research-library/user.yaml"
    cfg.parent.mkdir(parents=True)
    settings = {"agents": {"scout": {"max_parallel": 2}}}
    settings["research"] = dict(
        providers=["arxiv", "doi"],
        token_budget=1000,
        workflows={"research-prefill": {"min_papers": 2}},
    )
    cfg.write_text(json.dumps(settings))
    cfg.chmod(0o600)
    ledger.install(lib, lid)

    def cli(*args):
        return subprocess.run(
            [str(bin / "research-library"), *args], capture_output=True, timeout=30
        )

    assert cli("prefill", "schema").returncode == 2
    assert json.loads(cli("acquisition", "status", "--json").stdout)["protocol"] == PROTOCOL == 4
    assert policy.capabilities(lib)["installed"]
    full = None
    for label, profiles in [
        ("Claude", {"full": 32}),
        ("Codex", {"full": 32}),
        ("Pi", {"core": 7, "intake": 5, "research": 12, "novelty": 7}),
    ]:
        b = bridge.Bridge(
            lib,
            lambda: bridge.Principal("fixture", label, PROTOCOL),
            "test",
            ledger.Scope(
                project="demo",
                workflow="research-prefill",
                question="topic",
                cutoff="2025-01-01",
                providers=["arxiv", "doi"],
            ),
        )
        assert b.status()["operational"]
        names = set()
        for profile, n in profiles.items():
            transport = StdioTransport(
                str(bin / "research-library-mcp"),
                [] if profile == "full" else ["--profile", profile],
                env=dict(os.environ),
            )
            async with Client(transport) as client:
                tools = {t.name for t in await client.list_tools()}
                assert len(tools) == n and not names & tools and "stage_dossier" not in tools
                names.update(tools)
                if "search_local" in tools:
                    await client.call_tool("search_local", dict(query="topic", local_only=True))
                if "get_progress" in tools:
                    await client.call_tool(
                        "get_progress", dict(project="demo", task_prefix="fixture")
                    )
                if "get_novelty_state" in tools:
                    await client.call_tool(
                        "get_novelty_state", dict(project="demo", evidence_mode="local_only")
                    )
                if "acquisition" in tools:
                    old = await client.call_tool(
                        "get_research_policy", dict(main_model="fixture"), raise_on_error=False
                    )
                    assert old.is_error
                    hints = await client.call_tool(
                        "get_research_policy",
                        dict(main_model="fixture", workflow="research-prefill"),
                    )
                    assert hints.data["acquisition"]["protocol"] == 4

                    async def call(**command):
                        return await client.call_tool(
                            "acquisition", dict(run=b.run, command=command), raise_on_error=False
                        )

                    assert (await call(op="holdings")).data["scope"] == "metadata_only"
                    doi = "doi:10.1234/wheel"
                    key = (
                        await call(
                            op="screen",
                            work={"identifier": doi, "title": "Offline example"},
                            reason="minority",
                        )
                    ).data["key"]
                    item = (await call(op="progress")).data["items"][0]
                    assert not item["job"] and item["intake"] == "pending"
                    b.tick()
                    if label == "Claude":
                        transfer.deliver(
                            lib,
                            b.run,
                            key,
                            doi,
                            body,
                            hashlib.blake2b(body, digest_size=32).hexdigest(),
                        )
                        item = (await call(op="progress")).data["items"][0]
                        assert item["intake"] == "accepted" and item["job"]
                        assert Worker(lib).run_once([item["job"]])
                        b.tick()
                        assert (await call(op="progress")).data["items"][0]["intake"] == "archived"
                    else:
                        assert (await call(op="progress")).data["items"][0]["state"] == "reused"
                    assert (await call(op="read", key=key)).is_error
                    grants = [ledger.reserve(lib, b.run, "review", "opus-5.5@claude")]
                    grants.extend(
                        ledger.reserve(lib, b.run, "review_scout", "haiku-5.5") for _ in range(2)
                    )
                    try:
                        ledger.reserve(lib, b.run, "review_scout", "haiku-5.5")
                    except LibraryError as err:
                        assert err.code == "queue_scout"
                    else:
                        raise AssertionError("pool overrun")
                    for hold in reversed(grants):
                        ledger.reconcile(lib, hold, confirmed_unlaunched=True)
                    b.usage("main", "main", None)
                    b.usage("later", "main", None, 1001)
                    assert (await call(op="holdings")).is_error
                    assert not (await call(op="progress")).is_error
        if full is None:
            full = names
        assert names == full
        print(label, profiles, "ok")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        asyncio.run(probe(Path(tmp), Path(sys.argv[1]).read_bytes()))
