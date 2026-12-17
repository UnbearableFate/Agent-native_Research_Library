import json

import httpx
import pytest

from agent_native_research_library.acquisition import ledger, provider, scouts, service, transfer
from agent_native_research_library.acquisition import supervisor as su
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.worker import Worker
from tests.unit.test_acquisition import grant, start  # noqa: F401
from tests.unit.test_acquisition_transfer import add, fake
from tests.unit.test_native_search import pdf_of


@pytest.fixture
def owned(lib, grant):  # noqa: F811 - imported fixture
    ledger.install(lib, lib.registry.library_id())
    return su.enroll(
        lib,
        ledger.Scope(
            project="demo",
            question="study",
            workflow="deep-research",
            cutoff="2025-01-01",
            providers=["arxiv"],
        ),
        ["all:study"],
    )


def test_recovery(lib, owned, monkeypatch):
    assert not su.connected(lib)
    with provider.lock(lib, "owner-pump-v1"):
        assert su.connected(lib)
    service.local(lib, owned.run, "study")
    add(lib, owned.run)
    other = start(lib)
    service.local(lib, other, "study")
    add(lib, other)
    with pytest.raises(LibraryError, match="not hosted"):
        su.attach(lib, other)
    assert su.pending(lib) == [owned.run]
    real = transfer.pump
    transport = fake(pdf_of("The result of interest was reversed in the replication trial."))
    monkeypatch.setattr(transfer, "pump", lambda lib, run: real(lib, run, transport))
    owned.usage("a", "main", ledger.Usage(inputs=1001, outputs=0))
    su.cycle(lib)
    item = owned.status()["progress"]["items"][0]
    assert item["intake"] == "accepted"
    assert Worker(lib).run_once([item["job"]])
    su.cycle(lib)
    assert owned.status()["progress"]["items"][0]["intake"] == "archived"
    assert not su.pending(lib)


def test_paged_discovery(lib, owned, monkeypatch):
    count = []

    def response(req):
        offset = int(req.url.params["start"])
        count.append(offset)
        return httpx.Response(
            200,
            text=f"<feed><totalResults>3</totalResults><startIndex>{offset}</startIndex><entry><id>https://arxiv.org/abs/2101.1234{offset}v1</id><title>Study</title><published>2021-01-01T00:00:00Z</published></entry></feed>",
        )

    real = provider.execute

    def execute(lib, run, key):
        with ledger.transaction(lib) as c:
            c.execute("delete from pacing")
        return real(lib, run, key, httpx.MockTransport(response))

    monkeypatch.setattr(provider, "execute", execute)
    monkeypatch.setattr(scouts.Child, "start", lambda self: None)

    def score(child, n):
        child.bridge.usage(str(len(count)), "scout", ledger.Usage(inputs=20, outputs=2))
        return [True] * n

    monkeypatch.setattr(scouts.Child, "result", score)
    for _ in range(2):
        su.discover(*su.attach(lib, owned.run))
    assert count == [0, 1, 2]
    progress = owned.status()["progress"]
    assert len(progress["items"]) == 3 and progress["usage"]["measured"] == 66
    owned.cancel()
    assert not su.pending(lib)
    with pytest.raises(LibraryError, match="cancelled"):
        su.attach(lib, owned.run)


def test_host_identity(lib, owned, monkeypatch):
    with ledger.transaction(lib) as c:
        c.execute(
            "UPDATE events SET payload=json_set(payload,'$.task','other') WHERE kind='owner_enrolled'"
        )
    with pytest.raises(LibraryError, match="wrong host"):
        su.attach(lib, owned.run)
    with ledger.transaction(lib) as c:
        assert c.execute("select count(*) from runs").fetchone()[0] == 1


def test_gated_child(lib, owned, monkeypatch):
    import sys

    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "fixture")

    def fake_cmd(model, effort):
        report = dict(
            usage=dict(input_tokens=15, output_tokens=2), modelUsage={model: {}}, result="[true]"
        )
        return [
            sys.executable,
            "-I",
            "-c",
            scouts._GATE,
            sys.executable,
            "-I",
            "-c",
            f"print({json.dumps(report)!r})",
        ]

    monkeypatch.setattr(scouts, "sandbox", fake_cmd)
    child = scouts.Child(owned, b"test")
    child.start()
    assert child.result(1) == [True]
    assert owned.status()["progress"]["usage"]["measured"] == 17
    assert not owned.status()["progress"]["live_scouts"]
    monkeypatch.setattr(scouts, "sandbox", lambda *_: ["/no-such-binary"])
    with pytest.raises(LibraryError, match="child already started"):
        child.start()
    with pytest.raises(FileNotFoundError):
        scouts.Child(owned, b"test").start()
    assert not owned.status()["progress"]["live_scouts"]
