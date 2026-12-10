from __future__ import annotations

import threading
from pathlib import Path

import httpx
import pytest
import respx

from agent_native_research_library import service
from agent_native_research_library.library import FingerprintMismatch, Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.worker import Worker
from tests.conftest import PINNED, FakeRagflow, make_pdf

ATOM = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
 <opensearch:totalResults>1</opensearch:totalResults>
 <entry>
  <id>http://arxiv.org/abs/2402.12345v{v}</id>
  <title>A Test Paper</title><summary>An abstract.</summary>
  <published>2024-02-19T00:00:00Z</published>
  <author><name>Ada Lovelace</name></author>
  <link title="pdf" href="http://arxiv.org/pdf/2402.12345v{v}" rel="related" type="application/pdf"/>
 </entry>
</feed>"""


OAI = """<?xml version="1.0" encoding="UTF-8"?>
<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">
 <GetRecord><record><metadata>
  <arXivRaw xmlns="http://arxiv.org/OAI/arXivRaw/"><id>2402.12345</id>
   <version version="v1"><date>Mon, 19 Feb 2024 10:00:00 GMT</date><size>1kb</size></version>
   <version version="v2"><date>Fri, 01 Mar 2024 12:30:00 GMT</date><size>1kb</size></version>
  </arXivRaw></metadata></record></GetRecord>
</OAI-PMH>"""


def mock_arxiv(router: respx.MockRouter, versions: dict[str, bytes], latest: str = "2") -> None:
    router.get("https://oaipmh.arxiv.org/oai").mock(return_value=httpx.Response(200, content=OAI))

    def api(request: httpx.Request) -> httpx.Response:
        idl = request.url.params.get("id_list", "")
        v = idl.rsplit("v", 1)[1] if "v" in idl else latest
        return httpx.Response(200, content=ATOM.format(v=v))

    router.get("https://export.arxiv.org/api/query").mock(side_effect=api)
    for v, body in versions.items():
        router.get(f"https://arxiv.org/pdf/2402.12345v{v}").mock(
            return_value=httpx.Response(
                200, content=body, headers={"content-type": "application/pdf"}
            )
        )


def drain(lib: Library, limit: int = 50) -> None:
    w = Worker(lib)
    for _ in range(limit):
        if not w.run_once():
            return


@respx.mock
def test_fetch_archives_and_indexes(lib: Library, fake_rf: FakeRagflow) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    r = service.fetch_paper(lib, "arXiv:2402.12345", project="p", wait=True, wait_timeout_s=30)
    assert r["state"] == "succeeded" and r["index_state"] == "succeeded"
    assert r["version_state"] == "indexed" and r["integrity"] == "ok"
    assert Path(r["local_path"]).read_bytes() == make_pdf("v2")
    assert fake_rf.upload_calls == 1 and fake_rf.parse_calls == 1
    paper = service.get_paper(lib, "arxiv:2402.12345")
    assert paper["title"] == "A Test Paper" and paper["versions"][0]["version_label"] == "v2"
    # a fetch is an observation of 'fetched' only: never 'read'
    assert [o["action"] for o in paper["observations"]] == ["fetched"]


@respx.mock
def test_same_request_ten_times_concurrently_gives_one_job_version_and_document(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    receipts: list[dict] = []

    def go() -> None:
        receipts.append(service.fetch_paper(lib, "https://arxiv.org/abs/2402.12345"))

    ts = [threading.Thread(target=go) for _ in range(10)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert len({r["job_id"] for r in receipts}) == 1
    assert sum(1 for r in receipts if not r["deduplicated"]) == 1
    drain(lib)
    assert fake_rf.upload_calls == 1
    with lib.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 1
        assert c.execute("SELECT COUNT(*) FROM index_documents").fetchone()[0] == 1


@respx.mock
def test_explicit_new_version_retains_both(lib: Library) -> None:
    mock_arxiv(respx.mock, {"1": make_pdf("v1"), "2": make_pdf("v2")})
    service.fetch_paper(lib, "arxiv:2402.12345v1", wait=True, wait_timeout_s=30)
    service.fetch_paper(lib, "arxiv:2402.12345v2", wait=True, wait_timeout_s=30)
    p = service.get_paper(lib, "arxiv:2402.12345")
    assert sorted(v["version_label"] for v in p["versions"]) == ["v1", "v2"]
    assert all(v["state"] == "indexed" for v in p["versions"])
    assert len({v["digest"] for v in p["versions"]}) == 2


@respx.mock
def test_same_version_different_bytes_is_flagged_not_overwritten(lib: Library) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("first")})
    service.fetch_paper(lib, "arxiv:2402.12345v2", wait=True, wait_timeout_s=30)
    respx.mock.get("https://arxiv.org/pdf/2402.12345v2").mock(
        return_value=httpx.Response(200, content=make_pdf("CHANGED"))
    )
    r = service.fetch_paper(lib, "arxiv:2402.12345v2", refresh=True, wait=True, wait_timeout_s=30)
    assert r["integrity"] == "byte_conflict"
    p = service.get_paper(lib, "arxiv:2402.12345")
    assert len(p["versions"]) == 2
    assert {v["integrity"] for v in p["versions"]} == {"ok", "byte_conflict"}
    assert (lib.archive.pdf_path(p["versions"][0]["digest"])).read_bytes() == make_pdf("first")


@respx.mock
def test_parse_failure_preserves_pdf_and_retry_converges(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    fake_rf.parse_outcome = "FAILED"
    r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
    assert r["index_state"] == "permanent_failure" and "boom" in r["index_error"]
    p = service.get_paper(lib, "arxiv:2402.12345")
    assert p["versions"][0]["state"] == "parse_failed"
    assert Path(p["versions"][0]["path"]).is_file()  # original is never lost
    # operator fixes the cause and retries
    fake_rf.parse_outcome = "COMPLETED"
    service.retry_job(lib, r["index_job_id"])
    drain(lib)
    p = service.get_paper(lib, "arxiv:2402.12345")
    assert p["versions"][0]["state"] == "indexed"
    assert fake_rf.upload_calls == 1  # the remote document was reused, not re-uploaded


@respx.mock
def test_empty_parse_is_a_failure_not_an_index(lib: Library, fake_rf: FakeRagflow) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    fake_rf.parse_outcome = "EMPTY"
    r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
    assert r["index_state"] == "permanent_failure"
    assert service.get_paper(lib, "arxiv:2402.12345")["versions"][0]["state"] == "parse_failed"


@respx.mock
def test_ambiguous_upload_failure_does_not_duplicate_remote_document(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    fake_rf.crash_after_upload = True  # server stores the file, client sees a transport error
    r = service.fetch_paper(lib, "arxiv:2402.12345")
    w = Worker(lib)
    w.run_once()  # fetch
    w.run_once()  # index: upload ambiguous -> retry_wait
    job = lib.registry.get_job(r["job_id"])
    idx = lib.registry.get_job(job["result"]["index_job_id"])
    assert idx["state"] == "retry_wait" and len(fake_rf.docs) == 1
    with lib.registry.write() as c:  # fast-forward the backoff
        c.execute("UPDATE jobs SET next_run='2000-01-01T00:00:00Z' WHERE state='retry_wait'")
    drain(lib)
    assert len(fake_rf.docs) == 1  # reconciled by deterministic name, never uploaded twice
    assert service.get_paper(lib, "arxiv:2402.12345")["versions"][0]["state"] == "indexed"


@respx.mock
def test_worker_killed_mid_index_resumes_without_duplicate(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    service.fetch_paper(lib, "arxiv:2402.12345")
    w1 = Worker(lib, owner="w1")
    w1.run_once()  # fetch done, index queued
    real_start = fake_rf.start_parse

    def die(ds: str, doc: str) -> None:
        raise KeyboardInterrupt  # simulates SIGINT/kill between upload and parse start

    fake_rf.start_parse = die  # type: ignore[method-assign]
    with pytest.raises(KeyboardInterrupt):
        w1.run_once()
    assert fake_rf.upload_calls == 1
    fake_rf.start_parse = real_start  # type: ignore[method-assign]
    # the dead worker's lease expires; a new worker picks the job up
    with lib.registry.write() as c:
        c.execute("UPDATE jobs SET lease_expires='2000-01-01T00:00:00Z' WHERE state='leased'")
    drain(lib)
    assert fake_rf.upload_calls == 1 and len(fake_rf.docs) == 1
    assert service.get_paper(lib, "arxiv:2402.12345")["versions"][0]["state"] == "indexed"


@respx.mock
def test_embedding_fingerprint_mismatch_stops_indexing(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
    bad = {**PINNED, "revision": "deadbeef"}
    monkeypatch.setattr(
        Library, "embedding_health", lambda self, **kw: {"status": "ok", "fingerprint": bad}
    )
    with pytest.raises(FingerprintMismatch):
        lib.ensure_dataset(lib.cfg.ragflow.primary_dataset)
    # a rebuilt-but-compatible model with changed dtype is also a different vector space
    monkeypatch.setattr(
        Library,
        "embedding_health",
        lambda self, **kw: {"status": "ok", "fingerprint": {**PINNED, "dtype": "float32"}},
    )
    with pytest.raises(FingerprintMismatch):
        lib.ensure_dataset(lib.cfg.ragflow.primary_dataset)


@respx.mock
def test_transient_ragflow_errors_retry_then_succeed(lib: Library, fake_rf: FakeRagflow) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    fake_rf.fail_next = [RagflowError("HTTP 503", status=503, retryable=True)]
    r = service.fetch_paper(lib, "arxiv:2402.12345")
    w = Worker(lib)
    w.run_once()
    w.run_once()
    idx = lib.registry.get_job(lib.registry.get_job(r["job_id"])["result"]["index_job_id"])
    assert idx["state"] == "retry_wait" and idx["error_code"] == "ragflow_error"
    with lib.registry.write() as c:
        c.execute("UPDATE jobs SET next_run='2000-01-01T00:00:00Z' WHERE state='retry_wait'")
    drain(lib)
    assert service.get_paper(lib, "arxiv:2402.12345")["versions"][0]["state"] == "indexed"


@respx.mock
def test_bounded_retries_end_in_permanent_failure(lib: Library) -> None:
    respx.mock.get("https://export.arxiv.org/api/query").mock(return_value=httpx.Response(503))
    r = service.fetch_paper(lib, "arxiv:2402.12345")
    w = Worker(lib)
    for _ in range(lib.cfg.library.max_attempts + 2):
        w.run_once()
        with lib.registry.write() as c:
            c.execute("UPDATE jobs SET next_run='2000-01-01T00:00:00Z' WHERE state='retry_wait'")
    job = lib.registry.get_job(r["job_id"])
    assert job["state"] == "permanent_failure" and job["attempts"] == lib.cfg.library.max_attempts


# -- security at the service boundary ------------------------------------------------------
@pytest.mark.parametrize(
    "bad",
    [
        "file:///etc/passwd",
        "data:text/html,hi",
        "javascript:alert(1)",
        "https://user:pw@arxiv.org/abs/2402.12345",
        "Attention is all you need",
        "",
    ],
)
def test_invalid_identifiers_are_rejected(lib: Library, bad: str) -> None:
    with pytest.raises(Exception) as ei:
        service.fetch_paper(lib, bad)
    assert getattr(ei.value, "code", "") == "invalid_identifier"


def test_url_on_unapproved_or_private_host_never_downloads(lib: Library) -> None:
    for url in (
        "https://evil.example.com/paper.pdf",
        "https://127.0.0.1/x.pdf",
        "http://169.254.169.254/latest/meta-data",
    ):
        try:
            r = service.fetch_paper(lib, url, wait=True, wait_timeout_s=10)
        except Exception as e:  # rejected up front
            assert getattr(e, "code", "") == "invalid_identifier"
        else:
            assert r["state"] == "permanent_failure"
    assert lib.registry.counts()["versions"] <= 3


def test_import_is_confined_to_approved_directories(lib: Library, tmp_path: Path) -> None:
    ok = tmp_path / "inbox"
    ok.mkdir()
    (ok / "a.pdf").write_bytes(make_pdf("a"))
    secret = tmp_path / "secret.pdf"
    secret.write_bytes(make_pdf("s"))
    (ok / "link.pdf").symlink_to(secret)
    lib.cfg.library.import_dirs = [ok]
    r = service.import_pdf(lib, str(ok / "a.pdf"), project="p")
    assert r["integrity"] == "ok" and Path(r["local_path"]).is_file()
    for bad in (str(secret), str(ok / ".." / "secret.pdf"), str(ok / "link.pdf"), "/etc/passwd"):
        with pytest.raises(Exception) as ei:
            service.import_pdf(lib, bad)
        assert getattr(ei.value, "code", "") in ("path_not_allowed", "not_pdf")
    (ok / "fake.pdf").write_bytes(b"<html>not a pdf</html>")
    with pytest.raises(Exception) as ei:
        service.import_pdf(lib, str(ok / "fake.pdf"))
    assert getattr(ei.value, "code", "") == "not_pdf"


@respx.mock
def test_archive_quota_blocks_new_pdfs_and_names_the_limit(lib: Library) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    lib.cfg.library.max_archive_bytes = 10  # smaller than any PDF
    r = service.fetch_paper(lib, "arXiv:2402.12345", wait=True, wait_timeout_s=30)
    assert r["state"] == "permanent_failure" and r["error_code"] == "quota_exceeded"
    assert lib.registry.archive_bytes() == 0  # nothing was stored
    assert not list(lib.archive.root.rglob("*.pdf"))


@respx.mock
def test_archive_quota_zero_disables_the_limit(lib: Library) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    lib.cfg.library.max_archive_bytes = 0
    r = service.fetch_paper(lib, "arXiv:2402.12345", wait=True, wait_timeout_s=30)
    assert r["state"] == "succeeded" and lib.registry.archive_bytes() > 0


@respx.mock
def test_fetch_rate_limit_applies_to_new_requests_only(lib: Library) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    lib.cfg.library.max_new_fetches_per_hour = 1
    first = service.fetch_paper(lib, "arXiv:2402.12345")
    again = service.fetch_paper(lib, "arXiv:2402.12345")  # same request: not a new job
    assert again["job_id"] == first["job_id"]
    with pytest.raises(LibraryError) as e:
        service.fetch_paper(lib, "arXiv:2402.54321")
    assert e.value.code == "quota_exceeded"
    lib.cfg.library.max_new_fetches_per_hour = 0  # disabled
    assert service.fetch_paper(lib, "arXiv:2402.54321")["job_id"]


@respx.mock
def test_fetch_many_isolates_bad_identifiers_and_fails_over_quota_ones_individually(
    lib: Library,
) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    lib.cfg.library.max_new_fetches_per_hour = 2
    out = service.fetch_many(
        lib, ["arXiv:2402.12345", "not an identifier!!", "arXiv:2402.54321", "arXiv:2402.99999"]
    )
    by = {r["identifier"]: r for r in out["receipts"]}
    assert by["arXiv:2402.12345"]["status"] == "queued" and by["arXiv:2402.12345"]["job_id"]
    assert by["not an identifier!!"]["status"] == "error"
    assert by["arXiv:2402.54321"]["status"] == "queued"
    assert by["arXiv:2402.99999"]["code"] == "quota_exceeded"
    # an identifier that already has a job costs no quota, even after the quota was hit
    again = service.fetch_many(lib, ["arXiv:2402.99999", "arXiv:2402.12345"])
    assert [r["status"] for r in again["receipts"]] == ["error", "queued"]
    assert again["receipts"][1]["job_id"] == by["arXiv:2402.12345"]["job_id"]


@respx.mock
def test_fetch_many_still_serves_known_papers_after_the_quota_is_reached(lib: Library) -> None:
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    lib.cfg.library.max_new_fetches_per_hour = 1
    first = service.fetch_many(lib, ["arXiv:2402.12345"])
    out = service.fetch_many(lib, ["arXiv:2402.54321", "arXiv:2402.12345"], project="p2")
    assert [r["status"] for r in out["receipts"]] == ["error", "queued"]  # not "not_attempted"
    assert out["receipts"][1]["job_id"] == first["receipts"][0]["job_id"]
    assert out["tally"] == {"error": 1, "queued": 1}


def test_identifier_file_comments_do_not_cut_identifiers_that_contain_a_hash() -> None:
    from agent_native_research_library.cli import _identifier_lines

    text = "# header\narxiv:2402.12345  # trailing comment\n10.1002/(SICI)1097-4571(199806)49:8<693::AID-ASI4>3.0.CO;2-O#x\n\n  doi:10.1234/abc#frag\n"
    assert _identifier_lines(text) == [
        "arxiv:2402.12345",
        "10.1002/(SICI)1097-4571(199806)49:8<693::AID-ASI4>3.0.CO;2-O#x",
        "doi:10.1234/abc#frag",
    ]


@respx.mock
def test_archive_quota_is_checked_before_downloading(lib: Library) -> None:
    """A full archive must not even start the download (bandwidth, provider goodwill)."""
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    pdf_route = next(r for r in respx.mock.routes if "pdf" in str(r.pattern))
    first = service.fetch_paper(lib, "arXiv:2402.12345", wait=True, wait_timeout_s=30)
    assert first["state"] == "succeeded"
    lib.cfg.library.max_archive_bytes = lib.registry.archive_bytes()  # exactly full
    calls_before = pdf_route.call_count
    r = service.fetch_paper(lib, "arXiv:2402.12345", refresh=True, wait=True, wait_timeout_s=30)
    assert r["state"] == "permanent_failure" and r["error_code"] == "quota_exceeded"
    assert pdf_route.call_count == calls_before  # refused before the request was made
