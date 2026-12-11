"""Regression tests for the round-2 review findings (reports/DOING/code_review/*47f9796*)."""

from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import numpy as np
import pytest
import respx
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.exceptions import ToolError

from agent_native_research_library import capture, ingest, maintenance, mcp_server, service
from agent_native_research_library.config import Config
from agent_native_research_library.embedding.model import EncodeResult, Role, golden_record
from agent_native_research_library.embedding.server import create_app
from agent_native_research_library.identifiers import parse_identifier
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowClient, RagflowError
from agent_native_research_library.retrieval import read_paper, search_local
from agent_native_research_library.schemas import Namespace, PaperIdentifier
from agent_native_research_library.storage import Archive, hash_file
from agent_native_research_library.worker import Worker
from tests.conftest import PINNED, FakeRagflow, make_pdf
from tests.unit.test_ingest import mock_arxiv


def fetch_indexed(lib: Library) -> dict[str, Any]:
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
    assert r["version_state"] == "indexed", r
    return r


def make_due(lib: Library, job_id: str) -> None:
    with lib.registry.write() as c:
        c.execute("UPDATE jobs SET next_run='2000-01-01T00:00:00Z' WHERE job_id=?", (job_id,))


def run_job(lib: Library, job_id: str, times: int = 1) -> dict[str, Any]:
    for _ in range(times):
        make_due(lib, job_id)
        Worker(lib).run_once([job_id])
    job = lib.registry.get_job(job_id)
    assert job is not None
    return job


def set_embedding(monkeypatch: pytest.MonkeyPatch, status: str) -> None:
    monkeypatch.setattr(
        Library,
        "embedding_health",
        lambda self, **kw: {"status": status, "fingerprint": dict(PINNED)},
    )


# ---- #1 RAGFlow v1.1.0 answers a document-id miss with HTTP 200 + code 102 ---------------------
MISS = {"code": 102, "message": "you don't own the document doc-gone"}


@respx.mock
def test_get_document_miss_is_none_on_the_real_envelope() -> None:
    respx.get("http://rf.test/api/v1/datasets/ds1/documents").mock(
        return_value=httpx.Response(200, json=MISS)
    )
    rf = RagflowClient("http://rf.test", "k" * 20, timeout=5)
    assert rf.get_document("ds1", "doc-gone") is None
    assert rf.find_document_by_name("ds1", "x.pdf") is None


@respx.mock
def test_other_102_errors_and_server_errors_are_not_swallowed() -> None:
    rf = RagflowClient("http://rf.test", "k" * 20, timeout=5)
    respx.get("http://rf.test/api/v1/datasets/ds1/documents").mock(
        return_value=httpx.Response(200, json={"code": 102, "message": "dataset is locked"})
    )
    with pytest.raises(RagflowError):
        rf.get_document("ds1", "d")
    respx.get("http://rf.test/api/v1/datasets/ds1/documents").mock(
        return_value=httpx.Response(200, json={"code": 500, "message": "boom"})
    )
    with pytest.raises(RagflowError) as e:
        rf.get_document("ds1", "d")
    assert e.value.retryable


def test_reindex_detects_doc_store_loss_when_metadata_survives(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    r = fetch_indexed(lib)
    fake_rf.es_lost = True  # MySQL still says COMPLETED with chunks; Elasticsearch is empty
    out = maintenance.reindex(lib)
    assert out["stale_index_rows"] == 1 and out["requeued"] == 1
    fake_rf.es_lost = False
    Worker(lib).run_until([r["index_job_id"]], 60, poll_s=0.01)
    assert service.get_paper(lib, r["paper_id"])["versions"][0]["state"] == "indexed"


def test_reindex_does_not_pull_rows_from_under_a_running_index_job(lib: Library) -> None:
    r = fetch_indexed(lib)
    with lib.registry.write() as c:  # a worker holds the index job right now
        c.execute(
            "UPDATE jobs SET state='leased', lease_owner='w', lease_expires='2999-01-01T00:00:00Z'"
            " WHERE job_id=?",
            (r["index_job_id"],),
        )
        c.execute("UPDATE index_documents SET state='uploaded', ragflow_doc_id=NULL")
    out = maintenance.reindex(lib)
    assert out["skipped_active_jobs"] == 1 and out["newly_queued"] == out["requeued"] == 0


def test_updating_a_vanished_index_row_is_an_error_not_a_silent_noop(lib: Library) -> None:
    with pytest.raises(LookupError):
        lib.registry.update_index_document(999, state="indexed")


def test_index_job_restarts_cleanly_when_reindex_deleted_its_rows_between_runs(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    fake_rf.polls_until_done = 10**9  # parse never finishes during the first phase
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=3)
    job = lib.registry.get_job(r["index_job_id"])
    assert job is not None and job["state"] == "retry_wait"  # parsing
    ds = lib.cfg.ragflow.primary_dataset
    lib.registry.drop_index_documents(
        [d["id"] for d in lib.registry.index_documents_for_dataset(ds)]
    )
    fake_rf.polls_until_done = 1
    for _ in range(8):
        job = run_job(lib, r["index_job_id"])
        if job["state"] == "succeeded":
            break
    assert job["state"] == "succeeded"
    assert service.get_paper(lib, r["paper_id"])["versions"][0]["state"] == "indexed"


def test_a_row_deleted_while_the_job_runs_becomes_a_retry_not_a_crash(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_rf.polls_until_done = 10**9
    jid = start_index(lib, monkeypatch, "ok")  # index job is mid-parse (not finished)
    assert lib.registry.get_job(jid)["state"] == "retry_wait"

    def vanished(self: Any, row_id: int, **fields: Any) -> None:
        raise LookupError(f"index_documents row {row_id} no longer exists")

    monkeypatch.setattr(type(lib.registry), "update_index_document", vanished)
    fake_rf.polls_until_done = 1  # parse completes; marking the row indexed finds it deleted
    job = run_job(lib, jid)
    assert job["state"] == "retry_wait" and job["error_code"] == "index_row_missing"


def test_read_paper_degrades_to_the_pdf_when_the_index_is_gone(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = fetch_indexed(lib)

    def gone(*a: Any, **k: Any) -> Any:
        raise RagflowError("GET /chunks: code=102 you don't own the document", code=102)

    monkeypatch.setattr(FakeRagflow, "list_chunks", gone)
    out = read_paper(lib, r["paper_id"])
    assert out["text"] is None and out["index_state"] == "unavailable"
    assert out["pdf_path"] and out["read_scope"] == "unknown" and "reindex" in out["note"]


# ---- #2 the adapter fails closed ---------------------------------------------------------------
class FakeEncoder:
    loaded = True
    config = SimpleNamespace(device="cpu")

    def __init__(self, skew: float = 0.0) -> None:
        self.skew = skew

    def fingerprint(self) -> dict[str, Any]:
        return {"model_id": "m", "revision": "r", "dtype": "bfloat16"}

    def fingerprint_id(self) -> str:
        return "fp"

    def encode(self, texts: list[str], role: Role) -> EncodeResult:
        rows = []
        for t in texts:
            v = (
                np.random.default_rng(len(t) + (1000 if role is Role.QUERY_PASSAGE else 0))
                .normal(size=1024)
                .astype(np.float32)
            )
            if self.skew:
                v = v + self.skew * np.random.default_rng(7).normal(size=1024).astype(np.float32)
            rows.append(v / np.linalg.norm(v))
        return EncodeResult(vectors=np.stack(rows), token_counts=[3] * len(texts), role=role)


def serve(tmp_path: Path, runtime_skew: float) -> TestClient:
    golden = tmp_path / "golden.json"
    golden.write_text(__import__("json").dumps(golden_record(FakeEncoder())))  # type: ignore[arg-type]
    app = create_app(FakeEncoder(runtime_skew), golden_path=golden)  # type: ignore[arg-type]
    return TestClient(app)


def test_a_drifted_adapter_refuses_to_embed_and_reports_unhealthy(tmp_path: Path) -> None:
    with serve(tmp_path, runtime_skew=0.6) as c:
        h = c.get("/healthz")
        assert h.status_code == 503 and h.json()["status"] == "drift"  # compose healthcheck fails
        for path, body in (
            ("/v1/embeddings", {"input": "text"}),
            ("/internal/encode", {"role": "document", "texts": ["text"]}),
        ):
            r = c.post(path, json=body)
            assert r.status_code == 503 and "embedding_drift" in r.text


def test_a_matching_adapter_serves_normally(tmp_path: Path) -> None:
    with serve(tmp_path, runtime_skew=0.0) as c:
        assert c.get("/healthz").status_code == 200
        r = c.post("/v1/embeddings", json={"input": "text"})
        assert r.status_code == 200 and len(r.json()["data"][0]["embedding"]) == 1024


def test_library_reads_the_503_drift_body(lib: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # use the real Library.embedding_health with a mocked HTTP layer
    cfg = Config.model_validate({"library": {"home": str(lib.cfg.library.home)}})
    real = Library(cfg, ragflow=FakeRagflow())  # type: ignore[arg-type]
    with respx.mock:
        respx.get("http://127.0.0.1:8610/healthz").mock(
            return_value=httpx.Response(
                503, json={"status": "drift", "golden": {"status": "drift", "min_cosine": 0.8}}
            )
        )
        with pytest.raises(LibraryError) as e:
            real.current_fingerprint()
    assert e.value.code == "embedding_drift"


# ---- #3 dependency outages never park an index job --------------------------------------------
def start_index(lib: Library, monkeypatch: pytest.MonkeyPatch, health: str) -> str:
    set_embedding(monkeypatch, health)
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=2)
    assert r["index_job_id"]
    return r["index_job_id"]


def test_an_embedding_outage_longer_than_the_retry_budget_does_not_park_the_job(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib.cfg.library.max_attempts = 2  # the ordinary budget would be spent after 2 failures
    jid = start_index(lib, monkeypatch, "loading")
    job = run_job(lib, jid, times=6)
    assert job["state"] == "retry_wait" and job["error_code"] == "embedding_unavailable"
    set_embedding(monkeypatch, "ok")
    for _ in range(6):
        job = run_job(lib, jid)
        if job["state"] == "succeeded":
            break
    assert job["state"] == "succeeded"


def test_outage_backoff_grows_but_is_capped(lib: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    jid = start_index(lib, monkeypatch, "loading")
    delays = []
    for _ in range(9):
        before = time.time()
        job = run_job(lib, jid)
        nxt = time.mktime(time.strptime(job["next_run"], "%Y-%m-%dT%H:%M:%SZ")) - time.timezone
        delays.append(nxt - before)
    assert delays[1] > delays[0] and max(delays) <= 600 + 5


def test_a_parked_index_job_is_revived_by_asking_again(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib.cfg.library.outage_max_attempts = 2
    jid = start_index(lib, monkeypatch, "loading")
    job = run_job(lib, jid, times=4)
    assert job["state"] == "permanent_failure" and job["error_code"] == "embedding_unavailable"
    set_embedding(monkeypatch, "ok")
    lib.cfg.library.refetch_failed_after_s = 0.0
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        again = service.fetch_paper(lib, "arxiv:2402.12345")
    assert again["requeued"] is True and again["index_state"] == "queued"
    revived = lib.registry.get_job(jid)
    assert revived is not None and (revived["attempts"], revived["outages"]) == (0, 0)
    job = run_job(lib, jid, times=3)
    assert job["state"] == "succeeded"


def test_a_genuine_parse_failure_is_never_auto_revived(lib: Library, fake_rf: FakeRagflow) -> None:
    fake_rf.parse_outcome = "FAILED"
    r = fetch_indexed_or_failed(lib)
    lib.cfg.library.refetch_failed_after_s = 0.0
    again = service.fetch_paper(lib, "arxiv:2402.12345")
    assert again["requeued"] is False and again["index_state"] == "permanent_failure"
    assert r["index_state"] == "permanent_failure"


def fetch_indexed_or_failed(lib: Library) -> dict[str, Any]:
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        return service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)


def test_embedding_restart_in_the_middle_of_a_parse_does_not_fail_polls(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_rf.polls_until_done = 10**9
    jid = start_index(lib, monkeypatch, "ok")
    job = run_job(lib, jid, times=2)  # parse running, polled
    assert job["state"] == "retry_wait" and job["error_code"] is None
    set_embedding(monkeypatch, "loading")  # the embedding container restarts mid-parse
    job = run_job(lib, jid, times=3)
    assert job["error_code"] is None  # still just polling RAGFlow: no health check per poll
    fake_rf.polls_until_done = 1  # RAGFlow finishes parsing while the embedding service is down
    job = run_job(lib, jid)
    assert job["error_code"] == "embedding_unavailable"  # will not accept vectors unverified
    row = lib.registry.index_documents_for_dataset(lib.cfg.ragflow.primary_dataset)[0]
    assert row["state"] == "parsing"
    set_embedding(monkeypatch, "ok")
    job = run_job(lib, jid, times=2)
    assert job["state"] == "succeeded"


def test_drift_detected_after_parse_completion_blocks_indexed(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib.cfg.library.max_attempts = 2
    set_embedding(monkeypatch, "drift")
    jid = start_index(lib, monkeypatch, "drift")
    job = run_job(lib, jid, times=3)
    assert job["state"] == "retry_wait" and job["error_code"] == "embedding_drift"
    assert service.get_paper(lib, "arxiv:2402.12345")["versions"][0]["state"] != "indexed"


def test_receipt_shows_index_state_without_waiting(lib: Library) -> None:
    fetch_indexed(lib)
    again = service.fetch_paper(lib, "arxiv:2402.12345")
    assert again["index_state"] == "succeeded" and again["deduplicated"] is True


# ---- #4 stronger versions of the weak round-1 tests --------------------------------------------
def test_handle_fetch_stops_before_any_download_when_the_lease_is_lost(lib: Library) -> None:
    job, _ = lib.registry.enqueue_job(
        "fetch",
        "k",
        {"identifier": parse_identifier("arxiv:2402.12345").model_dump(mode="json"), "url": "x"},
    )
    leased = lib.registry.lease_job("w", 60, types=["fetch"])
    assert leased is not None
    leased["_lease"] = SimpleNamespace(
        lost=True, check=lambda: (_ for _ in ()).throw(ingest.LeaseLost(job["job_id"]))
    )
    with respx.mock(assert_all_called=False) as m:
        mock_arxiv(m, {"2": make_pdf("v2")})
        with pytest.raises(ingest.LeaseLost):
            ingest.handle_fetch(lib, leased)
        assert not any("/pdf/" in str(c.request.url) for c in m.calls)  # nothing downloaded
    assert not list((lib.cfg.library.home / "archive").rglob("*.pdf"))  # nothing archived


def test_handle_index_stops_before_upload_and_parse_when_the_lease_is_lost(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    r = fetch_indexed(lib)
    vid = service.get_paper(lib, r["paper_id"])["versions"][0]["version_id"]
    fake_rf.docs.clear()
    lib.registry.drop_index_documents(
        [d["id"] for d in lib.registry.index_documents_for_dataset(lib.cfg.ragflow.primary_dataset)]
    )
    job, _ = lib.registry.enqueue_job(
        "index", "again", {"version_id": vid, "dataset": lib.cfg.ragflow.primary_dataset}
    )
    leased = lib.registry.lease_job("w", 60, types=["index"], job_ids=[job["job_id"]])
    assert leased is not None
    uploads = fake_rf.upload_calls
    leased["_lease"] = SimpleNamespace(
        lost=True, check=lambda: (_ for _ in ()).throw(ingest.LeaseLost("x"))
    )
    with pytest.raises(ingest.LeaseLost):
        ingest.handle_index(lib, leased)
    assert fake_rf.upload_calls == uploads and fake_rf.parse_calls == 1  # no new upload/parse


def test_wait_only_drives_the_jobs_it_waits_for_even_if_others_are_older(lib: Library) -> None:
    other, _ = lib.registry.enqueue_job("fetch", "OLDER", {})  # enqueued (and due) first
    mine, _ = lib.registry.enqueue_job("fetch", "MINE", {})
    Worker(lib, handlers={"fetch": lambda _l, _j: {}}).run_until([mine["job_id"]], 2, poll_s=0.01)
    assert lib.registry.get_job(mine["job_id"])["state"] == "succeeded"
    assert lib.registry.get_job(other["job_id"])["state"] == "queued"


def test_transient_ragflow_errors_never_spend_the_ordinary_retry_budget(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    lib.cfg.library.max_attempts = 2
    err = RagflowError("code=500 doc engine timeout", code=500, retryable=True)
    fake_rf.fail_next = [err] * 6
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=1)
    job = run_job(lib, r["index_job_id"], times=4)
    assert job["outages"] > lib.cfg.library.max_attempts  # more failures than the ordinary budget
    assert job["attempts"] == 0  # none of them spent it
    assert job["state"] == "retry_wait" and job["error_code"] == "ragflow_error"


def test_search_local_never_creates_a_dataset_by_name(lib: Library, fake_rf: FakeRagflow) -> None:
    with pytest.raises(LibraryError) as e:
        search_local(lib, "q", dataset="attacker-chosen-name")
    assert e.value.code == "not_found"
    assert lib.registry.get_dataset("attacker-chosen-name") is None
    assert fake_rf.find_dataset("attacker-chosen-name") is None


def test_wait_timeout_is_capped_even_under_rate_limiting(lib: Library) -> None:
    lib.cfg.library.max_wait_seconds = 0.2
    t = time.monotonic()
    with respx.mock:
        respx.get("https://api.openalex.org/works/doi:10.1234/capped").mock(
            return_value=httpx.Response(429)
        )
        respx.get("https://api.crossref.org/works/10.1234/capped").mock(
            return_value=httpx.Response(429)
        )
        r = service.fetch_paper(lib, "doi:10.1234/capped", wait=True, wait_timeout_s=3600)
    assert time.monotonic() - t < 10 and r["state"] == "retry_wait"
    assert r["error_code"] == "rate_limited"  # the 429 path really ran


def test_openreview_capture_records_a_parseable_canonical_identifier(lib: Library) -> None:
    ev = {
        "session_id": "s",
        "tool_use_id": "u9",
        "tool_name": "WebFetch",
        "tool_input": {"url": "https://openreview.net/forum?id=TVP7TOz7yI&rev=AbCdEf123"},
        "tool_response": None,
    }
    out = capture.capture_event(lib, ev, agent="claude-code")
    assert out["status"] == "captured" and out["enqueued"] == 1
    with lib.registry.read() as c:
        idents = [r["identifier"] for r in c.execute("SELECT identifier FROM observations")]
    assert "openreview:TVP7TOz7yI@AbCdEf123" in idents
    assert lib.registry.find_job_by_key("fetch:openreview:TVP7TOz7yI@AbCdEf123") is not None


# ---- #5 identifiers ----------------------------------------------------------------------------
@pytest.mark.parametrize(
    "url",
    [
        "https://openreview.net/forum?id=TVP7TOz7yI&rev=AbCdEf123",
        "https://arxiv.org/abs/2402.12345v2",
    ],
)
def test_versioned_identifiers_round_trip_through_str(url: str) -> None:
    ident = parse_identifier(url)
    assert parse_identifier(str(ident)) == ident


def test_openreview_revision_stays_a_different_identifier_from_the_forum() -> None:
    with_rev = parse_identifier("https://openreview.net/forum?id=TVP7TOz7yI&rev=AbCdEf123")
    assert str(with_rev) == "openreview:TVP7TOz7yI@AbCdEf123"
    assert parse_identifier("openreview:TVP7TOz7yIAbCdEf123").value != with_rev.value


def test_local_identifiers_round_trip() -> None:
    d = "ab" * 32
    ident = PaperIdentifier(namespace=Namespace.LOCAL, value=d)
    assert parse_identifier(str(ident)) == ident
    for bad in ("local:xyz", "local:" + "a" * 63, "local:" + "G" * 64):
        with pytest.raises(Exception):  # noqa: B017
            parse_identifier(bad)


# ---- #6 loopback -------------------------------------------------------------------------------
@pytest.mark.parametrize("url", ["https://127.attacker.example", "http://127.0.0.1.evil.test:1"])
def test_loopback_check_rejects_dns_names_that_merely_start_with_127(url: str) -> None:
    with pytest.raises(ValueError, match="not loopback"):
        Config.model_validate({"ragflow": {"base_url": url}})


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:1", "http://127.1.2.3:1", "http://[::1]:1", "http://localhost:1"]
)
def test_loopback_check_accepts_real_loopback_addresses(url: str) -> None:
    assert Config.model_validate({"ragflow": {"base_url": url}})


# ---- #7 archive durability and self-repair ----------------------------------------------------
def put(arch: Archive, data: bytes, tmp: Path) -> tuple[Path, bool]:
    tmp.write_bytes(data)
    return arch.adopt(tmp, hash_file(tmp))


def test_adopt_replaces_a_corrupt_artifact_and_quarantines_the_old_one(tmp_path: Path) -> None:
    arch = Archive(tmp_path)
    data = make_pdf("good")
    dest, created = put(arch, data, tmp_path / "a.tmp")
    assert created and dest.read_bytes() == data
    os.chmod(dest, 0o600)
    dest.write_bytes(data[:20])  # crash-truncated
    dest2, created2 = put(arch, data, tmp_path / "b.tmp")
    assert created2 and dest2 == dest and hash_file(dest) == hash_file(dest2)
    assert dest.read_bytes() == data
    assert len(list((tmp_path / "archive" / "quarantine").glob("*.corrupt"))) == 1


def test_adopt_dedupes_identical_bytes_and_keeps_the_original(tmp_path: Path) -> None:
    arch = Archive(tmp_path)
    data = make_pdf("same")
    dest, _ = put(arch, data, tmp_path / "a.tmp")
    inode = dest.stat().st_ino
    again, created = put(arch, data, tmp_path / "b.tmp")
    assert again == dest and created is False and dest.stat().st_ino == inode
    assert not (tmp_path / "archive" / "quarantine").exists()


def test_adopt_syncs_file_and_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    synced: list[Path] = []
    from agent_native_research_library import storage

    real = storage._fsync_path
    monkeypatch.setattr(storage, "_fsync_path", lambda p: (synced.append(Path(p)), real(p))[1])
    dest, _ = put(Archive(tmp_path), make_pdf("sync"), tmp_path / "s.tmp")
    assert tmp_path / "s.tmp" in synced and dest.parent in synced


def test_refresh_repairs_a_corrupt_archived_pdf(lib: Library) -> None:
    r = fetch_indexed(lib)
    path = Path(r["local_path"])
    os.chmod(path, 0o600)
    path.write_bytes(b"%PDF-1.4 truncated")
    assert maintenance.verify_archive(lib)["corrupt"]
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        service.fetch_paper(lib, "arxiv:2402.12345", refresh=True, wait=True, wait_timeout_s=30)
    assert not maintenance.verify_archive(lib)["corrupt"]
    assert path.read_bytes() == make_pdf("v2")


# ---- #8 MCP hardening --------------------------------------------------------------------------
@pytest.fixture
def server(lib: Library, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(mcp_server, "_lib", lib)
    return mcp_server.mcp


async def test_async_tools_mask_internal_errors(
    server: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def boom(*a: Any, **k: Any) -> Any:
        raise RuntimeError("sqlite3.OperationalError: /home/yu/secret/registry.sqlite3 locked")

    monkeypatch.setattr(service, "search_online", boom)
    monkeypatch.setattr(service, "get_related_papers", boom)
    async with Client(server) as c:
        for tool, args in (
            ("search_online", {"query": "x"}),
            ("get_related_papers", {"id_or_alias": "arxiv:2402.12345"}),
        ):
            with pytest.raises(ToolError) as e:
                await c.call_tool(tool, args)
            msg = str(e.value)
            assert "internal_error" in msg and "RuntimeError" in msg
            assert "secret" not in msg and "sqlite" not in msg


async def test_async_tools_keep_structured_library_errors(server: Any) -> None:
    async with Client(server) as c:
        with pytest.raises(ToolError, match="invalid_query"):
            await c.call_tool("search_online", {"query": "  "})


def test_refresh_is_deduplicated_within_its_window(lib: Library) -> None:
    fetch_indexed(lib)
    a = service.fetch_paper(lib, "arxiv:2402.12345", refresh=True)
    b = service.fetch_paper(lib, "arxiv:2402.12345", refresh=True)
    assert a["job_id"] == b["job_id"] and b["deduplicated"] is True
