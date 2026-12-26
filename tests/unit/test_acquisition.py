import concurrent.futures
import subprocess
import sys

import pytest
import yaml

from agent_native_research_library.acquisition import ledger as l
from agent_native_research_library.acquisition import policy as p
from agent_native_research_library.acquisition import service as s
from agent_native_research_library.errors import LibraryError


@pytest.fixture
def grant(lib, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / "library.yaml"
    monkeypatch.setenv("RESEARCH_LIBRARY_CONFIG", str(path))
    lib.cfg._source = path
    lib.cfg.agents.scout.max_parallel = 1
    lib.cfg.library.import_dirs = [p.root(lib) / "staging"]
    path.write_text(yaml.safe_dump(lib.cfg.model_dump(mode="json", exclude={"agents", "research"})))
    path = tmp_path / ".config/research-library/user.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(
        yaml.safe_dump(
            dict(
                agents=lib.cfg.agents.model_dump(),
                research=dict(
                    providers=["arxiv"],
                    token_budget=1000,
                    workflows={"deep-research": dict(min_papers=2)},
                ),
            )
        )
    )
    path.chmod(0o600)
    return path


def start(lib, request="x", task="task"):
    return l.open_run(
        lib,
        "host",
        task,
        request,
        l.Scope(
            project="demo",
            workflow="deep-research",
            question="topic",
            cutoff="2025-01-01",
            providers=["arxiv"],
        ),
    )


@pytest.fixture(name="run")
def run(lib, grant):
    l.install(lib, lib.registry.library_id())
    run = start(lib)
    s.local(lib, run, "topic")
    return run


@pytest.mark.parametrize(
    "replacement",
    [
        "max_tokens: 1",
        "min_fulltext: 2",
        "min_deep_reads: 1",
        "min_papers: true",
        "min_papers: -1",
        "min_papers: 3\n      min_papers: 3",
        "min_papers: &x 3",
    ],
)
def test_denials(lib, grant, replacement):
    grant.write_text(grant.read_text().replace("min_papers: 2", replacement))
    assert p.capabilities(lib)["state"] != "configured"


def test_grants(lib, grant, run):
    assert p.capabilities(lib)["installed"]
    grant.chmod(0o666)
    assert p.capabilities(lib)["state"] == "unsafe_policy"
    grant.chmod(0o600)
    with pytest.raises(LibraryError, match="wrong library"):
        l.install(lib, "wrong")
    grant.unlink()
    assert p.capabilities(lib)["state"] == "absent"
    l.control(lib, run, "cancel")


def test_meter(lib, run):
    other = start(lib, "followup")
    assert start(lib) == run
    l.observe(lib, run, "unknown", "review")
    l.observe(lib, run, "b", "main", estimate=400)
    for v in (30, 30, 40):
        l.observe(lib, other, "a", "scout", l.Usage.pi(dict(input=200, output=v, cacheRead=20)))
    assert s.owner_view(lib, run)["usage"]["measured"] == 260
    l.observe(
        lib,
        run,
        "b",
        "main",
        l.Usage.claude(dict(input_tokens=700, output_tokens=30, cache_creation_input_tokens=10)),
    )
    assert s.owner_view(lib, run)["usage"]["estimated"] == 0
    with pytest.raises(LibraryError, match="budget"):
        l.reserve(lib, other, "scout", "gpt-6-luna")
    l.observe(lib, run, "c", "main", l.Usage(inputs=2, outputs=3, extra_reasoning=2))
    assert s.owner_view(lib, run)["usage"]["observed_overrun"] == 7
    l.observe(lib, run, "b", "main", l.Usage(inputs=1, outputs=3), correction=True)
    assert s.owner_view(lib, other)["stop"] == "budget_reached"
    for _ in range(2):
        s.publish(lib, run, 0, "partial", "budget", [])
    assert s.owner_view(lib, run)["answer"]["summary"] == "partial"


def test_race(lib, run):
    def dispatch(_):
        try:
            return l.reserve(lib, run, "scout", "gpt-6-luna")
        except LibraryError as e:
            assert e.code == "queue_scout"

    with concurrent.futures.ThreadPoolExecutor(4) as e:
        (g,) = filter(None, e.map(dispatch, range(8)))
    with subprocess.Popen([sys.executable, "-c", "import time;time.sleep(5)"]) as proc:
        l.bind(lib, g, proc.pid)
        try:
            with pytest.raises(LibraryError, match="still running"):
                l.reconcile(lib, g)
        finally:
            proc.terminate()
    l.reconcile(lib, g)
    l.reserve(lib, run, "review", "opus-5.5@claude")
    l.reserve(lib, run, "review_scout", "haiku-5.5")
    assert s.owner_view(lib, run)["live_scouts"] == 1
    l.control(lib, run, "cancel")
    with pytest.raises(LibraryError):
        s.publish(lib, run, 0, "no", "", [])


def test_breadth(lib, run):
    group = s.Group(
        basis="judgment",
        reason="topic",
        items=[
            dict(identifier=f"arxiv:2101.1234{i // 2}v{1 + i}", title="証明", year=year, author="A")
            for i, year in enumerate([2021, 2022, 2022])
        ],
    )
    assert s.screen(lib, run, [group])["registered"] == 3
    assert s.owner_view(lib, run)["breadth"]["relevant"] == 1
    with pytest.raises(LibraryError):
        s.publish(lib, run, 1, "partial", "", [])
