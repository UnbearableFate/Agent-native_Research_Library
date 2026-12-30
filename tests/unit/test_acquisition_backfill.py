"""Isolated operator repair: real registry and derived index, no provider access."""

import json

import httpx
import pytest
import yaml

from agent_native_research_library import search_index, service, survey_intake
from agent_native_research_library.acquisition import (
    ledger,
    openreview,
    provider,
    sources,
    withdrawals,
)
from agent_native_research_library.acquisition.backfill import backfill
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.identifiers import parse_identifier
from agent_native_research_library.schemas import PaperRecord
from agent_native_research_library.worker import Worker
from tests.conftest import make_pdf
from tests.unit.test_acquisition import grant  # noqa: F401


def seed(lib, ident, **fields):
    return lib.registry.upsert_paper(
        PaperRecord(identifiers=[parse_identifier(ident)], source="fixture", **fields), "fixture"
    ).paper_id


@pytest.fixture
def owned(lib, grant, monkeypatch):  # noqa: F811
    data = yaml.safe_load(grant.read_text())
    data["research"]["providers"] = ["arxiv", "doi", "openreview"]
    grant.write_text(yaml.safe_dump(data))
    monkeypatch.setattr(provider, "MIN_DELAY", {})
    monkeypatch.setattr(provider, "DEFAULT_DELAY", 0.0)
    monkeypatch.setattr(provider, "SLOW_SHARE", 0.0)
    lid = lib.registry.library_id()
    ledger.install(lib, lid)
    return lid


def test_local_dry_run_resume_conflicts_and_noop(lib):
    lid = lib.registry.library_id()
    papers = sorted(seed(lib, f"doi:10.1010/{i}", published="2021-02") for i in range(3))
    excluded = seed(lib, "doi:10.1010/drop", published="2022")
    lib.registry.mark_withdrawn("doi", "10.1010/drop", "fixture")
    events = []
    dry = backfill(lib, lid, limit=1, report=events.append)
    assert dry["dry_run"] and dry["by_field"] == {"year": 1}
    assert events[0]["changes"]["year"] == dict(source="catalog", before=None, after=2021)
    assert service.get_paper(lib, papers[0])["year"] is None
    start = backfill(lib, lid, apply=True, limit=2)
    assert start["counts"]["changed"] == 2 and start["last_paper_id"] == papers[1]
    finish = backfill(lib, lid, apply=True, after=start["last_paper_id"])
    assert finish["counts"]["changed"] == 1
    assert all(service.get_paper(lib, pid)["year"] == 2021 for pid in papers)
    assert lib.registry.get_paper(excluded)["year"] is None
    assert backfill(lib, lid, apply=True)["by_field"] == {}
    with pytest.raises(LibraryError, match="wrong library"):
        backfill(lib, "elsewhere", apply=True)


def test_archived_sidecar_repair_never_reprocesses_the_file(lib, owned):
    path = lib.cfg.library.import_dirs[0] / "sample.pdf"
    path.write_bytes(make_pdf())
    [ack] = survey_intake.submit_survey(
        lib,
        "old",
        "repair",
        [
            dict(
                item_id="file",
                source_kind="paper",
                source_url="https://arxiv.org/abs/2302.12345v2",
                title="Archived",
                abstract="Known in sidecar",
                authors=["A. One"],
                path=str(path),
                media_type="application/pdf",
                published_at="2023-02-12",
                public_date_kind="preprint_v1",
                updated_at="2024-02-12",
            )
        ],
    )["items"]
    assert Worker(lib).run_once([ack["job_id"]])
    with lib.registry.write() as c:
        c.execute("UPDATE papers SET abstract=NULL,authors_json='[]'")
        jobs = list(c.execute("SELECT * FROM jobs"))
    out = backfill(
        lib,
        owned,
        apply=True,
        providers=("arxiv",),
        transport=httpx.MockTransport(lambda _: pytest.fail("already in archive")),
    )
    assert out["by_source"] == {"holding": 2}
    assert service.get_paper(lib, "arxiv:2302.12345")["abstract"] == "Known in sidecar"
    with lib.registry.read() as c:
        assert jobs == list(c.execute("SELECT * FROM jobs"))
    assert backfill(lib, owned, apply=True)["counts"]["changed"] == 0


def test_batch_honors_identifiers_retractions_and_index_refresh(lib, owned):
    a, b, c = [seed(lib, f"doi:10.1234/{x}") for x in "abc"]
    d = seed(lib, "doi:10.1234/d", title="Do not overwrite")
    search_index.sync_papers(lib)
    assert search_index.sync_vectors(lib)["updated"] == 1  # preexisting title only
    seen = []

    def handle(request):
        assert request.url.host == "api.openalex.org" and request.url.path == "/works"
        seen.append(request.url.params["filter"])
        return httpx.Response(
            200,
            json={
                "results": [
                    dict(
                        doi=f"https://doi.org/10.1234/{suffix}",
                        title="Original",
                        authorships=[
                            {"author": {"display_name": "A. One"}},
                            {"author": {"display_name": "B. Two"}},
                        ],
                        publication_year=2023,
                        abstract_inverted_index={"predictive": [0], "tokens": [1]},
                        is_retracted=(suffix == "c"),
                    )
                    for suffix in "dcba"
                ]
            },
        )

    rows = []
    done = backfill(
        lib,
        owned,
        apply=True,
        providers=("doi",),
        report=rows.append,
        transport=httpx.MockTransport(handle),
    )
    assert len(seen) == 1 and len(seen[0].split("|")) == 4
    assert done["counts"] == dict(checked=4, changed=2, excluded=1, conflicts=1, errors=1)
    assert done["lexical"]["updated"] == 2 and done["by_source"] == {"openalex": 10}
    assert lib.registry.get_paper(c)["title"] is None
    assert lib.registry.get_paper(d)["title"] == "Do not overwrite"
    for pid in (a, b):
        paper = service.get_paper(lib, pid)
        assert paper["year"] == 2023 and paper["first_public_precision"] == "year"
        assert paper["authors"] == ["A. One", "B. Two"] and paper["abstract"] == "predictive tokens"
    hits, _, _ = search_index.lexical(
        lib, ["predictive"], {"paper": {a, b}}, limit=10, per_source=1, weights=(1.0, 1.0, 1.0)
    )
    assert len(hits) == 2
    # Repair itself is local-only; the normal embedding sync sees the changed stamps.
    assert search_index.sync_vectors(lib)["updated"] == 2
    assert search_index.sync_vectors(lib)["updated"] == 0
    with lib.registry.read() as c:
        assert not c.execute("SELECT * FROM jobs").fetchall()


def test_a_cleared_notice_does_not_exclude_a_row(lib, owned):
    seed(lib, "doi:10.1234/a")
    lib.registry.mark_withdrawn("doi", "10.1234/a", sources.RETRACTED)
    withdrawals.clear(lib, "doi:10.1234/a", "Wrong")
    record = {"doi": "https://doi.org/10.1234/a", "title": "Original", "publication_year": 2023}

    def look(retracted, **kw):
        answer = httpx.Response(200, json={"results": [record | {"is_retracted": retracted}]})
        transport = httpx.MockTransport(lambda _: answer)
        return backfill(lib, owned, providers=("doi",), transport=transport, **kw)["counts"]

    assert look(True)["changed"] == look(False)["changed"] == 1
    assert "ended_at" not in lib.registry.withdrawals()["cleared"][0]  # a dry run changes nothing
    assert look(True, apply=True)["excluded"] == 0
    assert look(False, apply=True)["changed"] == 0  # nothing left to repair, and still an answer
    assert lib.registry.withdrawals()["cleared"][0]["ended_at"]
    assert lib.registry.mark_withdrawn("doi", "10.1234/a", sources.RETRACTED)


@pytest.mark.parametrize("apply", [False, True])
def test_a_source_that_changes_its_answer_during_a_pass(lib, owned, apply):
    """Nothing against the paper by its DOI, then retracted by its own number: news, whatever an
    operator had cleared before. A test run says what the real one would do."""
    pid = lib.registry.upsert_paper(
        PaperRecord(
            identifiers=[parse_identifier(x) for x in ("doi:10.1234/a", "openalex:W123")],
            source="fixture",
        ),
        "fixture",
    ).paper_id
    lib.registry.mark_withdrawn("doi", "10.1234/a", sources.RETRACTED)
    withdrawals.clear(lib, "doi:10.1234/a", "Wrong")
    asked = []

    def answer(request):
        asked.append(request.url.params["filter"])
        record = dict(
            doi="https://doi.org/10.1234/a",
            id="https://openalex.org/W123",
            title="Original",
            is_retracted=len(asked) == 2,
        )
        return httpx.Response(200, json={"results": [record]})

    counts = backfill(
        lib, owned, apply=apply, providers=("doi",), transport=httpx.MockTransport(answer)
    )["counts"]
    assert asked == ["doi:10.1234/a", "id:W123"]
    assert (counts["changed"], counts["excluded"]) == (0, 1)
    assert lib.registry.get_paper(pid)["title"] is None
    [entry] = lib.registry.withdrawals()["cleared"]
    assert ("ended_at" in entry) == apply


def test_a_test_run_says_what_the_real_one_does_to_other_papers(lib, owned):
    """The record of one paper, clean, carries the number of another, which is then retracted."""
    seed(lib, "doi:10.1234/a", title="Original")
    seed(lib, "openalex:W123", title="Another one")
    lib.registry.mark_withdrawn("openalex", "W123", sources.RETRACTED)
    withdrawals.clear(lib, "openalex:W123", "Wrong")

    def answer(request):
        by_doi = request.url.params["filter"].startswith("doi:")
        record = dict(id="https://openalex.org/W123", publication_year=2020)
        record |= dict(title="Another one", is_retracted=True)
        if by_doi:
            record |= dict(doi="10.1234/a", title="Original", is_retracted=False)
        return httpx.Response(200, json={"results": [record]})

    def look(apply):
        rows = []
        out = backfill(
            lib,
            owned,
            apply=apply,
            providers=("doi",),
            transport=httpx.MockTransport(answer),
            report=lambda row: rows.append({k: row[k] for k in ("changes", "errors", "missing")}),
        )
        return out["counts"], rows

    dry = look(False)
    assert "ended_at" not in lib.registry.withdrawals()["cleared"][0]
    assert dry == look(True) and (dry[0]["changed"], dry[0]["excluded"]) == (1, 1)


@pytest.mark.parametrize("namespace,source", [("doi", "doi"), ("arxiv", "arxiv")])
def test_a_refusal_ends_the_pass(lib, owned, namespace, source):
    papers = {"doi": "10.1234/{}", "arxiv": "2102.0000{}"}[namespace]
    for n in range(3):
        seed(lib, f"{namespace}:{papers.format(n)}")
    asked, rows = [], []

    def refuse(request):
        asked.append(request)
        return httpx.Response(403)

    with pytest.raises(LibraryError) as exc:
        backfill(
            lib,
            owned,
            providers=(source,),
            transport=httpx.MockTransport(refuse),
            report=rows.append,
        )
    assert exc.value.code == "source_refused" and len(asked) == 1
    assert not rows  # none of them was checked: the pass resumes here


def test_disallowed_source_and_withdrawal_between_fetch_and_commit(lib, owned):
    pid = lib.registry.upsert_paper(
        PaperRecord(
            identifiers=[parse_identifier(x) for x in ("doi:10.1234/held", "arxiv:2102.00001")],
            source="fixture",
        ),
        "fixture",
    ).paper_id
    with pytest.raises(LibraryError, match="source not configured"):
        backfill(lib, owned, providers=("not_enabled",))

    def revoke(_):
        lib.registry.mark_withdrawn("arxiv", "2102.00001", "withdrawal")  # by arXiv meanwhile
        return httpx.Response(
            200,
            json={
                "results": [
                    dict(
                        doi="https://doi.org/10.1234/held",
                        title="Do not persist",
                        is_retracted=False,
                    )
                ]
            },
        )

    with pytest.raises(LibraryError, match="withdrawn"):
        backfill(lib, owned, providers=("doi",), apply=True, transport=httpx.MockTransport(revoke))
    assert lib.registry.get_paper(pid)["title"] is None


def test_arxiv_edition_and_openreview_visibility(lib, owned, monkeypatch):
    [ack] = survey_intake.submit_survey(
        lib,
        "old",
        "repair",
        [
            dict(
                item_id="held", source_kind="paper", source_url="https://arxiv.org/abs/2302.12345v2"
            )
        ],
    )["items"]
    assert Worker(lib).run_once([ack["job_id"]])
    pid = seed(lib, "openreview:Accepted")
    monkeypatch.setattr(openreview, "session", lambda: ("secret", 100))

    def fetch(req):
        if req.url.host == "oaipmh.arxiv.org":
            assert not req.headers.get("authorization")
            return httpx.Response(
                200,
                text="""<record><arXivRaw><id>2302.12345</id>
                <version version="v1"><date>Mon, 6 Feb 2023 10:00:00 GMT</date><size>4kb</size></version>
                <version version="v2"><date>Tue, 6 Feb 2024 10:00:00 GMT</date><size>6kb</size></version>
                <title>Source metadata</title><authors>A. One and B. Two</authors>
                <abstract>Provided</abstract></arXivRaw></record>""",
            )
        assert req.url.path == "/notes" and req.url.params["id"] == "Accepted"
        return httpx.Response(
            200,
            json={
                "notes": [
                    dict(
                        id="Accepted",
                        readers=["everyone"],
                        cdate=1699344010000,
                        content={
                            "title": "Public title",
                            "abstract": {"value": "private", "readers": ["chair"]},
                        },
                    )
                ]
            },
        )

    result = backfill(
        lib,
        owned,
        apply=True,
        providers=("arxiv", "openreview"),
        transport=httpx.MockTransport(fetch),
    )
    paper = service.get_paper(lib, "arxiv:2302.12345")
    assert paper["year"] == 2023 and paper["first_public_source"].endswith(":preprint_v1")
    assert paper["versions"][0]["version_date"]["date"] == "2024-02-06"
    public = service.get_paper(lib, pid)
    assert public["title"] == "Public title" and public["abstract"] is public["year"] is None
    assert "private" not in json.dumps([public, result]) and "secret" not in json.dumps(
        [public, result]
    )
    assert result["by_source"] == {"arxiv": 6, "openreview": 1}
    second = backfill(
        lib,
        owned,
        apply=True,
        providers=("arxiv",),
        transport=httpx.MockTransport(lambda _: pytest.fail("already complete")),
    )
    assert not second["by_field"] and second["lexical"]["updated"] == 0
