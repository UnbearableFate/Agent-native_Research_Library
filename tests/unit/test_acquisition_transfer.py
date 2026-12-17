import time

import httpx
import pytest

from agent_native_research_library import survey_intake
from agent_native_research_library.acquisition import ledger as l
from agent_native_research_library.acquisition import provider as p
from agent_native_research_library.acquisition import service as s
from agent_native_research_library.acquisition import transfer as t
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.worker import Worker
from tests.unit.test_acquisition import grant, start  # noqa: F401
from tests.unit.test_acquisition import run as managed_run  # noqa: F401
from tests.unit.test_native_search import pdf_of


def add(lib, run, ident="2101.12345v2"):
    return s.screen(lib, run, s.Work(identifier=f"arxiv:{ident}", title="Study"), "replication")


def fake(data):
    return httpx.MockTransport(
        lambda req: httpx.Response(200, content=data, headers={"content-type": "application/pdf"})
    )


def test_two_consumers(lib, run, monkeypatch):
    key = add(lib, run)
    l.observe(lib, run, "a", "main", estimate=1050)
    then = time.monotonic()
    t.acquire(lib, run, key, fake(pdf_of("The result of interest was reversed in a second trial.")))
    item = s.progress(lib, run)["items"][0]
    assert item["state"] == "verified", item
    result = t.read(lib, run, key)
    print("verified and read seconds", time.monotonic() - then)
    assert "reversed" in result["text"] and not result["version_id"]
    assert result["ref"] == t.read(lib, run, key)["ref"]
    assert item["intake"] == "pending"
    original = survey_intake._accept

    def lost(*a, **kw):
        original(*a, **kw)
        raise TimeoutError

    with monkeypatch.context() as patch:
        patch.setattr(survey_intake, "_accept", lost)
        with pytest.raises(TimeoutError):
            t.handoff(lib, run, key)
    t.pump(lib, run)
    item = s.progress(lib, run)["items"][0]
    assert item["intake"] == "accepted"
    assert Worker(lib).run_once([item["job"]])
    t.pump(lib, run)
    after = t.read(lib, run, key)
    assert after["version_id"] and after["ref"] == result["ref"]
    assert not t.stage(lib, run, key).exists()
    s.publish(lib, run, 1, "reversal", "limited", [after["ref"]])
    other = start(lib, task="new")
    s.local(lib, other, "reversed")
    add(lib, other)
    t.pump(lib, other)
    assert s.progress(lib, other)["items"][0]["state"] == "reused"


@pytest.mark.parametrize(
    "outcome",
    [
        "redirect_denied",
        "incomplete",
        "edition_conflict",
        "quota_exceeded",
        "provider_outage",
        "cancelled",
    ],
)
def test_negative(lib, run, outcome):
    key = add(lib, run)

    def send(req):
        body = pdf_of("A valid document for negative fixtures.")
        if outcome == "cancelled":
            l.control(lib, run, "cancel")
        if outcome == "redirect_denied":
            return httpx.Response(302, headers={"Location": "https://invalid.example/"})
        if outcome == "edition_conflict":
            body = pdf_of("arXiv:2101.12345v1 This paper is the wrong edition for the task.")
        if outcome == "quota_exceeded":
            import yaml

            lib.cfg.library.max_archive_bytes = 3
            path = lib.cfg.config_file
            settings = yaml.safe_load(path.read_text())
            settings["library"]["max_archive_bytes"] = 3
            path.write_text(yaml.safe_dump(settings))
        if outcome == "provider_outage":
            return httpx.Response(429, headers={"Retry-After": "5000"})
        headers = {
            "content-type": "application/pdf",
            "content-length": str(len(body) + int(outcome == "incomplete")),
        }
        return httpx.Response(200, content=body, headers=headers)

    if outcome == "cancelled":
        with pytest.raises(LibraryError):
            t.pump(lib, run, httpx.MockTransport(send))
    else:
        t.pump(lib, run, httpx.MockTransport(send))
        assert s.progress(lib, run)["items"][0]["error"] == outcome
    if outcome == "provider_outage":
        with l.transaction(lib) as c:
            assert c.execute("SELECT until FROM pacing").fetchone()[0] > time.time() + 4900
    assert not t.stage(lib, run, key).exists()


def test_large_unread(lib, run):
    add(lib, run)
    body = pdf_of("Large document").replace(
        b"startxref", b"%" + b"x" * 40 * 1024**2 + b"\nstartxref"
    )
    t.pump(lib, run, fake(body))
    report = s.progress(lib, run)
    assert report["items"][0]["intake"] == "accepted", report["items"]
    assert not any(e["kind"] == "read" for e in report["events"])


def test_500(lib, run):
    for i in range(500):
        add(lib, run, f"2101.{10000 + i}v1")
    result = s.progress(lib, run)
    assert result["live_scouts"] == 0 and result["breadth"]["relevant"] == 500


def test_ranked(lib, run):
    route = p.Route(task_id="test", query="all:topic")
    key = p.enqueue(lib, run, route)

    def send(req):
        assert req.url.host == "export.arxiv.org"
        return httpx.Response(
            200,
            text="<feed><totalResults>3</totalResults><startIndex>0</startIndex><entry><id>https://arxiv.org/abs/2101.12345v2</id><title>study</title></entry></feed>",
        )

    page = p.execute(lib, run, key, httpx.MockTransport(send))
    assert page["next_cursor"] == 1 and page["receipt"]["count"] == 1
    assert p.execute(lib, run, key) == page
    assert s.progress(lib, run)["breadth"]["relevant"] == 0
    with lib.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM search_runs").fetchone()[0] == 1
