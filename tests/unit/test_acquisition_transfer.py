import errno
import json
import os
import re
import time

import httpx
import pytest

from agent_native_research_library import survey_intake
from agent_native_research_library.acquisition import api
from agent_native_research_library.acquisition import ledger as l
from agent_native_research_library.acquisition import provider as p
from agent_native_research_library.acquisition import service as s
from agent_native_research_library.acquisition import transfer as t
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.storage import hash_file
from agent_native_research_library.worker import Worker
from tests.native_fixtures import pdf_of
from tests.unit.test_acquisition import grant, start  # noqa: F401
from tests.unit.test_acquisition import run as managed_run  # noqa: F401


def add(lib, run, ident="2101.12345v2"):
    work = s.Work(identifier=f"arxiv:{ident}", title="Study")
    group = s.Group(basis="judgment", reason="replication", items=[work.model_dump()])
    assert s.screen(lib, run, [group])["registered"] == 1
    return work.key()


def arxiv_record(base, sizes=(100,) * 9, note=""):
    """The version history arXiv gives: version ``n`` dated February ``n``, 2021."""
    rows = "".join(
        f'<version version="v{n}"><date>Mon, {n} Feb 2021 00:00:00 GMT</date>'
        f"<size>{size}kb</size></version>"
        for n, size in enumerate(sizes, 1)
    )
    return (
        '<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><GetRecord><record><metadata>'
        f'<arXivRaw xmlns="http://arxiv.org/OAI/arXivRaw/"><id>{base}</id>{rows}'
        f"<comments>{note}</comments></arXivRaw></metadata></record></GetRecord></OAI-PMH>"
    )


def oai(req):
    base = req.url.params["identifier"].removeprefix("oai:arXiv.org:")
    return httpx.Response(200, text=arxiv_record(base))


def fake(data):
    def send(req):
        if req.url.host == "oaipmh.arxiv.org":
            return oai(req)
        return httpx.Response(200, content=data, headers={"content-type": "application/pdf"})

    return httpx.MockTransport(send)


def test_two_consumers(lib, run, monkeypatch):
    key = add(lib, run)
    l.observe(lib, run, "a", "main", estimate=1050)
    then = time.monotonic()
    t.acquire(lib, run, key, fake(pdf_of("The result of interest was reversed in a second trial.")))
    item = s.owner_view(lib, run)["items"][0]
    assert item["state"] == "verified", item
    # Transitions stay in the private audit log and never reach the agent views.
    assert "changed" in [e["kind"] for e in s.owner_view(lib, run)["events"]]
    assert "events" not in s.details(lib, run) and "events" not in s.progress(lib, run)
    assert s.progress(lib, run)["originals"] == dict(ready=1, waiting=0, unavailable=0)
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
    item = s.owner_view(lib, run)["items"][0]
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
    assert s.owner_view(lib, other)["items"][0]["state"] == "reused"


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
        if req.url.host == "oaipmh.arxiv.org" and outcome not in (
            "cancelled",
            "provider_outage",
            "redirect_denied",
        ):
            return oai(req)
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
        assert s.owner_view(lib, run)["items"][0]["error"] == outcome
    if outcome == "provider_outage":
        with l.transaction(lib) as c:
            assert c.execute("SELECT until FROM pacing").fetchone()[0] > time.time() + 4900
    assert not t.stage(lib, run, key).exists()


def revised(data, note=b"saved again", header=b"%d 0 obj", attached=b"", stream=False):
    """The file as an editor saves it: with a revision appended. ``stream``: that has its table of
    objects in a stream."""
    size, prior = (int(re.search(x, data)[1]) for x in (rb"/Size (\d+)", rb"startxref\s+(\d+)"))
    top = re.search(rb"/Root \d+ 0 R", data)[0]
    added = header % size + b"\n<< /Note (%b) >>\nendobj\n" % note
    if attached:
        added = header % size + b"\n<< /Type /EmbeddedFile /Length %d >>\n" % len(attached)
        added += b"stream\n" + attached + b"\nendstream\nendobj\n"
    facts = b"/Size %d %s /Prev %d" % (size + 1, top, prior)
    table = b"xref\n%d 1\n%010d 00000 n \n" % (size, len(data)) + b"trailer\n<< %b >>\n" % facts
    if stream:
        entry = b"\1" + len(data).to_bytes(4, "big") + b"\0"
        table = b"%d 0 obj\n<< /Type /XRef /W [1 4 1] /Index [%d 1] " % (size + 1, size)
        table += b"/Length 6 %b >>\nstream\n%b\nendstream\nendobj\n" % (facts, entry)
    end = b"startxref\n%d\n%%%%EOF\n" % (len(data) + len(added))
    return data + added + table + end


def attachment(cut=None, *, itself=False):
    """A file saved again with another PDF attached to it, or with a copy of itself; ``cut``
    behind the last of these bytes."""

    def change(data):
        other = data if itself else pdf_of("Another document of the same author.")
        whole = revised(data, attached=other)
        return (
            whole[: whole.rindex(other) + len(other + (cut or b""))] if cut is not None else whole
        )

    return change


@pytest.mark.parametrize(
    "change, good",
    [
        (lambda b: b + b"\0" * 16, True),
        (lambda b: b + b"<!-- served in 12 ms -->\n", True),
        (lambda b: b"\n" + b, True),
        (lambda b: b + b"% rebuilt with a new xref\n", True),
        (revised, True),
        (lambda b: revised(b, b"%%EOF"), True),
        (lambda b: revised(b, b"startxref 9 %%EOF"), True),
        (lambda b: revised(b, header=b"%d 0\nobj"), True),
        (lambda b: b + b"%" * 60 + b"\n<", True),
        (lambda b: b[:-40], False),
        (lambda b: b"<html>" + b" " * 1024 + b, False),
        (lambda b: revised(b)[:-7], False),
        (lambda b: revised(b)[: len(b) + 30], False),
        (lambda b: revised(b)[: len(b) + 1], False),
        (lambda b: revised(b, b"%%EOF").rpartition(b"xref\n")[0].rpartition(b"xref\n")[0], False),
        (
            lambda b: revised(b, b"startxref 9 %%EOF").rpartition(b"endobj\n")[0] + b"endobj\n",
            False,
        ),
        (
            lambda b: (
                b + b"9 0 obj << /Note (startxref 9 %%EOF 50% done) >> endobj\nxref\n9 1\n"[:-9]
            ),
            False,
        ),
        (lambda b: b + b"% revision 2\n12 % updated\n0 obj\n<< /Note (a) >>\nendobj\n", False),
        (lambda b: b + b"\0" * 8 + b"xref\n0 1\n0000000000 65535 f \n", False),
        (lambda b: revised(b + b"<!-- served in 12 ms -->\n"), True),
        (lambda b: revised(b + b"<!-- served in 12 ms -->")[: len(b) + 50], False),
        (
            lambda b: revised(b + b"<!-- served in 12 ms -->\n").partition(b" obj\n<< /Note")[0],
            False,
        ),
        (lambda b: b + b"<!-- served in 12 ms -->\nxre", False),
        (lambda b: b + b"\r\n0\r\n\r\n", True),
        (lambda b: b + b"Downloaded with the trailer on 5 January 2024\n", True),
        (lambda b: b + b"% endobj, endstream and xref stand in this comment\n", True),
        (lambda b: revised(b, stream=True), True),
        (attachment(), True),
        (attachment(itself=True), True),
        (lambda b: revised(b, stream=True, attached=pdf_of("Another document.")), True),
        (lambda b: pdf_of("A cover page.") + b, True),
        (attachment(b""), False),
        (attachment(b"\n"), False),
        (attachment(b"\nendstream\nendobj\n"), False),
        (attachment(b"", itself=True), False),
        (lambda b: revised(revised(b, attached=b), attached=b), True),
        (
            lambda b: (w := revised(revised(b, attached=b), attached=b))[: w.rindex(b) + len(b)],
            False,
        ),
        (
            lambda b: (
                b"%PDF-1.4\n1 0 obj\n<< /Length 9999 >>\nstream\n" + pdf_of("Another document.")
            ),
            False,
        ),
        (lambda b: b + b"9 0 obj\n<< /Note (startxref 9 %%EOF", False),
        (lambda b: b + b"% saved again\n00009 0 ob", False),
    ],
    ids=[
        "bytes after the end mark",
        "comment after the end mark",
        "line before the header",
        "comment that names a table",
        "two revisions",
        "end mark in an object",
        "whole end mark in an object",
        "header of an object on two lines",
        "long comment after the end mark",
        "cut",
        "page before a file",
        "last end mark cut",
        "second revision cut",
        "second revision cut at its first byte",
        "second revision cut after an end mark in it",
        "second revision cut after a whole end mark in it",
        "second revision cut after a line with a whole end mark and a comment sign",
        "second revision cut that has comments",
        "second revision cut that has padding",
        "second revision behind a comment",
        "second revision cut behind a comment",
        "second revision cut in its first number behind a comment",
        "second revision cut in its first word behind a comment",
        "end of a chunked transfer",
        "words after the end mark",
        "comment that names the end of an object",
        "table of objects in a stream",
        "attached file",
        "copy of itself attached",
        "attached file and table in a stream",
        "file behind another one",
        "cut behind an attached file",
        "cut behind the line of an attached file",
        "cut behind the object of an attached file",
        "cut behind an attached copy of itself",
        "two copies of itself attached",
        "cut behind the second attached copy of itself",
        "first revision cut behind an attached file",
        "second revision cut in a string with a whole end mark",
        "second revision cut in a number with leading zeros",
    ],
)
def test_what_counts_as_a_whole_pdf(lib, run, change, good):
    path, work = t.root(lib) / "received.pdf", t.Stored(identifier="arxiv:2101.12345v1")
    path.write_bytes(change(pdf_of("A document with bytes around it.")))
    if good:
        assert t.verify(lib, path, work, titled=False) == (hash_file(path), "no_edition_stamp")
    else:
        with pytest.raises(LibraryError) as e:
            t.verify(lib, path, work, titled=False)
        assert e.value.code in ("incomplete", "not_pdf")


@pytest.mark.parametrize(
    "suffix", [b"", b"<!-- served in 12 ms -->", b"<!-- served in 12 ms -->\n"]
)
@pytest.mark.parametrize("header", [b"12 0 obj", b"12 0\nobj", b"12\r\n0 obj", b"12 0 % x\nobj"])
def test_a_pdf_cut_in_the_first_object_of_a_revision(lib, run, suffix, header):
    path, work = t.root(lib) / "received.pdf", t.Stored(identifier="arxiv:2101.12345v1")
    whole = pdf_of("A document that was saved again.") + suffix
    path.write_bytes(whole)
    assert t.verify(lib, path, work, titled=False)
    for end in range(1, len(header) + 1):
        path.write_bytes(whole + header[:end])
        with pytest.raises(LibraryError) as e:
            t.verify(lib, path, work, titled=False)
        assert e.value.code == "incomplete"
    add(lib, run)
    t.pump(lib, run, fake(whole + header[:-1]))
    [item] = s.owner_view(lib, run)["items"]
    assert (item["state"], item["error"], item["intake"]) == ("retry_wait", "incomplete", "pending")


def test_large_unread(lib, run):
    add(lib, run)
    body = pdf_of("Large document").replace(
        b"startxref", b"%" + b"x" * 40 * 1024**2 + b"\nstartxref"
    )
    t.pump(lib, run, fake(body))
    report = s.owner_view(lib, run)
    assert report["items"][0]["intake"] == "accepted", report["items"]
    assert not any(e["kind"] == "read" for e in report["events"])


def test_stages_and_retry(lib, run, fake_rf):
    fake_rf.parse_outcome = "FAILED"
    add(lib, run, "2101.54321v1")
    t.pump(lib, run, httpx.MockTransport(lambda req: httpx.Response(404)))
    with l.transaction(lib) as c:
        c.execute("DELETE FROM pacing")
    add(lib, run)
    t.pump(lib, run, fake(pdf_of("An original whose first parse fails.")))
    item = s.owner_view(lib, run)["items"][1]
    assert s.progress(lib, run)["intake"] == {"accepted": 1}
    Worker(lib).run_until([item["job"]], 60, poll_s=0.01)  # import, native text, failed index
    t.pump(lib, run)
    report = s.progress(lib, run)
    assert "ready" not in report and report["originals"] == dict(ready=1, waiting=0, unavailable=1)
    assert report["intake"] == {"archived": 1} and report["index"] == {"failed": 1}
    assert report["errors"] == dict(originals={"not_found": 1}, index={"parse_failed": 1})
    assert report["retryable"] == 1 and '{"op":"retry"} requeues 1' in report["next_action"]
    shown = s.details(lib, run)["items"]
    assert (shown[1]["index_state"], shown[1]["index_error"]) == ("failed", "parse_failed")
    assert "index_state" not in shown[0] and "index_error" not in shown[0]

    retry = api.commands.validate_python(dict(op="retry"))
    assert api.apply(lib, run, retry) == dict(requeued=1, skipped={})
    report = s.progress(lib, run)
    assert report["index"] == {"in_progress": 1} and report["next_action"] is None
    assert "errors" in report and "index" not in report["errors"]
    assert api.apply(lib, run, retry) == dict(requeued=0, skipped={})  # nothing failed is left
    assert "index_retried" in [e["kind"] for e in s.owner_view(lib, run)["events"]]

    index = lib.registry.get_job(item["job"])["result"]["index_job_id"]
    Worker(lib).run_until([index], 60, poll_s=0.01)  # the second failure makes it a known one
    report = s.progress(lib, run)
    assert report["retryable"] == 0 and "known_failures" in report["next_action"]
    assert api.apply(lib, run, retry) == dict(requeued=0, skipped={"known_failure": 1})
    fake_rf.parse_outcome = "COMPLETED"
    again = api.commands.validate_python(dict(op="retry", known_failures=True))
    assert api.apply(lib, run, again) == dict(requeued=1, skipped={})
    Worker(lib).run_until([index], 60, poll_s=0.01)
    assert s.progress(lib, run)["index"] == {"indexed": 1}
    assert s.details(lib, run)["items"][1]["index_error"] is None
    l.control(lib, run, "cancel")
    with pytest.raises(LibraryError, match="cancelled"):
        api.apply(lib, run, retry)


def failed_original(lib, run, fake_rf):
    """One archived original whose first parse failed: its import job and its index job."""
    fake_rf.parse_outcome = "FAILED"
    add(lib, run)
    t.pump(lib, run, fake(pdf_of("An original whose first parse fails.")))
    job = s.owner_view(lib, run)["items"][0]["job"]
    Worker(lib).run_until([job], 60, poll_s=0.01)
    t.pump(lib, run)
    return job, lib.registry.get_job(job)["result"]["index_job_id"]


def test_a_cancellation_before_the_retry_writes_stops_it(lib, run, fake_rf, monkeypatch):
    _, index = failed_original(lib, run, fake_rf)
    real, opened = s.transaction, []

    def cancelled_meanwhile(lib_):  # after the request was recorded, before any job changes
        opened.append(1)
        if len(opened) == 2:
            l.control(lib, run, "cancel")
        return real(lib_)

    monkeypatch.setattr(s, "transaction", cancelled_meanwhile)
    with pytest.raises(LibraryError, match="cancelled"):
        s.retry(lib, run)
    monkeypatch.setattr(s, "transaction", real)
    assert lib.registry.get_job(index)["state"] == "permanent_failure"  # nothing was queued
    assert [e["kind"] for e in s.owner_view(lib, run)["events"]][-2:] == ["index_retry", "cancel"]
    report = s.progress(lib, run)  # the failure stays visible, but no retry is offered
    assert report["index"] == {"failed": 1} and report["retryable"] == 0
    assert report["next_action"] is None


def test_a_retry_is_on_record_before_any_job_changes(lib, run, fake_rf, monkeypatch):
    _, index = failed_original(lib, run, fake_rf)
    real = s.log

    def dies(c, run_, kind, **facts):  # the registry has committed; the ledger never does
        if kind == "index_retried":
            raise RuntimeError("the process died here")
        real(c, run_, kind, **facts)

    monkeypatch.setattr(s, "log", dies)
    with pytest.raises(RuntimeError):
        s.retry(lib, run, known_failures=True)
    assert lib.registry.get_job(index)["state"] == "queued"
    last = s.owner_view(lib, run)["events"][-1]
    assert last["kind"] == "index_retry"
    assert json.loads(last["payload"]) == dict(known_failures=True, jobs=1)


def test_a_failed_import_is_named_as_beyond_a_retry(lib, run):
    add(lib, run)
    t.pump(lib, run, fake(pdf_of("An original whose import fails for good.")))
    job = s.owner_view(lib, run)["items"][0]["job"]
    with lib.registry.write() as c:
        c.execute(
            "UPDATE jobs SET state='permanent_failure', error_code='artifact_missing' "
            "WHERE job_id=?",
            (job,),
        )
    t.pump(lib, run)
    report = s.progress(lib, run)
    assert (
        report["originals"]["ready"] == 1
        and report["intake"] == {"failed": 1}
        and report["retryable"] == 0
    )
    assert report["errors"] == dict(intake={"artifact_missing": 1})
    assert "1 failed intake for good" in report["next_action"]
    assert s.retry(lib, run) == dict(requeued=0, skipped={})


def test_editions_sharing_one_archived_version_count_one_retry(lib, run, fake_rf):
    failed_original(lib, run, fake_rf)
    add(lib, run, "2101.12345")  # the unversioned identifier reuses the archived v2
    t.pump(lib, run)
    shown = s.details(lib, run)["items"]
    assert shown[0]["version"] == shown[1]["version"] and shown[1]["state"] == "reused"
    report = s.progress(lib, run)
    assert report["index"] == {"failed": 2} and report["errors"]["index"] == {"parse_failed": 2}
    assert report["retryable"] == 1 and "requeues 1 failed" in report["next_action"]
    assert s.retry(lib, run) == dict(requeued=1, skipped={})


def test_500(lib, run, monkeypatch):
    keys = [add(lib, run, f"2101.{10000 + i}v1") for i in range(500)]
    s.adjudicate(lib, run, keys[0], None, True, "duplicate")
    report = s.progress(lib, run)
    assert report["state"] == "running" and report["stop"] is None and "ready" not in report
    assert report["originals"] == dict(ready=0, waiting=499, unavailable=0)
    assert report["intake"] == report["index"] == report["errors"] == {}
    assert report["retryable"] == 0 and report["next_action"] is None
    assert report["scope"]["topic"] == "topic" and report["delivery"] == ["arxiv"]
    assert report["live_scouts"] == 0 and report["breadth"]["relevant"] == 499
    seen, after = [], 0
    resolved = []
    real = s.resolve
    monkeypatch.setattr(s, "resolve", lambda lib, w: resolved.append(w) or real(lib, w))
    while after is not None:
        resolved.clear()
        page = s.details(lib, run, after=after, limit=100)
        assert set(page) == {"items", "next_after", "as_of"}
        assert not {"run", "seq", "retry", "attempt", "metadata"} & set(page["items"][0])
        assert not resolved  # bulk lookup, even on the first page
        if after == 0:
            add(lib, run, "2101.99999v1")  # screened between pages
        seen += [x["key"] for x in page["items"]]
        after = page["next_after"]
    assert len(seen) == len(set(seen)) == 501 and seen[:500] == keys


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
    [result] = s.details(lib, run, view="routes")["items"]
    assert result["key"] == key and result["count"] == 1 and "query" not in result
    assert s.owner_view(lib, run)["breadth"]["relevant"] == 0
    with lib.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM search_runs").fetchone()[0] == 1


def test_an_original_of_another_member_is_read(lib, run, monkeypatch):
    """Linux refuses a hard link to another user's read-only file (fs.protected_hardlinks)."""
    key = add(lib, run)
    t.acquire(lib, run, key, fake(pdf_of("The result of interest was reversed in a second trial.")))
    own = t.read(lib, run, key)

    def refuse(source, target, **kw):
        raise PermissionError(errno.EPERM, "Operation not permitted", str(source))

    monkeypatch.setattr(os, "link", refuse)
    assert t.read(lib, run, key) == own and own["text"]
