"""A5: process boundaries, transport recovery and independent foreground status."""

import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest
from fastmcp import Client
from typer.testing import CliRunner

from agent_native_research_library import cli, mcp_server, novelty
from agent_native_research_library.acquisition import (
    host,
)
from agent_native_research_library.acquisition import (
    ledger as l,
)
from agent_native_research_library.acquisition import (
    provider as p,
)
from agent_native_research_library.acquisition import (
    service as s,
)
from agent_native_research_library.acquisition import (
    transfer as t,
)
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.worker import Worker
from tests.native_fixtures import pdf_of
from tests.unit.test_acquisition import grant  # noqa: F401
from tests.unit.test_acquisition import run as managed_run  # noqa: F401
from tests.unit.test_acquisition_transfer import add, fake
from tests.unit.test_novelty import claim


def test_rollback(lib, run, request):
    policy_fixture = request.getfixturevalue("grant")
    key = add(lib, run)
    t.pump(lib, run, fake(pdf_of("The archive worker is stopped until after cancellation.")))
    job = s.owner_view(lib, run)["items"][0]["job"]
    l.control(lib, run, "cancel")
    policy_fixture.unlink()
    with pytest.raises(LibraryError):
        s.owner_view(lib, run)
    assert Worker(lib).run_once([job])
    for _ in range(2):
        assert t.reconcile(lib, run)["items"][0]["intake"] == "archived"
    assert not t.stage(lib, run, key).exists()
    with pytest.raises(LibraryError):
        t.pump(lib, run)


def test_parser_and_pacing(lib, run, monkeypatch):
    key = add(lib, run)
    add(lib, run, "2101.12346v1")

    def fail(*args):
        raise LibraryError("parser_failed", "timeout")

    monkeypatch.setattr(t, "extract", fail)
    transport = fake(pdf_of("The intake path does not require native extraction."))
    with p.lock(lib, "provider:arxiv"):
        assert t.pump(lib, run, transport)["deferred"]
    assert sum(x["attempt"] for x in s.owner_view(lib, run)["items"]) == 0
    with l.transaction(lib) as c:
        c.execute("UPDATE works SET retry=0")
    assert t.pump(lib, run, transport)["deferred"]
    first, second = s.owner_view(lib, run)["items"]
    assert (
        first["intake"] == "accepted" and first["representation_gap"] == "unparsed_stamp_unchecked"
    )
    assert first["attempt"] == 1 and second["attempt"] == 0
    with pytest.raises(LibraryError):
        t.read(lib, run, key)


def test_hysteresis(lib, run, monkeypatch):
    for size, paused in [(512, True), (257, True), (255, False), (500, False)]:
        monkeypatch.setattr(
            lib.registry, "jobs_summary", lambda size=size: {"by_state": {"queued": size}}
        )
        if paused:
            with pytest.raises(LibraryError):
                t.check_pressure(lib)
        else:
            t.check_pressure(lib)


def test_actual_gate(lib, run, request):
    policy_fixture = request.getfixturevalue("grant")
    model = "gpt-6-luna"
    first, second = [l.schedule(lib, run, "scout", model, i) for i in ["one", "two"]]
    with pytest.raises(LibraryError):
        l.reserve(lib, run, "scout", model, ticket=second)
    processes = {}

    def start(g):
        child = subprocess.Popen(
            [sys.executable, "-c", "import sys;sys.stdin.read(1)"],
            start_new_session=True,
            stdin=subprocess.PIPE,
        )
        processes[g] = child
        return child.pid

    def release(g):
        processes[g].stdin.write(b"x")
        processes[g].stdin.flush()

    try:
        grant = host.dispatch(lib, run, first, "scout", model, start, release)
        processes[grant].wait(timeout=5)
        l.reconcile(lib, grant)

        def crossing(g):
            pid = start(g)
            msg = dict(
                role="assistant",
                id="physical",
                usage=dict(input_tokens=10, output_tokens=11, cache_read_input_tokens=980),
            )
            host.account_reports(lib, run, "main", [msg, msg])
            return pid

        with pytest.raises(LibraryError, match="budget"):
            host.dispatch(
                lib,
                run,
                second,
                "scout",
                model,
                crossing,
                lambda _: pytest.fail("released after stop"),
            )
        last = list(processes)[-1]
        assert s.owner_view(lib, run)["usage"]["measured"] == 1001
        with pytest.raises(LibraryError):
            l.reconcile(lib, last)
        host.terminate(lib, last)
        processes[last].wait(timeout=5)
        l.reconcile(lib, last)
        with pytest.raises(LibraryError):
            l.extend(lib, run)
        policy_fixture.write_text(policy_fixture.read_text().replace("1000", "2000"))
        l.extend(lib, run)
        assert not s.owner_view(lib, run)["stop"]
    finally:
        for proc in processes.values():
            proc.kill()
            proc.wait()
            proc.stdin.close()


@pytest.mark.parametrize("failure", ["isolation_required", "authority_changed", "identity_changed"])
def test_launch_failure(lib, run, monkeypatch, failure):
    model = "gpt-6-luna"
    ticket = l.schedule(lib, run, "scout", model, "probe")
    grants = []

    def gate(handle):
        grants.append(handle)
        if failure == "authority_changed":
            path = Path.home() / ".config/research-library/user.yaml"
            path.write_text(path.read_text().replace("gpt-6-luna", "haiku-5.5"))
        return child.pid

    with subprocess.Popen(
        [sys.executable, "-c", "import sys;sys.stdin.read(1)"],
        start_new_session=failure != "isolation_required",
        stdin=subprocess.PIPE,
    ) as child:
        try:
            with monkeypatch.context() as patch:
                if failure == "identity_changed":
                    real = l.identity
                    values = iter([real(child.pid), "different"])
                    patch.setattr(l, "identity", lambda pid: next(values))
                with pytest.raises(LibraryError) as exc:
                    host.dispatch(
                        lib,
                        run,
                        ticket,
                        "scout",
                        model,
                        gate,
                        lambda _: pytest.fail("invalid release"),
                    )
                assert exc.value.code == failure
            assert s.owner_view(lib, run)["live_scouts"] == 1
            with pytest.raises(LibraryError):
                l.reconcile(lib, grants[0])
        finally:
            child.kill()
    l.reconcile(lib, grants[0], confirmed_unlaunched=failure == "isolation_required")
    assert s.owner_view(lib, run)["live_scouts"] == 0


def test_ambiguous_pid(lib, run, monkeypatch):
    g = l.reserve(lib, run, "scout", "gpt-6-luna")
    with pytest.raises(LibraryError):
        l.reconcile(lib, g)
    boot = json.loads(l.identity(1))[1]
    monkeypatch.setattr(l, "identity", lambda pid: json.dumps([pid, boot, "old", 1, 1]))
    l.bind(lib, g, 999999)
    monkeypatch.setattr(l, "identity", lambda pid: json.dumps([pid, boot, "new", 1, 1]))
    l.reconcile(lib, g)
    assert s.owner_view(lib, run)["live_scouts"] == 0


def test_aliases_and_corrections(lib, run):
    rows = [
        dict(
            identifier=f"arxiv:2101.12345v{i}",
            title="同一研究",
            paper=None,
            local=False,
        )
        for i in range(1, 2002)
    ]
    rows.append(
        dict(
            identifier="doi:10.1000/rare",
            title="Minority",
            paper=None,
            local=True,
        )
    )
    assert s.breadth(rows)["relevant"] == 2
    key = add(lib, run)
    alternate = s.Work(identifier="doi:10.1000/alias", title="翻訳")
    assert (
        s.screen(
            lib,
            run,
            [s.Group(basis="judgment", reason="alternate title", items=[alternate.model_dump()])],
        )["registered"]
        == 1
    )
    alias = alternate.key()
    s.adjudicate(lib, run, alias, key, False, "verified translation")
    assert s.owner_view(lib, run)["breadth"]["shortfall"] == 1
    s.adjudicate(lib, run, alias, None, True, "wrong study")
    late = s.Group(
        basis="judgment",
        reason="late",
        items=[dict(identifier="doi:10.1000/late", title="irrelevant", published="2025-02-01")],
    )
    assert s.screen(lib, run, [late])["exceptions"][0]["code"] == "outside_cutoff"
    assert s.owner_view(lib, run)["breadth"]["relevant"] == 1


def test_claim_attempts(lib, run):
    novelty.save_claims(lib, "demo", [claim("C1"), claim("C2")])
    keys = [
        p.enqueue(
            lib,
            run,
            p.Route(
                task_id="search",
                query="all:same",
                claim_id=i,
                claim_revision=1,
                purpose="unbounded",
            ),
        )
        for i in ["C1", "C2"]
    ]
    assert len(set(keys)) == 2

    def send(req):
        return httpx.Response(
            200, text="<feed><totalResults>0</totalResults><startIndex>0</startIndex></feed>"
        )

    for key in keys:
        with l.transaction(lib) as c:
            c.execute("DELETE FROM pacing")
        assert p.execute(lib, run, key, httpx.MockTransport(send))["receipt"]["status"] == "ok"
    with lib.registry.read() as c:
        assert c.execute("SELECT COUNT(DISTINCT receipt_id) FROM search_runs").fetchone()[0] == 2
    s.publish(lib, run, 0, "shortfall", "no hits", [])


@pytest.mark.asyncio
async def test_profile(lib, run, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    monkeypatch.setattr(mcp_server, "lib", lambda: lib)
    file = tmp_path / "command.json"
    file.write_text('{"op":"progress"}')
    result = CliRunner().invoke(cli.app, ["acquisition", "apply", run, str(file), "--json"])
    assert result.exit_code == 0, result.exception
    with pytest.raises(ValueError):
        mcp_server.create_server(["acquisition"])
    async with Client(mcp_server.create_server(["research"])) as client:
        assert "acquisition" in [x.name for x in await client.list_tools()]
        reply = await client.call_tool("acquisition", dict(run=run, command=dict(op="progress")))
        response = json.loads(result.stdout)
        assert response.pop("as_of") and reply.data.pop("as_of")
        assert reply.data == response
    async with Client(mcp_server.create_server()) as client:
        assert "acquisition" in [x.name for x in await client.list_tools()]
