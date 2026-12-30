"""The local search index: every paper is findable by title and abstract, indexed documents are
searched as chunks and other PDFs as native text, stale rows are never served, and a vector-search
outage degrades only with a local corpus in scope."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client
from typer.testing import CliRunner

from agent_native_research_library import (
    cli,
    mcp_server,
    native_text,
    progress,
    retrieval,
    search_index,
)
from agent_native_research_library.identifiers import parse_identifier
from agent_native_research_library.ingest import Reschedule
from agent_native_research_library.library import Library, LibraryError, dataset_marker
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.schemas import PaperRecord
from agent_native_research_library.text_index import _terms
from agent_native_research_library.worker import Worker
from tests import native_fixtures as F
from tests.conftest import FakeRagflow, submit_pdf
from tests.native_fixtures import pdf_of
from tests.unit.test_native_extraction import ingest, version
from tests.unit.test_text_snapshots import import_snapshot

runner = CliRunner()
ENCODE = Library.encode  # before the fixtures replace it with a fake


def no_remote(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def refuse(*a: Any, **k: Any) -> Any:
        calls.append("remote")
        raise AssertionError("a local-only search contacted a remote service")

    for name in ("ragflow", "embedding_health", "ensure_dataset", "encode"):
        monkeypatch.setattr(Library, name, refuse)
    return calls


def add_paper(lib: Library, number: int, title: str, abstract: str, project: str = "p") -> str:
    """A metadata-only paper, as a survey's metadata item leaves it."""
    record = PaperRecord(
        title=title,
        abstract=abstract,
        identifiers=[parse_identifier(f"arxiv:2401.{number:05d}")],
        source="test",
    )
    pid = lib.registry.upsert_paper(record, "test").paper_id
    lib.registry.record_observation(
        f"seen-{number}", action="discovered", paper_id=pid, project=project
    )
    return pid


def native_hits(env: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for r in env["results"] if r.get("text_source") == "native"]


def rows(lib: Library, kind: str = "native") -> int:
    with sqlite3.connect(search_index.path(lib)) as c:
        return c.execute(
            "SELECT COUNT(*) FROM units u JOIN sources s ON s.id=u.source WHERE s.kind=?", (kind,)
        ).fetchone()[0]


def indexed(lib: Library, data: bytes, ident: str) -> dict[str, Any]:
    """A PDF indexed in RAGFlow whose native text was never extracted."""
    r = submit_pdf(lib, ident, data=data, project="survey")
    Worker(lib, types=["survey_import"]).run_once([r["job_id"]])
    result = lib.registry.get_job(r["job_id"])["result"]
    Worker(lib, types=["index"]).run_until([result["index_job_id"]], 10, poll_s=0.01)
    return result


def offline(fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch) -> None:
    def down(*a: Any, **k: Any) -> Any:
        raise RagflowError("offline", retryable=True)

    monkeypatch.setattr(fake_rf, "retrieve", down)


def unlist(lib: Library, fake_rf: FakeRagflow) -> None:
    """Rebuild the local index while RAGFlow cannot list chunks: no chunk units."""
    fake_rf.es_lost = True
    search_index.sync(lib, rebuild=True)


def state_of(lib: Library, r: dict[str, Any], digest: str) -> str:
    vid = r["version_id"]
    return search_index.entry_states(lib, [(vid, digest)])[vid]["search"]


def doc_of(lib: Library, version_id: str) -> str:
    return lib.registry.index_documents_for_version(version_id)[0]["ragflow_doc_id"]


# -- papers -----------------------------------------------------------------------------------
def test_a_paper_without_full_text_is_found_at_paper_level_only(lib: Library) -> None:
    pid = add_paper(lib, 1, "Quillwort descent", "A preconditioner for liverwort training.")
    add_paper(lib, 2, "Another study", "Nothing in common.")
    search_index.sync(lib)
    env = retrieval.search_local(lib, "liverwort preconditioner", level="paper")
    top = env["results"][0]
    assert top["paper_id"] == pid and top["matches"] == [] and not top["full_text_held"]
    assert "liverwort" in top["abstract"] and set(top["legs"]) == {"dense", "lexical"}
    assert env["legs"]["paper_vectors"]["papers_without_vector"] == 0
    assert retrieval.search_local(lib, "liverwort preconditioner")["results"] == []


def test_local_only_ranks_papers_lexically_without_any_remote_call(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = add_paper(lib, 1, "Spleenwort schedules", "Warmup for spleenwort.")
    search_index.sync(lib, documents=False, vectors=False)
    calls = no_remote(monkeypatch)
    env = retrieval.search_local(lib, "spleenwort", level="paper", local_only=True)
    assert [r["paper_id"] for r in env["results"]] == [pid] and calls == []
    assert env["legs"]["paper_vectors"] == {"status": "skipped", "reason": "local_only"}


def test_vector_and_lexical_ranks_are_fused_and_filters_apply(lib: Library) -> None:
    a = add_paper(lib, 1, "Moonwort momentum", "moonwort momentum schedules", project="one")
    b = add_paper(lib, 2, "Moonwort scaling", "moonwort width transfer", project="two")
    search_index.sync(lib)
    env = retrieval.search_local(lib, "moonwort momentum", level="paper")
    assert [r["paper_id"] for r in env["results"]] == [a, b]
    only = retrieval.search_local(
        lib, "moonwort momentum", level="paper", filters={"project": "two"}
    )
    assert [r["paper_id"] for r in only["results"]] == [b]


def test_similar_papers_ranks_by_title_and_abstract_vectors(lib: Library) -> None:
    a = add_paper(lib, 1, "Hornwort optimizer", "orthogonal momentum updates for training")
    near = add_paper(lib, 2, "Hornwort analysis", "orthogonal momentum updates converge")
    add_paper(lib, 3, "Fern taxonomy", "leaves and spores of woodland plants")
    with pytest.raises(LibraryError) as e:
        retrieval.similar_papers(lib, a)
    assert e.value.code == "not_indexed"
    search_index.sync(lib)
    out = retrieval.similar_papers(lib, "arxiv:2401.00001", top_k=2)
    assert out["paper_id"] == a and out["results"][0]["paper_id"] == near
    assert a not in [r["paper_id"] for r in out["results"]] and out["results"][0]["abstract"]


def test_vectors_and_paper_rows_follow_the_registry_and_the_runtime(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid = add_paper(lib, 1, "Clubmoss", "first abstract")
    assert search_index.sync(lib)["vectors"] == {"updated": 1, "pending": 0}
    assert search_index.sync(lib)["vectors"] == {"updated": 0, "pending": 0}
    with lib.registry.write() as c:
        c.execute("UPDATE papers SET abstract='second abstract' WHERE paper_id=?", (pid,))
    out = search_index.sync(lib)
    assert out["papers"]["updated"] == 1 and out["vectors"]["updated"] == 1
    monkeypatch.setattr(
        Library,
        "embedding_health",
        lambda self, **kw: {
            "status": "ok",
            "fingerprint": lib.cfg.embedding.model_dump()
            | {"model_id": lib.cfg.embedding.model_id},
            "fingerprint_id": "new-runtime",
        },
    )
    assert search_index.sync(lib)["vectors"]["updated"] == 1
    assert search_index.sync(lib)["vectors"]["updated"] == 0

    # the runtime changes between choosing the work and doing it: nothing is written
    add_paper(lib, 2, "Quillwort", "third abstract")
    seen: list[str] = []

    def switching(self: Library, **kw: Any) -> dict[str, Any]:
        seen.append("health")
        return {"status": "ok", "fingerprint_id": "new-runtime" if len(seen) == 1 else "newer"}

    monkeypatch.setattr(Library, "pinned_runtime", switching)
    monkeypatch.setattr(Library, "embedding_health", switching)
    with pytest.raises(LibraryError) as e:
        search_index.sync(lib)
    assert e.value.code == "embedding_drift"
    monkeypatch.undo()


def test_an_over_long_abstract_is_cut_until_the_service_accepts_it(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_paper(lib, 1, "Long", "word " * 5000)
    add_paper(lib, 2, "Short", "word " * 500 + "liverwort")
    real = Library.encode
    sent: list[str] = []

    def bounded(self: Library, texts: list[str], role: Any) -> Any:
        if max(map(len, texts)) > 3000:
            raise LibraryError("embedding_input_too_long", "too long")
        sent.extend(texts)
        return real(self, texts, role)

    monkeypatch.setattr(Library, "encode", bounded)
    assert search_index.sync(lib)["vectors"] == {"updated": 2, "pending": 0}
    assert any(t.endswith("liverwort") for t in sent)  # its neighbour's length is not its own


def test_a_drifted_or_switched_runtime_is_never_an_outage(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_paper(lib, 1, "Waterfern", "A paper without full text.")
    search_index.sync(lib)
    monkeypatch.setattr(Library, "encode", ENCODE)
    replies: dict[str, tuple[int, dict[str, Any]]] = {
        "refuses": (503, {"error": {"code": "embedding_drift"}}),
        "other": (200, {"vectors": [[1.0]], "fingerprint_id": "x"}),
        "busy": (503, {"error": {"code": "overloaded"}}),
    }

    def answer(name: str) -> None:
        status, body = replies[name]
        reply = httpx.MockTransport(lambda _: httpx.Response(status, json=body))
        client = httpx.Client(base_url="http://encode", transport=reply)
        monkeypatch.setattr(lib, "_embedder", client)

    for name in replies:
        answer(name)
        if name == "busy":  # an ordinary outage: the lexical ranking answers
            env = retrieval.search_local(lib, "waterfern", level="paper")
            assert env["legs"]["paper_vectors"]["status"] == "error" and env["results"]
            continue
        with pytest.raises(LibraryError) as e:
            retrieval.search_local(lib, "waterfern", level="paper")
        assert e.value.code == "embedding_drift", name
    add_paper(lib, 2, "Waterclover", "Another one.")
    answer("refuses")
    with pytest.raises(LibraryError) as e:  # nor may a sync record it as a partial success
        search_index.sync(lib)
    assert e.value.code == "embedding_drift"


def test_a_write_during_a_query_cannot_slip_another_source_into_its_scope(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = add_paper(lib, 1, "Glasswort one", "glasswort", project="mine")
    search_index.sync(lib)
    other = add_paper(lib, 2, "Glasswort two", "glasswort", project="other")
    connect = search_index._connect
    swapped: list[bool] = []

    def swap(statement: str) -> None:
        if "MATCH" not in statement or swapped:
            return
        with contextlib.closing(connect(lib)) as c, search_index._transaction(c):
            search_index._remove(c, "paper", mine)  # its row id is free again
            unit = [{"text": "glasswort"}]
            search_index._replace(c, "paper", other, "s", "Glasswort two", unit)
        swapped.append(True)

    def traced(of: Library) -> sqlite3.Connection:
        conn = connect(of)
        conn.set_trace_callback(swap)
        return conn

    monkeypatch.setattr(search_index, "_connect", traced)
    scope = {"project": "mine"}
    env = retrieval.search_local(lib, "glasswort", level="paper", filters=scope, local_only=True)
    assert swapped and [r["paper_id"] for r in env["results"]] == [mine]


def test_a_recreated_index_is_not_read_from_the_cached_matrix(lib: Library) -> None:
    first = add_paper(lib, 1, "Spikemoss one", "Spore dispersal.")
    search_index.sync(lib)
    assert retrieval.similar_papers(lib, first)["results"] == []  # warms the matrix
    second = add_paper(lib, 2, "Spikemoss two", "Spore dispersal.")
    with contextlib.closing(sqlite3.connect(search_index.path(lib))) as c:
        c.execute("DROP TABLE units_fts")  # the next writer recreates the schema
        c.commit()
    search_index.sync(lib)
    assert [r["paper_id"] for r in retrieval.similar_papers(lib, first)["results"]] == [second]


def test_one_long_document_cannot_use_up_the_lexical_ranking(lib: Library) -> None:
    with search_index._writer(lib) as conn, search_index._transaction(conn):
        strong = [{"chunk_id": f"a{i}", "text": "quillwort quillwort"} for i in range(40)]
        search_index._replace(conn, "chunk", "long", "s", "", strong)
        weak = [{"chunk_id": "b", "text": "quillwort among many other words of a passage"}]
        search_index._replace(conn, "chunk", "short", "s", "", weak)
    found, _, _ = search_index.lexical(
        lib,
        ["quillwort"],
        {"chunk": {"long", "short"}},
        limit=10,
        per_source=5,
        weights=(1.0, 1.0, 1.0),
    )
    assert [r["key"] for r in found] == ["long"] * 5 + ["short"]


# -- chunks -----------------------------------------------------------------------------------
def test_an_indexed_pdf_is_searched_as_chunks_and_survives_an_outage(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = pdf_of("The hornwort result.")
    r = submit_pdf(lib, "arxiv:2402.10002v1", data=data, project="survey")
    Worker(lib, types=["survey_import"]).run_once([r["job_id"]])
    result = lib.registry.get_job(r["job_id"])["result"]
    Worker(lib, types=["native_extract"]).run_once([result["native_job_id"]])
    assert rows(lib) == 1
    Worker(lib, types=["index"]).run_until([result["index_job_id"]], 10, poll_s=0.01)
    assert rows(lib) == 0 and rows(lib, "chunk") == 3  # the chunks supersede the native text
    doc = doc_of(lib, result["version_id"])
    c0, c1, c2 = fake_rf.docs[doc]["chunks"]
    fake_rf.retrieve_results = [c1, c0, c2]
    env = retrieval.search_local(lib, "chunk 1")
    top = env["results"][0]
    assert top["chunk_id"] == f"{doc}-c1" and set(top["legs"]) == {"dense", "lexical"}
    assert fake_rf.last_retrieve[1]["keywords_similarity_weight"] == 0.0
    offline(fake_rf, monkeypatch)
    env = retrieval.search_local(lib, "chunk 1", filters={"project": "survey"})
    assert env["legs"]["dense"]["status"] == "error" and "absence" in env["note"]
    assert env["results"][0]["chunk_id"] == f"{doc}-c1"


def test_chunks_carry_their_heading_and_an_excerpt_around_the_match(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    result = indexed(lib, pdf_of("Text."), "arxiv:2402.10003v1")
    doc = doc_of(lib, result["version_id"])
    filler = "nothing to see here. " * 60
    texts = [
        "1 Introduction\n" + filler,
        filler + "\n2 Method\n" + filler,
        filler + "the bladderwort bound",
    ]
    for chunk, text in zip(fake_rf.docs[doc]["chunks"], texts, strict=True):
        chunk["content"] = text
    search_index.sync(lib, rebuild=True)
    fake_rf.retrieve_results = []
    [hit] = retrieval.search_local(lib, "bladderwort")["results"]
    assert hit["section"] == "2 Method" and "bladderwort bound" in hit["text"]
    assert hit["text"].startswith("… ") and len(hit["text"]) <= search_index.WINDOW + 4


def test_a_document_no_longer_indexed_is_never_served_and_is_dropped(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    result = indexed(lib, pdf_of("Text."), "arxiv:2402.10004v1")
    assert retrieval.search_local(lib, "chunk")["results"]
    with lib.registry.write() as c:
        c.execute("UPDATE index_documents SET state='parsing'")
    assert retrieval.search_local(lib, "chunk")["results"] == []
    assert search_index.sync(lib)["documents"]["removed"] == 1 and rows(lib, "chunk") == 0
    assert result["paper_id"]


def while_ragflow_answers(
    fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch, act: Callable[[], Any], *, outage: bool
) -> None:
    """``act`` after the local index was searched for the first time, before RAGFlow answers."""
    local, ranked = search_index.lexical, threading.Event()

    def ranking(*a: Any, **k: Any) -> Any:
        try:
            return local(*a, **k)
        finally:
            ranked.set()

    def retrieve(*a: Any, **k: Any) -> dict[str, Any]:
        assert ranked.wait(10)
        act()
        if outage:
            raise RagflowError("offline", retryable=True)
        return {"chunks": []}

    monkeypatch.setattr(search_index, "lexical", ranking)
    monkeypatch.setattr(fake_rf, "retrieve", retrieve)


def unlink_index(lib: Library) -> None:
    for tail in ("", "-wal", "-shm"):
        Path(f"{search_index.path(lib)}{tail}").unlink(missing_ok=True)


@pytest.mark.parametrize("outage", [False, True])
@pytest.mark.parametrize("how", ["synced", "deleted", "replaced"])
def test_text_removed_while_ragflow_answers_is_not_served(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch, how: str, outage: bool
) -> None:
    result = indexed(lib, pdf_of("Text."), "arxiv:2402.10005v1")

    def remove() -> None:
        [row] = lib.registry.index_documents_for_version(result["version_id"])
        lib.registry.drop_index_documents([row["id"]])
        if how != "synced":
            unlink_index(lib)
        if how != "deleted":
            search_index.sync(lib, vectors=False)

    while_ragflow_answers(fake_rf, monkeypatch, remove, outage=outage)
    if outage:  # nothing local is left to serve instead
        with pytest.raises(LibraryError) as e:
            retrieval.search_local(lib, "chunk")
        assert e.value.code == "ragflow_unavailable"
    else:
        assert retrieval.search_local(lib, "chunk")["results"] == []


def test_an_index_rebuilt_while_ragflow_answers_is_searched(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    indexed(lib, pdf_of("Text."), "arxiv:2402.10006v1")
    unlink_index(lib)
    while_ragflow_answers(
        fake_rf, monkeypatch, lambda: search_index.sync(lib, vectors=False), outage=True
    )
    env = retrieval.search_local(lib, "chunk")
    assert env["results"] and env["legs"]["lexical"]["status"] == "ok"


def test_backfill_never_caches_chunks_of_a_dataset_that_is_not_ours(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    indexed(lib, pdf_of("Text."), "arxiv:2402.10013v1")
    [dataset] = fake_rf.datasets.values()
    dataset["description"] = dataset_marker("f" * 32)  # another library's now
    again = Library(lib.cfg, ragflow=fake_rf)  # type: ignore[arg-type] -- nothing verified yet
    fake_rf.list_calls = 0
    report = search_index.sync(again, rebuild=True)
    assert report["documents"]["error"] == "dataset_not_ours" and search_index.failed(report)
    assert fake_rf.list_calls == 0 and rows(lib, "chunk") == 0


def test_a_dataset_ragflow_no_longer_has_does_not_block_the_others(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    indexed(lib, pdf_of("Old."), "arxiv:2402.10016v1")
    [old] = fake_rf.datasets
    lib.cfg.ragflow.primary_dataset = "papers-new"
    indexed(lib, pdf_of("New."), "arxiv:2402.10017v1")
    del fake_rf.datasets[old]
    again = Library(lib.cfg, ragflow=fake_rf)  # type: ignore[arg-type] -- nothing verified yet
    search_index.path(lib).unlink()
    report = search_index.sync(again, limit=1)["documents"]
    assert (report["updated"], report["failed"], report["error"]) == (1, 1, "dataset_unavailable")
    assert rows(lib, "chunk") == 3


def test_versions_sharing_bytes_are_searchable_each_in_its_own_way(lib: Library) -> None:
    data = pdf_of("The duckweed line.")
    r = submit_pdf(lib, "arxiv:2402.10014v1", data=data, project="a")
    Worker(lib, types=["survey_import"]).run_once([r["job_id"]])
    plain = lib.registry.get_job(r["job_id"])["result"]
    Worker(lib, types=["native_extract"]).run_once([plain["native_job_id"]])
    parsed = indexed(lib, data, "arxiv:2402.10015v1")  # project "survey"
    search_index.sync(lib)
    [hit] = native_hits(retrieval.search_local(lib, "duckweed", filters={"project": "a"}))
    assert hit["version_id"] == plain["version_id"]
    assert not native_hits(retrieval.search_local(lib, "duckweed", filters={"project": "survey"}))
    digest = version(lib, plain["version_id"])["digest"]
    versions = [(plain["version_id"], digest), (parsed["version_id"], digest)]
    states = search_index.entry_states(lib, versions)
    assert [states[v]["passages"] for v, _ in versions] == [1, 3]  # native text; its own chunks


def test_shared_bytes_are_not_found_by_another_papers_title(lib: Library) -> None:
    data = pdf_of("The shared body line.")
    for ident, title, project in (
        ("arxiv:2402.10021v1", "Lilypad algorithm", "a"),
        ("arxiv:2402.10022v1", "Pondweed algorithm", "b"),
    ):
        r = submit_pdf(lib, ident, data=data, project=project)
        Worker(lib, types=["survey_import"]).run_once([r["job_id"]])
        result = lib.registry.get_job(r["job_id"])["result"]
        with lib.registry.write() as c:
            c.execute("UPDATE papers SET title=? WHERE paper_id=?", (title, result["paper_id"]))
        Worker(lib, types=["native_extract"]).run_once([result["native_job_id"]])
    search_index.sync(lib)
    for word in ("lilypad", "pondweed"):
        assert not native_hits(retrieval.search_local(lib, word, local_only=True))
    assert len(native_hits(retrieval.search_local(lib, "shared body", local_only=True))) == 2


def test_a_document_that_cannot_be_listed_does_not_starve_the_others(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    first = indexed(lib, pdf_of("One."), "arxiv:2402.10011v1")
    indexed(lib, pdf_of("Two."), "arxiv:2402.10012v1")
    search_index.path(lib).unlink()
    broken = doc_of(lib, first["version_id"])
    fake_rf.docs[broken]["chunks"] = []  # fewer than the registry counted: never complete
    report = search_index.sync(lib, limit=1)["documents"]
    assert (report["updated"], report["failed"], report["pending"]) == (0, 1, 2)  # one attempt
    report = search_index.sync(lib, limit=1)["documents"]
    assert (report["updated"], report["failed"]) == (1, 0) and rows(lib, "chunk") == 3


# -- native text ------------------------------------------------------------------------------
def test_a_new_pdf_is_found_from_native_text_without_any_remote_call(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = pdf_of("Front matter of the paper.", "The quillwort marker appears on page two.")
    r = ingest(lib, data, "arxiv:2402.10001v1")  # import + native extraction; no index job runs
    calls = no_remote(monkeypatch)
    env = retrieval.search_local(lib, "quillwort", local_only=True)
    [hit] = env["results"]
    assert (hit["version_id"], hit["page"], hit["text_source"]) == (r["version_id"], 2, "native")
    assert hit["locator"] == "p. 2" and "quillwort" in hit["text"]
    assert hit["media_type"] == "application/pdf" and hit["model"] is None
    assert env["legs"]["dense"] == {"status": "skipped", "reason": "local_only"}
    assert env["legs"]["lexical"]["status"] == "ok" and calls == []
    out = retrieval.read_paper(  # the hit reopens at its page and offset
        lib,
        r["paper_id"],
        version_id=r["version_id"],
        source="native",
        page=2,
        offset=hit["offset"],
        record=False,
    )
    assert out["text"].startswith(hit["text"][:20])


def test_two_papers_sharing_bytes_are_both_found_and_filters_apply(lib: Library) -> None:
    data = pdf_of("A shared spleenwort sentence.")
    a = ingest(lib, data, "arxiv:2402.10003v1")
    b = ingest(lib, data, "arxiv:2402.10004v1", extract=False)
    assert a["paper_id"] != b["paper_id"]
    env = retrieval.search_local(lib, "spleenwort", local_only=True)
    assert {h["version_id"] for h in env["results"]} == {a["version_id"], b["version_id"]}
    assert len({h["legs"]["lexical"]["rank"] for h in env["results"]}) == 1  # one shared rank
    only = retrieval.search_local(
        lib, "spleenwort", local_only=True, filters={"paper_ids": [b["paper_id"]]}
    )
    assert [h["version_id"] for h in only["results"]] == [b["version_id"]]
    with lib.registry.write() as c:
        c.execute(
            "UPDATE versions SET integrity='byte_conflict' WHERE version_id=?", (b["version_id"],)
        )
    env = retrieval.search_local(lib, "spleenwort", local_only=True)
    assert [h["version_id"] for h in env["results"]] == [a["version_id"]]


def test_cjk_queries_match_and_unbroken_runs_are_cut_without_losing_a_bigram(
    lib: Library,
) -> None:
    run = "".join(chr(0x4E00 + (i * 7) % 2000) for i in range(825))
    cuts = list(search_index.windows(run))
    assert cuts[0][0] == 0 and cuts[-1][1] == len(run)
    assert all(b - a <= search_index.WINDOW for a, b in cuts)
    assert all(nxt[0] == prev[1] - 1 for prev, nxt in zip(cuts, cuts[1:], strict=False))
    covered = {run[i : i + 2] for a, b in cuts for i in range(a, b - 1)}
    assert covered == {run[i : i + 2] for i in range(len(run) - 1)}
    words = " ".join(["word"] * 400)
    cuts = list(search_index.windows(words))
    assert all(words[b] == " " for _, b in cuts[:-1]) and cuts[-1][1] == len(words)
    pid = add_paper(lib, 1, "矩阵优化器", "本文提出一种新的矩阵优化器，并验证其收敛性。")
    search_index.sync(lib, vectors=False)
    for query, hit in (("矩阵优化器", True), ("收敛性", True), ("图像分割", False)):
        env = retrieval.search_local(lib, query, level="paper", local_only=True)
        assert [r["paper_id"] for r in env["results"]] == ([pid] if hit else []), query


# -- consistency ------------------------------------------------------------------------------
def test_revocation_and_replacement_never_serve_old_rows(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, pdf_of("The adderstongue line."), "arxiv:2402.10007v1")
    v = version(lib, r["version_id"])
    old = native_hits(retrieval.search_local(lib, "adderstongue", local_only=True))[0]
    out = native_text.revoke(lib, v["digest"])
    assert out["search_rows_removed"] and rows(lib) == 0
    assert retrieval.search_local(lib, "adderstongue", local_only=True)["results"] == []
    # a cleanup that did not run: the rows stay, but are never served
    monkeypatch.setattr(native_text, "utcnow", lambda: "2026-12-14T00:00:00Z")
    native_text.extract(lib, v)
    assert search_index.add_native(lib, v["digest"]) == "indexed"
    monkeypatch.setattr(search_index, "forget_native", lambda *a, **k: False)
    native_text.revoke(lib, v["digest"])
    native_text.extract(lib, v)  # same second, same build: only the publication differs
    env = retrieval.search_local(lib, "adderstongue", local_only=True)
    assert env["results"] == [] and env["legs"]["lexical"]["stale"] == 1
    search_index.add_native(lib, v["digest"])
    [hit] = retrieval.search_local(lib, "adderstongue", local_only=True)["results"]
    assert hit["publication"] != old["publication"]
    assert hit["publication"] == native_text.publication(native_text.winner(lib, v["digest"]))


def damage(win: native_text.NativeText, page: int) -> tuple[Path, bytes]:
    """Change one page file without changing its size: only its hash check notices."""
    where = win.root / win.manifest["pages"][page - 1]["file"]
    good = where.read_bytes()
    where.chmod(0o600)
    where.write_bytes(bytes(b ^ 1 for b in good))
    return where, good


def test_a_failed_page_takes_no_place_from_a_readable_one(lib: Library) -> None:
    long = " ".join(["frogbit"] * 400)  # more matching windows than a paper shows
    r = ingest(lib, pdf_of(long, "One frogbit among other words here."), "arxiv:2402.10023v1")
    win = native_text.winner(lib, version(lib, r["version_id"])["digest"])
    assert win is not None
    damage(win, 1)  # after the index was built
    env = retrieval.search_local(lib, "frogbit", local_only=True)
    assert [h["page"] for h in native_hits(env)] == [2] and env["legs"]["lexical"]["stale"] >= 1
    [paper] = retrieval.search_local(lib, "frogbit", level="paper", local_only=True)["results"]
    assert [m["page"] for m in paper["matches"]] == [2]


def test_an_unreadable_corpus_does_not_hide_an_outage(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, pdf_of("The arrowhead line."), "arxiv:2402.10024v1")
    indexed(lib, pdf_of("Other text."), "arxiv:2402.10025v1")
    unlist(lib, fake_rf)
    offline(fake_rf, monkeypatch)
    assert retrieval.search_local(lib, "nothingmatches")["results"] == []  # readable: degrade
    win = native_text.winner(lib, version(lib, r["version_id"])["digest"])
    assert win is not None
    damage(win, 1)
    for query in ("arrowhead", "nothingmatches"):
        with pytest.raises(LibraryError) as e:
            retrieval.search_local(lib, query)
        assert e.value.code == "ragflow_unavailable"


def test_a_partial_entry_follows_which_pages_survive(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, pdf_of("Page one naiad.", "Page two sedge."), "arxiv:2402.10026v1")
    win = native_text.winner(lib, version(lib, r["version_id"])["digest"])
    assert win is not None
    second, good = damage(win, 2)
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    res = runner.invoke(cli.app, ["search-index", "sync", "--rebuild", "--json"])
    assert res.exit_code == 1 and json.loads(res.output)["native"]["partial"] == 1, res.output
    second.write_bytes(good)
    damage(win, 1)  # as many windows survive, on the other page
    assert search_index.sync(lib)["native"]["updated"] == 1
    assert native_hits(retrieval.search_local(lib, "sedge", local_only=True))
    assert search_index.sync(lib)["native"]["updated"] == 0


def test_a_native_entry_that_cannot_be_indexed_fails_the_command(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest(lib, pdf_of("The bulrush line."), "arxiv:2402.10027v1")
    monkeypatch.setattr(cli, "_lib", lambda: lib)

    def locked(*a: Any, **k: Any) -> Any:
        raise sqlite3.OperationalError("database is locked")

    with monkeypatch.context() as m:
        m.setattr(search_index, "index_native", locked)
        res = runner.invoke(cli.app, ["search-index", "sync", "--rebuild", "--json"])
        assert res.exit_code == 1 and json.loads(res.output)["native"]["failed"] == 1, res.output
    res = runner.invoke(cli.app, ["search-index", "sync", "--json"])
    assert res.exit_code == 0, res.output


def test_a_withdrawal_during_the_query_is_not_served(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest(lib, pdf_of("The rockcap line."), "arxiv:2402.10018v1")
    monkeypatch.setattr(search_index, "publication_of", lambda lib_, d: "gone")
    env = retrieval.search_local(lib, "rockcap", local_only=True)
    assert env["results"] == [] and env["legs"]["lexical"]["stale"] == 1
    env = retrieval.search_local(lib, "rockcap", level="paper", local_only=True)
    assert env["results"] == [] and env["legs"]["lexical"]["pdfs_without_text"] == 1


def test_withdrawn_rows_left_behind_do_not_hide_an_outage(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest(lib, pdf_of("The bogmoss line."), "arxiv:2402.10019v1")
    indexed(lib, pdf_of("Other text."), "arxiv:2402.10020v1")
    unlist(lib, fake_rf)  # no chunk units; the native rows of the first PDF remain
    offline(fake_rf, monkeypatch)
    assert retrieval.search_local(lib, "bogmoss")["results"]
    monkeypatch.setattr(search_index, "publication_of", lambda lib_, d: "gone")
    with pytest.raises(LibraryError) as e:
        retrieval.search_local(lib, "bogmoss")
    assert e.value.code == "ragflow_unavailable"


def test_a_cleanup_never_removes_a_later_publication(lib: Library) -> None:
    r = ingest(lib, pdf_of("The clubmoss line."), "arxiv:2402.10008v1")
    digest = version(lib, r["version_id"])["digest"]
    assert not search_index.forget_native(lib, digest, ["0" * 32])  # an older publication
    assert rows(lib) == 1


def test_a_writer_whose_entry_changes_meanwhile_indexes_the_new_one(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, pdf_of("The quillwort line."), "arxiv:2402.10009v1")
    digest = version(lib, r["version_id"])["digest"]
    pub = native_text.publication(native_text.winner(lib, digest))
    assert search_index.forget_native(lib, digest, [pub]) and rows(lib) == 0
    real = search_index.publication_of
    seen: list[int] = []

    def changing(lib_: Library, d: str) -> str | None:
        seen.append(1)
        return "changed" if len(seen) == 1 else real(lib_, d)

    monkeypatch.setattr(search_index, "publication_of", changing)
    assert search_index.index_native(lib, digest, "t") == "indexed"
    assert len(seen) == 2 and rows(lib) == 1  # rolled back once, then committed


def test_a_sync_reports_what_another_one_removed_meanwhile(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest(lib, pdf_of("The quillwort line."), "arxiv:2402.10011v1")
    real, reset = search_index.publication_of, []

    def slow(lib_: Library, digest: str) -> str | None:
        if not reset:
            reset.append(digest)
            search_index.sync(lib, rebuild=True, limit=0)
        return real(lib_, digest)

    monkeypatch.setattr(search_index, "publication_of", slow)
    assert search_index.sync(lib)["native"]["pending"] == 1 and rows(lib) == 0
    assert search_index.sync(lib)["native"]["updated"] == 1 and rows(lib) == 1


def test_a_partial_entry_is_repaired_by_ordinary_sync(lib: Library) -> None:
    r = ingest(lib, pdf_of("Page one horsetail.", "Page two horsetail."), "arxiv:2402.10010v1")
    digest = version(lib, r["version_id"])["digest"]
    win = native_text.winner(lib, digest)
    assert win is not None
    page = win.root / win.manifest["pages"][1]["file"]
    good = page.read_bytes()
    page.chmod(0o600)
    page.write_bytes(bytes(b ^ 1 for b in good))  # same size, wrong hash
    assert search_index.forget_native(lib, digest, [native_text.publication(win)])  # index anew
    assert search_index.add_native(lib, digest) == "indexed"
    assert state_of(lib, r, digest) == "partial"
    assert search_index.index_native(lib, digest, "t") == "indexed"  # another title: rewritten
    assert search_index.index_native(lib, digest, "t") == "current"  # the same page still fails
    page.write_bytes(good)  # restored exactly: the publication did not change
    assert search_index.sync(lib)["native"]["updated"] == 1
    assert state_of(lib, r, digest) == "complete"
    env = retrieval.search_local(lib, "horsetail", local_only=True)
    assert sorted(h["page"] for h in env["results"]) == [1, 2]


def test_a_hit_page_that_fails_its_check_drops_its_hits(lib: Library) -> None:
    r = ingest(lib, pdf_of("Page one firmoss.", "Page two firmoss."), "arxiv:2402.10011v1")
    digest = version(lib, r["version_id"])["digest"]
    win = native_text.winner(lib, digest)
    assert win is not None
    page = win.root / win.manifest["pages"][0]["file"]
    page.chmod(0o600)
    page.write_bytes(bytes(b ^ 1 for b in page.read_bytes()))
    env = retrieval.search_local(lib, "firmoss", local_only=True)
    assert [h["page"] for h in env["results"]] == [2]
    assert env["legs"]["lexical"]["stale"] == 1


def test_a_side_index_failure_never_fails_the_extraction_job(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*a: Any, **k: Any) -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(search_index, "index_native", broken)
    r = submit_pdf(lib, "arxiv:2402.10012v1", data=pdf_of("Ground pine."))
    Worker(lib, types=["survey_import"]).run_once([r["job_id"]])
    jid = lib.registry.get_job(r["job_id"])["result"]["native_job_id"]
    Worker(lib, types=["native_extract"]).run_once([jid])
    job = lib.registry.get_job(jid)
    assert job["state"] == "succeeded"
    assert job["result"]["search_index"] == "error" and "rechecked" in job["result"]


def test_without_fts5_or_with_another_schema_the_leg_is_unavailable(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest(lib, pdf_of("The bracken line."), "arxiv:2402.10013v1")
    with sqlite3.connect(search_index.path(lib)) as c:
        c.execute("UPDATE meta SET value='older' WHERE key='segmenter'")
    env = retrieval.search_local(lib, "bracken", local_only=True)
    assert env["legs"]["lexical"] == {"status": "unavailable", "reason": "search_index_schema"}
    assert rows(lib) == 1  # a reader never resets the tables
    search_index.path(lib).unlink()
    create = [s.replace("fts5(title", "fts5_missing(title") for s in search_index._CREATE]
    monkeypatch.setattr(search_index, "_CREATE", tuple(create))
    assert search_index.sync(lib) == {"status": "unavailable", "reason": "no_fts5"}
    env = retrieval.search_local(lib, "bracken", local_only=True)
    assert env["legs"]["lexical"]["status"] == "unavailable" and env["results"] == []


# -- degradation ------------------------------------------------------------------------------
def test_an_outage_is_not_hidden_by_a_corpus_outside_the_scope(
    lib: Library, fake_rf: FakeRagflow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_snapshot(lib, tmp_path / "inbox", "a snapshot about moonwort", "r1")
    pdf = indexed(lib, pdf_of("Indexed moonwort text."), "arxiv:2402.10014v1")
    unlist(lib, fake_rf)
    offline(fake_rf, monkeypatch)
    with pytest.raises(LibraryError) as e:
        retrieval.search_local(lib, "moonwort", filters={"paper_ids": [pdf["paper_id"]]})
    assert e.value.code == "ragflow_unavailable"


def test_a_scan_without_searchable_passages_is_no_local_corpus(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = indexed(lib, F.image_only_pdf(), "arxiv:2402.10015v1")
    Worker(lib, types=["native_extract"]).run_once([r["native_job_id"]])
    unlist(lib, fake_rf)
    offline(fake_rf, monkeypatch)
    with pytest.raises(LibraryError):
        retrieval.search_local(lib, "anything")


def test_a_wrong_marker_after_marking_is_an_ownership_error(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    row = lib.ensure_dataset("papers-old")
    fake_rf.datasets[row["ragflow_id"]]["description"] = ""  # unmarked, as before 0008
    real = fake_rf.update_dataset

    def foreign(dataset_id: str, **kw: Any) -> Any:
        out = real(dataset_id, **kw)
        fake_rf.datasets[dataset_id]["description"] = "library:" + "f" * 32
        return out

    fake_rf.update_dataset = foreign  # type: ignore[method-assign]
    again = Library(lib.cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    with pytest.raises(LibraryError) as e:
        again.ensure_dataset("papers-old")
    assert e.value.code == "dataset_ownership_unverified"
    assert e.value.code not in retrieval.DEGRADABLE


def test_a_damaged_index_file_is_unavailable_everywhere(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = pdf_of("The seawort marker line.")
    r = submit_pdf(lib, "arxiv:2402.10070v1", data=data, project="survey")
    Worker(lib, types=["survey_import"]).run_once([r["job_id"]])
    jid = lib.registry.get_job(r["job_id"])["result"]["native_job_id"]
    Worker(lib, types=["native_extract"]).run_once([jid])
    sid = f"test-2402.10070-v1-{hashlib.blake2b(data, digest_size=16).hexdigest()}"
    snap = progress.get_progress(lib, "survey", submission_ids=[sid])
    assert snap["items"][0]["native"]["search"] == "complete"
    search_index.path(lib).write_bytes(b"not a database at all" * 100)
    snap = progress.get_progress(lib, "survey", submission_ids=[sid])
    assert snap["items"][0]["native"]["search"] == "unavailable"
    env = retrieval.search_local(lib, "seawort", local_only=True)
    assert env["legs"]["lexical"]["status"] == "unavailable"
    assert search_index.sync(lib)["status"] == "damaged"


def test_a_missing_table_is_unavailable_to_readers_and_rebuilt_by_sync(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, pdf_of("The fanwort marker line."), "arxiv:2402.10090v1")
    digest = version(lib, r["version_id"])["digest"]
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    with contextlib.closing(sqlite3.connect(search_index.path(lib))) as c:
        c.execute("DROP TABLE units_fts")
        c.commit()
    assert state_of(lib, r, digest) == "unavailable"
    res = runner.invoke(cli.app, ["search-index", "sync", "--json"])
    assert res.exit_code == 0 and json.loads(res.output)["native"]["updated"] == 1, res.output
    [hit] = native_hits(retrieval.search_local(lib, "fanwort", local_only=True))
    assert hit["version_id"] == r["version_id"]
    search_index.path(lib).write_bytes(b"not a database at all" * 100)
    res = runner.invoke(cli.app, ["search-index", "sync", "--json"])
    assert res.exit_code == 1 and json.loads(res.output)["status"] == "damaged", res.output


def test_an_orphan_source_is_removed_and_comes_back(lib: Library) -> None:
    r = ingest(lib, pdf_of("The waterwort line."), "arxiv:2402.10050v1")
    digest = version(lib, r["version_id"])["digest"]

    def media(kind: str) -> None:
        with lib.registry.write() as c:
            c.execute(
                "UPDATE versions SET media_type=? WHERE version_id=?", (kind, r["version_id"])
            )

    media("text/plain")  # the bytes leave the archived PDFs: their rows are orphans
    assert search_index.sync(lib)["native"]["removed"] == 1
    media("application/pdf")
    assert search_index.sync(lib)["native"]["updated"] == 1
    assert state_of(lib, r, digest) == "complete"


# -- worker and surfaces ----------------------------------------------------------------------
def test_an_idle_worker_indexes_and_the_local_lane_never_embeds(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    add_paper(lib, 1, "Duckweed", "pond duckweed")
    calls = no_remote(monkeypatch)
    assert Worker(lib, types=["native_extract"]).sync_index() is False and calls == []
    assert rows(lib, "paper") == 1
    monkeypatch.undo()


def test_progress_reports_whether_the_version_is_searchable(lib: Library) -> None:
    data = pdf_of("The polypody line.")
    r = submit_pdf(lib, "arxiv:2402.10016v1", data=data)
    Worker(lib, types=["survey_import"]).run_once([r["job_id"]])
    sid = f"test-2402.10016-v1-{hashlib.blake2b(data, digest_size=16).hexdigest()}"
    snap = progress.get_progress(lib, "fixture", submission_ids=[sid])
    assert snap["items"][0]["native"]["search"] in ("missing", "unavailable")
    jid = lib.registry.get_job(r["job_id"])["result"]["native_job_id"]
    Worker(lib, types=["native_extract"]).run_once([jid])
    snap = progress.get_progress(lib, "fixture", submission_ids=[sid])
    native = snap["items"][0]["native"]
    assert native["search"] == "complete" and native["passages"] == 1


def test_progress_never_holds_the_registry_while_the_index_is_locked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_native_research_library import registry as registry_mod
    from agent_native_research_library.config import Config

    cfg = Config.model_validate(
        {
            "library": {
                "home": str(tmp_path / "home"),
                "import_dirs": [str(tmp_path / "inbox")],
                "journal_mode": "delete",  # readers block commits, as on a network filesystem
            }
        }
    )
    lib = Library(cfg)
    sids = []
    for i in range(3):
        data = pdf_of(f"The lockwort{i} line.")
        r = submit_pdf(lib, f"arxiv:2402.1008{i}v1", data=data)
        Worker(lib, types=["survey_import"]).run_once([r["job_id"]])
        jid = lib.registry.get_job(r["job_id"])["result"]["native_job_id"]
        Worker(lib, types=["native_extract"]).run_once([jid])
        sids.append(f"test-2402.1008{i}-v1-{hashlib.blake2b(data, digest_size=16).hexdigest()}")
    monkeypatch.setattr(search_index, "BUSY_TIMEOUT_MS", 300)
    monkeypatch.setattr(registry_mod, "BUSY_TIMEOUT_MS", 300)
    real = search_index._reader
    commits: list[str] = []

    def reader_after_a_registry_commit(lib_: Library) -> Any:
        with lib.registry.write() as c:  # an unrelated registry writer, while progress waits
            c.execute("UPDATE jobs SET state=state WHERE rowid=(SELECT MIN(rowid) FROM jobs)")
        commits.append("ok")
        return real(lib_)

    monkeypatch.setattr(search_index, "_reader", reader_after_a_registry_commit)
    side = sqlite3.connect(search_index.path(lib), isolation_level=None)
    side.execute("BEGIN EXCLUSIVE")  # a writer holding its lock (e.g. a cache spill)
    try:
        t0 = time.monotonic()
        snap = progress.get_progress(lib, "fixture", submission_ids=sids)
        elapsed = time.monotonic() - t0
    finally:
        side.execute("ROLLBACK")
        side.close()
    assert commits == ["ok"]  # one index read for the page, and the registry was free
    assert [i["native"]["search"] for i in snap["items"]] == ["unavailable"] * 3
    assert [i["native"]["state"] for i in snap["items"]] == ["ready"] * 3
    assert elapsed < 2.0  # one bounded wait, not one per item


def test_mcp_and_cli_offer_local_only_and_similar(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest(lib, pdf_of("The wall rue line."), "arxiv:2402.10017v1")
    a = add_paper(lib, 1, "Wall rue", "a fern on walls")
    add_paper(lib, 2, "Wall rue again", "a fern on old walls")
    search_index.sync(lib)
    monkeypatch.setattr(mcp_server, "lib", lambda: lib)

    async def go() -> Any:
        async with Client(mcp_server.mcp) as c:
            found = await c.call_tool("search_local", {"query": "wall rue", "local_only": True})
            near = await c.call_tool("find_similar_papers", {"paper_id": a, "top_k": 1})
            return found.data, near.data

    found, near = asyncio.run(go())
    assert found["results"][0]["text_source"] == "native" and len(near["results"]) == 1
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    res = runner.invoke(cli.app, ["similar", a, "--json"])
    assert res.exit_code == 0 and json.loads(res.output)["results"], res.output
    res = runner.invoke(cli.app, ["search-index", "status", "--json"])
    assert json.loads(res.output)["papers"] == 3, res.output
    calls = no_remote(monkeypatch)
    res = runner.invoke(cli.app, ["search", "wall rue", "--local-only", "--json"])
    assert res.exit_code == 0 and calls == [], res.output
    assert json.loads(res.output)["local"]["results"][0]["text_source"] == "native"


def test_terms_split_cjk_into_bigrams() -> None:
    assert list(_terms("矩阵优化 Muon_v2")) == ["矩阵", "阵优", "优化", "muon_v2"]


def test_function_words_do_not_drive_the_lexical_ranking() -> None:
    assert search_index.terms_of("How is the warm restart defined?") == [
        "warm",
        "restart",
        "defined",
    ]
    assert search_index.terms_of("to be or not to be") == ["not"]
    assert search_index.terms_of("the of") == ["the", "of"]  # nothing else to match on


def test_the_held_out_queries_target_no_paper_of_the_tuning_set() -> None:
    fixtures = Path(__file__).parents[1] / "fixtures"
    targets = [
        {
            p
            for q in json.loads((fixtures / name).read_text())["queries"]
            for p in q["expect_papers"]
        }
        for name in ("scale_queries.json", "heldout_queries.json")
    ]
    assert not targets[0] & targets[1]


def test_the_worker_updates_the_index_after_finished_jobs_only(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Polling a parser re-reads no manifest of the library."""
    passes: list[int] = []
    polls = iter(range(3))

    def poll(lib_: Library, job: dict[str, Any]) -> dict[str, Any]:
        if next(polls) < 2:
            raise Reschedule(1, "still parsing")
        return {}

    def idle(seconds: float) -> None:
        if lib.registry.get_job(job)["state"] == "succeeded" and len(passes) > 1:
            raise KeyboardInterrupt

    job = lib.registry.enqueue_job("index", "index:x", {})[0]["job_id"]
    worker = Worker(lib, handlers={"index": poll})
    monkeypatch.setattr(worker, "sync_index", lambda: passes.append(1) and False)
    monkeypatch.setattr("agent_native_research_library.worker.time.sleep", idle)
    worker.run_forever()
    assert len(passes) == 2  # one when it started, one after the job was done
