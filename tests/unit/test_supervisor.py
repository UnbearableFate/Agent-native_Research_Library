import json
from pathlib import Path

import httpx
import pytest
import yaml

from agent_native_research_library.acquisition import ledger, provider, scouts, service, transfer
from agent_native_research_library.acquisition import supervisor as su
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.worker import Worker
from tests.native_fixtures import pdf_of
from tests.unit.test_acquisition import grant, start  # noqa: F401
from tests.unit.test_acquisition_transfer import add, fake
from tests.unit.test_native_extraction import ingest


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


def test_provider_guards_precede_dispatch(lib, owned):
    transport = httpx.MockTransport(lambda req: pytest.fail("denial must not dispatch"))
    with ledger.transaction(lib) as c:
        c.execute("INSERT INTO pacing VALUES ('arxiv', 9999999999, 10)")
    for expected in ("local_required", "source_not_configured"):
        with (
            pytest.raises(LibraryError) as exc,
            provider.request(
                lib,
                owned.run,
                "transfer",
                "https://arxiv.org/pdf/2101.12345",
                transport,
                source="doi",
            ),
        ):
            pytest.fail("denied")
        assert exc.value.code == expected
        service.local(lib, owned.run, "study")
    with ledger.transaction(lib) as c:
        assert not c.execute("SELECT 1 FROM events WHERE kind='dispatch'").fetchone()


def test_pending_excludes_ineligible_and_placeholder(lib, owned):
    service.local(lib, owned.run, "study")
    group = service.Group(basis="judgment", reason="relevant", items=["arxiv:2101.12345"])
    service.screen(lib, owned.run, [group])
    assert su.pending(lib) == [owned.run]
    for state, error in [
        ("ineligible", "outside_cutoff"),
        ("conflict", "metadata_conflict"),
        ("unavailable", "not_found"),
    ]:
        with ledger.transaction(lib) as c:
            c.execute("UPDATE works SET state=?,error=?", (state, error))
        su.sync(lib)
        assert not su.pending(lib)
    with ledger.transaction(lib) as c:
        c.execute("UPDATE works SET state='verified',intake='accepted'")
        ledger.log(
            c,
            owned.run,
            "source_withdrawn",
            key=c.execute("SELECT id FROM works").fetchone()[0],
            reason="withdrawn",
        )
    assert su.pending(lib) == [owned.run]


@pytest.mark.parametrize("state", ["finished", "budget", "estimate", "paused"])
def test_idle_stopped_substitution_is_not_scheduled(lib, owned, state):
    run = owned.run
    assert not su.pending(lib)
    service.local(lib, run, "study")
    group = service.Group(
        basis="judgment",
        reason="relevant",
        items=[dict(identifier="doi:10.1234/article", title="Public study")],
    )
    assert service.screen(lib, run, [group])["registered"] == 1
    with ledger.transaction(lib) as c:
        c.execute("UPDATE works SET state='unavailable',error='not_open'")
    assert su.pending(lib) == [run]
    if state == "finished":
        service.publish(lib, run, service.progress(lib, run)["epoch"], "Done", "No PDF", [])
    elif state == "budget":
        ledger.observe(lib, run, "usage", "main", estimate=1001)
    elif state == "estimate":
        with ledger.transaction(lib) as c:
            c.execute("UPDATE accounts SET spent=995,estimated=5")
    else:
        ledger.control(lib, run, "pause")
    assert not su.pending(lib)


def test_recovery(lib, owned, monkeypatch):
    assert not su.connected(lib)
    with provider.lock(lib, f"owner-pump:{lib.actor_uid}"):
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


def test_operator_selection_keeps_valid_siblings(lib, owned, monkeypatch):
    service.local(lib, owned.run, "study")
    monkeypatch.setattr(scouts.Child, "start", lambda self: None)
    monkeypatch.setattr(scouts.Child, "result", lambda child, n: [True] * n)
    hits = [
        dict(
            identifier=f"arxiv:2101.1234{i}v1",
            title=title,
            author=None,
            published=None,
            abstract="Study",
        )
        for i, title in enumerate([None, "Study"])
    ]
    su.classify(owned, "route", hits)
    [item] = service.details(lib, owned.run)["items"]
    assert item["identifier"] == hits[1]["identifier"] and item["published"] is None
    with ledger.transaction(lib) as c:
        raw = c.execute("SELECT payload FROM events WHERE kind='screened_batch'").fetchone()[0]
        [exc] = json.loads(raw)["exceptions"]
        assert exc["item"] == 0 and exc["outcome"] == "rejected"


def test_shared_editions(lib, owned, monkeypatch):
    def response(req):
        offset = int(req.url.params["start"])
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
    monkeypatch.setattr(scouts.Child, "result", lambda child, n: [True] * n)
    service.local(lib, owned.run, "study")
    # The agent screened two of the operator's editions first, one with other facts.
    agent = [
        service.Work(identifier="arxiv:2101.12340v1", title="study ", year=2021),
        service.Work(identifier="arxiv:2101.12341v1", title="Another study", year=2021),
    ]

    def submit(*items):
        group = service.Group(
            basis="judgment", reason="agent", items=[w.model_dump() for w in items]
        )
        return service.screen(lib, owned.run, [group])

    assert submit(*agent)["registered"] == 2
    keys = [w.key() for w in agent]
    for _ in range(2):
        su.discover(*su.attach(lib, owned.run))
    items = service.details(lib, owned.run)["items"]
    assert [x["key"] for x in items[:2]] == keys and len(items) == 3
    # The first record stays; the operator's compatible day neither rewrites it nor the epoch.
    assert items[0]["published"] is None and items[1]["title"] == "Another study"
    with ledger.transaction(lib) as c:
        conflicts = c.execute("SELECT count(*) FROM events WHERE kind='metadata_conflict'")
        assert conflicts.fetchone()[0] == 1
    result = submit(agent[1].model_copy(update={"year": 2020}), agent[0])
    assert result["exceptions"][0]["code"] == "metadata_conflict" and result["repeat"] == 1
    named = agent[0].model_copy(
        update={"identifier": "arxiv:2101.99999v1", "author": "Alice Adams"}
    )
    assert submit(named)["registered"] == 1
    for same in ("Adams, A.", "A. Adams", ""):
        assert submit(named.model_copy(update={"author": same}))["repeat"] == 1
    result = submit(
        named.model_copy(update={"author": "Bob Brown"}),
        named.model_copy(update={"year": None, "published": "2020-05-01"}),
    )
    assert result["rejected"] == 2
    assert {e["code"] for e in result["exceptions"]} == {"metadata_conflict"}


def test_operator_routes_need_arxiv(lib, owned, grant, monkeypatch, capsys):  # noqa: F811
    settings = yaml.safe_load(grant.read_text())
    settings["research"]["providers"] = []
    grant.write_text(yaml.safe_dump(settings))
    monkeypatch.setattr(su, "checked_library", lambda path: lib)
    monkeypatch.setattr(su, "connected", lambda lib: True)
    argv = ["research-library-host", "start", "--workflow", "deep-research", "--topic", "t"]
    monkeypatch.setattr("sys.argv", [*argv, "--arxiv-query", "all:t"])
    with pytest.raises(SystemExit):
        su.main()
    assert "arxiv_not_configured" in capsys.readouterr().err
    with ledger.transaction(lib) as c:
        assert c.execute("SELECT count(*) FROM runs").fetchone()[0] == 1  # no handle minted


def test_health_names_a_source_that_refuses_the_host(lib, owned, monkeypatch, capsys):
    monkeypatch.setattr(su, "checked_library", lambda path: lib)
    monkeypatch.setattr("sys.argv", ["research-library-host", "health"])
    su.main()
    assert json.loads(capsys.readouterr().out)["refused_by"] == {}
    service.local(lib, owned.run, "study")
    add(lib, owned.run)
    transfer.pump(lib, owned.run, httpx.MockTransport(lambda req: httpx.Response(403)))
    su.main()
    assert list(json.loads(capsys.readouterr().out)["refused_by"]) == ["oaipmh.arxiv.org"]


@pytest.mark.parametrize("status", [503, 403])
def test_explicit_retry(lib, owned, monkeypatch, status):
    responses = iter(
        [
            httpx.Response(status),
            httpx.Response(
                200, text="<feed><totalResults>0</totalResults><startIndex>0</startIndex></feed>"
            ),
        ]
    )
    real = provider.execute

    def execute(lib, run, key):
        with ledger.transaction(lib) as c:
            c.execute("delete from pacing")
        return real(lib, run, key, httpx.MockTransport(lambda req: next(responses)))

    monkeypatch.setattr(provider, "execute", execute)
    with pytest.raises(LibraryError, match="search failed"):
        su.discover(*su.attach(lib, owned.run))
    for _ in range(2):
        su.discover(*su.attach(lib, owned.run), retry_failed=True)
    with ledger.transaction(lib) as c:
        assert c.execute("SELECT count(*) FROM routes").fetchone()[0] == 2


def test_schema_guard(lib, owned):
    path = lib.cfg._source
    assert su.checked_library(path).registry.library_id() == lib.registry.library_id()
    with lib.registry.read() as c:
        c.execute("delete from schema_migrations where version=1")
        c.commit()
    with pytest.raises(LibraryError) as exc:
        su.checked_library(path)
    assert exc.value.code == "migration_required"


def test_stale(lib, owned):
    import subprocess

    name = su.policy.read(lib)[1].scout.models[0]
    token = ledger.reserve(lib, owned.run, "scout", name)
    with pytest.raises(LibraryError, match="queue scout"):
        su.capacity(owned)
    with subprocess.Popen(["sleep", "10"], start_new_session=True) as p:
        ledger.bind(lib, token, p.pid)
        p.terminate()
    assert su.capacity(owned) == 1


@pytest.mark.parametrize("started", [False, True])
def test_cancel_frees_the_slot_of_a_scout_that_is_gone(lib, owned, started):
    import subprocess

    from agent_native_research_library.acquisition import host

    token = ledger.reserve(lib, owned.run, "scout", su.policy.read(lib)[1].scout.models[0])
    if started:
        with subprocess.Popen(["sleep", "30"], start_new_session=True) as p:
            ledger.bind(lib, token, p.pid)
            p.kill()
    assert host.cancel(lib, owned.run) == []
    with ledger.transaction(lib) as c:
        assert not c.execute("SELECT 1 FROM grants WHERE ended=0").fetchone()


def test_a_task_with_no_holding_costs_no_registry_read_per_work(lib, owned, monkeypatch):
    service.local(lib, owned.run, "study")
    for i in range(3):
        add(lib, owned.run, f"2101.1234{i}v1")
    ingest(lib, pdf_of("A study the library holds."), "arxiv:2101.12340v1")
    with ledger.transaction(lib) as c:
        c.execute("UPDATE works SET state='unavailable',error='not_found'")
    asked = []
    monkeypatch.setattr(
        transfer, "holdings", lambda lib, work, *a: asked.append(work.identifier) or []
    )
    su.sync(lib)
    assert asked == ["arxiv:2101.12340v1"]


def test_tasks_take_turns(lib, owned):
    other = su.enroll(lib, ledger.Scope(**owned_scope(lib, owned) | {"question": "another"}), [])
    for run in (owned.run, other.run):
        service.local(lib, run, "study")
        add(lib, run)
    assert su.pending(lib) == [owned.run, other.run]
    with ledger.transaction(lib) as c:
        ledger.log(c, owned.run, "dispatch", work_key="k", mode="transfer", provider="arxiv")
    assert su.pending(lib) == [other.run, owned.run]


def owned_scope(lib, owned):
    with ledger.transaction(lib) as c:
        return ledger.access(lib, c, owned.run, "explore")["scope"].model_dump()


def test_the_host_ends_when_its_settings_changed(lib, owned, monkeypatch):
    def changed(_):
        raise LibraryError("restart_required", "settings changed")

    monkeypatch.setattr(su, "sync", changed)
    with pytest.raises(LibraryError, match="settings changed"):
        su.cycle(lib)


def test_sibling_and_budget(lib, owned, monkeypatch):
    cfg = Path.home() / ".config/research-library/user.yaml"
    cfg.write_text(cfg.read_text().replace("max_parallel: 1", "max_parallel: 2"))
    service.local(lib, owned.run, "study")
    monkeypatch.setattr(scouts.Child, "start", lambda s: None)

    def score(child, n):
        if n == 8:
            raise ValueError("bad sibling")
        owned.usage("a", "scout", ledger.Usage(inputs=1200, outputs=0))
        return [True]

    monkeypatch.setattr(scouts.Child, "result", score)
    hits = [
        dict(
            identifier="arxiv:2101.12345v2",
            title="Study",
            author="A",
            published="2021-01-01",
            abstract="study",
        )
    ] * 9
    with pytest.raises(ValueError, match="bad sibling"):
        su.classify(owned, "key", hits)
    cfg.write_text(cfg.read_text().replace("token_budget: 1000", "token_budget: 2000"))
    ledger.extend(lib, owned.run)
    monkeypatch.setattr(scouts.Child, "result", lambda child, n: [False] * n)
    su.classify(owned, "key", hits)
    assert len(owned.status()["progress"]["items"]) == 1


def test_other_route(lib, owned, monkeypatch):
    visited = []

    def execute(lib, run, key):
        visited.append(key)
        if len(visited) == 1:
            return dict(receipt=dict(status="failed", detail="outcome_unknown"))
        return dict(
            receipt=dict(status="ok"), hits=[], truncated=len(visited) == 2, next_cursor=None
        )

    monkeypatch.setattr(provider, "execute", execute)
    with pytest.raises(LibraryError, match="search failed"):
        su.discover(owned, ["all:a", "all:b", "all:c"])
    assert len(set(visited)) == 3


def test_enrollment_outlives_protocol(lib, owned, monkeypatch):
    from agent_native_research_library.acquisition import bridge

    monkeypatch.setattr(su, "PROTOCOL", 99)
    monkeypatch.setattr(bridge, "PROTOCOL", 99)
    b, queries = su.attach(lib, owned.run)
    assert b.run == owned.run and queries == ["all:study"]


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

    def fake_cmd(model, effort, executable):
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
