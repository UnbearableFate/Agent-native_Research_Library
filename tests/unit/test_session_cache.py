import multiprocessing as mp
from concurrent.futures import ProcessPoolExecutor

import pytest

from agent_native_research_library import session_cache as sc
from agent_native_research_library.errors import LibraryError
from tests.unit.test_native_evidence import v3_bytes as v3_bytes
from tests.unit.test_working import operator as operator

Q = sc.Query(
    provider="x",
    endpoint="public",
    query="example",
    filters={},
    window=("a", "b"),
    cutoff="b",
    sort="date",
    cursor="",
    options={},
    fresh_seconds=60,
)
D = sc.Document(arxiv="arxiv:2402.12345v3")


def claim(host, i, req):
    return host.claim(str(i), req, 65536)


@pytest.fixture
def host(lib, operator):
    return sc.Coordinator(lib, "survey", "run", "public", public_reuse_allowed=True)


def test_race(lib, host, v3_bytes):
    # Pass only library paths to spawned workers, not open clients.
    with ProcessPoolExecutor(16, mp_context=mp.get_context("fork")) as pool:
        for req, data in [
            (Q, b'{"count":0,"hits":[]}'),
            (D, v3_bytes),
            (
                sc.Extraction(
                    source_digest=sc.checksum(v3_bytes),
                    extractor="x1",
                    options={},
                    coordinates="physical",
                ),
                b"text",
            ),
        ]:
            results = [
                p.result() for p in [pool.submit(remote, lib.cfg.home, i, req) for i in range(16)]
            ]
            [winner] = [i for i, r in enumerate(results) if r["state"] == "GRANTED"]
            attempt = results[winner]["attempt"]
            assert len({r["attempt"] for r in results}) == 1
            with pytest.raises(LibraryError):
                host.publish("other", attempt, data, sc.checksum(data))
            for _ in range(2):
                host.publish(str(winner), attempt, data, sc.checksum(data))
            assert all(host.read(str(i), attempt) for i in range(16))
            assert claim(host, 0, req)["state"] == "READY"
            if req == D:
                doc = attempt
    url = "https://arxiv.org/pdf/2402.12345v3"
    lib.cfg.library.import_dirs[0].mkdir(exist_ok=True)
    assert host.promote(doc, url)["job_id"] == host.promote(doc, url)["job_id"]
    with lib.registry.read() as c:
        assert not c.execute("SELECT 1 FROM search_runs").fetchone()
    host.close()


def remote(home, i, req):
    from agent_native_research_library.config import Config
    from agent_native_research_library.library import Library

    return claim(
        sc.Coordinator(
            Library(Config(library={"home": home})),
            "survey",
            "run",
            "public",
            public_reuse_allowed=True,
        ),
        i,
        req,
    )


@pytest.mark.parametrize("case", ["ordinary", "combined"])
def test_cold_overlap(host, case):
    import json

    from tests.scenarios.replay_autonomy import DATA, ColdOverlap

    provider = ColdOverlap()
    editions = set()
    for i, (route, query) in enumerate(DATA["overlap"]["assignments"]):
        req = Q.model_copy(update=dict(provider=route, query=query))
        result = claim(host, i, req)
        a = result["attempt"]
        if result["state"] == "GRANTED":
            hits = [dict(edition=x) for x in provider.search(route, query)]
            data = json.dumps(dict(count=len(hits), hits=hits)).encode()
            host.publish(str(i), a, data, sc.checksum(data))
        editions.update(x["edition"] for x in host.read(str(i), a)["hits"])
    for edition in editions:
        assert provider.extract(provider.download(edition)) == DATA["sources"][edition]
    assert len(provider.routes) == len(set(provider.routes)) == 2
    assert provider.downloads == 1 and provider.extracted_bytes == 69


def test_routes(host):
    events = []
    docs = []
    for i in range(3):
        q = Q.model_copy(update={"provider": str(i), "cutoff": "2025-01-01"})
        a = claim(host, i, q)["attempt"]
        data = b'{"count":1,"hits":[{"url":"https://arxiv.org/abs/2402.12345v3"}]}'
        host.publish(str(i), a, data, sc.checksum(data))
        docs.append(claim(host, i, D)["attempt"])
        events.append((a, dict(task_id=f"run/{i}", purpose="survey")))
    assert len(set(docs)) == 1
    events.insert(1, ("bad", {}))
    out = host.flush(events)
    assert out["errors"] == 1 and out["recorded"] == 3
    assert host.flush(events)["duplicates"] == 3


def test_recovery(host, operator):
    a = claim(host, 0, Q)["attempt"]
    host.recover(a)
    assert claim(host, 1, Q)["state"] == "IN_PROGRESS"
    host.recover(a, exit_and_accounting_verified=True)
    b = claim(host, 1, Q)["attempt"]
    assert a != b
    with pytest.raises(LibraryError):
        host.publish("0", a, b"", sc.checksum(b""))
    host.publish("1", b, b"", sc.checksum(b""), status="failed", detail="timeout")
    assert claim(host, 0, Q)["state"] == "failed"
    assert host.claim("b", Q, 100, attempt_scope="independent")["state"] == "GRANTED"
    assert claim(host, 1, Q.model_copy(update={"cursor": "2"}))["state"] == "GRANTED"
    operator.unlink()
    with pytest.raises(LibraryError):
        claim(host, 2, Q)
