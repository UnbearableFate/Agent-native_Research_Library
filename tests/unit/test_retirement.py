import hashlib
import json

import pytest
import yaml
from typer.testing import CliRunner

from agent_native_research_library import PROTOCOL, cli
from agent_native_research_library.acquisition import bridge, ledger, policy, service, transfer
from agent_native_research_library.config import load_config
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.worker import Worker
from scripts.retirement import drill
from tests.unit.test_acquisition import grant as grant
from tests.unit.test_native_search import pdf_of

RETIRED = [
    "search",
    *[
        "agents." + k
        for k in ("search_model", "search_effort", "notes_enabled", "max_parallel_search")
    ],
    *[
        "library." + k
        for k in (
            "approved_hosts",
            "contact",
            "max_new_fetches_per_hour",
            "arxiv_version_dates",
            "refetch_failed_after_s",
            "refetch_metadata_only_after_s",
            "max_wait_seconds",
        )
    ],
]


@pytest.mark.parametrize("field", RETIRED)
def test_unknown(tmp_path, field):
    path = tmp_path / "config.yaml"
    group, _, key = field.partition(".")
    path.write_text(json.dumps({group: {key: 1}}))
    with pytest.raises(ValueError, match="extra_forbidden"):
        load_config(path)


def test_no_aliases(lib, grant, tmp_path):
    assert policy.read(lib)[1].scout.max_parallel == 1
    raw = grant.read_bytes()
    for bad in [b"research: {}\n" + raw, b"a: &x 1\nb: *x", b"[]", b" " * 65537]:
        grant.write_bytes(bad)
        with pytest.raises(LibraryError):
            policy.read(lib)
    grant.unlink()
    other = tmp_path / "other"
    other.write_bytes(raw)
    other.chmod(0o600)
    grant.symlink_to(other)
    with pytest.raises(LibraryError):
        policy.read(lib)
    assert CliRunner().invoke(cli.app, ["prefill", "schema"]).exit_code == 2
    assert CliRunner().invoke(cli.app, ["search", "x", "--local"]).exit_code == 2


def test_domains(lib, grant):
    from agent_native_research_library import autonomy

    data = yaml.safe_load(grant.read_text())
    data["grants"] = dict(library_id=lib.registry.library_id(), projects=["demo"], working=True)
    data["research"]["token_budget"] = 0
    grant.write_text(yaml.safe_dump(data))
    assert load_config(grant)._invalid_domains == {"research"}
    assert policy.capabilities(lib)["state"] == "invalid_policy"
    assert autonomy.load(lib)[0] == "active"
    data["research"]["token_budget"] = 1234
    data["grants"] = "oops"
    grant.write_text(yaml.safe_dump(data))
    assert load_config(grant)._invalid_domains == {"grants"}
    assert autonomy.load(lib)[0] == "invalid"
    assert policy.read(lib)[0].token_budget == 1234
    del data["agents"]["scout"]["max_parallel"]
    data["agents"]["scout"]["models"] = ["custom-scout"]
    grant.write_text(yaml.safe_dump(data))
    status = policy.capabilities(lib)
    assert status["state"] == "explicit_parallel_required" and status["agents"]["scout"][
        "models"
    ] == ["custom-scout"]


@pytest.mark.parametrize("action", ["cancel", "budget", "disconnect", "revoke"])
def test_session_fence(lib, grant, action):
    from tests.unit.test_session_cache import Q

    data = yaml.safe_load(grant.read_text())
    data["grants"] = dict(library_id=lib.registry.library_id(), projects=["demo"], cache=True)
    grant.write_text(yaml.safe_dump(data))
    ledger.install(lib, lib.registry.library_id())
    principal = bridge.Principal("fixture", "task", PROTOCOL)
    b = bridge.Bridge(
        lib,
        lambda: principal,
        "x",
        ledger.Scope(
            project="demo",
            workflow="deep-research",
            question="topic",
            cutoff="2025-01-01",
            providers=["arxiv"],
        ),
    )
    session = b.session()
    issued = session.claim("one", Q, 1000)
    assert issued["state"] == "GRANTED"
    attempt = issued["attempt"]
    if action == "cancel":
        b.cancel()
    if action == "budget":
        b.usage("x", "main", None, 1001)
    if action == "disconnect":
        principal = bridge.Principal("fixture", "another", PROTOCOL)
    if action == "revoke":
        grant.unlink()
    with pytest.raises(LibraryError):
        session.claim("two", Q.model_copy(update={"query": "2"}), 1000)
    if action == "disconnect":
        with pytest.raises(LibraryError):
            session.recover(attempt, exit_and_accounting_verified=True)
        return
    if action != "budget":
        from agent_native_research_library.acquisition.cache import checksum

        with pytest.raises(LibraryError):
            session.publish("one", attempt, b"", checksum(b""), status="failed")
        with pytest.raises(LibraryError):
            session.read("one", attempt)
    session.recover(attempt)
    with pytest.raises(LibraryError):
        session.close()
    session.recover(attempt, exit_and_accounting_verified=True)
    session.close()
    import sqlite3
    from contextlib import closing

    with closing(sqlite3.connect(session.root / "local.sqlite")) as c:
        assert not c.execute("SELECT 1 FROM work WHERE s=?", (session.sid,)).fetchone()


def test_bridge(lib, grant, tmp_path):
    data = yaml.safe_load(grant.read_text())
    data["research"]["providers"] = ["doi"]
    data["research"]["workflows"]["research-prefill"] = {"min_papers": 2}
    grant.write_text(yaml.safe_dump(data))
    ledger.install(lib, lib.registry.library_id())
    scope = ledger.Scope(
        project="demo",
        workflow="deep-research",
        question="topic",
        cutoff="2025-01-01",
        providers=["doi"],
    )
    principal = bridge.Principal("trusted", "task", 0)

    def auth():
        return principal

    with pytest.raises(LibraryError):
        bridge.Bridge(lib, auth, "q", scope)
    principal = bridge.Principal("trusted", "task", PROTOCOL)
    b = bridge.Bridge(lib, auth, "q", scope)
    assert b.status()["operational"]
    with lib.registry.write() as db:
        db.executemany(
            "INSERT INTO papers(paper_id,title,created_at,updated_at) VALUES(?,?,'a','a')",
            [(str(i), "topic " + str(i)) for i in range(65)],
        )
    first = service.holdings(lib, b.run, "topic", limit=50)
    assert len(service.holdings(lib, b.run, "topic", first["next_after"])["results"]) == 15
    doi = "doi:10.1234/example"
    for when in ("", "spring 2024"):
        with pytest.raises(ValueError):
            service.screen(
                lib, b.run, service.Work(identifier=doi, title="Study", published=when), "bad date"
            )
    key = service.screen(
        lib, b.run, service.Work(identifier=doi, title="Study" * 160), "minority evidence"
    )
    b.tick()
    job = transfer.metadata(lib, b.run, key)["job_id"]
    assert Worker(lib).run_once([job])
    body = pdf_of("A controlled minority result overturned the previous conclusion.")
    with pytest.raises(LibraryError):
        transfer.deliver(lib, b.run, key, doi, body, "bad")
    transfer.deliver(lib, b.run, key, doi, body, hashlib.blake2b(body, digest_size=32).hexdigest())
    assert "minority" in transfer.read(lib, b.run, key)["text"]
    item = service.progress(lib, b.run)["items"][0]
    assert item["intake"] == "accepted" and Worker(lib).run_once([item["job"]])
    b.tick()
    assert transfer.read(lib, b.run, key)["version_id"]
    pf = bridge.Bridge(lib, auth, "p", scope.model_copy(update={"workflow": "research-prefill"}))
    assert service.local(lib, pf.run, "Study")["scope"] == "metadata_only"
    second = service.screen(lib, pf.run, service.Work(identifier=doi, title="Study"), "local")
    pf.tick()
    assert service.progress(lib, pf.run)["items"][0]["state"] == "reused"
    with pytest.raises(LibraryError):
        transfer.read(lib, pf.run, second)
    b.usage("x", "main", None)
    b.usage("y", "main", None, 1234)
    with pytest.raises(LibraryError):
        service.holdings(lib, pf.run)
    principal = bridge.Principal("trusted", "different", PROTOCOL)
    with pytest.raises(LibraryError):
        b.tick()
    assert drill(lib.cfg.home, tmp_path / "backup")["databases"] >= 2
