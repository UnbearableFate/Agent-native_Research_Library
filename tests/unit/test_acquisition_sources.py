"""Edition resolution, the open routes, withdrawals, preprint substitutes and OpenReview
(docs/design/old/acquisition-resolver.md), against a mocked web."""

import errno
import json
import os
import stat
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest
import yaml
from typer.testing import CliRunner

from agent_native_research_library import cli, search_index, survey_intake
from agent_native_research_library.acquisition import ledger as l
from agent_native_research_library.acquisition import openreview, provider, sources, withdrawals
from agent_native_research_library.acquisition import service as s
from agent_native_research_library.acquisition import supervisor as su
from agent_native_research_library.acquisition import transfer as t
from agent_native_research_library.acquisition.backfill import backfill
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.identifiers import parse_identifier
from agent_native_research_library.retrieval import search_local, similar_papers
from agent_native_research_library.schemas import PaperRecord
from agent_native_research_library.worker import Worker
from tests.native_fixtures import pdf_of
from tests.unit.test_acquisition import grant  # noqa: F401
from tests.unit.test_acquisition_transfer import arxiv_record

TITLE = "Gradient orthogonalization at scale"
PDF = pdf_of(f"{TITLE}. We study optimizers for very large training runs.")
OTHER = pdf_of("An unrelated report about crop rotation in northern orchards.")


@pytest.fixture(autouse=True)
def unpaced(monkeypatch):
    monkeypatch.setattr(provider, "MIN_DELAY", {})
    monkeypatch.setattr(provider, "DEFAULT_DELAY", 0.0)
    monkeypatch.setattr(provider, "SLOW_SHARE", 0.0)  # a busy machine is no slow provider


@pytest.fixture
def world(lib, grant):  # noqa: F811 - imported fixture
    data = yaml.safe_load(grant.read_text())
    data["research"]["providers"] = ["arxiv", "doi", "openreview"]
    grant.write_text(yaml.safe_dump(data))
    l.install(lib, lib.registry.library_id())
    return new_run(lib)


def known(lib, *identifiers, title=TITLE):
    """A paper that the library has under these identifiers."""
    return lib.registry.upsert_paper(
        PaperRecord(
            identifiers=[parse_identifier(x) for x in identifiers], source="fixture", title=title
        ),
        "fixture",
    ).paper_id


def new_run(lib, request="x", cutoff="2025-01-01", providers=("arxiv", "doi", "openreview")):
    run = l.open_run(
        lib,
        "host",
        "task",
        request,
        l.Scope(
            project="demo",
            workflow="deep-research",
            question="topic",
            cutoff=cutoff,
            providers=list(providers),
        ),
    )
    s.local(lib, run, "topic")
    return run


class Web:
    """A handler per ``host/path`` prefix; anything else is 404. Records what was asked."""

    def __init__(self, routes):
        self.routes, self.seen = routes, []

    def __call__(self, req):
        where = req.url.host + req.url.path
        self.seen.append(str(req.url))
        for prefix, answer in self.routes.items():
            if where.startswith(prefix):
                result = answer(req) if callable(answer) else answer
                if req.url.host == "api.openalex.org" and isinstance(result, dict):
                    result = {"doi": req.url.path.removeprefix("/works/doi:")} | result
                return respond(result)
        return httpx.Response(404)

    def asked(self, host):
        return [u for u in self.seen if httpx.URL(u).host == host]


def respond(answer):
    if isinstance(answer, httpx.Response):
        return answer
    if isinstance(answer, bytes):
        return httpx.Response(200, content=answer, headers={"content-type": "application/pdf"})
    if isinstance(answer, dict):
        return httpx.Response(200, json=answer)
    return httpx.Response(200, text=answer)


def history(*sizes, note="", title="", author=""):
    facts = f"<title>{title}</title><authors>{author}</authors><comments>"
    return lambda req: arxiv_record(
        req.url.params["identifier"].rsplit(":", 1)[1], sizes or (100,), note
    ).replace("<comments>", facts)


def openalex(*locations, retracted=False):
    return {"locations": list(locations), "is_retracted": retracted}


def published(url):
    return {"version": "publishedVersion", "pdf_url": url}


def screen(lib, run, identifier, title=TITLE, author="Ada Lovelace", **kw):
    work = s.Work(identifier=identifier, title=title, author=author, **kw)
    result = s.screen(
        lib, run, [s.Group(basis="judgment", reason="relevant", items=[work.model_dump()])]
    )
    if result["rejected"]:
        code = result["exceptions"][0]["code"]
        raise LibraryError(code, code)
    return work.key()


def pump(lib, run, web):
    return t.pump(lib, run, httpx.MockTransport(web))


def item(lib, run, key):
    with l.transaction(lib) as c:
        return dict(c.execute("SELECT * FROM works WHERE run=? AND id=?", (run, key)).fetchone())


def shown(lib, run, key):
    return next(x for x in s.details(lib, run)["items"] if x["key"] == key)


# -- arXiv ------------------------------------------------------------------------------------


def test_unversioned_takes_newest_version_by_cutoff(lib, world):
    web = Web(
        {
            "oaipmh.arxiv.org/oai": history(10, 11, 12),  # February 1, 2, 3 of 2021
            "arxiv.org/pdf/2102.00001v2": PDF,
        }
    )
    run = new_run(lib, "early", cutoff="2021-02-02")
    key = screen(lib, run, "arxiv:2102.00001")
    pump(lib, run, web)
    got = shown(lib, run, key)
    assert got["state"] == "verified" and got["edition"] == "arxiv:2102.00001v2"
    assert t.read(lib, run, key)["ref"]
    assert web.asked("arxiv.org") == ["https://arxiv.org/pdf/2102.00001v2"]


def test_unversioned_reuses_the_newest_held_version_by_cutoff(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": history(10, 11, 12), "arxiv.org/pdf/": PDF})
    asked = "arxiv:2102.00001"
    archive(lib, world, screened_and_fetched(lib, world, web, asked + "v3"))
    web.routes["arxiv.org/pdf/"] = pdf_of(f"{TITLE}. The first version of the study.")
    early = new_run(lib, "early", cutoff="2021-02-01")
    first = screened_and_fetched(lib, early, web, asked)
    archive(lib, early, first)  # archived last, but the oldest
    sent = len(web.seen)
    editions = {}
    for name, cutoff in (("again", "2021-02-01"), ("late", "2025-01-01")):
        run = new_run(lib, name, cutoff=cutoff)
        key = screened_and_fetched(lib, run, web, asked)
        held = lib.registry.get_version(item(lib, run, key)["version"])
        editions[name] = held["version_label"]
    assert editions == {"again": "v1", "late": "v3"} and len(web.seen) == sent


def submit(lib, identifier, data):
    """One file submitted by hand from the owner's import directory."""
    original = lib.cfg.library.import_dirs[0] / "by-hand.pdf"
    original.write_bytes(data)
    kind, value = identifier.split(":", 1)
    host = {
        "arxiv": "https://arxiv.org/abs/",
        "doi": "https://doi.org/",
        "openreview": "https://openreview.net/forum?id=",
    }[kind]
    submitted = dict(
        item_id=value,
        source_kind="paper",
        source_url=host + value,
        identifiers=[identifier],
        title=TITLE,
        path=str(original),
        media_type="application/pdf",
    )
    return survey_intake.submit_survey(lib, "by-hand", "demo", [submitted])["items"][0]


def screened_and_fetched(lib, run, web, identifier):
    key = screen(lib, run, identifier)
    pump(lib, run, web)
    return key


def archive(lib, run, key):
    """Import and index the verified original of ``key``; returns the paper."""
    job = item(lib, run, key)["job"]
    Worker(lib).run_once([job])
    result = lib.registry.get_job(job)["result"]
    Worker(lib).run_until([result["index_job_id"]], 30, poll_s=0.01)
    search_index.sync(lib)
    return result["paper_id"]


def found(lib, **kw):
    return {x["paper_id"] for x in search_local(lib, "gradient orthogonalization", **kw)["results"]}


def test_withdrawn_paper_is_left_out_everywhere(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    old = screen(lib, world, "arxiv:2102.00021v1")
    pump(lib, world, web)
    pid = archive(lib, world, old)
    web.routes["arxiv.org/pdf/"] = pdf_of("Gradient methods for orchards.")
    other = screen(lib, world, "arxiv:2102.99999v1", title="Gradient methods for orchards")
    pump(lib, world, web)
    near = archive(lib, world, other)
    assert pid in found(lib, level="paper") and pid in found(lib)
    assert pid in [x["paper_id"] for x in similar_papers(lib, near)["results"]]
    web = Web(
        {
            "oaipmh.arxiv.org/oai": history(100, 0, note="Not ready. We withdraw it"),
            "arxiv.org/pdf/": PDF,
        }
    )
    run = new_run(lib, "later")
    key = screen(lib, run, "arxiv:2102.00021v2")  # not held, so arXiv is asked
    pump(lib, run, web)
    got = shown(lib, run, key)
    assert (got["state"], got["error"], got["withdrawn"]) == ("unavailable", "withdrawn", 1)
    assert got["correction"].startswith("arXiv: the latest version is withdrawn")
    assert not web.asked("arxiv.org") and not web.asked("export.arxiv.org")
    assert s.progress(lib, run)["breadth"]["relevant"] == 0
    # The library keeps the record, marked: out of search and holdings, refused at screening.
    assert lib.registry.get_paper(pid)["withdrawn"] and lib.registry.get_paper(pid)["versions"]
    assert pid not in found(lib, level="paper") and pid not in found(lib)
    assert pid not in found(lib, local_only=True)
    assert pid not in [x["paper_id"] for x in similar_papers(lib, near)["results"]]
    page = s.local(lib, run, "gradient", mode="exact")
    assert [x["paper_id"] for x in page["results"]] == [near]
    with pytest.raises(LibraryError, match="withdrawn"):
        screen(lib, new_run(lib, "third"), "arxiv:2102.00021v1")
    by_hand = submit(lib, "arxiv:2102.00021v2", pdf_of(f"{TITLE}. Second version."))
    assert (by_hand["status"], by_hand["error_code"]) == ("rejected", "withdrawn")
    su.sync(lib)  # never queued again
    assert item(lib, run, key)["state"] == "unavailable"


@pytest.mark.parametrize(
    "sizes,note,identifier,cutoff,error",
    [
        (
            (21,),
            "arXiv admin note: This version has been removed by arXiv administrators due to x",
            "arxiv:2102.00022v1",
            "2025-01-01",
            "withdrawn",
        ),
        ((100, 0, 100), "", "arxiv:2102.00002v2", "2025-01-01", "version_withdrawn"),
        ((100, 100), "", "arxiv:2102.00002", "2020-01-01", "outside_cutoff"),
        ((100, 100), "", "arxiv:2102.00002v2", "2021-02-01", "outside_cutoff"),
        ((100, 100), "", "arxiv:2102.00002v9", "2025-01-01", "not_found"),
    ],
)
def test_arxiv_refusals(lib, world, sizes, note, identifier, cutoff, error):
    web = Web({"oaipmh.arxiv.org/oai": history(*sizes, note=note), "arxiv.org/pdf/": PDF})
    run = new_run(lib, "r", cutoff=cutoff)
    key = screen(lib, run, identifier)
    pump(lib, run, web)
    state = "unavailable" if error == "withdrawn" else "ineligible"
    assert (item(lib, run, key)["state"], item(lib, run, key)["error"]) == (state, error)
    assert s.progress(lib, run)["breadth"]["relevant"] == 0
    assert not t.unsearched(lib, run)
    assert not web.asked("arxiv.org")


def test_withdrawal_between_download_and_intake(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": history(100, 100), "arxiv.org/pdf/": PDF})
    archive(lib, world, screened_and_fetched(lib, world, web, "arxiv:2102.00014v1"))
    run = new_run(lib, "later")
    key = screen(lib, run, "arxiv:2102.00014v2")
    t.acquire(lib, run, key, httpx.MockTransport(web))
    assert item(lib, run, key)["state"] == "verified"
    lib.registry.mark_withdrawn("arxiv", "2102.00014", "arXiv: the latest version is withdrawn")
    pump(lib, run, web)
    got = shown(lib, run, key)
    assert (got["state"], got["error"], got["withdrawn"]) == ("unavailable", "withdrawn", 1)
    assert got["job"] is None and not t.stage(lib, run, key).exists()


def test_restored_version_is_not_withdrawn(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": history(100, 0, 100), "arxiv.org/pdf/": PDF})
    key = screen(lib, world, "arxiv:2102.00003")
    pump(lib, world, web)
    assert shown(lib, world, key)["edition"] == "arxiv:2102.00003v3"


def test_held_version_dated_after_cutoff_is_not_reused(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": history(100, 100), "arxiv.org/pdf/": PDF})
    first = screen(lib, world, "arxiv:2102.00004v2")
    pump(lib, world, web)
    Worker(lib).run_once([item(lib, world, first)["job"]])
    pid = lib.registry.resolve_paper("arxiv", "2102.00004")
    [held] = lib.registry.get_paper(pid)["versions"]
    assert held["version_date"]["date"] == "2021-02-02"  # as arXiv dated the version fetched
    early = new_run(lib, "early", cutoff="2021-02-01")
    key = screen(lib, early, "arxiv:2102.00004")
    web.routes["arxiv.org/pdf/2102.00004v1"] = PDF
    pump(lib, early, web)
    assert shown(lib, early, key)["edition"] == "arxiv:2102.00004v1"
    late = new_run(lib, "late")
    key = screen(lib, late, "arxiv:2102.00004")
    web.seen.clear()
    pump(lib, late, web)
    got = shown(lib, late, key)
    assert (got["state"], got["edition"]) == ("reused", "arxiv:2102.00004v2") and not web.seen


def refused(call, code):
    with pytest.raises(LibraryError) as error:
        call()
    assert error.value.code == code


@pytest.mark.parametrize("archived", [False, True])
def test_withdrawal_reaches_the_task_s_ready_editions(lib, world, archived):
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    first = screened_and_fetched(lib, world, web, "arxiv:2102.00030v1")
    if archived:
        archive(lib, world, first)
        pump(lib, world, web)
    ref = t.read(lib, world, first)["ref"]
    web.routes["oaipmh.arxiv.org/oai"] = history(100, 0)
    screened_and_fetched(lib, world, web, "arxiv:2102.00030v2")
    s.adjudicate(lib, world, first, None, False, "relevant after all")  # cannot undo it
    view = s.details(lib, world)
    assert [x["withdrawn"] for x in view["items"]] == [1, 1]
    progress = s.progress(lib, world)
    assert progress["breadth"]["relevant"] == 0
    assert progress["originals"] == {"ready": 0, "waiting": 0, "unavailable": 0}
    refused(lambda: t.read(lib, world, first), "withdrawn")
    refused(
        lambda: s.publish(lib, world, progress["epoch"], "summary", "limits", [ref]),
        "invalid_evidence",
    )


def test_a_library_mark_reaches_running_tasks(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    key = screened_and_fetched(lib, world, web, "arxiv:2102.00031v1")
    archive(lib, world, key)
    pump(lib, world, web)
    ref = t.read(lib, world, key)["ref"]
    epoch = s.progress(lib, world)["epoch"]
    lib.registry.mark_withdrawn("arxiv", "2102.00031", "arXiv: the latest version is withdrawn")
    refused(lambda: s.publish(lib, world, epoch, "summary", "limits", [ref]), "stale_or_incomplete")
    got = shown(lib, world, key)
    assert got["withdrawn"] and got["correction"].startswith("arXiv:")
    assert s.progress(lib, world)["breadth"]["relevant"] == 0
    refused(lambda: t.read(lib, world, key), "withdrawn")


def test_a_decision_cannot_undo_a_retraction(lib, world):
    web = Web({"api.openalex.org/works/": openalex(retracted=True)})
    key = screened_and_fetched(lib, world, web, "doi:10.1000/retracted2")
    s.adjudicate(lib, world, key, None, False, "relevant")
    got = shown(lib, world, key)
    assert got["withdrawn"] and got["error"] == "withdrawn"
    assert s.progress(lib, world)["breadth"]["relevant"] == 0
    refused(lambda: t.metadata(lib, world, key), "withdrawn")


def test_retraction_learnt_while_looking_for_a_preprint(lib, world):
    answers = [openalex(), openalex(retracted=True)]
    web = Web({"api.openalex.org/works/": lambda req: answers.pop(0)})
    key = screened_and_fetched(lib, world, web, "doi:10.1000/later")
    got = shown(lib, world, key)
    assert got["error"] == "withdrawn" and len(s.details(lib, world)["items"]) == 1


def test_no_preprint_for_a_work_dropped_during_the_search(lib, world):
    def answer(req):
        s.adjudicate(lib, world, key, None, True, "off topic")
        return feed(("2102.00032", TITLE, "Ada Lovelace"))

    key = screen(lib, world, "s2:" + "9" * 40)
    pump(lib, world, Web({"export.arxiv.org/api/query": answer}))
    assert len(s.details(lib, world)["items"]) == 1


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(404),
        httpx.Response(410),
        '<OAI-PMH><error code="idDoesNotExist">none</error></OAI-PMH>',
    ],
)
def test_no_record_does_not_clear_a_mark(lib, world, answer):
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    pid = archive(lib, world, screened_and_fetched(lib, world, web, "arxiv:2102.00033v1"))
    lib.registry.mark_withdrawn("arxiv", "2102.00033", "arXiv: the latest version is withdrawn")
    counts = withdrawals.check(
        lib, transport=httpx.MockTransport(Web({"oaipmh.arxiv.org": answer}))
    )
    assert (counts["unknown"], counts["cleared"]) == (1, 0) and lib.registry.withdrawn(pid)


def test_model_addresses_are_only_recognised_venue_pages(lib, world):
    web = Web({"www.nature.com/sample.pdf": PDF, "export.arxiv.org/api/query": feed()})
    key = screened_and_fetched(lib, world, web, "https://www.nature.com/sample.pdf")
    assert shown(lib, world, key)["error"] == "no_route" and not web.asked("www.nature.com")


@pytest.mark.parametrize(
    "url,fetched",
    [
        (
            "http://aclanthology.org/p19-1001/?x=1",
            "https://aclanthology.org/P19-1001.pdf",
        ),
        (
            "https://aclanthology.org/2020.findings-emnlp.12.pdf",
            "https://aclanthology.org/2020.findings-emnlp.12.pdf",
        ),
        (
            "https://proceedings.neurips.cc/paper_files/paper/2023/hash/"
            + "a" * 32
            + "-Abstract-Conference.html",
            "https://proceedings.neurips.cc/paper_files/paper/2023/hash/"
            + "a" * 32
            + "-Abstract-Conference.html",
        ),
        (
            "https://papers.nips.cc/paper/7181-attention-is-all-you-need",
            "https://papers.nips.cc/paper/7181-attention-is-all-you-need.pdf",
        ),
        (
            "https://proceedings.mlr.press/v139/radford21a/radford21a.pdf",
            "https://proceedings.mlr.press/v139/radford21a/radford21a.pdf",
        ),
        (
            "https://openaccess.thecvf.com/content_CVPR_2019/html/A_B_CVPR_2019_paper.html",
            "https://openaccess.thecvf.com/content_CVPR_2019/html/A_B_CVPR_2019_paper.html",
        ),
        (
            "https://openaccess.thecvf.com/content/CVPR2023/papers/A_paper.pdf",
            "https://openaccess.thecvf.com/content/CVPR2023/papers/A_paper.pdf",
        ),
    ],
)
def test_venue_addresses(url, fetched):
    assert sources.venue_url(url) == fetched


@pytest.mark.parametrize(
    "url",
    [
        "https://aclanthology.org/people/a/ada/",
        "https://proceedings.neurips.cc/paper/2020/file/" + "a" * 32 + "-Supplemental.pdf",
        "https://proceedings.mlr.press/v139/radford21a/radford21a-supp.pdf",
        "https://openaccess.thecvf.com/content/CVPR2023/supplemental/A.pdf",
        "https://proceedings.mlr.press/v139/../x.html",
        "https://evil.example/v1/a.html",
        "https://user@aclanthology.org/P19-1001",
        "https://aclanthology.org:8443/P19-1001",
    ],
)
def test_other_addresses_are_not_venue_pages(url):
    assert sources.venue_url(url) is None


def test_a_long_venue_address_is_read_at_once():
    name = "_".join(["Ab"] * 22)
    page = f"https://openaccess.thecvf.com/content/CVPR2024/papers/{name}_paper.pdf"
    started = time.process_time()
    assert sources.venue_url(page) == page
    assert time.process_time() - started < 1


def redirect(**headers):
    target = "https://assets-eu.researchsquare.com/files/a.pdf"
    return httpx.Response(302, headers={"location": target} | headers)


@pytest.mark.parametrize("case", ["cancelled", "destination", "retry_after"])
def test_each_redirect_hop_asks_again(lib, world, case):
    def moved(req):
        if case == "cancelled":
            l.control(lib, world, "cancel")
        return redirect(**({"retry-after": "3600"} if case == "retry_after" else {}))

    web = Web(
        {
            "www.researchsquare.com/article/rs-78/v1.pdf": moved,
            "assets-eu.researchsquare.com/files/a.pdf": PDF,
        }
    )
    key = screen(lib, world, "doi:10.21203/rs.3.rs-78/v1")
    if case == "destination":
        with l.transaction(lib) as c:
            c.execute(
                "INSERT INTO pacing VALUES('host:assets-eu.researchsquare.com',?,1)",
                (time.time() + 3600,),
            )
    if case == "cancelled":
        refused(lambda: pump(lib, world, web), "cancelled")
    else:
        pump(lib, world, web)
        row = item(lib, world, key)
        if case == "destination":
            assert row["state"] == "retry_wait" and row["retry"] > time.time() + 3000
        else:
            assert (row["state"], row["error"]) == ("unavailable", "redirect_deferred")
    assert not web.asked("assets-eu.researchsquare.com")


def test_a_short_redirect_pause_is_waited(lib, world):
    web = Web(
        {
            "www.researchsquare.com/article/rs-79/v1.pdf": redirect(**{"retry-after": "1"}),
            "assets-eu.researchsquare.com/files/a.pdf": PDF,
        }
    )
    started = time.monotonic()
    key = screened_and_fetched(lib, world, web, "doi:10.21203/rs.3.rs-79/v1")
    assert shown(lib, world, key)["state"] == "verified" and time.monotonic() - started >= 1


def test_a_bot_check_ends_the_attempt_and_puts_off_the_search(lib, world):
    challenge = httpx.Response(403, headers={"cf-mitigated": "challenge"})
    web = Web(
        {
            "api.openalex.org/works/": openalex(
                published("https://www.nature.com/a.pdf"),
                published("https://link.springer.com/b.pdf"),
            ),
            "www.nature.com/a.pdf": challenge,
            "link.springer.com/b.pdf": PDF,
            "export.arxiv.org/api/query": challenge,
        }
    )
    key = screened_and_fetched(lib, world, web, "doi:10.1145/8")
    pump(lib, world, web)
    assert shown(lib, world, key)["error"] == "challenge"
    assert not web.asked("link.springer.com") and len(web.asked("export.arxiv.org")) == 1
    web.routes["export.arxiv.org/api/query"] = feed()
    pause_over(lib)
    pump(lib, world, web)
    assert len(web.asked("export.arxiv.org")) == 2 and not t.unsearched(lib, world)


def test_no_title_search_after_the_budget(lib, world):
    web = Web({"export.arxiv.org/api/query": feed()})
    key = screen(lib, world, "s2:" + "f" * 40)
    l.observe(lib, world, "call", "main", estimate=1050)
    pump(lib, world, web)
    pump(lib, world, web)
    assert shown(lib, world, key)["error"] == "no_route" and not web.seen
    assert not t.unsearched(lib, world)
    with l.transaction(lib) as c:
        assert not c.execute("SELECT 1 FROM events WHERE kind='substitute_search'").fetchone()


@pytest.mark.parametrize(
    "note_,error",
    [
        (
            {"readers": ["ICLR/Reviewers"], "content": {"venueid": {"value": "Hidden/Withdrawn"}}},
            "not_public",
        ),
        (
            {
                "readers": ["everyone"],
                "content": {"venueid": {"value": "Hidden/Withdrawn", "readers": ["ICLR/Chairs"]}},
            },
            "withdrawn",
        ),
    ],
)
def test_restricted_openreview_text_is_never_kept(lib, world, note_, error):
    signed_in()
    answer = {"notes": [{"id": "Xy12"} | note_]}
    key = screened_and_fetched(lib, world, Web({"api2.openreview.net/": answer}), "openreview:Xy12")
    assert shown(lib, world, key)["error"] == error
    with l.transaction(lib) as c:
        kept = json.dumps([tuple(x) for x in c.execute("SELECT payload FROM events")])
    assert "Hidden" not in kept + json.dumps(s.details(lib, world))


def test_a_withdrawn_submission_does_not_hide_the_paper(lib, world):
    signed_in()
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    pid = archive(lib, world, screened_and_fetched(lib, world, web, "arxiv:2102.00034v1"))
    with lib.registry.write() as c:  # the library knows the two are one paper
        c.execute(
            "INSERT INTO identifiers(paper_id,namespace,value,provenance,created_at) "
            "VALUES(?,'openreview','Xy12','test','x')",
            (pid,),
        )
    withdrawn = note(venue={"value": "ICLR 2025 Conference Withdrawn Submission"})
    key = screened_and_fetched(
        lib, world, Web({"api2.openreview.net/": withdrawn}), "openreview:Xy12"
    )
    assert shown(lib, world, key)["error"] == "withdrawn"
    assert not lib.registry.withdrawn(pid)


@pytest.mark.parametrize("second", [PDF, None])
def test_an_unreadable_file_is_refused(lib, world, second):
    junk = b"%PDF-1.4\njunk\nstartxref\n0\n%%EOF"
    locations = [published("https://www.nature.com/a.pdf")]
    if second:
        locations.append(published("https://link.springer.com/b.pdf"))
    web = Web(
        {
            "api.openalex.org/works/": openalex(*locations),
            "www.nature.com/a.pdf": junk,
            "link.springer.com/b.pdf": PDF,
        }
    )
    key = screened_and_fetched(lib, world, web, "doi:10.1145/7")
    got = shown(lib, world, key)
    assert (got["state"], got["error"]) == (
        ("verified", None) if second else ("unavailable", "corrupt")
    )


# -- DOI and publishers -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "identifier,routes",
    [
        (
            "doi:10.18653/v1/2020.acl-main.1",
            {"aclanthology.org/2020.acl-main.1.pdf": PDF},
        ),
        (
            "doi:10.18653/v1/p19-1001",
            {"aclanthology.org/P19-1001.pdf": PDF},
        ),
        (
            "doi:10.21203/rs.3.rs-77/v1",
            {
                "www.researchsquare.com/article/rs-77/v1.pdf": httpx.Response(
                    302, headers={"location": "https://assets-eu.researchsquare.com/files/a.pdf"}
                ),
                "assets-eu.researchsquare.com/files/a.pdf": PDF,
            },
        ),
        (
            "doi:10.5281/zenodo.5",
            {
                "zenodo.org/api/records/5/files/paper.pdf/content": httpx.Response(
                    200, content=PDF, headers={"content-type": "application/octet-stream"}
                ),
                "zenodo.org/api/records/5": {
                    "metadata": {"access_right": "open"},
                    "files": [
                        {
                            "key": "paper.pdf",
                            "size": 9,
                            "links": {
                                "self": "https://zenodo.org/api/records/5/files/paper.pdf/content"
                            },
                        }
                    ],
                },
            },
        ),
        (
            "doi:10.52202/1-2",
            {
                "api.openalex.org/works/doi:10.52202/1-2": openalex(
                    published("https://proceedings.neurips.cc/paper/x-Paper.pdf")
                ),
                "proceedings.neurips.cc/paper/x-Paper.pdf": PDF,
            },
        ),
        (
            "https://proceedings.mlr.press/v300/a26e.html",
            {
                "proceedings.mlr.press/v300/a26e.html": (
                    '<html><meta name="citation_pdf_url" content='
                    '"https://raw.githubusercontent.com/mlresearch/v300/main/a26e.pdf"></html>'
                ),
                "raw.githubusercontent.com/mlresearch/v300/main/a26e.pdf": PDF,
            },
        ),
    ],
)
def test_open_routes(lib, world, identifier, routes):
    web = Web(routes)
    key = screen(lib, world, identifier)
    pump(lib, world, web)
    got = shown(lib, world, key)
    assert got["state"] == "verified", got
    assert got["edition"] == str(s.parse_identifier(identifier))
    Worker(lib).run_once([item(lib, world, key)["job"]])
    pump(lib, world, web)
    assert shown(lib, world, key)["intake"] == "archived"


@pytest.mark.parametrize(
    "locations,served,error",
    [
        ([], None, "not_open"),
        ([published("https://dl.acm.org/doi/pdf/10.1145/1")], None, "not_open"),
        ([published("http://169.254.169.254/latest")], None, "not_open"),
        ([published("https://www.nature.com/a.pdf")], OTHER, "title_mismatch"),
        ([published("https://www.nature.com/a.pdf")], "<html>paywall</html>", "not_pdf"),
        (
            [published("https://www.nature.com/a.pdf")],
            httpx.Response(403, headers={"cf-mitigated": "challenge"}),
            "challenge",
        ),
        (
            [published("https://www.nature.com/a.pdf")],
            httpx.Response(302, headers={"location": "https://evil.example/a.pdf"}),
            "redirect_denied",
        ),
    ],
)
def test_undeliverable_doi(lib, world, locations, served, error):
    routes = {"api.openalex.org/works/doi:10.1145/1": openalex(*locations)}
    if served is not None:
        routes["www.nature.com/a.pdf"] = served
    web = Web(routes)
    key = screen(lib, world, "doi:10.1145/1")
    pump(lib, world, web)
    got = shown(lib, world, key)
    assert (got["state"], got["error"]) == ("unavailable", error)
    assert got["link"] == "https://doi.org/10.1145/1"
    assert not web.asked("dl.acm.org") and not web.asked("evil.example")
    assert not t.stage(lib, world, key).exists()


@pytest.mark.parametrize(
    "first",
    [httpx.Response(500), httpx.Response(400), httpx.Response(202), PDF[:-3000] + b"\n", b""],
    ids=["500", "400", "202", "cut", "empty"],
)
def test_another_address_of_the_edition_is_asked_before_a_retry(lib, world, first):
    answers = {
        "www.nature.com/a.pdf": first,
        "www.mdpi.com/a.pdf": PDF,
    }
    addresses = [published(f"https://{where}") for where in answers]
    web = Web({"api.openalex.org/works/doi:10.1145/1": openalex(*addresses)} | answers)
    key = screen(lib, world, "doi:10.1145/1")
    pump(lib, world, web)
    assert shown(lib, world, key)["state"] == "verified"
    assert len(web.asked("www.nature.com")) == len(web.asked("www.mdpi.com")) == 1


def test_an_address_that_may_recover_outranks_a_permanent_answer(lib, world):
    web = Web(
        {
            "api.openalex.org/works/doi:10.1145/1": openalex(
                published("https://www.nature.com/a.pdf"), published("https://www.mdpi.com/a.pdf")
            ),
            "www.nature.com/a.pdf": httpx.Response(500),
        }
    )
    key = screen(lib, world, "doi:10.1145/1")
    pump(lib, world, web)
    got = shown(lib, world, key)
    assert (got["state"], got["error"]) == ("retry_wait", "provider_outage")
    assert len(web.asked("www.mdpi.com")) == 1


def test_retracted_work_is_withdrawn(lib, world):
    web = Web({"api.openalex.org/works/": openalex(retracted=True)})
    key = screen(lib, world, "doi:10.1000/retracted")
    pump(lib, world, web)
    got = shown(lib, world, key)
    assert (got["error"], got["withdrawn"]) == ("withdrawn", 1)
    assert "retracted" in got["correction"] and not web.asked("export.arxiv.org")


# -- preprint substitutes ---------------------------------------------------------------------


def test_preprint_stands_in_for_the_published_edition(lib, world):
    web = Web(
        {
            "api.openalex.org/works/doi:10.1145/2": openalex(
                {"version": "submittedVersion", "landing_page_url": "http://arxiv.org/abs/2102.1"}
                | {"landing_page_url": "https://arxiv.org/abs/2102.00005"}
            ),
            "oaipmh.arxiv.org/oai": history(100, title=TITLE),
            "arxiv.org/pdf/2102.00005v1": PDF,
        }
    )
    key = screen(lib, world, "doi:10.1145/2")
    pump(lib, world, web)
    [requested, copy] = s.details(lib, world)["items"]
    assert (requested["state"], requested["error"]) == ("unavailable", "not_open")
    assert copy["substitute_for"] == key and copy["group"] == key and copy["state"] == "pending"
    assert copy["reason"] == "Preprint of doi:10.1145/2, not deliverable: not_open"
    pump(lib, world, web)
    assert shown(lib, world, copy["key"])["edition"] == "arxiv:2102.00005v1"
    pump(lib, world, web)  # searched once
    assert s.progress(lib, world)["breadth"]["relevant"] == 1
    assert len(s.details(lib, world)["items"]) == 2
    s.adjudicate(lib, world, key, None, True, "off topic")
    assert all(x["withdrawn"] for x in s.details(lib, world)["items"])
    s.adjudicate(lib, world, key, None, False, "on topic after all")
    assert not any(x["withdrawn"] for x in s.details(lib, world)["items"])


ORCHARDS = "An unrelated report about crop rotation in northern orchards"
ABSENT = '<OAI-PMH><error code="idDoesNotExist"/></OAI-PMH>'


def located(title, author, *found):
    """OpenAlex names 2102.00777, which has this title and author, as a location of 10.1145/2."""
    place = {"version": "submittedVersion", "landing_page_url": "https://arxiv.org/abs/2102.00777"}
    names = [{"author": {"display_name": "Ada Lovelace"}}]
    records = {ident: history(title=t, author=a) for ident, t, a in found}
    records["2102.00777"] = history(title=title, author=author)
    return Web(
        {
            "api.openalex.org/works/": openalex(place) | {"title": TITLE, "authorships": names},
            "oaipmh.arxiv.org/oai": lambda req: records[req.url.params["identifier"][-10:]](req),
            "export.arxiv.org/api/query": feed(*found),
            "arxiv.org/pdf/": pdf_of(f"{title}. We study it in detail."),
        }
    )


@pytest.mark.parametrize(
    "title, author, same",
    [
        (TITLE, "L. A.", True),
        ("Orthogonal gradients in large runs", "A. Lovelace", True),
        ("Orthogonal gradients in large runs", "Charles Babbage, A. Lovelace Jr.", True),
        ("Orthogonal gradients in large runs", "Lovelace Ada K.", True),
        (ORCHARDS, "Ada Ramirez, Someone Else", False),
        (ORCHARDS, "Casey Ada, Charles Lovelace", False),
        (ORCHARDS, "Anna Lovelace", False),
    ],
)
def test_a_location_is_the_preprint_unless_its_title_and_authors_both_differ(
    lib, world, title, author, same
):
    web = located(title, author, ("2102.00005", TITLE, "Ada Lovelace"))
    key = screen(lib, world, "doi:10.1145/2", author="")
    pump(lib, world, web)
    [_, copy] = s.details(lib, world)["items"]
    assert copy["identifier"] == ("arxiv:2102.00777" if same else "arxiv:2102.00005")
    if not same:  # the paper at the wrong location can still be selected for its own sake
        own = screen(lib, world, "arxiv:2102.00777", title, author)
        pump(lib, world, web)
        assert shown(lib, world, own)["state"] == "verified"
        assert (shown(lib, world, own)["group"], copy["group"]) == (None, key)


@pytest.mark.parametrize("answer, tried", [(ABSENT, 1), ("<html>", 1), (httpx.Response(503), 2)])
def test_a_location_without_a_record_does_not_end_the_search(lib, world, answer, tried):
    web = located(TITLE, "Ada Lovelace", ("2102.00005", TITLE, "Ada Lovelace"))
    record = web.routes["oaipmh.arxiv.org/oai"]
    web.routes["oaipmh.arxiv.org/oai"] = lambda req: (
        answer if "2102.00777" in str(req.url) else record(req)
    )
    screen(lib, world, "doi:10.1145/2")
    pump(lib, world, web)
    assert len(s.details(lib, world)["items"]) == (2 if tried == 1 else 1)
    web.routes["oaipmh.arxiv.org/oai"] = record  # after an outage it is asked again
    with l.transaction(lib) as c:
        c.execute("UPDATE works SET retry=0")
        c.execute("DELETE FROM pacing")
    pump(lib, world, web)
    [_, copy] = s.details(lib, world)["items"]
    assert copy["identifier"] == ("arxiv:2102.00005" if tried == 1 else "arxiv:2102.00777")


@pytest.mark.parametrize("trouble", ["a pause", "a broken record"])
def test_an_interrupted_search_goes_on_where_it_stopped(lib, world, trouble):
    web = located(ORCHARDS, "Someone Else", ("2102.00005", TITLE, "Ada Lovelace"))
    found, record = (web.routes[x] for x in ("export.arxiv.org/api/query", "oaipmh.arxiv.org/oai"))
    if trouble == "a pause":
        ask = {"Retry-After": "30", "X-RateLimit-Remaining": "0"}
        web.routes["export.arxiv.org/api/query"] = lambda req: httpx.Response(
            200, text=found, headers=ask
        )
    else:
        web.routes["oaipmh.arxiv.org/oai"] = lambda req: (
            "<html>" if "2102.00005" in str(req.url) else record(req)
        )
    screen(lib, world, "doi:10.1145/2")
    pump(lib, world, web)
    assert len(s.details(lib, world)["items"]) == 1
    web.routes["oaipmh.arxiv.org/oai"] = record
    with l.transaction(lib) as c:
        c.execute("UPDATE works SET retry=0")
        c.execute("DELETE FROM pacing")
    pump(lib, world, web)
    [_, copy] = s.details(lib, world)["items"]
    assert copy["identifier"] == "arxiv:2102.00005"
    assert len(web.asked("export.arxiv.org")) == 1
    assert sum("2102.00777" in url for url in web.asked("oaipmh.arxiv.org")) == 1


@pytest.mark.parametrize(
    "name, other, same",
    [
        ("Ada Lovelace", "Lovelace, A. K.", True),
        ("Ada Lovelace Jr.", "Ada K. Lovelace", True),
        ("Ada Kim Lovelace", "AK Lovelace III", True),
        ("Klaus-Robert Müller", "K.-R. Muller", True),
        ("Ada Lovelace", "Lovelace", True),
        ("Ada Lovelace", "Ada", False),  # as in "Someone, Ada"
        ("Lovelace A.", "Lovelace Ada", True),
        ("Ada Lovelace", "Ada Ramirez", False),
        ("Ada Lovelace", "Ada L. Ramirez", False),
        ("Ada Lovelace", "Casey Ada", False),
        ("Ada Lovelace", "Charles Lovelace", False),
        ("Ada Lovelace", "Anna Lovelace", False),
        ("Ada Lovelace", "ADA LOVELACE", True),
        ("Ada K. Lovelace", "Ada M. Lovelace", False),
        ("Ada K. Lovelace", "AM Lovelace", False),
        ("Kim Ada Lovelace", "A. K. Lovelace", False),
        ("Min-Jun Kim", "Minjun Kim", True),
        ("LI Wei", "Wei Li", True),
        ("W. Li", "Wei LI", True),
        ("Lim, A.", "LIM Ada", True),
        ("Ada Lim", "AK Lim", True),
        ("Ada LIM", "AK Lim", True),
        ("Ada Lovelace", "Lovelace AK", True),
        ("A. Lim", "Casey LIM", False),
        ("Ada Lim", "Ada LIN", False),
        ("Ada Lu", "Ada LI", False),
        ("II Rabi", "Ada Rabi", False),
        ("Ada Kim Lovelace", "Kim Ada Lovelace", False),
        ("Ada Kim Lovelace", "Lovelace Ada Kim", True),
        ("Ada Kim Lovelace", "Lovelace Kim Ada", False),
        ("Ada Kim Lovelace", "Lovelace, A.", True),
        ("Ada Kim Lovelace", "Lovelace, K. A.", False),
        ("Ada Lovelace Kim", "Lovelace Kim, Ada", True),
        ("AK Lovelace", "Lovelace, Ada Kim", True),
        ("Ada Lovelace", "Lovelace, Ada, Jr.", True),
        ("Ada Lovelace, Jr.", "A. Lovelace", True),
        ("Ada Lovelace", "", False),
    ],
)
def test_two_names_of_one_person(name, other, same):
    assert (sources._one_person(name, other), sources._one_person(other, name)) == (same, same)


@pytest.mark.parametrize(
    "published, author, same",
    [
        ("Ada Kim Lovelace", "Kim Ada Lovelace", False),
        ("Ada Kim Lovelace", "Lovelace Ada Kim", True),
        ("A. Lim", "Ada LIM", True),
        ("A. Lim", "LIM Ada", True),
        ("A. Lim", "Casey LIM", False),
    ],
)
def test_the_same_names_in_another_order_are_another_author(lib, world, published, author, same):
    web = located(ORCHARDS, author)
    names = [{"author": {"display_name": published}}]
    web.routes["api.openalex.org/works/"]["authorships"] = names
    screen(lib, world, "doi:10.1145/2", author="")
    pump(lib, world, web)
    assert len(s.details(lib, world)["items"]) == 1 + same


def test_a_candidate_is_compared_again_with_the_authors_named_later(lib, world):
    """One answer of the source left them out, and then the search was interrupted."""
    web = located("Orthogonal gradients in large runs", "A. Lovelace")
    usual = dict(web.routes)
    web.routes["api.openalex.org/works/"] = usual["api.openalex.org/works/"] | {"authorships": []}
    web.routes["export.arxiv.org/api/query"] = httpx.Response(503)
    screen(lib, world, "doi:10.1145/2", author="")
    pump(lib, world, web)
    assert len(s.details(lib, world)["items"]) == 1
    web.routes.update(usual)
    with l.transaction(lib) as c:
        c.execute("UPDATE works SET retry=0")
        c.execute("DELETE FROM pacing")
    pump(lib, world, web)
    [_, copy] = s.details(lib, world)["items"]
    assert copy["identifier"] == "arxiv:2102.00777"


@pytest.mark.parametrize("author", ["Someone Else", "Anna Lovelace"])
def test_a_hit_of_the_title_search_is_compared_with_its_record_as_well(lib, world, author):
    """The search index has the title under the identifier of another paper, selected on its own."""
    hits = [(ident, TITLE, "Ada Lovelace") for ident in ("2102.00777", "2102.00005")]
    web = located(ORCHARDS, author, *hits)
    own = screen(lib, world, "arxiv:2102.00777", ORCHARDS, author)
    pump(lib, world, web)
    key = screen(lib, world, "doi:10.1145/2")
    pump(lib, world, web)
    [_, _, copy] = s.details(lib, world)["items"]
    assert web.asked("export.arxiv.org") and copy["identifier"] == "arxiv:2102.00005"
    assert (shown(lib, world, own)["group"], copy["group"]) == (None, key)
    lib.registry.mark_withdrawn("doi", "10.1145/2", "retracted")
    assert not shown(lib, world, own)["withdrawn"] and shown(lib, world, copy["key"])["withdrawn"]


def test_a_withdrawn_hit_of_the_title_search_is_passed_over(lib, world):
    """Such as a submission that was made twice."""
    hits = [(ident, TITLE, "Ada Lovelace") for ident in ("2102.00004", "2102.00005")]
    web = located(ORCHARDS, "Someone Else", *hits)
    lib.registry.mark_withdrawn("arxiv", "2102.00004", "submitted twice")
    screen(lib, world, "doi:10.1145/2")
    pump(lib, world, web)
    [_, copy] = s.details(lib, world)["items"]
    assert copy["identifier"] == "arxiv:2102.00005"


def test_a_location_without_a_record_is_compared_again_when_its_title_is_found(lib, world):
    """The first search was interrupted, and arXiv has the record now."""
    web = located(TITLE, "Ada Lovelace", ("2102.00777", TITLE, "Ada Lovelace"))
    usual = dict(web.routes)
    web.routes["oaipmh.arxiv.org/oai"] = ABSENT
    web.routes["export.arxiv.org/api/query"] = httpx.Response(503)
    screen(lib, world, "doi:10.1145/2")
    pump(lib, world, web)
    assert len(s.details(lib, world)["items"]) == 1
    web.routes.update(usual)
    with l.transaction(lib) as c:
        c.execute("UPDATE works SET retry=0")
        c.execute("DELETE FROM pacing")
    pump(lib, world, web)
    [_, copy] = s.details(lib, world)["items"]
    assert copy["identifier"] == "arxiv:2102.00777"


def test_authors_that_the_source_named_before_still_count(lib, world):
    """Its next answer leaves them out."""
    web = located("Orthogonal gradients in large runs", "A. Lovelace")
    record = web.routes["api.openalex.org/works/"]
    web.routes["api.openalex.org/works/"] = lambda req: (
        record if len(web.asked("api.openalex.org")) == 1 else record | {"authorships": []}
    )
    screen(lib, world, "doi:10.1145/2", author="")
    pump(lib, world, web)
    [_, copy] = s.details(lib, world)["items"]
    assert copy["identifier"] == "arxiv:2102.00777"


@pytest.mark.parametrize(
    "host, answers, compared", [("api.openalex.org", 2, 0), ("oaipmh.arxiv.org", 1, 1)]
)
def test_no_location_is_compared_once_the_budget_is_spent(lib, world, host, answers, compared):
    """That is still exploring, unlike the delivery of what was selected."""
    places = [published(f"https://arxiv.org/pdf/2102.0077{n}") for n in range(4)]

    def answer(req):
        if len(web.asked(host)) == answers:  # spent while this answer is under way
            l.observe(lib, world, "call", "main", estimate=1050)
        if req.url.host == "api.openalex.org":
            return openalex(*places) | {"title": TITLE}
        return history(title=ORCHARDS)(req)

    web = Web({"api.openalex.org/works/": answer, "oaipmh.arxiv.org/oai": answer})
    screen(lib, world, "doi:10.1145/2")
    pump(lib, world, web)
    assert len(web.asked("oaipmh.arxiv.org")) == compared and not web.asked("export.arxiv.org")


@pytest.mark.parametrize("read_first", [False, True])
@pytest.mark.parametrize("same", [False, True])
def test_a_screened_preprint_counts_with_the_request_only_if_they_are_one_paper(
    lib, world, read_first, same
):
    """By arXiv's record of it. The hints it was screened with say the opposite."""
    title = "Orthogonal gradients in large runs" if same else ORCHARDS
    web = located(title, "Ada Lovelace" if same else "Someone Else")
    preprint = screen(lib, world, "arxiv:2102.00777", *((ORCHARDS, "") if same else (TITLE,)))
    key = screen(lib, world, "doi:10.1145/2", author="")
    if not read_first:  # the publisher answers before arXiv does
        with l.transaction(lib) as c:
            c.execute("UPDATE works SET retry=? WHERE id=?", (time.time() + 60, preprint))
    pump(lib, world, web)
    assert shown(lib, world, preprint)["group"] == (key if same else None)
    assert s.progress(lib, world)["breadth"]["relevant"] == 2 - same
    lib.registry.mark_withdrawn("doi", "10.1145/2", "retracted")
    with l.transaction(lib) as c:
        assert set(s.settle(lib, c, world)) == ({key, preprint} if same else {key})


@pytest.mark.parametrize("named, found", [("Ada Lovelace", True), ("Alan Turing", False)])
def test_the_title_search_uses_the_authors_the_source_names(lib, world, named, found):
    names = [{"author": {"display_name": "Ada Lovelace"}}]
    web = Web(
        {
            "api.openalex.org/works/": openalex() | {"title": TITLE, "authorships": names},
            "export.arxiv.org/api/query": feed(("2102.00005", TITLE, named)),
            "oaipmh.arxiv.org/oai": history(title=TITLE, author=named),
        }
    )
    screen(lib, world, "doi:10.1145/2", author="")
    pump(lib, world, web)
    assert len(s.details(lib, world)["items"]) == 1 + found


def feed(*entries):
    body = "".join(
        f"<entry><id>https://arxiv.org/abs/{ident}v1</id><title>{title}</title>"
        f"<author><name>{author}</name></author></entry>"
        for ident, title, author in entries
    )
    return f'<feed xmlns="http://www.w3.org/2005/Atom">{body}</feed>'


def test_a_paced_search_puts_off_one_work_a_pass(lib, world):
    web = Web({"export.arxiv.org/api/query": feed()})
    for n in "ab":
        screen(lib, world, "s2:" + n * 40, title=f"{TITLE} {n}")
    with l.transaction(lib) as c:
        c.execute("INSERT OR REPLACE INTO pacing VALUES('arxiv',?,3)", (time.time() + 30,))
    pump(lib, world, web)
    with l.transaction(lib) as c:
        put_off, untouched = sorted(
            (r[0] for r in c.execute("SELECT retry FROM works")), reverse=True
        )
    assert put_off > time.time() and untouched == 0 and not web.seen


def test_title_search_skips_words_arxiv_does_not_index(lib, world):
    web = Web({"export.arxiv.org/api/query": feed()})
    screen(lib, world, "s2:" + "b" * 40, title="Planning with Proofs that are not Slow")
    pump(lib, world, web)
    [asked] = web.asked("export.arxiv.org")
    assert httpx.URL(asked).params["search_query"] == "ti:Planning AND ti:Proofs AND ti:Slow"


def test_preprint_found_by_its_title(lib, world):
    web = Web(
        {
            "export.arxiv.org/api/query": feed(
                ("2102.00006", "Gradient orthogonalization at small scale", "Ada Lovelace"),
                ("2102.00007", TITLE, "Charles Babbage"),
                ("2102.00008", "Gradient Orthogonalization  at Scale", "A. Lovelace"),
            ),
            "oaipmh.arxiv.org/oai": history(title=TITLE),
        }
    )
    key = screen(lib, world, "s2:" + "a" * 40)
    pump(lib, world, web)
    [requested, copy] = s.details(lib, world)["items"]
    assert (requested["error"], copy["identifier"]) == ("no_route", "arxiv:2102.00008")
    assert copy["substitute_for"] == key
    query = httpx.URL(web.asked("export.arxiv.org")[0]).params["search_query"]
    assert query == "ti:Gradient AND ti:orthogonalization AND ti:scale"


def test_private_files_are_never_searched_for(lib, world):
    web = Web({"export.arxiv.org/api/query": feed()})
    refused(lambda: screen(lib, world, "local:" + "b" * 64), "invalid_identifier")
    pump(lib, world, web)
    assert not s.details(lib, world)["items"] and not web.seen


def test_search_outage_is_retried(lib, world):
    web = Web({"export.arxiv.org/api/query": httpx.Response(503)})
    key = screen(lib, world, "s2:" + "c" * 40)
    pump(lib, world, web)
    assert item(lib, world, key)["error"] == "no_route" and item(lib, world, key)["retry"] > 0
    with l.transaction(lib) as c:
        assert not c.execute("SELECT 1 FROM events WHERE kind='substitute_search'").fetchone()
        c.execute("UPDATE works SET retry=0")
        c.execute("DELETE FROM pacing")
    web.routes["export.arxiv.org/api/query"] = feed()
    pump(lib, world, web)
    with l.transaction(lib) as c:
        assert c.execute("SELECT 1 FROM events WHERE kind='substitute_search'").fetchone()


def test_searches_take_turns_at_the_providers_pace(lib, world, monkeypatch):
    monkeypatch.setitem(provider.MIN_DELAY, "arxiv", 30.0)
    web = Web({"export.arxiv.org/api/query": feed()})
    second = [screen(lib, world, "s2:" + c * 40) for c in "de"][1]
    pump(lib, world, web)
    assert len(web.seen) == 1
    assert 25 < item(lib, world, second)["retry"] - time.time() <= 30


def test_published_request_is_not_met_by_a_held_preprint(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    preprint = screen(lib, world, "arxiv:2102.00009v1")
    pump(lib, world, web)
    Worker(lib).run_once([item(lib, world, preprint)["job"]])
    pid = lib.registry.resolve_paper("arxiv", "2102.00009")
    with lib.registry.write() as c:  # the library knows the two are one paper
        c.execute(
            "INSERT INTO identifiers(paper_id,namespace,value,provenance,created_at) "
            "VALUES(?,'doi','10.1145/9','test','x')",
            (pid,),
        )
    key = screen(lib, world, "doi:10.1145/9")
    pump(lib, world, Web({}))
    pump(lib, world, Web({}))
    [first, requested] = s.details(lib, world)["items"]
    assert (requested["state"], requested["error"]) == ("unavailable", "not_open")
    assert shown(lib, world, key)["paper"] == pid
    assert first["group"] == key  # the preprint already screened is counted with the request
    assert s.progress(lib, world)["breadth"]["relevant"] == 1


def test_manual_download_is_picked_up(lib, world, tmp_path):
    run = su.enroll(
        lib,
        l.Scope(
            project="demo",
            workflow="deep-research",
            question="topic",
            cutoff="2025-01-01",
            providers=["arxiv", "doi", "openreview"],
        ),
        [],
    ).run
    s.local(lib, run, "topic")
    key = screen(lib, run, "doi:10.1145/3")
    pump(lib, run, Web({}))
    assert shown(lib, run, key)["error"] == "not_open"
    su.sync(lib)
    assert item(lib, run, key)["state"] == "unavailable"
    Worker(lib).run_once([submit(lib, "doi:10.1145/3", PDF)["job_id"]])
    su.sync(lib)
    assert su.pending(lib) == [run]
    pump(lib, run, Web({}))
    assert shown(lib, run, key)["state"] == "reused"


def test_old_refusals_are_queued_again(lib, world):
    run = su.enroll(
        lib,
        l.Scope(
            project="demo",
            workflow="deep-research",
            question="topic",
            cutoff="2025-01-01",
            providers=["arxiv", "doi", "openreview"],
        ),
        [],
    ).run
    s.local(lib, run, "topic")
    key = screen(lib, run, "arxiv:2102.00010")
    t.update(lib, run, key, state="unavailable", error="edition_required")
    assert not su.pending(lib)  # a historic refusal alone cannot establish the record exists
    su.sync(lib)
    assert item(lib, run, key)["state"] == "pending"


# -- OpenReview -------------------------------------------------------------------------------


def note(forum="Xy12", **content):
    base = {"title": {"value": TITLE}, "pdf": {"value": "/pdf/a.pdf"}}
    return {"notes": [{"id": forum, "readers": ["everyone"], "content": base | content}]}


def test_openreview_needs_the_owners_login(lib, world):
    web = Web({"export.arxiv.org/api/query": feed()})
    key = screen(lib, world, "openreview:Xy12")
    pump(lib, world, web)
    assert shown(lib, world, key)["error"] == "login_required"
    assert not web.asked("api2.openreview.net")


def signed_in():
    openreview.save("secret-token", 4102444800.0)


def test_openreview_download_with_the_token(lib, world):
    signed_in()
    authorization = []

    def answer(req):
        authorization.append(req.headers.get("authorization"))
        return (
            note()
            if req.url.path == "/notes"
            else httpx.Response(200, content=PDF, headers={"content-type": "application/pdf"})
        )

    key = screen(lib, world, "openreview:Xy12")
    pump(lib, world, Web({"api2.openreview.net/": answer}))
    got = shown(lib, world, key)
    assert got["state"] == "verified" and got["edition"] == "openreview:Xy12", got
    assert authorization == ["Bearer secret-token"] * 2
    assert stat.S_IMODE(openreview.token_file().stat().st_mode) == 0o600


@pytest.mark.parametrize(
    "answer,error",
    [
        ({"notes": [{"id": "Xy12", "readers": ["ICLR/Reviewers"], "content": {}}]}, "not_public"),
        (note(pdf={"value": "/pdf/a.pdf", "readers": ["ICLR/Authors"]}), "not_public"),
        ({"notes": [note()["notes"][0] | {"forum": "Other", "replyto": "Other"}]}, "not_public"),
        (note(venueid={"value": "ICLR.cc/2025/Conference/Withdrawn_Submission"}), "withdrawn"),
        (httpx.Response(403, json={"name": "ForbiddenError"}), "not_public"),
        (httpx.Response(403, json={"name": "ChallengeRequiredError"}), "challenge"),
        (httpx.Response(401, json={"name": "TokenExpiredError"}), "login_required"),
        (httpx.Response(403, headers={"cf-mitigated": "challenge"}), "challenge"),
        (httpx.Response(401, headers={"x-amzn-waf-action": "challenge"}), "challenge"),
        ({"notes": []}, "not_found"),
    ],
)
def test_openreview_refusals(lib, world, answer, error):
    signed_in()
    web = Web({"api2.openreview.net/notes": answer, "api.openreview.net/notes": answer})
    key = screen(lib, world, "openreview:Xy12")
    pump(lib, world, web)
    assert shown(lib, world, key)["error"] == error
    assert not [u for u in web.seen if "/pdf" in u]


def test_openreview_older_venues_answer_on_the_first_api(lib, world):
    signed_in()
    old = {"notes": [{"id": "Xy12", "readers": ["everyone"], "content": {"pdf": "/pdf/a.pdf"}}]}
    web = Web(
        {
            "api2.openreview.net/notes": httpx.Response(404),
            "api.openreview.net/notes": old,
            "api.openreview.net/pdf": PDF,
        }
    )
    key = screen(lib, world, "openreview:Xy12")
    pump(lib, world, web)
    assert shown(lib, world, key)["state"] == "verified"


def test_login_unblocks_waiting_works(lib, world):
    run = su.enroll(
        lib,
        l.Scope(
            project="demo",
            workflow="deep-research",
            question="topic",
            cutoff="2025-01-01",
            providers=["openreview"],
        ),
        [],
    ).run
    s.local(lib, run, "topic")
    key = screen(lib, run, "openreview:Xy12")
    pump(lib, run, Web({}))
    su.sync(lib)
    assert item(lib, run, key)["state"] == "unavailable"
    signed_in()
    su.sync(lib)
    assert item(lib, run, key)["state"] == "pending"
    pump(lib, run, Web({"api2.openreview.net/": httpx.Response(401)}))
    su.sync(lib)  # the same token is not tried twice
    assert item(lib, run, key)["state"] == "unavailable"


@pytest.mark.parametrize("method", [None, "totp", "emailOtp"])
def test_login_stores_only_the_token(lib, world, method):
    asked, posted = [], []

    def site(req):
        body = json.loads(req.content)
        posted.append((req.url.path, body))
        if req.url.path == "/login" and method:
            return httpx.Response(
                200,
                json={"mfaPending": True, "mfaPendingToken": "p", "mfaMethods": [method]},
            )
        if req.url.path == "/mfa/challenge":
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"token": "t", "user": {"profile": {"id": "~A1"}}})

    openreview.login(
        "a@b.c", "hunter2", lambda what: asked.append(what) or " 123456 ", httpx.MockTransport(site)
    )
    stored = openreview.token_file().read_text()
    assert openreview.session()[0] == "t" and "hunter2" not in stored and "a@b.c" not in stored
    paths = [p for p, _ in posted]
    assert (
        paths
        == {
            None: ["/login"],
            "totp": ["/login", "/mfa/verify"],
            "emailOtp": ["/login", "/mfa/challenge", "/mfa/verify"],
        }[method]
    )
    if method:
        assert posted[-1][1]["code"] == "123456" and len(asked) == 1


def test_login_refusal_is_reported(lib, world):
    def site(req):
        return httpx.Response(400, json={"message": "Invalid username or password"})

    with pytest.raises(LibraryError, match="Invalid username or password"):
        openreview.login("a", "b", lambda what: "", httpx.MockTransport(site))
    assert not openreview.token_file().exists()


# -- the operator's withdrawal check ----------------------------------------------------------


def test_withdrawal_check_is_resumable(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    papers = []
    for base in ("2102.00011", "2102.00012", "2102.00013"):
        key = screen(lib, world, f"arxiv:{base}v1")
        pump(lib, world, web)
        Worker(lib).run_once([item(lib, world, key)["job"]])
        papers.append(lib.registry.resolve_paper("arxiv", base))
    lib.registry.mark_withdrawn("arxiv", "2102.00013", "arXiv: the latest version is withdrawn")

    def answer(req):
        base = req.url.params["identifier"].rsplit(":", 1)[1]
        sizes = (100, 0) if base == "2102.00012" else (100,)
        return arxiv_record(base, sizes)

    web = Web({"oaipmh.arxiv.org/oai": answer})
    transport = httpx.MockTransport(web)
    first = withdrawals.check(lib, limit=2, transport=transport)
    assert first == dict(checked=2, marked=1, cleared=0, unknown=0, remaining=1)
    assert [bool(lib.registry.withdrawn(p)) for p in papers] == [False, True, True]
    then = withdrawals.check(lib, transport=transport)
    assert then == dict(checked=1, marked=0, cleared=1, unknown=0, remaining=0)
    assert not lib.registry.withdrawn(papers[2])
    assert withdrawals.check(lib, limit=1, transport=transport)["remaining"] == 2  # a new round


def test_the_withdrawal_check_ends_when_arxiv_refuses(lib, world, monkeypatch):
    monkeypatch.setattr(
        withdrawals.time, "sleep", lambda s: pytest.fail("waited it out") if s else None
    )
    for n in (14, 15):
        lib.registry.mark_withdrawn("arxiv", f"2102.000{n}", "arXiv: withdrawn")
    web = Web({"oaipmh.arxiv.org/oai": history(100)})
    transport = httpx.MockTransport(web)
    withdrawals.check(lib, limit=1, transport=transport)
    web.routes["oaipmh.arxiv.org/oai"] = httpx.Response(403)
    refused(lambda: withdrawals.check(lib, transport=transport), "source_refused")
    assert lib.registry.withdrawn_identifier("arxiv", "2102.00015")
    pause_over(lib)
    web.routes["oaipmh.arxiv.org/oai"] = history(100)
    assert withdrawals.check(lib, transport=transport)["cleared"] == 1  # from that paper on


def test_title_and_publisher_rules():
    page = "Gradient Orthogonali-\nzation at\nScale\nAda Lovelace"
    assert sources.title_on([page], TITLE)
    assert not sources.title_on(["Crop rotation in orchards"], TITLE)
    assert sources.title_on([" \n "], TITLE) is None
    assert sources.title_on(
        ["Polar Transformers: SO(2)K-Equivariant Angular Encoding"],
        "Polar Transformers: $SO(2)^K$-Equivariant Angular Encoding",
    )
    for same in (
        ('Schr\\"odinger bridges', "Schrödinger bridges", "Schrodinger Bridges"),
        ("Poincar\\'e maps", "Poincaré Maps", "Poincar{\\'e} maps"),
        ("Growth of <i>E. coli</i> &amp; yeast", "Growth of E. coli & yeast"),
    ):
        assert len({sources._plain(x) for x in same}) == 1, same
        assert sources.title_on([same[1]], same[0]), same
    assert sources._plain("Learning with n < m samples") != sources._plain("Learning samples")
    assert sources._words("Schölkopf") == sources._words('Sch\\"{o}lkopf') == {"scholkopf"}
    ok = sources.publisher_url("http://www.NATURE.com:80/a.pdf?x=1#y")
    assert ok == "https://www.nature.com/a.pdf"
    for bad in (
        "https://user:pw@evil.example/a.pdf",
        "https://raw.githubusercontent.com/other/repo/a.pdf",
        "https://raw.githubusercontent.com/mlresearch/%2e%2e/other/a.pdf",
        "https://www.researchsquare.com/login",
        "ftp://aclanthology.org/a.pdf",
        "not a url",
        None,
    ):
        assert sources.publisher_url(bad) is None, bad


# -- withdrawals across tasks and requests ----------------------------------------------------


def test_a_withdrawal_precedes_the_first_import(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    first = screened_and_fetched(lib, world, web, "arxiv:2102.00040v1")  # accepted, not imported
    waiting = new_run(lib, "waiting")
    before = screen(lib, waiting, "arxiv:2102.00040v1")
    web.routes["oaipmh.arxiv.org/oai"] = history(100, 0)
    screened_and_fetched(lib, world, web, "arxiv:2102.00040v2")
    asked = len(web.seen)
    pump(lib, waiting, web)  # the first run's staged bytes are not shared
    assert shown(lib, waiting, before)["error"] == "withdrawn" and len(web.seen) == asked
    refused(lambda: screen(lib, new_run(lib, "later"), "arxiv:2102.00040v1"), "withdrawn")
    refused(lambda: screen(lib, world, "arxiv:2102.00040v3"), "withdrawn")
    Worker(lib).run_once([item(lib, world, first)["job"]])
    assert lib.registry.withdrawn(lib.registry.resolve_paper("arxiv", "2102.00040"))


def test_a_listing_reaches_the_paper_s_other_identifiers(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    key = screened_and_fetched(lib, world, web, "arxiv:2102.00045v1")
    pid = archive(lib, world, key)
    with lib.registry.write() as c:
        c.execute(
            "INSERT INTO identifiers(paper_id,namespace,value,provenance,created_at) "
            "VALUES(?,'doi','10.1145/45','test','x')",
            (pid,),
        )
    lib.registry.mark_withdrawn("doi", "10.1145/45", "OpenAlex marks the work as retracted")
    assert lib.registry.withdrawn(pid) and shown(lib, world, key)["withdrawn"]
    refused(lambda: screen(lib, new_run(lib, "b"), "arxiv:2102.00045v1"), "withdrawn")


def test_the_check_covers_listed_papers_the_library_lacks(lib, world):
    lib.registry.mark_withdrawn("arxiv", "2102.00046", "arXiv: the latest version is withdrawn")
    web = Web({"oaipmh.arxiv.org/oai": history(100)})
    counts = withdrawals.check(lib, transport=httpx.MockTransport(web))
    assert counts["cleared"] == 1
    assert not lib.registry.withdrawn_identifier("arxiv", "2102.00046")


def substituted(lib, run, number):
    """A published edition that is not open, and the preprint the host took for it."""
    doi, base = f"10.1145/{number}", f"2102.000{number}"
    where = {"version": "submittedVersion", "landing_page_url": f"https://arxiv.org/abs/{base}"}
    web = Web(
        {
            f"api.openalex.org/works/doi:{doi}": openalex(where),
            "oaipmh.arxiv.org/oai": history(100, title=TITLE),
            f"arxiv.org/pdf/{base}v1": PDF,
        }
    )
    key = screen(lib, run, f"doi:{doi}")
    pump(lib, run, web)
    copy = next(x for x in s.details(lib, run)["items"] if x["key"] != key)
    return doi, copy["key"], web


@pytest.mark.parametrize("downloaded", [False, True])
def test_a_retraction_reaches_the_preprint_taken_for_it(lib, world, downloaded):
    doi, copy, web = substituted(lib, world, 47)
    if downloaded:
        pump(lib, world, web)
        assert t.read(lib, world, copy)["ref"]
    lib.registry.mark_withdrawn("doi", doi, "OpenAlex marks the work as retracted")
    pump(lib, world, web)
    view = s.details(lib, world)
    assert (
        all(x["withdrawn"] for x in view["items"])
        and s.progress(lib, world)["breadth"]["relevant"] == 0
    )
    if downloaded:
        refused(lambda: t.read(lib, world, copy), "withdrawn")
    else:
        assert not web.asked("arxiv.org")


# -- notices the operator clears ---------------------------------------------------------------


def retracted_work(lib, run, doi="10.1000/wrong"):
    """A work that OpenAlex calls retracted, and the web it could be fetched from."""
    where = published("https://www.nature.com/a.pdf")
    web = Web({"api.openalex.org/works/": openalex(where, retracted=True), "www.nature.com/": PDF})
    key = screened_and_fetched(lib, run, web, f"doi:{doi}")
    assert item(lib, run, key)["error"] == "withdrawn" and not web.asked("www.nature.com")
    return key, web, where


def test_a_cleared_retraction_gives_the_paper_back(lib, world):
    key, web, where = retracted_work(lib, world)
    refused(lambda: screen(lib, new_run(lib, "b"), "doi:10.1000/wrong"), "withdrawn")
    entry = withdrawals.clear(lib, "https://doi.org/10.1000/WRONG", " The journal denies it ")
    assert (entry["identifier"], entry["reason"]) == ("doi:10.1000/wrong", "The journal denies it")
    assert entry["notice"] == sources.RETRACTED and entry["still_listed"] is None
    pump(lib, world, web)  # OpenAlex says the same as before
    got = shown(lib, world, key)
    assert (got["state"], got["withdrawn"], got["correction"]) == ("verified", 0, None)
    pid = archive(lib, world, key)
    paper = lib.registry.get_paper(pid)
    assert paper["withdrawn"] is None and pid in found(lib)
    [told] = paper["withdrawals_cleared"]  # who reads it learns what OpenAlex says
    assert (told["notice"], told["reason"]) == (sources.RETRACTED, "The journal denies it")
    assert screen(lib, new_run(lib, "c"), "doi:10.1000/wrong")
    # nor does a later look from another task list it again
    assert not lib.registry.mark_withdrawn("doi", "10.1000/wrong", sources.RETRACTED)
    assert not lib.registry.withdrawals()["listed"]


def test_a_claim_that_its_source_took_back_counts_when_it_returns(lib, world):
    _, web, where = retracted_work(lib, world)
    withdrawals.clear(lib, "doi:10.1000/wrong", "The journal denies it")
    del web.routes["www.nature.com/"]  # no copy to reuse, so every task asks OpenAlex
    for n, (claim, error) in enumerate(
        [(True, "not_found"), (False, "not_found"), (True, "withdrawn")]
    ):
        web.routes["api.openalex.org/works/"] = openalex(where, retracted=claim)
        run = new_run(lib, f"look {n}")
        key = screened_and_fetched(lib, run, web, "doi:10.1000/wrong")
        assert item(lib, run, key)["error"] == error
    [entry] = lib.registry.withdrawals()["cleared"]
    assert entry["ended_at"] and lib.registry.withdrawn_identifier("doi", "10.1000/wrong")
    withdrawals.clear(lib, "doi:10.1000/wrong", "Wrong once more")
    assert [x["reason"] for x in lib.registry.withdrawals()["cleared"]] == [
        "The journal denies it",
        "Wrong once more",
    ]


@pytest.mark.parametrize("how", ["operator", "source"])
def test_ready_originals_come_back_to_their_tasks(lib, world, how):
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    key = screened_and_fetched(lib, world, web, "arxiv:2102.00081v1")
    archive(lib, world, key)
    pump(lib, world, web)
    ref = t.read(lib, world, key)["ref"]
    lib.registry.mark_withdrawn("arxiv", "2102.00081", "arXiv: misread")
    refused(lambda: t.read(lib, world, key), "withdrawn")
    out = s.progress(lib, world)
    assert out["withdrawn"] == 1 and out["originals"]["ready"] == 0
    if how == "operator":
        withdrawals.clear(lib, "arxiv:2102.00081", "The comment is about another paper")
    else:
        assert withdrawals.check(lib, transport=httpx.MockTransport(web))["cleared"] == 1
    back = s.progress(lib, world)
    assert back["originals"]["ready"] == 1 and back["epoch"] > out["epoch"]
    assert not back["withdrawn"] and t.read(lib, world, key)["ref"] == ref
    assert s.publish(lib, world, back["epoch"], "summary", "limits", [ref])["refs"] == [ref]


def test_the_preprint_comes_back_with_its_request(lib, world):
    doi, copy, web = substituted(lib, world, 82)
    lib.registry.mark_withdrawn("doi", doi, sources.RETRACTED)
    pump(lib, world, web)
    assert item(lib, world, copy)["error"] == "withdrawn"
    withdrawals.clear(lib, f"doi:{doi}", "The journal denies it")
    pump(lib, world, web)
    assert item(lib, world, copy)["state"] == "verified"


def test_a_comparison_with_the_preprint_is_an_answer_too(lib, world):
    """arXiv had nothing against it any more when the host compared it with the request."""
    lib.registry.mark_withdrawn("arxiv", "2102.00095", "arXiv: the latest version is withdrawn (A)")
    withdrawals.clear(lib, "arxiv:2102.00095", "Wrong")
    _, copy, web = substituted(lib, world, 95)
    web.routes["oaipmh.arxiv.org/oai"] = history(100, 0, note="A", title=TITLE)
    pump(lib, world, web)
    assert item(lib, world, copy)["error"] == "withdrawn" and not web.asked("arxiv.org")


@pytest.mark.parametrize("listed", [False, True])
def test_a_withdrawn_preprint_is_no_copy_until_that_is_cleared(lib, world, listed):
    run, base = hosted(lib, ["arxiv", "doi"]), "2102.00096"
    where = {"version": "submittedVersion", "landing_page_url": f"https://arxiv.org/abs/{base}"}
    web = Web(
        {
            "api.openalex.org/works/": openalex(where),
            "oaipmh.arxiv.org/oai": history(100, 0, note="A", title=TITLE),
            "export.arxiv.org/api/query": feed(),
            "arxiv.org/pdf/": PDF,
        }
    )
    if listed:
        lib.registry.mark_withdrawn("arxiv", base, "arXiv: the latest version is withdrawn (A)")
    screened_and_fetched(lib, run, web, "doi:10.1145/96")
    for _ in range(2):
        [requested] = s.details(lib, run)["items"]  # the published paper is not withdrawn by that
        assert (requested["error"], requested["withdrawn"]) == ("not_open", 0)
        su.sync(lib)
        assert not t.unsearched(lib, run)
    withdrawals.clear(lib, f"arxiv:{base}", "The comment is about another paper")
    su.sync(lib)
    assert run in su.pending(lib)
    for _ in range(2):
        pump(lib, run, web)
    [_, copy] = s.details(lib, run)["items"]
    assert (copy["identifier"], copy["state"]) == (f"arxiv:{base}", "verified")
    su.sync(lib)
    assert not t.unsearched(lib, run)


@pytest.mark.parametrize("cleared", [0, 1])
def test_each_withdrawn_preprint_can_reopen_the_search(lib, world, cleared):
    """Such as a submission that was made twice: the notice against either may be wrong."""
    run, bases = hosted(lib, ["arxiv", "doi"]), ("2102.00011", "2102.00012")
    for base in bases:
        lib.registry.mark_withdrawn("arxiv", base, "arXiv: submitted twice")
    web = Web(
        {
            "api.openalex.org/works/": openalex(),
            "export.arxiv.org/api/query": feed(*[(base, TITLE, "Ada Lovelace") for base in bases]),
            "oaipmh.arxiv.org/oai": history(100, title=TITLE),
            "arxiv.org/pdf/": PDF,
        }
    )
    screened_and_fetched(lib, run, web, "doi:10.1145/11")
    su.sync(lib)
    assert len(s.details(lib, run)["items"]) == 1 and not t.unsearched(lib, run)
    withdrawals.clear(lib, f"arxiv:{bases[cleared]}", "This is the one to read")
    for _ in range(3):
        su.sync(lib)
        pump(lib, run, web)
    [_, copy] = s.details(lib, run)["items"]
    assert (copy["identifier"], copy["state"]) == (f"arxiv:{bases[cleared]}", "verified")
    with l.transaction(lib) as c:
        [reopened] = c.execute("SELECT count(*) FROM events WHERE kind='search_reopened'")
    assert tuple(reopened) == (1,)


@pytest.mark.parametrize("cleared", ["at once", "later"])
def test_a_request_stopped_by_a_wrong_notice_is_made_later(lib, world, monkeypatch, cleared):
    """OpenAlex names the paper to another task while arXiv answers this one."""
    known(lib, "arxiv:2102.00092", "doi:10.1000/x")
    key = screen(lib, world, "arxiv:2102.00092")

    def answer(req):
        lib.registry.mark_withdrawn("doi", "10.1000/x", sources.RETRACTED)
        return history(100)(req)

    def clear():
        withdrawals.clear(lib, "doi:10.1000/x", "The journal denies it")

    marks = lib.registry.withdrawn_marks

    def read_and_cleared():
        found = marks()
        if found[1] and cleared == "at once":
            clear()  # before the task has kept why the request was stopped
        return found

    monkeypatch.setattr(lib.registry, "withdrawn_marks", read_and_cleared)
    web = Web({"oaipmh.arxiv.org/oai": answer, "arxiv.org/pdf/": PDF})
    t.acquire(lib, world, key, httpx.MockTransport(web))
    assert not web.asked("arxiv.org")
    if cleared == "later":
        assert item(lib, world, key)["error"] == "withdrawn"
        clear()
    web.routes["oaipmh.arxiv.org/oai"] = history(100)
    pump(lib, world, web)
    assert shown(lib, world, key)["state"] == "verified"


def test_a_file_dropped_by_a_wrong_notice_is_fetched_again(lib, world, monkeypatch):
    """The operator clears the notice, and the task takes note, while the host hands the file on."""
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    key = screen(lib, world, "arxiv:2102.00093")
    t.acquire(lib, world, key, httpx.MockTransport(web))
    lib.registry.mark_withdrawn("arxiv", "2102.00093", "arXiv: misread")

    @contextmanager
    def interrupted(*args, **kw):
        with l.transaction(*args, **kw) as c:
            yield c
            taken_out = key in s.excluded(c, world)
        if taken_out and lib.registry.withdrawals()["listed"]:
            withdrawals.clear(lib, "arxiv:2102.00093", "The comment is about another paper")
            s.progress(lib, world)

    monkeypatch.setattr(t, "transaction", interrupted)
    t.handoff(lib, world, key)
    pump(lib, world, web)
    got = shown(lib, world, key)
    assert (got["state"], got["intake"]) == ("verified", "accepted")


def test_a_file_is_not_dropped_while_another_pass_takes_it_up(lib, world, monkeypatch):
    """The operator clears the notice at the moment when the file goes, and a second pass starts."""
    web = Web({"oaipmh.arxiv.org/oai": history(100), "arxiv.org/pdf/": PDF})
    key = screen(lib, world, "arxiv:2102.00093")
    t.acquire(lib, world, key, httpx.MockTransport(web))
    lib.registry.mark_withdrawn("arxiv", "2102.00093", "arXiv: misread")
    staged, unlink = t.stage(lib, world, key), Path.unlink

    def dropped(path, *args, **kw):
        if path == staged and lib.registry.withdrawals()["listed"]:
            withdrawals.clear(lib, "arxiv:2102.00093", "The comment is about another paper")
            assert pump(lib, world, web)["errors"] == {key: "busy"}
            assert item(lib, world, key)["state"] == "pending"
        unlink(path, *args, **kw)

    monkeypatch.setattr(Path, "unlink", dropped)
    t.handoff(lib, world, key)
    pump(lib, world, web)
    got = shown(lib, world, key)
    assert (got["state"], got["intake"]) == ("verified", "accepted")


def test_a_search_that_a_wrong_notice_stops_is_made_later(lib, world):
    run, doi = hosted(lib, ["arxiv", "doi"]), "10.1145/97"
    where = {"version": "submittedVersion", "landing_page_url": "https://arxiv.org/abs/2102.00097"}

    def compared(req):
        lib.registry.mark_withdrawn("doi", doi, sources.RETRACTED)  # by a task that asks now
        return history(100, title=TITLE)(req)

    web = Web(
        {
            "api.openalex.org/works/": openalex(where),
            "oaipmh.arxiv.org/oai": compared,
            "arxiv.org/pdf/": PDF,
        }
    )
    key = screened_and_fetched(lib, run, web, f"doi:{doi}")
    assert shown(lib, run, key)["withdrawn"] and len(s.details(lib, run)["items"]) == 1
    withdrawals.clear(lib, f"doi:{doi}", "The journal denies it")
    web.routes["oaipmh.arxiv.org/oai"] = history(100, title=TITLE)
    for _ in range(2):
        pump(lib, run, web)
    [_, copy] = s.details(lib, run)["items"]
    assert (copy["identifier"], copy["state"]) == ("arxiv:2102.00097", "verified")


def test_a_withdrawn_submission_stays_out(lib, world):
    signed_in()
    web = Web({"api2.openreview.net/notes": note(venueid="ICLR.cc/2024/Conference/Withdrawn")})
    key = screened_and_fetched(lib, world, web, "openreview:Xy12")
    lib.registry.mark_withdrawn("doi", "10.1000/other", sources.RETRACTED)
    withdrawals.clear(lib, "doi:10.1000/other", "Wrong")
    for _ in range(2):
        assert shown(lib, world, key)["withdrawn"] and item(lib, world, key)["state"] != "pending"
    refused(lambda: withdrawals.clear(lib, "openreview:Xy12", "Wrong"), "not_listed")


@pytest.mark.parametrize("noticed", ["before", "meanwhile", "after"])
def test_a_withdrawn_submission_stays_out_when_its_paper_is_cleared(lib, world, noticed):
    """Another task learns of a notice against the paper, which concerns every edition of it."""
    signed_in()
    known(lib, "openreview:Xy12", "doi:10.1145/77")
    submission = screen(lib, world, "openreview:Xy12")
    published = screen(lib, world, "doi:10.1145/77")

    def listed(when):
        if when == noticed:
            lib.registry.mark_withdrawn("doi", "10.1145/77", sources.RETRACTED)

    def answer(req):
        listed("meanwhile")
        return note(venueid="ICLR.cc/2024/Conference/Withdrawn")

    web = Web({"api2.openreview.net/notes": answer, "api.openalex.org/works/": openalex()})
    if noticed == "before":  # and it is cleared, and listed again, before anybody asks OpenReview
        listed("before")
        pump(lib, world, web)
        withdrawals.clear(lib, "doi:10.1145/77", "The journal denies it")
        noticed = "meanwhile"
        lib.registry.mark_sound("doi", "10.1145/77", [], lib.registry.clearances())
    pump(lib, world, web)
    listed("after")
    assert all(shown(lib, world, key)["withdrawn"] for key in (submission, published))
    withdrawals.clear(lib, "doi:10.1145/77", "The journal denies it")
    Worker(lib).run_once([submit(lib, "openreview:Xy12", PDF)["job_id"]])  # a copy of our own
    for _ in range(2):
        pause_over(lib)
        pump(lib, world, web)
        assert shown(lib, world, submission)["withdrawn"]
        assert item(lib, world, submission)["state"] == "unavailable"
        assert not shown(lib, world, published)["withdrawn"]


def test_a_clearance_is_for_one_notice_of_the_paper(lib, world):
    pid = known(lib, "doi:10.1000/a", "openalex:W123", "arxiv:2102.00083")
    lib.registry.mark_withdrawn("doi", "10.1000/a", sources.RETRACTED)
    lib.registry.mark_withdrawn("arxiv", "2102.00083", "arXiv: misread")
    assert withdrawals.clear(lib, "doi:10.1000/a", "Wrong")["still_listed"] == "arXiv: misread"
    assert lib.registry.withdrawn(pid)
    withdrawals.clear(lib, "arxiv:2102.00083", "Another paper is meant")
    assert not lib.registry.withdrawn(pid)
    # the same words of OpenAlex under its own number of the paper; arXiv says something new
    assert not lib.registry.mark_withdrawn("openalex", "W123", sources.RETRACTED)
    lib.registry.mark_sound("arxiv", "2102.00083", [], lib.registry.clearances())  # says nothing
    assert [x["identifier"] for x in lib.registry.get_paper(pid)["withdrawals_cleared"]] == [
        "doi:10.1000/a"
    ]
    assert lib.registry.mark_withdrawn("arxiv", "2102.00083", "arXiv: withdrawn by its authors")
    assert lib.registry.withdrawn(pid) == "arXiv: withdrawn by its authors"


def test_a_clean_answer_ends_the_clearance_under_every_name_of_the_record(lib, world):
    """Asked for by its OpenAlex number, listed by its DOI too: the source speaks of one record."""
    pid = known(lib, "doi:10.1000/alias", "openalex:W123")
    lib.registry.mark_withdrawn("openalex", "W123", sources.RETRACTED)
    lib.registry.mark_withdrawn("doi", "10.1000/alias", sources.RETRACTED)
    for ident in ("openalex:W123", "doi:10.1000/alias"):
        withdrawals.clear(lib, ident, "Wrong")
    names = {"id": "https://openalex.org/W123", "doi": "https://doi.org/10.1000/alias"}
    web, errors = Web({}), []
    for n, claim in enumerate((True, False, True)):
        web.routes["api.openalex.org/works/"] = openalex(retracted=claim) | names
        run = new_run(lib, f"look {n}")
        errors.append(item(lib, run, screened_and_fetched(lib, run, web, "openalex:W123"))["error"])
    assert errors == ["not_open", "not_open", "withdrawn"] and lib.registry.withdrawn(pid)


def test_every_cleared_wording_counts_until_the_source_is_clean(lib, world):
    known(lib, "arxiv:2102.00084")
    web = Web({})
    long = "An extended version of the paper with this title. " * 8  # the notices differ behind it

    def check(note, *sizes):
        web.routes["oaipmh.arxiv.org/oai"] = history(100, *sizes, note=note)
        return withdrawals.check(lib, transport=httpx.MockTransport(web))["marked"]

    for words in ("notice A", "notice B"):
        assert check(long + words, 0) == 1
        cleared = withdrawals.clear(lib, "arxiv:2102.00084", "Wrong")
        assert words in cleared["notice"]  # the operator has read all of it
    assert not check(long + "notice A", 0) and not check(long + "notice B", 0)
    assert not check("", 110)  # a clean version: both are over
    assert check(long + "notice A", 0) == 1


def test_a_listing_gives_the_words_that_its_source_uses_now(lib, world):
    """An operator who knows one notice to be wrong must not clear another one by it."""
    lib.registry.mark_withdrawn("arxiv", "2102.00085", "arXiv: notice A")
    key, web = screen(lib, world, "doi:10.1000/late"), Web({})
    known(lib, "doi:10.1000/late", "arxiv:2102.00085")
    assert "notice A" in shown(lib, world, key)["correction"]
    web.routes["oaipmh.arxiv.org/oai"] = history(100, 0, note="notice B")
    assert withdrawals.check(lib, transport=httpx.MockTransport(web))["marked"] == 0
    [listed] = lib.registry.withdrawals()["listed"]
    assert "notice B" in listed["notice"] and "notice B" in shown(lib, world, key)["correction"]
    # two notices: the task names one that stands, and is not told twice that the work is gone
    lib.registry.mark_withdrawn("doi", "10.1000/late", sources.RETRACTED)
    before = s.progress(lib, world)
    withdrawals.clear(lib, "arxiv:2102.00085", "Another paper is meant")
    assert shown(lib, world, key)["correction"] == sources.RETRACTED
    after = s.progress(lib, world)
    assert (after["withdrawn"], after["epoch"]) == (1, before["epoch"])


@pytest.mark.parametrize(
    "ask,source,claim",
    [(way, "arxiv", claim) for way in ("the check", "a task") for claim in (True, False)]
    + [("a task", "openalex", True), ("a task", "openalex", False)]
    + [("a repair", "arxiv", False), ("a repair", "openalex", False)],
)
def test_an_answer_is_kept_before_its_source_is_asked_again(
    lib, world, monkeypatch, ask, source, claim
):
    """Otherwise an older answer could undo what a newer one said."""
    ident = {"arxiv": "arxiv:2102.00086", "openalex": "doi:10.1000/turn"}[source]
    known(lib, "arxiv:2102.00086", "doi:10.1000/turn")
    lib.registry.mark_withdrawn(*ident.split(":", 1), "an earlier notice")
    withdrawals.clear(lib, ident, "Wrong")
    record = {"doi": "10.1000/turn", "title": TITLE, "is_retracted": claim}
    web = Web(
        {
            "oaipmh.arxiv.org/oai": history(100, *[0] * claim),
            "api.openalex.org/works/": record,
            "api.openalex.org/works": {"results": [record]},
        }
    )
    write, kept = lib.registry.write, []

    def notices(c):
        cleared = "SELECT key,value FROM library_meta WHERE key GLOB 'withdrawal_cleared:*'"
        return [[*map(tuple, c.execute(q))] for q in ("SELECT * FROM withdrawals", cleared)]

    @contextmanager
    def watched(**kw):
        with write(**kw) as c:
            before = notices(c)
            yield c
            if notices(c) != before:
                refused(provider.lock(lib, "provider:" + source).__enter__, "busy")
                kept.append(ident)

    monkeypatch.setattr(lib.registry, "write", watched)
    if ask == "the check":
        withdrawals.check(lib, transport=httpx.MockTransport(web))
    elif ask == "a task":
        screened_and_fetched(lib, world, web, ident)
    else:
        backfill(
            lib,
            lib.registry.library_id(),
            apply=True,
            providers=(ident.split(":")[0],),
            transport=httpx.MockTransport(web),
        )
    assert kept == [ident] and bool(lib.registry.withdrawals()["listed"]) == claim


def test_a_clearance_made_while_the_source_answers_stands(lib, world):
    """The answer says nothing about a decision that the operator took after the question."""
    base = "2102.00089"
    lib.registry.mark_withdrawn("arxiv", base, "arXiv: notice A")
    withdrawals.clear(lib, f"arxiv:{base}", "Wrong")
    lib.registry.mark_withdrawn("arxiv", base, "arXiv: notice B")

    def answer(req):
        withdrawals.clear(lib, f"arxiv:{base}", "Wrong as well")
        return arxiv_record(base)

    web = Web({"oaipmh.arxiv.org/oai": answer})
    withdrawals.check(lib, transport=httpx.MockTransport(web))
    ended = [bool(x.get("ended_at")) for x in lib.registry.withdrawals()["cleared"]]
    assert ended == [True, False]
    assert not lib.registry.mark_withdrawn("arxiv", base, "arXiv: notice B")
    assert lib.registry.mark_withdrawn("arxiv", base, "arXiv: notice A")


def test_a_repeated_notice_leaves_another_listing(lib, world):
    base = "2102.00098"
    record = arxiv_record(base, (100, 0), "notice A")
    claim = sources.parse_history(record.encode(), base).withdrawal()
    lib.registry.mark_withdrawn("arxiv", base, claim)
    withdrawals.clear(lib, f"arxiv:{base}", "Wrong")
    lib.registry.mark_withdrawn("arxiv", base, "arXiv: notice B")
    web = Web({"oaipmh.arxiv.org/oai": record})
    counts = withdrawals.check(lib, transport=httpx.MockTransport(web))
    assert (counts["marked"], counts["cleared"]) == (0, 0)
    assert lib.registry.withdrawn_identifier("arxiv", base) == "arXiv: notice B"


@pytest.mark.parametrize("cleared", ["doi:10.1000/b", "openalex:W123"])
@pytest.mark.parametrize("held", [True, False])
def test_a_clearance_excuses_no_other_paper(lib, world, held, cleared):
    """OpenAlex mixes up two papers: its record of the retracted one has its number of the other."""
    if held:
        known(lib, "doi:10.1000/a")
    other = known(lib, "doi:10.1000/b", "openalex:W123", title="Another paper")
    lib.registry.mark_withdrawn(*cleared.split(":", 1), sources.RETRACTED)
    withdrawals.clear(lib, cleared, "Only the paper that it is mixed up with is retracted")
    record = openalex(published("https://www.nature.com/a.pdf"), retracted=True)
    record |= {"id": "https://openalex.org/W123", "title": TITLE}
    web = Web({"api.openalex.org/works/": record, "www.nature.com/": PDF})
    key = screened_and_fetched(lib, world, web, "doi:10.1000/a")
    assert item(lib, world, key)["error"] == "withdrawn" and not web.asked("www.nature.com")
    [listed] = lib.registry.withdrawals()["listed"]
    assert listed["identifier"] == "doi:10.1000/a" and not lib.registry.withdrawn(other)
    withdrawals.clear(lib, "doi:10.1000/a", "Wrong as well")
    web.routes["api.openalex.org/works/"] = record | {"is_retracted": False}
    pump(lib, world, web)
    assert item(lib, world, key)["state"] == "verified"
    # over is what was cleared under a name in the record that is sound now
    left = {x["identifier"] for x in lib.registry.withdrawals()["cleared"] if "ended_at" not in x}
    assert left == {"doi:10.1000/b"} & {cleared}


def test_the_check_refuses_the_record_of_another_paper(lib, world):
    lib.registry.mark_withdrawn("arxiv", "2102.00087", "arXiv: misread")
    web = Web({"oaipmh.arxiv.org/oai": arxiv_record("2102.00088")})
    counts = withdrawals.check(lib, transport=httpx.MockTransport(web))
    assert (counts["unknown"], counts["cleared"]) == (1, 0)
    assert lib.registry.withdrawn_identifier("arxiv", "2102.00087")


def test_only_the_owner_clears_with_a_reason(lib, monkeypatch):
    lib.registry.mark_withdrawn("doi", "10.1000/a", sources.RETRACTED)
    refused(lambda: withdrawals.clear(lib, "doi:10.1000/a", "  "), "invalid_reason")
    refused(lambda: withdrawals.clear(lib, "doi:10.1000/b", "Wrong"), "not_listed")
    monkeypatch.setattr(lib, "actor_uid", lib.actor_uid + 1)
    refused(lambda: withdrawals.clear(lib, "doi:10.1000/a", "Wrong"), "wrong_owner")
    assert lib.registry.withdrawn_identifier("doi", "10.1000/a")


def test_the_operator_s_commands(lib, monkeypatch):
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    lib.registry.mark_withdrawn("doi", "10.1000/a", sources.RETRACTED)

    def run(*args):
        result = CliRunner().invoke(cli.app, ["withdrawals", *args, "--json"])
        return result.exit_code, json.loads(result.stdout or result.stderr)

    assert [x["identifier"] for x in run("list")[1]["listed"]] == ["doi:10.1000/a"]
    code, out = run("clear", "doi:10.1000/a", "--reason", "Wrong")
    assert code == 0 and out["notice"] == sources.RETRACTED
    code, out = run("list")
    assert not out["listed"] and [x["reason"] for x in out["cleared"]] == ["Wrong"]
    code, out = run("clear", "doi:10.1000/a", "--reason", "Wrong")
    assert code == 1 and out["error"]["code"] == "not_listed"


def hosted(lib, providers):
    run = su.enroll(
        lib,
        l.Scope(
            project="demo",
            workflow="deep-research",
            question="topic",
            cutoff="2025-01-01",
            providers=providers,
        ),
        [],
    ).run
    s.local(lib, run, "topic")
    return run


def test_a_withdrawn_submission_keeps_the_preprint(lib, world):
    run = hosted(lib, ["arxiv", "openreview"])
    web = Web(
        {
            "export.arxiv.org/api/query": feed(("2102.00042", TITLE, "Ada Lovelace")),
            "oaipmh.arxiv.org/oai": history(100, title=TITLE),
            "arxiv.org/pdf/2102.00042v1": PDF,
        }
    )
    key = screen(lib, run, "openreview:Xy12")
    pump(lib, run, web)
    pump(lib, run, web)
    copy = next(x for x in s.details(lib, run)["items"] if x["key"] != key)["key"]
    assert shown(lib, run, copy)["state"] == "verified"
    signed_in()
    su.sync(lib)
    withdrawn = note(venue={"value": "ICLR 2025 Conference Withdrawn Submission"})
    pump(lib, run, Web({"api2.openreview.net/": withdrawn}))
    assert shown(lib, run, key)["error"] == "withdrawn"
    assert t.read(lib, run, copy)["ref"] and s.progress(lib, run)["breadth"]["relevant"] == 1


def test_a_listing_during_a_redirect_stops_the_next_hop(lib, world):
    def moved(req):
        lib.registry.mark_withdrawn("doi", "10.21203/rs.3.rs-80/v1", "listed meanwhile")
        return redirect()

    web = Web(
        {
            "www.researchsquare.com/article/rs-80/v1.pdf": moved,
            "assets-eu.researchsquare.com/files/a.pdf": PDF,
        }
    )
    key = screened_and_fetched(lib, world, web, "doi:10.21203/rs.3.rs-80/v1")
    assert shown(lib, world, key)["error"] == "withdrawn"
    assert not web.asked("assets-eu.researchsquare.com")


def test_a_drop_suspends_a_transfer_without_failing_it(lib, world):
    def moved(req):
        s.adjudicate(lib, world, key, None, True, "off topic")
        return redirect()

    web = Web(
        {
            "www.researchsquare.com/article/rs-81/v1.pdf": moved,
            "assets-eu.researchsquare.com/files/a.pdf": PDF,
        }
    )
    key = screen(lib, world, "doi:10.21203/rs.3.rs-81/v1")
    pump(lib, world, web)
    assert item(lib, world, key)["state"] == "pending"
    assert not web.asked("assets-eu.researchsquare.com")
    web.routes["www.researchsquare.com/article/rs-81/v1.pdf"] = redirect()
    s.adjudicate(lib, world, key, None, False, "on topic after all")
    pump(lib, world, web)
    assert shown(lib, world, key)["state"] == "verified"


def test_a_work_dropped_mid_search_is_searched_once_it_returns(lib, world):
    lookups = []

    def answer(req):
        lookups.append(req)
        if len(lookups) == 2:  # the search's own lookup
            s.adjudicate(lib, world, key, None, True, "off topic")
        return openalex()

    web = Web({"api.openalex.org/works/": answer, "export.arxiv.org/api/query": feed()})
    key = screen(lib, world, "doi:10.1145/48")
    pump(lib, world, web)
    assert not web.asked("export.arxiv.org")
    s.adjudicate(lib, world, key, None, False, "on topic after all")
    pump(lib, world, web)
    assert len(web.asked("export.arxiv.org")) == 1


def test_a_listing_during_a_hand_submission_refuses_it(lib, world, monkeypatch):
    copy = survey_intake._copy

    def listed_meanwhile(*args):
        result = copy(*args)
        lib.registry.mark_withdrawn("arxiv", "2102.00043", "listed meanwhile")
        return result

    monkeypatch.setattr(survey_intake, "_copy", listed_meanwhile)
    got = submit(lib, "arxiv:2102.00043v1", PDF)
    assert (got["status"], got["error_code"]) == ("rejected", "withdrawn")


def test_a_listing_keeps_an_accepted_receipt(lib, world):
    first = submit(lib, "arxiv:2102.00044v1", PDF)
    lib.registry.mark_withdrawn("arxiv", "2102.00044", "listed later")
    again = submit(lib, "arxiv:2102.00044v1", PDF)
    assert (again["status"], again["job_id"]) == ("accepted", first["job_id"])
    assert submit(lib, "arxiv:2102.00044v2", OTHER)["error_code"] == "withdrawn"


def test_a_challenged_redirect_is_not_followed(lib, world):
    web = Web(
        {
            "www.researchsquare.com/article/rs-82/v1.pdf": redirect(
                **{"cf-mitigated": "challenge"}
            ),
            "assets-eu.researchsquare.com/files/a.pdf": PDF,
        }
    )
    key = screened_and_fetched(lib, world, web, "doi:10.21203/rs.3.rs-82/v1")
    assert shown(lib, world, key)["error"] == "challenge"
    assert not web.asked("assets-eu.researchsquare.com")


def pause_over(lib):
    """The time that a source asked for, or was given after a refusal, has passed."""
    with l.transaction(lib) as c:
        c.execute("UPDATE pacing SET until=0,delay=0")
        c.execute("UPDATE works SET retry=0")


def test_a_slow_answer_leaves_more_time_until_the_next_request(lib, world, monkeypatch):
    monkeypatch.setattr(provider, "SLOW_SHARE", 100.0)

    def slow(request):
        time.sleep(0.02)
        return httpx.Response(200)

    with provider.request(
        lib, world, "transfer", "https://export.arxiv.org/api/query", httpx.MockTransport(slow)
    ):
        pass
    with l.transaction(lib) as c:
        [(until, delay)] = c.execute("SELECT until,delay FROM pacing")
    assert 2.0 <= delay <= 60.0 and until > time.time()


def left_alone(lib):
    """Seconds until each host that refuses us may be asked again."""
    now = time.time()
    with l.transaction(lib) as c:
        rows = c.execute("SELECT provider,until FROM pacing WHERE provider GLOB 'refused:*'")
        return {name.rsplit(":", 1)[1]: round((until - now) / 60) for name, until in rows}


CHALLENGE = httpx.Response(403, headers={"cf-mitigated": "challenge"})


@pytest.mark.parametrize("answer", [httpx.Response(403), httpx.Response(401), CHALLENGE])
@pytest.mark.parametrize("source", ["arxiv", "openalex"])
def test_a_source_that_refuses_the_host_loses_no_work(lib, world, source, answer):
    host, idents, usual = {
        "arxiv": ("arxiv.org", [f"arxiv:2102.0005{n}v1" for n in range(4)], PDF),
        "openalex": (
            "api.openalex.org",
            [f"doi:10.1145/5{n}" for n in range(4)],
            openalex(published("https://www.nature.com/a.pdf")),
        ),
    }[source]
    web = Web({host + "/": answer, "oaipmh.arxiv.org/oai": history(), "www.nature.com/a.pdf": PDF})
    keys = [screen(lib, world, i, title=f"{TITLE} {n}") for n, i in enumerate(idents)]
    for _ in range(6):
        pump(lib, world, web)
    assert len(web.asked(host)) == 1  # nobody asks again meanwhile
    assert {x["state"] for x in s.details(lib, world)["items"]} == {"retry_wait"}
    report = s.progress(lib, world)
    assert report["originals"] == dict(ready=0, waiting=4, unavailable=0)
    assert report["errors"]["originals"] == {"source_refused": 4}
    assert left_alone(lib) == {host: 5} and list(provider.refusing(lib)) == [host]
    for asked in (2, 3):  # it goes on refusing, whichever work asks
        pause_over(lib)
        pump(lib, world, web)
        assert len(web.asked(host)) == asked and left_alone(lib) == {host: 60}
    web.routes[host + "/"] = usual
    web.routes["www.nature.com/a.pdf"] = web.routes["arxiv.org/"] = lambda req: pdf_of(
        " ".join(f"{TITLE} {n}." for n in range(4))
    )
    if source == "arxiv":
        web.routes["arxiv.org/"] = lambda req: pdf_of(f"{TITLE} {req.url.path}.")
    for _ in keys:
        pause_over(lib)
        pump(lib, world, web)
    assert {x["state"] for x in s.details(lib, world)["items"]} == {"verified"}
    assert not left_alone(lib) and not provider.refusing(lib)


def test_a_work_that_its_source_alone_refuses_is_given_up(lib, world):
    """A lookup that a filter in front of OpenAlex always refuses, among others that it serves."""
    web = Web(
        {
            "api.openalex.org/works/doi:10.1002/odd": httpx.Response(403),
            "api.openalex.org/works/": openalex(),
            "export.arxiv.org/api/query": feed(("2102.00061", TITLE, "Ada Lovelace")),
            "oaipmh.arxiv.org/oai": history(title=TITLE),
            "arxiv.org/pdf/2102.00061v1": PDF,
        }
    )
    assert not su_requeues(lib, world)  # the host's first look at the task
    key = screened_and_fetched(lib, world, web, "doi:10.1002/odd")
    for n in range(3):  # each time OpenAlex has served something else since it last refused
        assert item(lib, world, key)["state"] == "retry_wait"
        other = screen(lib, world, f"doi:10.1145/6{n}", title=f"Another paper, number {n}")
        pause_over(lib)
        pump(lib, world, web)  # the other one first, though the odd one is older in the queue
        assert item(lib, world, other)["error"] == "not_open"
        assert left_alone(lib) == {"api.openalex.org": 5}  # never an hour: it serves in between
    asked = [u for u in web.seen if "10.1002/odd" in u]
    [requested] = [x for x in s.details(lib, world)["items"] if x["key"] == key]
    assert (requested["state"], requested["error"]) == ("unavailable", "forbidden")
    # its preprint is looked for all the same, without another question to OpenAlex
    [copy] = [x for x in s.details(lib, world)["items"] if x["substitute_for"] == key]
    assert copy["identifier"] == "arxiv:2102.00061"
    pause_over(lib)
    pump(lib, world, web)
    assert shown(lib, world, copy["key"])["state"] == "verified"
    assert [u for u in web.seen if "10.1002/odd" in u] == asked and len(asked) == 4
    assert not su_requeues(lib, world)


def test_one_work_does_not_show_that_its_source_serves_others(lib, world):
    """Its own metadata, or a redirect on the way to it, says nothing about other works."""
    web = Web({"arxiv.org/pdf/": httpx.Response(403)})
    key = screen(lib, world, "arxiv:2102.00075v1")
    for served in (True, False, True, False, True):  # the two hosts refuse in turn
        web.routes["oaipmh.arxiv.org/oai"] = history(100) if served else httpx.Response(403)
        pause_over(lib)
        pump(lib, world, web)
        assert item(lib, world, key)["error"] == "source_refused"
    pause_over(lib)
    moved = lambda _: httpx.Response(302, headers={"location": "/works/W75"})  # noqa: E731
    web = Web(
        {
            "api.openalex.org/works/doi:": moved,
            "api.openalex.org/works/W75": httpx.Response(403),
            "export.arxiv.org/api/query": feed(),
        }
    )
    key = screen(lib, world, "doi:10.1145/75", title="Another heading")
    for _ in range(4):
        pause_over(lib)
        pump(lib, world, web)
        assert item(lib, world, key)["error"] == "source_refused"
    assert not web.asked("export.arxiv.org")


@pytest.mark.parametrize(
    "way", ["the check", "another version", "a repair of arxiv", "a repair of doi"]
)
def test_the_paper_itself_does_not_show_that_its_source_serves_others(lib, world, way):
    """Whoever asked for it, in whichever version, and whatever the address was."""
    known(lib, "arxiv:2102.00094", "doi:10.1145/94")
    record = {"doi": "10.1145/94", "title": TITLE, "is_retracted": False}
    served = Web(
        {
            "oaipmh.arxiv.org/oai": history(100, 100, title=TITLE),
            "api.openalex.org/works": {"results": [record]},
        }
    )
    transport = httpx.MockTransport(served)
    ident = "doi:10.1145/94" if way.endswith("doi") else "arxiv:2102.00094v1"
    key = screen(lib, world, ident)
    hosts = ("oaipmh.arxiv.org", "api.openalex.org")
    refusing = Web(dict.fromkeys(hosts, httpx.Response(403)))
    for n in range(4):
        pause_over(lib)
        if way == "the check":
            withdrawals.check(lib, transport=transport)
        elif way == "another version":
            screened_and_fetched(lib, new_run(lib, f"look {n}"), served, "arxiv:2102.00094v2")
        else:
            backfill(
                lib,
                lib.registry.library_id(),
                providers=(way.rsplit(" ", 1)[1],),
                transport=transport,
            )
        assert sum(len(served.asked(host)) for host in hosts) == n + 1
        pump(lib, world, refusing)
        assert item(lib, world, key)["error"] == "source_refused" and len(refusing.seen) == n + 1


@pytest.mark.parametrize("linked", ["before", "meanwhile"])
def test_another_name_of_the_paper_does_not_show_that_its_source_serves_others(lib, world, linked):
    """OpenAlex refuses its DOI each time and answers to its own number for it in between. The
    library learns only from that answer, or knew, that both are one paper."""
    if linked == "before":
        known(lib, "doi:10.1145/77", "openalex:W777")
    key = screen(lib, world, "doi:10.1145/77")
    web = Web(
        {
            "api.openalex.org/works/doi:": httpx.Response(403),
            "api.openalex.org/works/W777": openalex(),
            "export.arxiv.org/api/query": feed(),
        }
    )
    for n in range(4):
        pause_over(lib)
        other = new_run(lib, f"look {n}")
        t.acquire(lib, other, screen(lib, other, "openalex:W777"), httpx.MockTransport(web))
        known(lib, "doi:10.1145/77", "openalex:W777")
        pump(lib, world, web)
        assert item(lib, world, key)["error"] == "source_refused"
    assert len(web.asked("api.openalex.org")) == 8 and not web.asked("export.arxiv.org")


def test_a_refusal_after_outages_is_waited_for_once(lib, world, monkeypatch):
    """The outages have put the next request off for longer than a refusal does."""
    clock, passed = time.time, [0.0]
    monkeypatch.setattr(time, "time", lambda: clock() + passed[0])
    monkeypatch.setattr(provider, "MIN_DELAY", {"arxiv": 3.0})
    monkeypatch.setattr(provider.secrets, "randbelow", lambda n: 0)
    key, web = screen(lib, world, "arxiv:2102.00072v1"), Web({})
    for status in (503,) * 7 + (403,):
        passed[0] += 4000
        web.routes["oaipmh.arxiv.org/oai"] = httpx.Response(status)
        pump(lib, world, web)
    due = item(lib, world, key)["retry"]
    assert item(lib, world, key)["error"] == "source_refused" and len(web.seen) == 8
    assert list(provider.refusing(lib).values()) == [provider._utc(due)]
    web.routes["oaipmh.arxiv.org/oai"] = history(100)
    for late, asked in ((-5, 8), (1, 9)):
        passed[0] = due - clock() + late
        with l.transaction(lib) as c:  # as another work would, that has not waited
            c.execute("UPDATE works SET retry=0")
        pump(lib, world, web)
        assert len(web.seen) == asked


def enrolled_before(lib, providers):
    """A task of an earlier release that the host looks at for the first time with this one."""
    run = hosted(lib, providers)
    with l.transaction(lib) as c:
        c.execute("DELETE FROM events WHERE run=? AND kind='refusals_reviewed'", (run,))
    return run


def su_requeues(lib, run):
    """What the next host cycle would queue again."""
    with l.transaction(lib) as c:
        su.review_refusals(c, run)
        su.requeue(lib, c, run, l.access(lib, c, run)["scope"], None)
        return [
            json.loads(p)["cause"]
            for (p,) in c.execute("SELECT payload FROM events WHERE kind='requeued'")
        ]


def test_works_lost_to_a_refusal_are_tried_once_more(lib, world):
    """Those of an earlier release whose own last request went to the source that refused it."""
    openalex_, publisher = ("openalex", "transfer"), ("doi", "transfer")
    search = ("openalex", "explore"), ("arxiv", "explore")
    lost = [
        ("arxiv:2102.00071v1", "forbidden", [("arxiv", "transfer")], True),
        ("doi:10.1145/71", "challenge", [openalex_, *search], True),
        ("doi:10.1145/72", "forbidden", [openalex_, publisher, *search], False),
        ("doi:10.1145/73", "forbidden", [openalex_, publisher, openalex_, *search], True),
        ("openreview:Xy72", "challenge", [("openreview", "transfer")], False),
        ("arxiv:2102.00072v1", "not_found", [("arxiv", "transfer")], False),
        ("arxiv:2102.00073v1", "forbidden", [("arxiv", "transfer")], True),
    ]
    keys = [screen(lib, world, i, title=f"{TITLE} {i}") for i, *_ in lost]
    with l.transaction(lib) as c:
        for key, (_, error, sent, _) in zip(keys, lost, strict=True):
            c.execute("UPDATE works SET state='unavailable',error=? WHERE id=?", (error, key))
            for source, mode in sent:
                l.log(c, world, "dispatch", provider=source, mode=mode, work_key=key)
    s.adjudicate(lib, world, keys[-1], None, True, "not relevant")
    assert su_requeues(lib, world) == ["refusal"] * 3
    again = [item(lib, world, key)["state"] == "pending" for key in keys]
    assert again == [*[x[3] for x in lost[:-1]], False]
    s.adjudicate(lib, world, keys[-1], None, False, "relevant after all")
    assert su_requeues(lib, world) == ["refusal"] * 4
    assert item(lib, world, keys[-1])["state"] == "pending"
    with l.transaction(lib) as c:
        c.execute("UPDATE works SET state='unavailable',error='forbidden' WHERE state='pending'")
    assert len(su_requeues(lib, world)) == 4  # once


@pytest.mark.parametrize("ended", ["challenge", "forbidden", None])
def test_a_search_lost_to_a_refusal_is_made_once_more(lib, world, ended):
    """An earlier release noted a search that OpenAlex refused as finished, or went on without
    OpenAlex and found nothing."""
    run = enrolled_before(lib, ["arxiv", "doi"])
    where = {"version": "submittedVersion", "landing_page_url": "https://arxiv.org/abs/2102.00076"}
    web = Web(
        {
            "api.openalex.org/works/": openalex(where),
            "oaipmh.arxiv.org/oai": history(100, title=TITLE),
            "arxiv.org/pdf/2102.00076v1": PDF,
        }
    )
    lost = screen(lib, run, "doi:10.1145/76")
    done = screen(lib, run, "doi:10.1145/77", title="Another heading")
    with l.transaction(lib) as c:
        c.execute("UPDATE works SET state='unavailable',error='not_open'")
        if not ended:
            l.log(c, run, "openalex_challenged", key=lost)
        l.log(c, run, "substitute_search", key=lost, found=None, stopped=ended)
        l.log(c, run, "substitute_search", key=done, found=None, stopped=None)
    assert run not in su.pending(lib)
    su.sync(lib)
    assert run in su.pending(lib) and t.unsearched(lib, run) == [lost]
    pump(lib, run, web)
    [copy] = [x for x in s.details(lib, run)["items"] if x["substitute_for"]]
    assert (copy["identifier"], copy["substitute_for"]) == ("arxiv:2102.00076", lost)
    with l.transaction(lib) as c:  # refused for good in this release: that is an answer
        l.log(c, run, "substitute_search", key=lost, found=None, stopped="forbidden")
    su.sync(lib)
    assert not t.unsearched(lib, run)


@pytest.mark.parametrize(
    "ident,host",
    [("arxiv:2102.00078v1", "oaipmh.arxiv.org"), ("doi:10.1145/78", "api.openalex.org")],
)
def test_a_paper_that_may_not_be_shown_is_asked_for_once(lib, world, ident, host):
    """451 is about the paper, not about this host: nothing to wait for or to repeat, not even
    before the host has looked over its tasks once."""
    run = hosted(lib, ["arxiv", "doi"])
    web = Web({host: httpx.Response(451), "export.arxiv.org/api/query": feed()})
    key = screen(lib, run, ident)
    for _ in range(3):
        pause_over(lib)
        pump(lib, run, web)
        su.sync(lib)
    assert item(lib, run, key)["error"] == "forbidden" and len(web.asked(host)) == 1
    # the preprint of a published paper is looked for without OpenAlex
    assert len(web.asked("export.arxiv.org")) == (host == "api.openalex.org")


@pytest.mark.parametrize("first", ["the host", "the operator"])
def test_a_task_from_before_an_upgrade_repeats_only_what_was_lost_then(lib, world, first):
    """It is paused when the host first looks at it, or an operator has it go on by hand before."""
    run = enrolled_before(lib, ["arxiv"])
    web = Web({"oaipmh.arxiv.org/oai": httpx.Response(451)})
    lost = screen(lib, run, "arxiv:2102.00077v1", title="Another heading")
    with l.transaction(lib) as c:
        c.execute("UPDATE works SET state='unavailable',error='forbidden'")
        l.log(c, run, "dispatch", provider="arxiv", mode="transfer", work_key=lost)
    new = screen(lib, run, "arxiv:2102.00078v1")
    if first == "the host":
        l.control(lib, run, "pause")
        su.sync(lib)
        assert item(lib, run, lost)["state"] == "unavailable"  # nothing is queued in a pause
        l.control(lib, run, "resume")
    for _ in range(4):
        if first == "the operator" or run in su.pending(lib):
            pump(lib, run, web)
        su.sync(lib)
        pause_over(lib)
    asked = [url for url in web.seen if "2102.00077" in url], [u for u in web.seen if "00078" in u]
    assert [len(x) for x in asked] == [1, 1]
    assert {item(lib, run, key)["error"] for key in (lost, new)} == {"forbidden"}


def test_the_last_event_decides_whether_a_preprint_is_looked_for(lib, world):
    runs = [hosted(lib, ["arxiv", "doi"]) for _ in range(2)]
    search, reopened = "substitute_search", "search_reopened"
    past = {
        "a": [],
        "b": [search],
        "c": [search, reopened],
        "d": [search, reopened, search],
        "e": [search, reopened, search, reopened],
    }
    keys = {n: [screen(lib, run, f"doi:10.1145/{n}", title=n) for run in runs][0] for n in past}
    with l.transaction(lib) as c:
        c.execute("UPDATE works SET state='unavailable',error='not_open'")
        for n, kinds in past.items():
            for kind in kinds:
                l.log(c, runs[0], kind, key=keys[n], found=None, stopped=None)
            l.log(c, runs[1], search, key=keys[n], found=None, stopped=None)
    assert set(t.unsearched(lib, runs[0])) == {keys[n] for n in "ace"}
    assert not t.unsearched(lib, runs[1]) and su.pending(lib) == runs[:1]


def test_refusals_do_not_use_up_the_attempts_at_a_file(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": httpx.Response(403), "arxiv.org/pdf/": PDF[:-64]})
    key = screen(lib, world, "arxiv:2102.00079v1")

    def again(times):
        for _ in range(times):
            pause_over(lib)
            pump(lib, world, web)
        return item(lib, world, key)["state"], item(lib, world, key)["error"]

    assert again(6) == ("retry_wait", "source_refused") and not web.asked("arxiv.org/pdf")
    web.routes["oaipmh.arxiv.org/oai"] = history(120)
    assert again(5) == ("retry_wait", "incomplete")
    assert again(1) == ("unavailable", "corrupt")  # the source's own copy is cut


@pytest.mark.parametrize(
    "asked,minutes",
    [("30", 5), ("1200", 20), ("1800", 30), ("9" * 14, 7 * 24 * 60), ("nonsense", 5)],
)
def test_a_refusal_that_names_a_pause_gets_it(lib, world, monkeypatch, asked, minutes):
    """Whatever its rate limit says, for every host of the source, and not a second longer."""
    refusal = httpx.Response(403, headers={"retry-after": asked, "x-ratelimit-remaining": "5"})
    web = Web({"oaipmh.arxiv.org/oai": refusal, "arxiv.org/pdf/": PDF})
    key = screened_and_fetched(lib, world, web, "arxiv:2102.00073v1")
    assert left_alone(lib) == {"oaipmh.arxiv.org": minutes}
    clock, due = time.time, item(lib, world, key)["retry"]
    ahead = due - clock()
    assert round(ahead / 60) == minutes
    web.routes["oaipmh.arxiv.org/oai"] = history(100)
    for late, served in ((-15, False), (1, True)):
        monkeypatch.setattr(time, "time", lambda late=late: clock() + ahead + late)
        asked_before = len(web.seen)
        if not served:
            with (
                pytest.raises(provider.Refused),
                provider.paced(
                    lib,
                    "arxiv",
                    "https://arxiv.org/pdf/2102.00073v1",
                    httpx.MockTransport(web),
                    hosts=provider.ARXIV_HOSTS,
                ),
            ):
                pytest.fail("the source's other hosts are left alone as well")
        pump(lib, world, web)
        assert (len(web.seen) > asked_before) == served
    assert shown(lib, world, key)["state"] == "verified"


def test_an_answer_that_says_nothing_keeps_the_refusal(lib, world):
    """An outage or a rate limit does not show that the source serves us again."""
    web = Web({"oaipmh.arxiv.org/oai": httpx.Response(403)})
    screen(lib, world, "arxiv:2102.00074v1")
    for status in (403, 503, 429, 403):
        pause_over(lib)
        web.routes["oaipmh.arxiv.org/oai"] = httpx.Response(status)
        pump(lib, world, web)
        assert "oaipmh.arxiv.org" in left_alone(lib)
    assert left_alone(lib) == {"oaipmh.arxiv.org": 60}
    pause_over(lib)
    web.routes["oaipmh.arxiv.org/oai"] = httpx.Response(404)
    pump(lib, world, web)
    assert not left_alone(lib)


def test_a_session_is_tried_once_and_a_holding_comes_first(lib, world):
    signed_in()
    run = hosted(lib, ["openreview"])
    key = screen(lib, run, "openreview:Xy12")
    web = Web(
        {"api2.openreview.net/notes": httpx.Response(403, json={"name": "ChallengeRequiredError"})}
    )
    pump(lib, run, web)
    su.sync(lib)  # the same sign-in
    assert item(lib, run, key)["state"] == "unavailable"
    openreview.save("another-token", 4102444801.0)  # a new one
    su.sync(lib)
    pump(lib, run, web)
    su.sync(lib)
    assert item(lib, run, key)["state"] == "unavailable"
    assert len(web.asked("api2.openreview.net")) == 2
    # the public PDF added by hand is used, though the sign-in has not changed
    Worker(lib).run_once([submit(lib, "openreview:Xy12", PDF)["job_id"]])
    su.sync(lib)
    pump(lib, run, web)
    assert shown(lib, run, key)["state"] == "reused"
    assert len(web.asked("api2.openreview.net")) == 2


def zenodo(**quota):
    """Zenodo's answers for a concept record: a redirect, the record and the file, each carrying
    Retry-After as its rate limiter adds it."""
    limits = {"retry-after": "57"} | quota
    record = {
        "metadata": {"access_right": "open"},
        "files": [
            {
                "key": "paper.pdf",
                "links": {"self": "https://zenodo.org/api/records/8/files/paper.pdf/content"},
            }
        ],
    }
    return Web(
        {
            "api.openalex.org/works/": openalex(),
            "zenodo.org/api/records/7": httpx.Response(
                302, headers={"location": "/api/records/8"} | limits
            ),
            "zenodo.org/api/records/8/files/paper.pdf": httpx.Response(
                200, content=PDF, headers={"content-type": "application/pdf"} | limits
            ),
            "zenodo.org/api/records/8": httpx.Response(200, json=record, headers=limits),
        }
    )


def test_retry_after_with_quota_left_is_no_pause(lib, world):
    web = zenodo(**{"x-ratelimit-remaining": "131"})
    key = screened_and_fetched(lib, world, web, "doi:10.5281/zenodo.7")
    assert shown(lib, world, key)["state"] == "verified"


def test_retry_after_without_quota_is_a_pause(lib, world):
    web = zenodo(**{"x-ratelimit-remaining": "0"})
    key = screened_and_fetched(lib, world, web, "doi:10.5281/zenodo.8")
    row = item(lib, world, key)
    assert row["state"] == "retry_wait" and row["retry"] > time.time() + 30


def enriched(req):
    base = req.url.params["identifier"].rsplit(":", 1)[1]
    return arxiv_record(base, (100, 110)).replace(
        "<comments>",
        f"<title>{TITLE}</title><authors>Ada Lovelace (1), Charles Babbage (2)"
        " and Grace Hopper (3) ((1) Institute, (2) Lab)</authors>"
        "<abstract>Differentiable orthoblocks.</abstract><comments>",
    )


@pytest.mark.parametrize("owner", ["me", "another member"])
def test_source_facts_survive_shared_staging_and_archive(lib, world, monkeypatch, owner):
    web = Web({"oaipmh.arxiv.org/oai": enriched, "arxiv.org/pdf/": PDF})
    identifier = "arxiv:2102.00421v2"
    key = s.Work(identifier=identifier).key()
    group = s.Group(basis="title_match", reason="Gradient", items=[identifier])
    assert s.screen(lib, world, [group])["registered"] == 1
    t.acquire(lib, world, key, httpx.MockTransport(web))
    assert s.screen(lib, world, [group])["repeat"] == 1
    second = new_run(lib, "other")
    assert s.screen(lib, second, [group])["registered"] == 1
    link = os.link

    def refuse(source, target, **kw):  # Linux does, for another user's original
        if Path(source) == t.stage(lib, world, key):
            raise PermissionError(errno.EPERM, "Operation not permitted", str(source))
        link(source, target, **kw)

    with monkeypatch.context() as m:
        if owner != "me":  # as after a move
            m.setattr(t.os, "link", refuse)
        pump(lib, second, web)
    assert len(web.seen) == 2
    assert shown(lib, second, key)["resolved_title"] == TITLE
    assert json.loads(item(lib, second, key)["metadata"])["title"] == ""
    with l.transaction(lib) as c:
        assert not c.execute("SELECT 1 FROM events WHERE payload LIKE '%orthoblocks%'").fetchone()
    pid = archive(lib, second, key)
    record = lib.registry.get_paper(pid)
    assert record["title"] == TITLE and record["year"] == 2021
    assert record["authors"] == ["Ada Lovelace", "Charles Babbage", "Grace Hopper"]
    assert record["abstract"] == "Differentiable orthoblocks."
    assert {(d["kind"], d["date"], d["source"]) for d in record["dates"]} == {
        ("preprint_v1", "2021-02-01", sources.history_url("2102.00421")),
        ("arxiv_version", "2021-02-02", sources.history_url("2102.00421")),
    }
    assert s.local(lib, world, "orthoblocks", mode="exact")["results"][0]["paper_id"] == pid


def test_later_title_is_not_an_older_edition_conflict(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": enriched, "arxiv.org/pdf/": PDF})
    key = screen(lib, world, "arxiv:2102.00423v1", title="Previous heading")
    pump(lib, world, web)
    older = shown(lib, world, key)
    assert older["state"] == "verified" and older["edition"] == "arxiv:2102.00423v1"
    assert older["metadata_edition"] == "arxiv:2102.00423v2"
    payload = lib.registry.get_job(older["job"])["payload"]
    assert payload["evidence_origins"][0]["edition"] == "arxiv:2102.00423v2"
    assert payload["version_label"] == "v1" and payload["updated_at"] == "2021-02-01"
    assert older["submitted_title"] == "Previous heading" and older["resolved_title"] == TITLE


def test_preprint_public_date_and_edition_hint_are_not_competing_facts(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": enriched, "arxiv.org/pdf/": PDF})
    work = s.Work(identifier="arxiv:2102.00427v2", title=TITLE, published="2021-02-02")
    group = s.Group(basis="judgment", reason="Updated version", items=[work.model_dump()])
    assert s.screen(lib, world, [group])["registered"] == 1
    pump(lib, world, web)
    got = shown(lib, world, work.key())
    assert got["state"] == "verified" and got["date_kind"] == "preprint_v1"
    assert got["published"] == "2021-02-01"
    assert got["submitted_published"] == got["edition_date"] == "2021-02-02"
    assert lib.registry.get_job(got["job"])["payload"]["published_at"] == got["published"]


def test_unpinned_preprint_title_change_is_visible(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": enriched, "arxiv.org/pdf/": PDF})
    key = screen(lib, world, "arxiv:2102.00428", title="Earlier heading", year=2022)
    pump(lib, world, web)
    item = shown(lib, world, key)
    assert item["edition"] == "arxiv:2102.00428v2" and item["state"] == "verified"
    assert item["hint_mismatch"] == ["title", "year"]
    assert item["submitted_year"] == 2022 and item["year"] == 2021
    assert lib.registry.get_job(item["job"])["payload"]["title"] == TITLE


def test_doi_issue_date_and_preprint_title_are_independent(lib, world):
    record = openalex(
        {"version": "submittedVersion", "landing_page_url": "https://arxiv.org/abs/2102.00429"}
    ) | dict(title="Publisher heading", publication_date="2022-01-01")
    web = Web(
        {"api.openalex.org/works/": record, "oaipmh.arxiv.org/oai": enriched, "arxiv.org/pdf/": PDF}
    )
    key = screen(lib, world, "doi:10.1234/issue", title="Publisher heading", published="2021-12-27")
    pump(lib, world, web)
    original, copy = s.details(lib, world)["items"]
    assert original["hint_mismatch"] == ["published"] and original["error"] == "not_open"
    job = t.metadata(lib, world, key)["job_id"]
    assert lib.registry.get_job(job)["payload"]["published_at"] == "2022-01-01"
    pump(lib, world, web)
    preprint = shown(lib, world, copy["key"])
    assert preprint["substitute_for"] == key and preprint["state"] == "verified"
    assert preprint["resolved_title"] == TITLE and not preprint["submitted_title"]


def test_conflicting_title_blocks_download_and_metadata(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": enriched, "arxiv.org/pdf/": PDF})
    key = screen(lib, world, "arxiv:2102.00422v2", title="Unrelated research")
    pump(lib, world, web)
    got = shown(lib, world, key)
    assert (got["state"], got["error"]) == ("conflict", "metadata_conflict")
    assert got["resolved_title"] == TITLE and got["submitted_title"] == "Unrelated research"
    assert not web.asked("arxiv.org") and not got["job"] and not t.unsearched(lib, world)
    refused(lambda: t.metadata(lib, world, key), "not_unavailable")


def test_unopen_doi_keeps_public_facts_across_lost_ack(lib, world, monkeypatch):
    record = openalex() | dict(
        title=TITLE,
        publication_year=2023,
        authorships=[
            {"author": {"display_name": name}} for name in ("Ada Lovelace", "Grace Hopper")
        ],
        abstract_inverted_index={"orthoblocks": [1], "New": [0]},
    )
    web = Web({"api.openalex.org/works/": record})
    key = screened_and_fetched(lib, world, web, "doi:10.1234/closed")
    assert shown(lib, world, key)["error"] == "not_open"
    original = survey_intake._accept

    def lost(*args, **kwargs):
        original(*args, **kwargs)
        raise TimeoutError

    monkeypatch.setattr(survey_intake, "_accept", lost)
    with pytest.raises(TimeoutError):
        t.metadata(lib, world, key)
    ack = t.metadata(lib, world, key)  # must not enter _accept again
    assert ack["duplicate"] and not item(lib, world, key)["job"]
    assert Worker(lib).run_once([ack["job_id"]])
    paper = lib.registry.get_paper(lib.registry.resolve_paper("doi", "10.1234/closed"))
    assert paper["year"] == 2023 and paper["title"] == TITLE
    assert paper["authors"] == ["Ada Lovelace", "Grace Hopper"]
    assert paper["abstract"] == "New orthoblocks"
    assert paper["dates"][0]["kind"] == "publication" and paper["dates"][0]["precision"] == "year"
    assert s.progress(lib, world)["intake"] == {}


def test_old_pdf_receipt_is_frozen_and_new_fields_have_their_own_job(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": history(100, 110), "arxiv.org/pdf/": PDF})
    key = screened_and_fetched(lib, world, web, "arxiv:2102.00425v2")
    job = item(lib, world, key)["job"]
    original = lib.registry.get_job(job)["payload"]
    assert original["authors"] == []
    assert Worker(lib).run_once([job])
    _, work, _ = t.lookup(lib, world, key, "transfer")
    facts = sources.parse_history(
        enriched(httpx.Request("GET", sources.history_url("2102.00425"))).encode(), "2102.00425"
    ).facts
    later = work.model_copy(update={"facts": facts})
    t.update(lib, world, key, metadata=later.model_dump_json())
    t.handoff(lib, world, key, existing_only=True)  # operator-only recovery cannot start a new job
    assert not shown(lib, world, key)["metadata_job"]
    t.update(lib, world, key, intake="accepted", version=None)  # lost ledger acknowledgement
    t.handoff(lib, world, key)
    result = shown(lib, world, key)
    assert result["job"] == job and result["intake"] == "archived"
    assert lib.registry.get_job(job)["payload"] == original
    fill = result["metadata_job"]
    assert fill and fill != job and not lib.registry.get_job(fill)["payload"]["digest"]
    assert Worker(lib).run_once([fill])
    paper = lib.registry.get_paper(result["paper"])
    assert paper["authors"] == facts.authors and paper["abstract"] == facts.abstract
    assert len(paper["versions"]) == 1


def test_note_fields_are_independently_public(lib, world):
    signed_in()
    hidden = {"value": "Restricted", "readers": ["ICLR/Chairs"]}
    answer = note(authors=hidden, abstract=hidden, pdf=hidden)
    answer["notes"][0].update(cdate=1464782400000, pdate=1672531200000)
    web = Web({"api2.openreview.net/notes": answer})
    key = screened_and_fetched(lib, world, web, "openreview:Xy12")
    assert shown(lib, world, key)["error"] == "not_public"
    assert not any("/pdf" in url for url in web.seen)
    assert "Restricted" not in item(lib, world, key)["metadata"]
    ack = t.metadata(lib, world, key)
    payload = lib.registry.get_job(ack["job_id"])["payload"]
    assert payload["title"] == TITLE and payload["published_at"] == "2023-01-01"
    assert payload["authors"] == [] and "abstract" not in payload
    assert not any(secret in json.dumps(payload) for secret in ("Restricted", "secret-token"))


def test_missing_record_never_creates_a_placeholder_or_keeps_the_supervisor_active(lib, world):
    run = hosted(lib, ["arxiv"])
    web = Web({"oaipmh.arxiv.org/oai": ABSENT})
    key = screened_and_fetched(lib, run, web, "arxiv:2102.00426v1")
    assert shown(lib, run, key)["availability"] == "ineligible"
    assert not su.pending(lib)
    refused(lambda: t.metadata(lib, run, key), "not_unavailable")
    su.sync(lib)
    assert not su.pending(lib) and not lib.registry.resolve_paper("arxiv", "2102.00426")


def test_mismatched_openalex_record_is_not_a_retraction_or_a_substitute(lib, world):
    record = openalex(retracted=True) | {"doi": "https://doi.org/10.1234/other"}
    web = Web({"api.openalex.org/works/": record})
    key = screened_and_fetched(lib, world, web, "doi:10.1234/asked")
    got = shown(lib, world, key)
    assert (got["state"], got["error"]) == ("conflict", "metadata_conflict")
    assert not lib.registry.withdrawn_identifier("doi", "10.1234/asked")
    assert len(web.seen) == 1 and not t.unsearched(lib, world)


def test_stale_staging_cannot_bypass_resolution(lib, world):
    key = screen(lib, world, "arxiv:2102.00424v1")
    t.stage(lib, world, key).write_bytes(PDF)
    pump(lib, world, Web({}))
    result = item(lib, world, key)
    assert result["state"] == "conflict" and not result["job"]


def test_an_answer_beyond_its_limit_is_refused_with_the_code_of_the_caller():
    def answer(size):
        return httpx.Response(200, content=b"x" * size)

    assert provider.body(answer(10), 10) == b"x" * 10
    for code in ("too_large", "invalid_page"):
        with pytest.raises(LibraryError) as e:
            provider.body(answer(11), 10, code)
        assert e.value.code == code
