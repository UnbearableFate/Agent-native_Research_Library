"""Opt-in wheel test: an actual Claude Scout, synthetic public metadata, disposable library."""

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from agent_native_research_library.acquisition import ledger, supervisor
from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library


def smoke(home):
    claude = (Path.home() / ".local/bin/claude").resolve(strict=True)
    os.environ["HOME"] = str(home)
    binary = home / ".local/bin/claude"
    binary.parent.mkdir(parents=True)
    binary.symlink_to(claude)
    config = home / "library.yaml"
    os.environ["RESEARCH_LIBRARY_CONFIG"] = str(config)
    cfg = dict(
        library=dict(
            home=str(home / "library"), import_dirs=[str(home / "library/acquisition-v2/staging")]
        ),
    )
    config.write_text(json.dumps(cfg))
    config.chmod(0o600)
    lib = Library(load_config(config))
    lid = lib.registry.library_id()
    config = home / ".config/research-library/user.yaml"
    config.parent.mkdir(parents=True)
    cfg = dict(agents=dict(scout=dict(max_parallel=2)))
    cfg["research"] = dict(
        providers=["arxiv"],
        token_budget=900000,
        workflows={"research-prefill": dict(min_papers=10)},
    )
    config.write_text(json.dumps(cfg))
    config.chmod(0o600)
    ledger.install(lib, lid)
    cmd = str(Path(sys.executable).parent / "research-library-host")
    p = subprocess.Popen([cmd, "serve"])
    try:
        for _ in range(100):
            if supervisor.connected(lib):
                break
            time.sleep(0.1)
        out = subprocess.check_output(
            [cmd, "start", "--topic", "graph clustering", "--workflow", "research-prefill"]
        )
        run = json.loads(out.splitlines()[0])["run"]
        b, _ = supervisor.attach(lib, run)
        assert b.status()["operational"]
    finally:
        p.terminate()
        p.wait(timeout=10)
    hits = [
        dict(
            identifier="arxiv:2101.12345v2",
            title="Graph clustering",
            abstract="Community detection in graphs.",
            author="Author",
            published="2021-01-01",
        ),
        dict(
            identifier="arxiv:2101.12346v1",
            title="A medieval cookbook",
            abstract="Historical recipes.",
            author="Author",
            published="2021-01-02",
        ),
    ]
    hits.extend(dict(hits[1], identifier=f"arxiv:2101.1235{i}v1") for i in range(7))
    supervisor.classify(b, "fixture", hits)
    with ledger.transaction(lib) as c:
        assert c.execute("SELECT count(*) FROM grants WHERE ended=1").fetchone()[0] == 2
    state = b.status()["progress"]
    print(state["usage"], state["breadth"], state["live_scouts"])
    assert (
        state["usage"]["measured"] > 0
        and not state["live_scouts"]
        and state["breadth"]["relevant"] == 1
    )
    assert supervisor.pending(lib) == [run]
    subprocess.check_call([cmd, "cancel", run])
    assert not supervisor.pending(lib)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as temp:
        smoke(Path(temp))
