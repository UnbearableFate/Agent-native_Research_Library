"""Edition resolution, the open routes, withdrawals, preprint substitutes and OpenReview
(docs/design/doing/acquisition-resolver.md), against a mocked web."""

import json
import stat
import time

import httpx
import pytest
import yaml

from agent_native_research_library import search_index, survey_intake
from agent_native_research_library.acquisition import ledger as l
from agent_native_research_library.acquisition import openreview, provider, sources, withdrawals
from agent_native_research_library.acquisition import service as s
from agent_native_research_library.acquisition import supervisor as su
from agent_native_research_library.acquisition import transfer as t
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.retrieval import search_local, similar_papers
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


@pytest.fixture
def world(lib, grant):  # noqa: F811 - imported fixture
    data = yaml.safe_load(grant.read_text())
    data["research"]["providers"] = ["arxiv", "doi", "openreview"]
    grant.write_text(yaml.safe_dump(data))
    l.install(lib, lib.registry.library_id())
    return new_run(lib)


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


def history(*sizes, note=""):
    return lambda req: arxiv_record(
        req.url.params["identifier"].rsplit(":", 1)[1], sizes or (100,), note
    )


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


def test_a_bot_check_ends_the_attempt_and_the_search(lib, world):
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
            "oaipmh.arxiv.org/oai": history(100),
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


def test_title_and_publisher_rules():
    page = "Gradient Orthogonali-\nzation at\nScale\nAda Lovelace"
    assert sources.title_on([page], TITLE)
    assert not sources.title_on(["Crop rotation in orchards"], TITLE)
    assert sources.title_on([" \n "], TITLE) is None
    assert sources.title_on(
        ["Polar Transformers: SO(2)K-Equivariant Angular Encoding"],
        "Polar Transformers: $SO(2)^K$-Equivariant Angular Encoding",
    )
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
            "oaipmh.arxiv.org/oai": history(100),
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
            "oaipmh.arxiv.org/oai": history(100),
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


def test_a_challenged_lookup_is_not_repeated(lib, world):
    challenge = httpx.Response(403, headers={"cf-mitigated": "challenge"})
    web = Web({"api.openalex.org/works/": challenge, "export.arxiv.org/api/query": feed()})
    key = screened_and_fetched(lib, world, web, "doi:10.1145/49")
    pump(lib, world, web)
    assert shown(lib, world, key)["error"] == "challenge"
    assert len(web.asked("api.openalex.org")) == 1 and len(web.asked("export.arxiv.org")) == 1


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


def test_source_facts_survive_shared_staging_and_archive(lib, world):
    web = Web({"oaipmh.arxiv.org/oai": enriched, "arxiv.org/pdf/": PDF})
    identifier = "arxiv:2102.00421v2"
    key = s.Work(identifier=identifier).key()
    group = s.Group(basis="title_match", reason="Gradient", items=[identifier])
    assert s.screen(lib, world, [group])["registered"] == 1
    t.acquire(lib, world, key, httpx.MockTransport(web))
    assert s.screen(lib, world, [group])["repeat"] == 1
    second = new_run(lib, "other")
    assert s.screen(lib, second, [group])["registered"] == 1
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
        enriched(httpx.Request("GET", sources.history_url("2102.00425"))).encode()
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
    web = Web({"oaipmh.arxiv.org/oai": '<OAI-PMH><error code="idDoesNotExist"/></OAI-PMH>'})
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
