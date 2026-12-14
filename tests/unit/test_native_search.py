"""Native passage search (plan item 1): a newly archived PDF is searchable from its native text
without RAGFlow; rows describe one publication and are never served stale; the leg keeps a pool
counted the way the envelope selects; RAGFlow failures degrade only with a local corpus in
scope."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from typer.testing import CliRunner

from agent_native_research_library import (
    cli,
    mcp_server,
    native_search,
    native_text,
    progress,
    retrieval,
)
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.worker import Worker
from tests import native_fixtures as F
from tests.conftest import FakeRagflow, submit_pdf
from tests.unit.test_native_extraction import ingest, version
from tests.unit.test_text_snapshots import import_snapshot

runner = CliRunner()


FILLER = "This sentence pads the page beyond the sparse-page threshold of the extractor."


def pdf_of(*pages: str) -> bytes:
    """One page per string, each padded so that it is not a sparse (gap) page."""
    return F.lines_pdf([[line, FILLER] for line in pages])


def no_remote(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    def refuse(*a: Any, **k: Any) -> Any:
        calls.append("remote")
        raise AssertionError("a local-only search contacted a remote service")

    monkeypatch.setattr(Library, "ragflow", refuse)
    monkeypatch.setattr(Library, "embedding_health", refuse)
    monkeypatch.setattr(Library, "ensure_dataset", refuse)
    return calls


def native_hits(env: dict[str, Any]) -> list[dict[str, Any]]:
    return [r for r in env["results"] if r.get("text_source") == "native"]


def rows(lib: Library) -> int:
    with sqlite3.connect(native_search.path(lib)) as c:
        return c.execute("SELECT COUNT(*) FROM passages").fetchone()[0]


# -- lifecycle --------------------------------------------------------------------------------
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
    assert env["legs"]["pdf"] == {"status": "skipped", "reason": "local_only"}
    assert env["legs"]["native"]["status"] == "ok" and calls == []
    # the hit reopens at its page and offset
    out = retrieval.read_paper(
        lib,
        r["paper_id"],
        version_id=r["version_id"],
        source="native",
        page=2,
        offset=hit["offset"],
        record=False,
    )
    assert out["text"].startswith(hit["text"][:20])


def test_an_indexed_pdf_answers_from_both_corpora_and_survives_an_outage(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = pdf_of("Intro text.", "The hornwort result on page two.")
    r = submit_pdf(lib, "arxiv:2402.10002v1", data=data, project="survey")
    Worker(lib).run_until([r["job_id"]], 10, poll_s=0.01)
    result = lib.registry.get_job(r["job_id"])["result"]
    Worker(lib, types=["native_extract", "index"]).run_until(
        [result["native_job_id"], result["index_job_id"]], 10, poll_s=0.01
    )
    doc = next(iter(fake_rf.docs))
    fake_rf.retrieve_results = [
        {"id": "c1", "document_id": doc, "content": "hornwort", "positions": [[2, 0, 0, 0, 0]]}
    ]
    env = retrieval.search_local(lib, "hornwort")
    assert {retrieval._corpus(h) for h in env["results"]} == {"pdf", "native"}
    assert all(h["paper_id"] == result["paper_id"] for h in env["results"])

    def half(question: str, ids: list[str], **kw: Any) -> dict[str, Any]:
        if kw.get("keywords_similarity_weight") == 1.0:
            raise RagflowError("lexical leg down", retryable=True)
        return {"chunks": []}

    monkeypatch.setattr(fake_rf, "retrieve", half)  # dense ok with zero hits, lexical failed
    env = retrieval.search_local(lib, "hornwort")
    assert env["legs"]["dense"]["status"] == "ok" and env["legs"]["lexical"]["status"] == "error"
    assert [h["text_source"] for h in env["results"]] == ["native"]

    def down(*a: Any, **k: Any) -> Any:
        raise RagflowError("offline", retryable=True)

    monkeypatch.setattr(fake_rf, "retrieve", down)
    env = retrieval.search_local(lib, "hornwort", filters={"project": "survey"})
    assert env["legs"]["pdf"]["status"] == "error" and "absence" in env["note"]
    assert [h["text_source"] for h in env["results"]] == ["native"]


def test_two_papers_sharing_bytes_are_both_found_and_filters_apply(lib: Library) -> None:
    data = pdf_of("A shared spleenwort sentence.")
    a = ingest(lib, data, "arxiv:2402.10003v1")
    b = ingest(lib, data, "arxiv:2402.10004v1", extract=False)
    assert a["paper_id"] != b["paper_id"]
    assert version(lib, a["version_id"])["digest"] == version(lib, b["version_id"])["digest"]
    env = retrieval.search_local(lib, "spleenwort", local_only=True)
    assert {h["version_id"] for h in env["results"]} == {a["version_id"], b["version_id"]}
    assert len({h["legs"]["native"]["rank"] for h in env["results"]}) == 1  # one shared rank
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


def test_the_pool_counts_papers_the_way_the_envelope_selects(lib: Library) -> None:
    heavy = ingest(lib, pdf_of(*["moonwort moonwort moonwort moonwort"] * 5), "arxiv:2402.10005v1")
    light = ingest(
        lib,
        pdf_of("A long page that mentions moonwort once among many other words."),
        "arxiv:2402.10006v1",
    )
    env = retrieval.search_local(lib, "moonwort", local_only=True, level="paper", top_k=2)
    assert [r["paper_id"] for r in env["results"]] == [heavy["paper_id"], light["paper_id"]]
    env = retrieval.search_local(lib, "moonwort", local_only=True, top_k=2, per_paper_cap=1)
    assert [r["paper_id"] for r in env["results"]] == [heavy["paper_id"], light["paper_id"]]


def test_cjk_queries_match_and_unbroken_runs_are_cut_without_losing_a_bigram() -> None:
    run = "".join(chr(0x4E00 + (i * 7) % 2000) for i in range(825))
    cuts = list(native_search.windows(run))
    assert cuts[0][0] == 0 and cuts[-1][1] == len(run)
    assert all(b - a <= native_search.WINDOW for a, b in cuts)
    assert all(nxt[0] == prev[1] - 1 for prev, nxt in zip(cuts, cuts[1:], strict=False))
    covered = {run[i : i + 2] for a, b in cuts for i in range(a, b - 1)}
    assert covered == {run[i : i + 2] for i in range(len(run) - 1)}
    words = " ".join(["word"] * 400)
    cuts = list(native_search.windows(words))
    assert all(words[b] == " " for _, b in cuts[:-1]) and cuts[-1][1] == len(words)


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
    native_search.index_digest(lib, v["digest"])
    monkeypatch.setattr(native_search, "forget", lambda *a, **k: False)
    native_text.revoke(lib, v["digest"])
    native_text.extract(lib, v)  # same second, same build: only the publication differs
    env = retrieval.search_local(lib, "adderstongue", local_only=True)
    assert env["results"] == [] and env["legs"]["native"]["stale"] == 1
    native_search.index_digest(lib, v["digest"])
    [hit] = retrieval.search_local(lib, "adderstongue", local_only=True)["results"]
    assert hit["publication"] != old["publication"]
    assert hit["publication"] == native_text.publication(native_text.winner(lib, v["digest"]))


def test_a_cleanup_never_removes_a_later_publication(lib: Library) -> None:
    r = ingest(lib, pdf_of("The clubmoss line."), "arxiv:2402.10008v1")
    digest = version(lib, r["version_id"])["digest"]
    assert not native_search.forget(lib, digest, ["0" * 32])  # a withdrawn, older publication
    assert rows(lib) == 1


def test_a_writer_whose_entry_changes_meanwhile_indexes_the_new_one(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, pdf_of("The quillwort line."), "arxiv:2402.10009v1")
    digest = version(lib, r["version_id"])["digest"]
    pub = native_text.publication(native_text.winner(lib, digest))
    assert native_search.forget(lib, digest, [pub]) and rows(lib) == 0
    real = native_search._publication_of
    seen: list[int] = []

    def changing(lib_: Library, d: str) -> str | None:
        seen.append(1)
        return "changed" if len(seen) == 1 else real(lib_, d)

    monkeypatch.setattr(native_search, "_publication_of", changing)
    out = native_search.index_digest(lib, digest)
    assert out["status"] == "indexed" and len(seen) == 2  # rolled back once, then committed
    assert rows(lib) == 1


def test_a_partial_entry_is_repaired_by_ordinary_reconciliation(lib: Library) -> None:
    r = ingest(lib, pdf_of("Page one horsetail.", "Page two horsetail."), "arxiv:2402.10010v1")
    digest = version(lib, r["version_id"])["digest"]
    win = native_text.winner(lib, digest)
    assert win is not None
    page = win.root / win.manifest["pages"][1]["file"]
    good = page.read_bytes()
    page.chmod(0o600)
    page.write_bytes(bytes(b ^ 1 for b in good))  # same size, wrong hash
    assert native_search.forget(lib, digest, [native_text.publication(win)])  # index anew
    assert native_search.index_digest(lib, digest)["skipped_pages"] == 1
    assert native_search.entry_state(lib, digest)["search"] == "partial"
    page.write_bytes(good)  # restored exactly: the publication did not change
    out = native_search.reconcile(lib)
    assert (
        out.get("indexed") == 1 and native_search.entry_state(lib, digest)["search"] == "complete"
    )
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
    assert env["legs"]["native"]["corrupt_pages"] == 1


def test_a_side_index_failure_never_fails_the_extraction_job(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*a: Any, **k: Any) -> Any:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(native_search, "index_digest", broken)
    r = submit_pdf(lib, "arxiv:2402.10012v1", data=pdf_of("Ground pine."))
    Worker(lib, types=["survey_import"]).run_once([r["job_id"]])
    jid = lib.registry.get_job(r["job_id"])["result"]["native_job_id"]
    Worker(lib, types=["native_extract"]).run_once([jid])
    job = lib.registry.get_job(jid)
    assert job["state"] == "succeeded"
    assert job["result"]["search_index"]["status"] == "error" and "rechecked" in job["result"]


def test_without_fts5_or_with_another_schema_the_leg_is_unavailable(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    ingest(lib, pdf_of("The bracken line."), "arxiv:2402.10013v1")
    with sqlite3.connect(native_search.path(lib)) as c:
        c.execute("UPDATE meta SET value='older' WHERE key='segmenter'")
        before = c.execute("SELECT COUNT(*) FROM passages").fetchone()[0]
    env = retrieval.search_local(lib, "bracken", local_only=True)
    assert env["legs"]["native"] == {"status": "unavailable", "reason": "search_index_schema"}
    assert rows(lib) == before  # a reader never resets the tables
    native_search.path(lib).unlink()
    create = list(native_search._CREATE)
    create[-1] = create[-1].replace("fts5(", "fts5_missing(")
    monkeypatch.setattr(native_search, "_CREATE", tuple(create))
    assert native_search.index_quietly(lib, "a" * 64)["status"] == "unavailable"
    env = retrieval.search_local(lib, "bracken", local_only=True)
    assert env["legs"]["native"]["status"] == "unavailable" and env["results"] == []


# -- degradation ------------------------------------------------------------------------------
def indexed_only(lib: Library, fake_rf: FakeRagflow, data: bytes, ident: str) -> dict[str, Any]:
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


def test_an_outage_is_not_hidden_by_a_corpus_outside_the_scope(
    lib: Library, fake_rf: FakeRagflow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_snapshot(lib, tmp_path / "inbox", "a snapshot about moonwort", "r1")
    pdf = indexed_only(lib, fake_rf, pdf_of("Indexed moonwort text."), "arxiv:2402.10014v1")
    offline(fake_rf, monkeypatch)
    with pytest.raises(LibraryError) as e:
        retrieval.search_local(lib, "moonwort", filters={"paper_ids": [pdf["paper_id"]]})
    assert e.value.code == "ragflow_unavailable"


def test_a_scan_without_searchable_passages_is_no_local_corpus(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = indexed_only(lib, fake_rf, F.image_only_pdf(), "arxiv:2402.10015v1")
    Worker(lib, types=["native_extract"]).run_once([r["native_job_id"]])
    digest = version(lib, r["version_id"])["digest"]
    assert native_search.entry_state(lib, digest)["search"] == "empty"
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


# -- surfaces ---------------------------------------------------------------------------------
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


def test_mcp_and_cli_offer_local_only(
    lib: Library, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ingest(lib, pdf_of("The wall rue line."), "arxiv:2402.10017v1")
    calls = no_remote(monkeypatch)
    monkeypatch.setattr(mcp_server, "lib", lambda: lib)

    async def go() -> Any:
        async with Client(mcp_server.mcp) as c:
            return (
                await c.call_tool("search_local", {"query": "wall rue", "local_only": True})
            ).data

    out = asyncio.run(go())
    assert out["results"][0]["text_source"] == "native"
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    res = runner.invoke(cli.app, ["search", "wall rue", "--local-only", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["local"]["results"][0]["text_source"] == "native"
    res = runner.invoke(cli.app, ["native", "search-repair", "--rebuild", "--json"])
    assert res.exit_code == 0 and json.loads(res.output)["indexed"] == 1
    assert calls == []


def test_a_withdrawal_seen_at_the_final_check_is_refilled(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    heavy = ingest(lib, pdf_of("rockcap rockcap rockcap rockcap"), "arxiv:2402.10018v1")
    light = ingest(
        lib, pdf_of("A page that mentions rockcap once among other words."), "arxiv:2402.10019v1"
    )
    gone = version(lib, heavy["version_id"])["digest"]
    real = native_search._publication_of
    monkeypatch.setattr(
        native_search, "_publication_of", lambda lib_, d: "gone" if d == gone else real(lib_, d)
    )
    env = retrieval.search_local(lib, "rockcap", local_only=True, top_k=1)
    assert [h["paper_id"] for h in env["results"]] == [light["paper_id"]]
    assert env["legs"]["native"]["stale"] == 1 and env["results"][0]["legs"]["native"]["rank"] == 1


# -- implementation review round 1 ------------------------------------------------------------
def test_a_refill_rechecks_a_digest_whose_pages_were_read_after_its_check(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = ingest(
        lib,
        pdf_of(
            "bladderwort bladderwort bladderwort bladderwort", "One bladderwort in a long line."
        ),
        "arxiv:2402.10031v1",
    )
    b = ingest(lib, pdf_of("bladderwort bladderwort twice here"), "arxiv:2402.10032v1")
    va, vb = version(lib, a["version_id"]), version(lib, b["version_id"])
    ranked = native_hits(retrieval.search_local(lib, "bladderwort", local_only=True, top_k=3))
    assert [(h["version_id"], h["page"]) for h in ranked] == [
        (va["version_id"], 1),
        (vb["version_id"], 1),
        (va["version_id"], 2),
    ]
    real = native_search._publication_of
    checks: list[str] = []

    def at_check(lib_: Library, d: str) -> str | None:
        checks.append(d)
        if d == vb["digest"] and checks.count(d) == 1:  # A passed; now A and B are withdrawn
            monkeypatch.setattr(native_search, "forget", lambda *x, **k: False)
            native_text.revoke(lib, va["digest"])
            native_text.revoke(lib, vb["digest"])
            native_text.extract(lib, va)  # same build: only the publication differs
        return real(lib_, d)

    monkeypatch.setattr(native_search, "_publication_of", at_check)
    env = retrieval.search_local(lib, "bladderwort", local_only=True, top_k=2)
    served = native_text.publication(native_text.winner(lib, va["digest"]))
    assert all(h["publication"] == served for h in native_hits(env))  # no withdrawn publication
    assert checks.count(va["digest"]) >= 2  # A was checked again after the refill read page 2


def test_repair_beside_a_worker_keeps_a_newly_indexed_pdf(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = native_search._registry_digests
    added: list[str] = []

    def then_import(lib_: Library, version_ids: Any) -> list[str]:
        out = real(lib_, version_ids)  # the registry is read; then a worker binds and indexes
        r = ingest(
            lib, pdf_of(f"The pipewort{len(added)} marker."), f"arxiv:2402.1004{len(added)}v1"
        )
        added.append(r["version_id"])
        return out

    monkeypatch.setattr(native_search, "_registry_digests", then_import)
    for rebuild, n in ((False, 0), (True, 1)):
        out = native_search.reconcile(lib, rebuild=rebuild)
        assert out.get("orphans_removed", 0) == 0, out
        env = retrieval.search_local(lib, f"pipewort{n}", local_only=True)
        assert [h["version_id"] for h in native_hits(env)] == [added[n]], (rebuild, env["legs"])


def test_an_orphan_is_removed_only_if_the_registry_still_lacks_its_bytes(lib: Library) -> None:
    r = ingest(lib, pdf_of("The waterwort line."), "arxiv:2402.10050v1")
    digest = version(lib, r["version_id"])["digest"]
    with lib.registry.write() as c:  # the bytes leave the registry: the rows are orphans
        c.execute(
            "UPDATE versions SET media_type='text/plain' WHERE version_id=?", (r["version_id"],)
        )
    assert native_search.reconcile(lib)["orphans_removed"] == 1
    with lib.registry.write() as c:
        c.execute(
            "UPDATE versions SET media_type='application/pdf' WHERE version_id=?",
            (r["version_id"],),
        )
    native_search.index_digest(lib, digest)
    pub = native_search._publication_of(lib, digest)
    assert pub is not None and not native_search._drop_orphan(lib, digest, pub)  # registered
    assert native_search.entry_state(lib, digest)["search"] == "complete"


def test_an_outage_decision_trusts_the_leg_not_a_prefix(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = indexed_only(lib, fake_rf, pdf_of("The mudwort marker line."), "arxiv:2402.10060v1")
    Worker(lib, types=["native_extract"]).run_once([r["native_job_id"]])
    digest = version(lib, r["version_id"])["digest"]
    offline(fake_rf, monkeypatch)
    stale = [f"{i:064x}" for i in range(250)]  # earlier in digest order, none served
    with sqlite3.connect(native_search.path(lib)) as c:
        c.executemany("INSERT INTO entries VALUES (?, 'g', 'p', 1, 0, 'x')", [(d,) for d in stale])
    real_scope = retrieval._native_scope
    monkeypatch.setattr(
        retrieval,
        "_native_scope",
        lambda c, f: [*real_scope(c, f), *((d, "p", "v") for d in stale)],
    )
    env = retrieval.search_local(lib, "mudwort")  # a validated native hit proves the corpus
    assert native_hits(env) and env["legs"]["pdf"]["status"] == "error"
    env = retrieval.search_local(lib, "nohitword")  # no hit: coverage pages past the prefix
    assert env["results"] == [] and env["legs"]["pdf"]["status"] == "error"
    assert native_search.covers(lib, [*stale, digest])
    assert not native_search.covers(lib, stale)
    with sqlite3.connect(native_search.path(lib)) as c:  # postings unusable, metadata intact
        c.execute("DROP TABLE passages_fts")
    with pytest.raises(LibraryError) as e:
        retrieval.search_local(lib, "mudwort")
    assert e.value.code == "ragflow_unavailable"


def test_a_damaged_side_file_is_unavailable_everywhere(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = pdf_of("The seawort marker line.")
    r = indexed_only(lib, fake_rf, data, "arxiv:2402.10070v1")
    Worker(lib, types=["native_extract"]).run_once([r["native_job_id"]])
    sid = f"test-2402.10070-v1-{hashlib.blake2b(data, digest_size=16).hexdigest()}"
    snap = progress.get_progress(lib, "survey", submission_ids=[sid])
    assert snap["items"][0]["native"]["search"] == "complete"
    native_search.path(lib).write_bytes(b"not a database at all" * 100)
    snap = progress.get_progress(lib, "survey", submission_ids=[sid])
    assert snap["items"][0]["native"]["search"] == "unavailable"
    env = retrieval.search_local(lib, "seawort", local_only=True)
    assert env["legs"]["native"]["status"] == "unavailable"
    offline(fake_rf, monkeypatch)
    with pytest.raises(LibraryError) as e:  # the primary outage, not the side file's error
        retrieval.search_local(lib, "seawort")
    assert e.value.code == "ragflow_unavailable"


def test_a_cjk_query_matches_through_the_fts_table(lib: Library) -> None:
    from agent_native_research_library.text_index import _terms

    body = "本文提出一种新的矩阵优化器，并在大规模语言模型上验证其收敛性。"
    with native_search._writer(lib) as conn:
        conn.execute(
            "INSERT INTO passages_fts (rowid, tokens) VALUES (1, ?)", (" ".join(_terms(body)),)
        )
    with native_search._reader(lib) as conn:
        for query, hit in (("矩阵优化器", True), ("收敛性", True), ("图像分割", False)):
            match = " OR ".join(f'"{t}"' for t in dict.fromkeys(_terms(query)))
            got = conn.execute(
                "SELECT rowid FROM passages_fts WHERE passages_fts MATCH ?", (match,)
            )
            assert bool(got.fetchall()) is hit, query


# -- implementation review round 2 ------------------------------------------------------------
def test_progress_never_holds_the_registry_while_the_side_index_is_locked(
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
    monkeypatch.setattr(native_search, "BUSY_TIMEOUT_MS", 300)
    monkeypatch.setattr(registry_mod, "BUSY_TIMEOUT_MS", 300)
    real = native_search._reader
    commits: list[str] = []

    def reader_after_a_registry_commit(lib_: Library) -> Any:
        with lib.registry.write() as c:  # an unrelated registry writer, while progress waits
            c.execute("UPDATE jobs SET state=state WHERE rowid=(SELECT MIN(rowid) FROM jobs)")
        commits.append("ok")
        return real(lib_)

    monkeypatch.setattr(native_search, "_reader", reader_after_a_registry_commit)
    side = sqlite3.connect(native_search.path(lib), isolation_level=None)
    side.execute("BEGIN EXCLUSIVE")  # a side writer holding its lock (e.g. a cache spill)
    try:
        t0 = time.monotonic()
        snap = progress.get_progress(lib, "fixture", submission_ids=sids)
        elapsed = time.monotonic() - t0
    finally:
        side.execute("ROLLBACK")
        side.close()
    assert commits == ["ok"]  # one side read for the page, and the registry was free
    assert [i["native"]["search"] for i in snap["items"]] == ["unavailable"] * 3
    assert [i["native"]["state"] for i in snap["items"]] == ["ready"] * 3
    assert elapsed < 2.0  # one bounded wait, not one per item


def test_a_missing_table_is_unavailable_to_readers_and_rebuilt_by_repair(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = indexed_only(lib, fake_rf, pdf_of("The fanwort marker line."), "arxiv:2402.10090v1")
    Worker(lib, types=["native_extract"]).run_once([r["native_job_id"]])
    digest = version(lib, r["version_id"])["digest"]
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    for args in (
        ["native", "search-repair", "--json"],
        ["native", "search-repair", "--rebuild", "--json"],
    ):
        with contextlib.closing(sqlite3.connect(native_search.path(lib))) as c:
            c.execute("DROP TABLE passages_fts")  # postings gone, metadata intact
            c.commit()
        assert native_search.entry_state(lib, digest)["search"] == "unavailable"
        assert not native_search.covers(lib, [digest])
        env = retrieval.search_local(lib, "!!!", local_only=True)  # no lexical terms
        assert env["legs"]["native"]["status"] == "unavailable"
        res = runner.invoke(cli.app, args)
        assert res.exit_code == 0 and json.loads(res.output)["indexed"] == 1, res.output
        [hit] = native_hits(retrieval.search_local(lib, "fanwort", local_only=True))
        assert hit["version_id"] == r["version_id"]
    native_search.path(lib).write_bytes(b"not a database at all" * 100)
    res = runner.invoke(cli.app, ["native", "search-repair", "--json"])
    assert res.exit_code == 1 and json.loads(res.output)["status"] == "damaged", res.output
    res = runner.invoke(cli.app, ["native", "backfill", "--json"])  # its own counts survive
    out = json.loads(res.output)
    assert res.exit_code == 0 and out["search_index"]["status"] == "damaged" and "queued" in out


def test_known_empty_or_unreadable_content_is_no_local_corpus(
    lib: Library, fake_rf: FakeRagflow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_snapshot(lib, tmp_path / "inbox", "   \n", "r1")  # the empty indexing sentinel only
    one = indexed_only(lib, fake_rf, pdf_of("The quillmoss marker."), "arxiv:2402.10091v1")
    offline(fake_rf, monkeypatch)
    with pytest.raises(LibraryError):
        retrieval.search_local(lib, "quillmoss")
    Worker(lib, types=["native_extract"]).run_once([one["native_job_id"]])
    win = native_text.winner(lib, version(lib, one["version_id"])["digest"])
    assert win is not None
    page = win.root / win.manifest["pages"][0]["file"]
    page.chmod(0o600)
    page.write_bytes(bytes(b ^ 1 for b in page.read_bytes()))  # its only page fails its check
    with pytest.raises(LibraryError):
        retrieval.search_local(lib, "quillmoss")
    ingest(lib, pdf_of("Other text.", "A healthy page."), "arxiv:2402.10092v1")  # native only
    env = retrieval.search_local(lib, "quillmoss")  # a readable corpus exists: degrade
    assert env["results"] == [] and env["legs"]["pdf"]["status"] == "error"
