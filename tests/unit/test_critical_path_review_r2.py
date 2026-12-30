"""Regression tests for the second (final) cross-model review of the critical-path work: wrapped
and multi-source citations, row-major columns, provably complete listings, arXiv editions,
withdrawn native entries, listing cancellation and the audit deadline, sources without text,
strict MCP inputs, same-second evidence writes and wrong-shape manifests."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from typer.testing import CliRunner

from agent_native_research_library import (
    audit,
    cli,
    dossiers,
    mcp_server,
    native_text,
    novelty,
    quotes,
    survey_intake,
)
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowClient, RagflowError
from agent_native_research_library.schemas import Namespace, PaperIdentifier, PaperRecord
from agent_native_research_library.worker import Worker
from tests import native_fixtures as F
from tests.conftest import FakeRagflow
from tests.unit.test_critical_path_review import strict_kinds, trickling_server
from tests.unit.test_native_evidence import ARX, cite, claims, evidence, page_chunks
from tests.unit.test_native_evidence import v3_bytes as v3_bytes
from tests.unit.test_native_extraction import ingest, version
from tests.unit.test_novelty import index_version, make_paper

LABEL = "domain-b.round2"
DAY = "2026-12-01"
runner = CliRunner()


def confirm(lib: Library, text: str) -> dict[str, Any]:
    return dossiers.save_dossier(
        lib, LABEL, "survey", text, cutoff_date=DAY, confirmed=True, checkpoint=True
    )


# -- R2-1: wrapped and multi-source citations -------------------------------------------------------
@pytest.mark.parametrize("wrap", ["", "\n"])
def test_a_wrapped_citation_keeps_its_quote_check(
    lib: Library,
    fake_rf: FakeRagflow,
    v3_bytes: bytes,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    wrap: str,
) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    index_version(lib, fake_rf, r["version_id"], page_chunks())
    text = f'"{F.ABSENT[0]}" [{ARX}v3,{wrap} p. 1]\n'
    out = audit.audit_text(lib, text, checkpoint=True)
    [q] = out["quotes"]
    assert q["state"] == "not_found" and "quote_not_found" in strict_kinds(out)
    with pytest.raises(LibraryError) as e:
        confirm(lib, text)
    assert e.value.code == "audit_failed"
    f = tmp_path / "s.md"
    f.write_text(text)
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    assert runner.invoke(cli.app, ["audit", str(f), "--checkpoint"]).exit_code == 1
    saved = dossiers.save_dossier(
        lib, LABEL, "survey", text, cutoff_date=DAY, evidence_mode="local_only"
    )
    with lib.registry.read() as c:
        [detail] = [
            json.loads(x[0])
            for x in c.execute(
                "SELECT detail_json FROM dossier_citations WHERE dossier_id=?",
                (saved["dossier_id"],),
            )
        ]
    assert [o["kind"] for o in detail["occurrences"]] == ["quote"]


def test_a_pin_on_the_continuation_line_is_checked(lib: Library, v3_bytes: bytes) -> None:
    ingest(lib, v3_bytes)
    text = f'"{F.PRESENT[1][0]}" [{ARX},\nversion_id={"f" * 32}, p. 1]\n'
    out = audit.audit_text(lib, text, evidence_mode="local_only")
    [s] = out["selectors"]
    assert s["error"] == "unknown_version" and "citation_pin_invalid" in strict_kinds(out)


def test_a_quote_with_several_sources_is_a_strict_error(lib: Library, v3_bytes: bytes) -> None:
    ingest(lib, v3_bytes)
    text = f'"{F.PRESENT[1][0]}" [{ARX}v3; {ARX}, version_id=zzz, p. 1]\n'
    out = audit.audit_text(lib, text, evidence_mode="local_only")
    kinds = strict_kinds(out)
    assert {"quote_source_ambiguous", "citation_pin_invalid"} <= kinds
    assert {s["error"] for s in out["selectors"]} == {None, "malformed_pin"}
    with pytest.raises(LibraryError):
        confirm(lib, text)


def test_every_adjacent_pin_in_prose_is_read(lib: Library, v3_bytes: bytes) -> None:
    vid = ingest(lib, v3_bytes)["version_id"]
    for tail, error in ((f", version_id={vid}, version_id=zzz.", "malformed_pin"),
                        (f", version_id={vid},\nversion_id={'e' * 32}.", "conflicting_pins")):  # fmt: skip
        out = audit.audit_text(lib, f"See {ARX}{tail}\n", evidence_mode="local_only")
        [s] = out["selectors"]
        assert s["error"] == error and "citation_pin_invalid" in strict_kinds(out)


# -- R2-2: columns printed row by row -------------------------------------------------------------------
def test_a_gutter_inside_a_line_is_a_hard_border(lib: Library, fake_rf: FakeRagflow) -> None:
    r = ingest(lib, F.row_major_pdf())
    pid, vid = r["paper_id"], r["version_id"]
    text = native_text.load(lib, version(lib, vid)["digest"])
    assert text is not None and text.manifest["settings"]["normalization"].endswith("v3")
    assert len(text.chunks()) == 2 * len(F.ROW_MAJOR_ROWS)  # one region per cell
    claims(lib)
    across = "On the test split our method improves accuracy dramatically"
    row = evidence(lib, pid, vid, across, evidence_mode="local_only")
    assert row["quote_state"] == "pending" and row["quote_detail"]["reason"] == "native_miss"
    cell = evidence(lib, pid, vid, "improves accuracy dramatically.", evidence_mode="local_only")
    assert cell["quote_state"] == "verified"
    left, right = zip(*F.ROW_MAJOR_ROWS, strict=True)
    index_version(lib, fake_rf, vid, [(1, "\n".join(left)), (1, "\n".join(right))])
    quoted = cite(across, f"{ARX}v3") + "\n"
    with lib.registry.write() as c:  # cite it by its arXiv label
        c.execute(
            "UPDATE versions SET version_label='v3', source='arxiv' WHERE version_id=?", (vid,)
        )
    out = audit.audit_text(lib, quoted, checkpoint=True)
    [q] = out["quotes"]
    assert q["state"] == "not_found" and "quote_not_found" in strict_kinds(out)
    with pytest.raises(LibraryError):
        confirm(lib, quoted)


def test_blank_cells_do_not_join_the_columns(lib: Library) -> None:
    r = ingest(lib, F.row_major_pdf(rows=F.ROW_MAJOR_GAPPED))
    text = native_text.load(lib, version(lib, r["version_id"])["digest"])
    assert text is not None
    left = [a for a, _ in F.ROW_MAJOR_GAPPED[1:] if a]
    right = [b for _, b in F.ROW_MAJOR_GAPPED if b]
    for chunk in text.chunks():
        body = " ".join(chunk["content"].split())
        sides = {any(x in body for x in left), any(x in body for x in right)}
        assert sides != {True}, body  # never text of both columns in one region
    claims(lib)
    for quote, state in (
        ("On the test split our method improves accuracy", "pending"),  # across the gutter
        ("does not improve accuracy. This also reduces memory", "pending"),  # across columns
        ("This also reduces memory use", "verified"),  # one cell
        # down one column across rows: row-major text never has the two lines adjacent, so the
        # native check cannot clear it (the index or a reader must)
        ("improves accuracy dramatically. This also reduces memory use", "pending"),
    ):
        row = evidence(lib, r["paper_id"], r["version_id"], quote, evidence_mode="local_only")
        assert row["quote_state"] == state, quote


def test_a_single_split_row_is_read_left_to_right(lib: Library) -> None:
    r = ingest(lib, F.run_in_pdf())
    text = native_text.load(lib, version(lib, r["version_id"])["digest"])
    assert text is not None and len(text.chunks()) == 1  # no columns on this page
    claims(lib)
    for quote in (
        "Bias Update In prior work the bias is updated by a fixed rule",  # run-in heading
        "where u is the update ratio for every expert",  # past the split row
    ):
        row = evidence(lib, r["paper_id"], r["version_id"], quote, evidence_mode="local_only")
        assert row["quote_state"] == "verified", quote


# -- R2-3: only a provably complete listing completes a checkpoint -----------------------------------
def _listing(fake_rf: FakeRagflow, kind: str) -> Any:
    real = fake_rf.list_chunks

    def listing(*a: Any, page: int = 1, **k: Any) -> Any:
        chunks, total = real(*a, page=page, **k)
        if kind == "early_end":
            return (chunks, total + 1) if page == 1 else ([], total + 1)
        if kind == "repeated":
            return [chunks[0], *chunks[:-1]], total
        raise RagflowError("503", retryable=True)

    return listing


@pytest.mark.parametrize("kind", ["early_end", "repeated"])
def test_an_inconsistent_listing_is_incomplete(
    lib: Library,
    fake_rf: FakeRagflow,
    v3_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    index_version(lib, fake_rf, r["version_id"], page_chunks())
    monkeypatch.setattr(fake_rf, "list_chunks", _listing(fake_rf, kind))
    text = cite(F.PRESENT[1][0], f"{ARX}v3") + "\n"
    out = audit.audit_text(lib, text, checkpoint=True)
    assert not out["summary"]["checkpoint"]["complete"]
    with pytest.raises(LibraryError) as e:
        confirm(lib, text)
    assert e.value.code == "checkpoint_incomplete"


def test_a_short_excerpt_still_owes_the_index_a_read(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    index_version(lib, fake_rf, r["version_id"], page_chunks())
    monkeypatch.setattr(fake_rf, "list_chunks", _listing(fake_rf, "down"))
    out = audit.audit_text(lib, f'"Wrong method" [{ARX}v3, p. 1]\n', checkpoint=True)
    [q] = out["quotes"]
    assert q["state"] == "unverifiable" and q["detail"]["reason"] == "excerpt_too_short"
    ck = out["summary"]["checkpoint"]
    assert not ck["complete"] and ck["index_reads"] == 1


def test_a_paginated_listing_is_complete(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes
) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    pages = [(1, f"filler chunk number {i} with words") for i in range(150)] + page_chunks()
    index_version(lib, fake_rf, r["version_id"], pages)
    out = audit.audit_text(lib, cite(F.PRESENT[1][0], f"{ARX}v3"), checkpoint=True)
    assert out["summary"]["checkpoint"]["complete"] and out["quotes"][0]["state"] == "verified"
    assert fake_rf.list_calls == 2  # two pages of 100


# -- R2-4: an arXiv label names an arXiv edition ---------------------------------------------------------
def test_an_arxiv_label_never_resolves_to_a_doi_edition(lib: Library, v3_bytes: bytes) -> None:
    lib.registry.upsert_paper(
        PaperRecord(
            identifiers=[
                PaperIdentifier(namespace=Namespace.DOI, value="10.5555/abc123"),
                PaperIdentifier(namespace=Namespace.ARXIV, value="2401.00001"),
            ],
            title="One paper, two publishers",
            source="test",
        ),
        "test",
    )
    inbox = lib.cfg.library.import_dirs[0]
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "doi.pdf").write_bytes(v3_bytes)
    item = {
        "item_id": "doi", "source_kind": "paper", "media_type": "application/pdf",
        "identifiers": ["doi:10.5555/abc123"], "version_label": "v1",
        "source_url": "https://doi.org/10.5555/abc123", "title": "One paper, two publishers",
        "path": str(inbox / "doi.pdf"),
    }  # fmt: skip
    survey_intake.submit_survey(lib, "sub-doi", LABEL, [item])
    w = Worker(lib, types=["survey_import", "native_extract"])
    while w.run_once():
        pass
    [st] = survey_intake.get_survey_status(lib, "sub-doi")["items"]
    v = version(lib, st["version_id"])
    assert (v["source"], v["version_label"]) == ("doi", "v1")
    quote = F.PRESENT[1][0]
    out = audit.audit_text(lib, cite(quote, "arxiv:2401.00001v1"), evidence_mode="local_only")
    [q] = out["quotes"]
    assert q["state"] == "pending" and q["detail"]["reason"] == "pin_not_archived"
    pinned = cite(quote, f"arxiv:2401.00001v1, version_id={v['version_id']}")
    [s] = audit.audit_text(lib, pinned, evidence_mode="local_only")["selectors"]
    assert s["error"] == "contradictory_pin" and s["version_source"] == "doi"
    own = audit.audit_text(lib, cite(quote, "doi:10.5555/abc123"), evidence_mode="local_only")
    assert own["quotes"][0]["state"] == "verified"  # the DOI edition by its own identifier


# -- R2-6: a withdrawn native entry cannot authorize a confirmation -------------------------------------
@pytest.mark.parametrize(
    "republished",
    [None, "2026-12-14T00:00:00Z", "2026-12-14T00:00:01Z"],
    ids=["never", "in-the-same-second", "later"],
)
def test_a_native_entry_withdrawn_during_the_checkpoint_refuses_the_save(
    lib: Library,
    fake_rf: FakeRagflow,
    v3_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
    republished: str | None,
) -> None:
    monkeypatch.setattr(native_text, "utcnow", lambda: "2026-12-14T00:00:00Z")
    v = version(lib, ingest(lib, v3_bytes)["version_id"])
    quote = F.PRESENT[3][0]  # the index lost it: only the native text has it
    index_version(lib, fake_rf, v["version_id"], page_chunks(drop=("demon", "strated")))
    real = fake_rf.list_chunks
    fired: list[bool] = []

    def withdrawing(*a: Any, **k: Any) -> Any:
        if not fired:
            fired.append(True)
            native_text.revoke(lib, v["digest"])
            if republished:  # the same build and the same text
                monkeypatch.setattr(native_text, "utcnow", lambda: republished)
                native_text.extract(lib, v)
        return real(*a, **k)

    monkeypatch.setattr(fake_rf, "list_chunks", withdrawing)
    with pytest.raises(LibraryError) as e:
        confirm(lib, cite(quote, f"{ARX}v3"))
    assert e.value.code == "stale_checkpoint" and "native text" in e.value.message


# -- R2-7: cancellation and the deadline of the whole audit ---------------------------------------------
def test_a_timed_out_listing_releases_its_thread_and_connection(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    index_version(lib, fake_rf, r["version_id"], page_chunks())
    monkeypatch.setattr(audit, "CHECKPOINT_DEADLINE_S", 0.3)
    with trickling_server() as url:
        client = RagflowClient(url, "test-key", timeout=0.5)
        monkeypatch.setattr(lib, "_ragflow", client)
        for _ in range(3):
            out = audit.audit_text(lib, cite(F.PRESENT[1][0], f"{ARX}v3"), checkpoint=True)
            assert not out["summary"]["checkpoint"]["complete"]
        time.sleep(0.4)
        alive = [t for t in threading.enumerate() if t.name == "chunk-listing"]
        client.close()
    assert alive == []


def test_an_audit_that_overruns_its_deadline_is_not_a_clearance(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, v3_bytes)
    index_version(lib, fake_rf, r["version_id"], page_chunks())
    monkeypatch.setattr(audit, "CHECKPOINT_DEADLINE_S", 0.2)
    real = audit._check_quote

    def slow(*a: Any, **k: Any) -> Any:
        out = real(*a, **k)
        time.sleep(0.3)  # long local work after the last index read
        return out

    monkeypatch.setattr(audit, "_check_quote", slow)
    text = cite(F.PRESENT[1][0], f"{ARX}v3") + "\n"
    ck = audit.audit_text(lib, text, checkpoint=True)["summary"]["checkpoint"]
    assert not ck["complete"] and ck["incomplete"] == [
        {"version_id": None, "reason": "deadline_exhausted"}
    ]
    with pytest.raises(LibraryError) as e:
        confirm(lib, text)
    assert e.value.code == "checkpoint_incomplete"


def test_an_elided_part_is_searched_only_within_its_window() -> None:
    # a frequent first part and an absent later part: searching the whole remaining stream for
    # each occurrence is quadratic (about 8 s here); within the window it is linear (0.2 s)
    text = "the model is trained on the data. " * 16_000
    started = time.monotonic()
    state, _ = quotes.find_in_text("the model is trained on the data ... absent words never", text)
    assert state == "not_found" and time.monotonic() - started < 2.5
    hay = quotes.hays(["a b c d e f g h"])[0]
    g = (["g"], [quotes.NONE])
    assert hay.find(g, 0, 3) is None and hay.find(g, 0, 6) == 6


# -- R2-8: a source without usable text checks nothing ---------------------------------------------------
def test_a_scan_is_not_checked_by_its_empty_native_text(lib: Library, fake_rf: FakeRagflow) -> None:
    r = ingest(lib, F.image_only_pdf(), f"{ARX}v3")
    vid = r["version_id"]
    quote = F.PRESENT[1][0]
    out = audit.audit_text(lib, cite(quote, f"{ARX}v3"), evidence_mode="local_only")
    [q] = out["quotes"]
    assert q["state"] == "pending" and q["detail"]["reason"] == "native_no_text"
    assert q["checked_version_id"] is None and q["detail"]["examined"] == []
    [occ] = out["selectors"][0]["occurrences"]
    assert occ["sources"][0]["result"] == "no_text" and occ["sources"][0]["generation"]
    index_version(lib, fake_rf, vid, page_chunks())  # the parser read the scan
    out = audit.audit_text(lib, cite(quote, f"{ARX}v3"), checkpoint=True)
    [q] = out["quotes"]
    assert q["state"] == "verified" and q["detail"]["source"] == "index"
    assert [x["source"] for x in q["detail"]["examined"]] == ["index"]
    assert out["summary"]["checkpoint"]["complete"]


# -- R2-9: the MCP boundary does not coerce ---------------------------------------------------------------
def test_mcp_keeps_per_item_receipts_and_strict_review_flags(lib: Library) -> None:
    mcp_server._lib = lib  # type: ignore[attr-defined]
    receipt = {
        "receipt_id": "R1", "task_id": "R1/RQ1/main", "query": "q", "source": "arxiv",
        "purpose": "survey", "cutoff_date": DAY, "window_from": 2024, "window_to": 2026,
        "status": "ok", "count": 0, "hits": [],
    }  # fmt: skip
    review = {
        "project": LABEL, "inputs": [{"name": "s", "digest": "a" * 64}], "status": "completed",
        "session_model": "claude-opus-5-5", "reviewer_model": "gpt-6.3-astra",
        "identity_evidence": "reported", "observed_models": ["gpt-6.3-astra", "claude-opus-5-5"],
    }  # fmt: skip

    async def run() -> None:
        async with Client(mcp_server.mcp) as c:
            out = (
                await c.call_tool(
                    "record_search_receipts", {"project": LABEL, "receipts": [receipt, "x"]}
                )
            ).data
            assert (out["recorded"], out["errors"]) == (1, 1)
            assert out["results"][1]["index"] == 1 and not out["results"][1]["ok"]
            for flag in ("role_attributed", "allow_scout", "host_scout_permitted"):
                for bad in ("yes", 1):
                    with pytest.raises(Exception, match="valid boolean"):
                        await c.call_tool("record_research_review", {**review, flag: bad})
            with pytest.raises(Exception, match="valid integer"):
                await c.call_tool("record_research_review", {**review, "scouts_used": "1"})
            ok = await c.call_tool("record_research_review", {**review, "role_attributed": True})
            assert ok.data["status"] == "completed"

    asyncio.run(run())


# -- residuals: same-second writes, wrong-shape manifests, editions in the packet -----------------------
def test_an_equal_write_in_the_same_second_is_not_overwritten(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, _ = make_paper(lib, abstract=None)
    claims(lib)
    row = novelty.save_evidence(
        lib, project="demo", claim_id="C1", expected_claim_revision=1,
        paper_id=pid, excerpt=F.ABSENT[0],
        locator={"page": 1}, basis="fulltext", evidence_mode="local_only",
    )  # fmt: skip
    eid = row["evidence_id"]
    with lib.registry.read() as c:
        at = c.execute(
            "SELECT quote_checked_at FROM novelty_evidence WHERE evidence_id=?", (eid,)
        ).fetchone()[0]

    def check(lib_: Library, r: Any, cache: Any) -> Any:
        with lib.registry.write() as c:  # another writer, in the same second
            c.execute(
                "UPDATE novelty_evidence SET quote_detail_json=? WHERE evidence_id=?",
                (json.dumps({"reason": "ragflow_unavailable"}), eid),
            )
            assert (
                c.execute(
                    "SELECT quote_checked_at FROM novelty_evidence WHERE evidence_id=?", (eid,)
                ).fetchone()[0]
                == at
            )
        return "pending", {"reason": "native_miss"}

    monkeypatch.setattr(novelty, "_check", check)
    novelty.verify_evidence_row(lib, eid)
    with lib.registry.read() as c:
        detail = json.loads(
            c.execute(
                "SELECT quote_detail_json FROM novelty_evidence WHERE evidence_id=?", (eid,)
            ).fetchone()[0]
        )
    assert detail == {"reason": "ragflow_unavailable"}


def test_matcher_memos_are_bounded_by_bytes(lib: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    cache = quotes.IndexCache(lib, mode="local_only")
    doc = [{"content": "word " * 4000, "positions": [[1, 0, 0, 0, 0]]}]
    for k in range(4):
        quotes.find_in_chunks("word word word word word", doc, True, None, cache.memo_for(str(k)))
        if k == 0:
            one = quotes._memo_bytes(cache._memos["0"])
            assert one > 0
            monkeypatch.setattr(quotes, "MAX_MEMO_BYTES", int(1.5 * one))  # room for about two
    assert list(cache._memos) == ["2", "3"]  # under the count limit, dropped by size


def test_a_manifest_of_the_wrong_shape_is_rejected_not_a_crash(
    lib: Library, v3_bytes: bytes
) -> None:
    r = ingest(lib, v3_bytes)
    v = version(lib, r["version_id"])
    text = native_text.load(lib, v["digest"])
    assert text is not None
    m = text.root / "manifest.json"
    m.chmod(0o600)
    m.write_text("[]")
    assert native_text.load(lib, v["digest"]) is None
    assert native_text.status(lib, v)["state"] == "missing"
    assert native_text.backfill(lib)["requeued"] == 1
    out = audit.audit_text(lib, cite(F.PRESENT[1][0], f"{ARX}v3"), checkpoint=True)
    assert out["quotes"][0]["state"] == "pending"


def test_the_review_packet_names_the_edition_of_each_excerpt(lib: Library) -> None:
    a = ingest(lib, F.paper_pdf("v1"), f"{ARX}v1")
    b = ingest(lib, F.paper_pdf("v3"), f"{ARX}v3")
    claims(lib)
    for r in (a, b):
        evidence(lib, r["paper_id"], r["version_id"], F.PRESENT[1][0], evidence_mode="local_only")
    text = novelty.export_review_packet(lib, "demo", evidence_mode="local_only")["text"]
    assert "https://arxiv.org/abs/2402.12345v1" in text
    assert "https://arxiv.org/abs/2402.12345v3" in text
    assert f"version_id={a['version_id']}" in text and f"version_id={b['version_id']}" in text
