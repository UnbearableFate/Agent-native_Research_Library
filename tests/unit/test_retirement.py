import json
import traceback
from importlib.util import find_spec

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from agent_native_research_library import PROTOCOL, cli
from agent_native_research_library.acquisition import bridge, ledger, policy, service, transfer
from agent_native_research_library.config import load_config
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.worker import Worker
from scripts.retirement import drill
from tests.native_fixtures import pdf_of
from tests.unit.test_acquisition import grant as grant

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
    with pytest.raises(
        LibraryError, match="Extra inputs are not permitted|Misplaced settings"
    ) as e:
        load_config(path)
    assert e.value.code == "invalid_config"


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
    for module in ("prefill", "foreground"):
        assert find_spec("agent_native_research_library." + module) is None
    assert CliRunner().invoke(cli.app, ["prefill", "schema"]).exit_code == 2
    assert CliRunner().invoke(cli.app, ["search", "x", "--local"]).exit_code == 2


def test_domains(lib, grant):
    data = yaml.safe_load(grant.read_text())
    for bad in [
        {"grants": {}},
        {"library": {}},
        {"research": data["research"] | {"projects": ["demo"]}},
        {"research": data["research"] | {"library_id": "x"}},
    ]:
        grant.write_text(yaml.safe_dump(data | bad))
        with pytest.raises(LibraryError) as e:
            load_config(lib.cfg.config_file)
        assert e.value.code == "invalid_config"
        assert policy.capabilities(lib)["state"] == "invalid_policy"
    data["research"]["token_budget"] = 1234
    grant.write_text(yaml.safe_dump(data))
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


def publisher(doi, body):
    """OpenAlex knows where ``doi`` is published; every other DOI has no open copy."""

    def send(req):
        if req.url.host == "api.openalex.org":
            opened = req.url.path.endswith(doi)
            pdf = "https://link.springer.com/content/pdf/open.pdf"
            where = dict(version="publishedVersion", pdf_url=pdf)
            return httpx.Response(
                200,
                json=dict(
                    doi=req.url.path.split("/works/")[1],
                    is_retracted=False,
                    title="Study" if opened else "Study " * 160,
                    locations=[where] if opened else [],
                ),
            )
        return httpx.Response(200, content=body, headers={"content-type": "application/pdf"})

    return httpx.MockTransport(send)


def test_bridge(lib, grant, tmp_path, monkeypatch):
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
    first = service.local(lib, b.run, "topic", mode="exact", limit=50)
    assert (
        len(service.local(lib, b.run, "topic", mode="exact", after=first["next_after"])["results"])
        == 15
    )
    doi, published = "doi:10.1234/example", "doi:10.1234/open"
    body = pdf_of("Study: a controlled minority result overturned the previous conclusion.")
    real, transport = transfer.pump, publisher("10.1234/open", body)
    monkeypatch.setattr(transfer, "pump", lambda lib, run: real(lib, run, transport))

    def register(run, reason, item):
        return service.screen(
            lib, run, [service.Group(basis="judgment", reason=reason, items=[item])]
        )

    for when in ("", "spring 2024"):
        receipt = register(b.run, "bad date", dict(identifier=doi, title="Study", published=when))
        assert receipt["exceptions"][0]["code"] == "invalid_item"
    assert (
        register(b.run, "minority evidence", dict(identifier=doi, title="Study " * 160))[
            "registered"
        ]
        == 1
    )
    missing = service.Work(identifier=doi).key()
    b.tick()
    job = transfer.metadata(lib, b.run, missing)["job_id"]
    [item] = service.details(lib, b.run)["items"]
    assert item["metadata_job"] == job and item["job"] is None and item["state"] == "unavailable"
    assert item["error"] == "not_open" and item["link"] == "https://doi.org/10.1234/example"
    assert Worker(lib).run_once([job])
    assert register(b.run, "open", dict(identifier=published, title="Study"))["registered"] == 1
    key = service.Work(identifier=published).key()
    with ledger.transaction(lib) as c:
        c.execute("DELETE FROM pacing")
    b.tick()
    assert "minority" in transfer.read(lib, b.run, key)["text"]
    item = service.owner_view(lib, b.run)["items"][1]
    assert item["intake"] == "accepted" and Worker(lib).run_once([item["job"]])
    b.tick()
    assert transfer.read(lib, b.run, key)["version_id"]
    pf = bridge.Bridge(lib, auth, "p", scope.model_copy(update={"workflow": "research-prefill"}))
    assert service.local(lib, pf.run, "Study")["scope"] == "metadata_only"
    assert register(pf.run, "local", published)["registered"] == 1
    pf.tick()
    assert service.owner_view(lib, pf.run)["items"][0]["state"] == "reused"
    with pytest.raises(LibraryError):
        transfer.read(lib, pf.run, key)
    b.usage("x", "main", None)
    b.usage("y", "main", None, 1234)
    with pytest.raises(LibraryError):
        service.local(lib, pf.run, "Study")
    principal = bridge.Principal("trusted", "different", PROTOCOL)
    with pytest.raises(LibraryError):
        b.tick()
    assert drill(lib.cfg.home, tmp_path / "backup")["databases"] >= 2


def test_a_settings_mistake_names_the_file_and_the_key_but_not_the_value(tmp_path, monkeypatch):
    config, personal = tmp_path / "config.yaml", tmp_path / "user.yaml"
    config.write_text(f"library:\n  home: {tmp_path / 'home'}\n")
    monkeypatch.setenv("RESEARCH_LIBRARY_PERSONAL", str(personal))
    for text, key in (
        ("agents:\n  scout:\n    max_parallel: sk-secret\n", "agents.scout.max_parallel"),
        ("agents:\n  sk-secret: [\n", "line"),
        ("agents: sk-secret\n", "agents"),
    ):
        personal.write_text(text)
        personal.chmod(0o600)
        with pytest.raises(LibraryError) as e:
            load_config(config)
        assert e.value.code == "invalid_config"
        assert str(personal) in str(e.value) and key in str(e.value)
        assert "sk-secret" not in str(e.value)
    monkeypatch.setenv("RESEARCH_LIBRARY_CONFIG", str(tmp_path / "absent.yaml"))
    with pytest.raises(LibraryError) as e:
        load_config()
    assert e.value.code == "config_missing"


@pytest.mark.parametrize(
    "text, key",
    [
        ("ragflow: {base_url: http://example.org/sk-secret}", "ragflow.base_url is not loopback"),
        ("embedding: {base_url: http://sk-secret\u2100.org}", "embedding.base_url is not loopback"),
        ("embedding: {base_url: [sk-secret]}", "embedding.base_url"),
        ("ragflow: {primary_dataset: !sk-secret x}", "line 1"),
        ("ragflow: {primary_dataset: *sk-secret}", "invalid configuration"),
        ("library: {max_attempts: !!int sk-secret}", "line 1"),
        ("library: {max_attempts: !!bool sk-secret}", "line 1"),
        ("library: {max_attempts: !!timestamp sk-secret}", "line 1"),
        ("library: {max_attempts: sk-secret}", "library.max_attempts"),
    ],
)
def test_no_settings_error_of_the_command_line_shows_a_value(tmp_path, text, key):
    config = tmp_path / "config.yaml"
    config.write_text(text)
    with pytest.raises(LibraryError) as e:
        load_config(config)
    assert "sk-secret" not in "".join(traceback.format_exception(e.value))
    result = CliRunner().invoke(cli.app, ["--config", str(config), "status", "x", "--json"])
    assert result.exit_code == 1 and str(config) in result.output and key in result.output
    assert "sk-secret" not in result.output and ": : " not in result.output
