import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta

import pytest

from agent_native_research_library import foreground as fg
from agent_native_research_library import prefill as pf
from agent_native_research_library.errors import LibraryError
from tests.unit.test_prefill import finish, lead, reserve, start
from tests.unit.test_working import operator as operator


class Fake:
    def metered(self, *args):
        return None

    def verified(self, *args):
        return True

    def usage(self):
        return dict(slots=0, scouts=0, downloads=0, bytes=0, next={})

    def enforce(self, *args):
        pass

    def terminated(self, *args):
        return True


@pytest.fixture
def call(lib, operator, monkeypatch):
    now = datetime(2025, 1, 2, tzinfo=UTC)
    root = fg.root_for(lib)
    limits = start()["budget"]
    limits["tokens"] = 1000
    for k in ("queries", "candidates", "files", "bytes", "retries"):
        limits[k] *= 2
    p = json.loads(operator.read_text())
    p["projects"].append("prefill.demo")
    p["foreground"] = dict(
        budget_id="x",
        period="A",
        start=now.isoformat(),
        deadline="2025-01-03T00:00:00Z",
        settle_until="2025-01-04T00:00:00Z",
        root=str(root),
        project="prefill.demo",
        limits=limits,
        slots=2,
    )
    operator.write_text(json.dumps(p))
    monkeypatch.setattr(fg, "clock", lambda: now + timedelta(seconds=run.t))

    def run(cmd, name="R"):
        return pf.apply(lib, root, name, json.dumps(cmd).encode(), foreground_host=Fake())

    run.t = 0
    return run


def test_untrusted_refund_and_cooldown(call):
    call(start())
    call(start(), "S")
    call(reserve())
    call(reserve(), "S")
    dispatch = dict(op="dispatch", id="g0")
    call(dispatch)
    with pytest.raises(LibraryError):
        call(dispatch, "S")
    assert call(finish(tokens=0))["usage"]["tokens"] == 10
    call.t = 2
    call(dispatch, "S")
    assert call(finish(tokens=12), "S")["closed"] == "overrun"
    assert call(reserve(1))["closed"] == "overrun"


def test_cache_winner_only(lib, call):
    from agent_native_research_library.session_cache import Coordinator, checksum
    from tests.unit.test_session_cache import Q

    call(start())
    host = Fake()
    cache = Coordinator(lib, "prefill.demo", "session", "public", public_reuse_allowed=True)
    req = Q.model_copy(update=dict(provider="p0", query="fixture 0", cutoff="2025-01-01"))

    def ask(actor):
        return cache.prefill_query(
            actor, req, 1000, host=host, run="R", reservation=pf.Reserve(**reserve(actor=actor))
        )

    first = ask("a")
    assert first["state"] == "RESERVED" and ask("b")["state"] == "IN_PROGRESS"
    grant = first["attempt"]
    assert call(dict(op="status"))["live"] == [grant]
    call(dict(op="dispatch", id=grant))
    call(finish(id=grant))
    data = b'{"count":0,"hits":[]}'
    cache.publish("a", grant, data, checksum(data))
    assert ask("c")["state"] == "READY"
    assert call(dict(op="status"))["usage"]["queries"] == 1


def test_hysteresis(lib, call, monkeypatch):
    call(start())
    pending = 5
    monkeypatch.setattr(lib.registry, "jobs_summary", lambda: dict(by_state={"queued": pending}))
    for pending in (5, 3, 2):
        with pytest.raises(pf.BacklogPause):
            call(reserve())
        assert not call(dict(op="status"))["live"]
    pending = 1
    assert call(reserve())["reserved"] == "g0"


def test_shared(call):
    def attempt(i):
        try:
            return call(start(), str(i))
        except LibraryError:
            return None

    with ThreadPoolExecutor(3) as pool:
        assert sum(bool(r) for r in pool.map(attempt, range(3))) == 2


@pytest.mark.parametrize("reason", ["expiry", "late", "stop", "pause", "revoked", "overrun"])
def test_settle(lib, call, operator, reason):
    call(start())
    call(reserve())
    dispatch = dict(op="dispatch", id="g0")
    call(dispatch)
    with pytest.raises(LibraryError):
        call(dispatch)
    [cid] = call(finish(leads=[lead()]))["candidates"]
    call.t = 3
    call(reserve(1, route=None, candidate=cid, candidates=0, bytes=4000))
    call(dict(op="dispatch", id="g1"))
    root = lib.cfg.library.import_dirs[0]
    root.mkdir(exist_ok=True)
    path = root / "x.pdf"
    path.write_bytes(b"%PDF-fixture")
    if reason == "late":
        call.t = 86401
    report = dict(
        op="finish",
        id="g1",
        outcome="ok",
        detail="fixture",
        path=str(path),
        tokens=11 if reason == "overrun" else None,
    )
    call(report)
    call(report)
    if reason in ("stop", "pause"):
        call(dict(op=reason))
    if reason == "revoked":
        operator.unlink()
    call.t = 86402
    if reason in ("stop", "pause"):
        with pytest.raises(LibraryError):
            call(dict(op="settle"))
    else:
        for _ in range(2):
            r = call(dict(op="settle"))
            assert r.get("settled", 0) == int(reason == "expiry")
    with lib.registry.read() as c:
        assert not c.execute("SELECT 1 FROM jobs").fetchone()
