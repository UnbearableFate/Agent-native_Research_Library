"""Gate A, evidence side: one verification rule over two sources (native text and the same
version's index), an explicit local-only mode with zero remote calls, strict checkpoints that
cannot be passed by omission, per-citation version pins, and monotone stored results."""

from __future__ import annotations

import contextlib
import json
import shutil
import socket
import threading
import time
from collections.abc import Iterator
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
    retrieval,
)
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowClient, RagflowError
from agent_native_research_library.worker import Worker
from tests import native_fixtures as F
from tests.conftest import FakeRagflow
from tests.unit.test_native_extraction import ingest, version
from tests.unit.test_novelty import index_version

LABEL = "domain-b.native-gate"
ARX = "arxiv:2402.12345"
runner = CliRunner()


@pytest.fixture(scope="module")
def v3_bytes() -> bytes:
    return F.paper_pdf("v3")


@pytest.fixture(scope="module")
def v1_bytes() -> bytes:
    return F.paper_pdf("v1")


def page_chunks(version_: str = "v3", drop: tuple[str, ...] = ()) -> list[tuple[int, str]]:
    """The fixture's text as index chunks (one per column), optionally without some lines."""
    out = []
    for page, cols in F.pages_of(version_).items():
        for col in cols:
            text = "\n".join(line for line in col if not any(d in line for d in drop))
            out.append((page, text.replace(F.LIG, "fi")))
    return out


class Forbidden:
    """Stands in for every remote client: any use is recorded and fails."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        def call(*a: Any, **k: Any) -> Any:
            self.calls.append(name)
            raise AssertionError(f"remote call: {name}")

        return call


@pytest.fixture
def forbid(lib: Library, monkeypatch: pytest.MonkeyPatch):  # type: ignore[no-untyped-def]
    """Install the spies: RAGFlow, the embedding service and the extraction subprocess."""

    def install() -> Forbidden:
        spy = Forbidden()
        monkeypatch.setattr(lib, "_ragflow", spy)

        def embedding(self: Library, **kw: Any) -> Any:
            spy.calls.append("embedding")
            raise AssertionError("embedding call")

        def launch(*a: Any, **k: Any) -> Any:
            spy.calls.append("extraction")
            raise AssertionError("extraction launched from a read path")

        monkeypatch.setattr(Library, "embedding_health", embedding)
        monkeypatch.setattr(native_text, "_run_child", launch)
        return spy

    return install


def claims(lib: Library, project: str = "demo") -> None:
    novelty.save_claims(
        lib,
        project,
        [{"claim_id": "C1", "kind": "mechanism", "text": "Gate.", "conditions": ["a"]}],
    )


def evidence(lib: Library, pid: str, vid: str | None, excerpt: str, **kw: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "project": "demo",
        "claim_id": "C1",
        "expected_claim_revision": 1,
        "paper_id": pid,
        "excerpt": excerpt,
        "locator": {"page": 1},
        "basis": "fulltext",
        "version_id": vid,
        **kw,
    }
    return novelty.save_evidence(lib, **args)


def cite(quote: str, selector: str, page: int = 1) -> str:
    return f'"{quote}" [{selector}, p. {page}]'


# -- zero remote calls in local-only mode ----------------------------------------------------------
async def test_every_local_only_entry_point_makes_zero_remote_calls(
    lib: Library,
    fake_rf: FakeRagflow,
    v3_bytes: bytes,
    forbid: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = ingest(lib, v3_bytes)
    pid, vid = r["paper_id"], r["version_id"]
    index_version(lib, fake_rf, vid, page_chunks())  # already indexed: still no remote call
    claims(lib)
    present, absent = F.PRESENT[1][0], F.ABSENT[0]
    spy = forbid()
    mode = {"evidence_mode": "local_only"}
    # reads
    page = retrieval.read_paper(lib, pid, version_id=vid, source="native", page=2, project=LABEL)
    assert page["text_source"] == "native" and page["coverage"]["pages_in_selection"] == [2]
    assert "Training uses AdamW" in page["text"] and page["readiness"]["index"] == "indexed"
    # novelty records
    ok = evidence(lib, pid, vid, present, **mode)
    assert ok["quote_state"] == "verified" and ok["quote_detail"]["source"] == "native"
    miss = evidence(lib, pid, vid, absent, **mode)
    assert miss["quote_state"] == "pending" and miss["quote_detail"]["reason"] == "native_miss"
    novelty.save_assessment(
        lib,
        project="demo",
        claim_id="C1",
        expected_claim_revision=1,
        verdict="insufficient_evidence",
        **mode,
    )
    st = novelty.get_novelty_state(lib, "demo", **mode)
    assert st["evidence_mode"] == "local_only"
    assert (
        "verified in the native PDF text"
        in novelty.export_review_packet(lib, "demo", **mode)["text"]
    )
    novelty.export_novelty_report(lib, "demo", **mode)
    novelty.verify_pending(lib, states=("pending", "not_found"), **mode)
    # audit and dossiers
    text = cite(present, f"{ARX}v3") + "\n" + cite(absent, f"{ARX}v3") + "\n"
    out = audit.audit_text(lib, text, project=LABEL, **mode)
    assert out["summary"]["draft_only"] and out["summary"]["quotes"] == {
        "verified": 1,
        "pending": 1,
    }
    f = tmp_path / "s.md"
    f.write_text(text)
    assert audit.audit_files(lib, [f], **mode)["draft_only"]
    saved = dossiers.save_dossier(lib, LABEL, "survey", text, cutoff_date="2026-12-01", **mode)
    assert saved["audit"]["draft_only"]
    got = dossiers.get_dossier(lib, LABEL, "survey", **mode)
    assert got["audit_now"]["evidence_mode"] == "local_only"
    assert got["audit_at_save_mode"] == {"evidence_mode": "local_only", "checkpoint": False}
    # the CLI
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    for args in (
        ["audit", str(f), "--evidence-mode", "local_only"],
        ["dossier", "save", LABEL, "--kind", "survey", "--file", str(f), "--cutoff",
         "2026-12-02", "--evidence-mode", "local_only"],
        ["dossier", "show", LABEL, "--kind", "survey", "--evidence-mode", "local_only"],
        ["novelty", "state", "--project", "demo", "--evidence-mode", "local_only"],
        ["novelty", "packet", "--project", "demo", "--evidence-mode", "local_only"],
        ["novelty", "report", "--project", "demo", "--evidence-mode", "local_only"],
        ["novelty", "verify", "--evidence-mode", "local_only", "--not-found"],
        ["read", pid, "--version", vid, "--source", "native"],
    ):  # fmt: skip
        res = runner.invoke(cli.app, args)
        assert res.exit_code == 0, (args, res.output)
    assert (
        "draft only"
        in runner.invoke(cli.app, ["audit", str(f), "--evidence-mode", "local_only"]).output
    )
    # MCP
    monkeypatch.setattr(mcp_server, "_lib", lib)
    async with Client(mcp_server.mcp) as c:

        async def call(name: str, **args: Any) -> Any:
            return (await c.call_tool(name, args)).data

        read = await call("read_paper", paper_id=pid, version_id=vid, source="native", page=1)
        assert read["text_source"] == "native"
        e = await call(
            "save_evidence", project="demo", claim_id="C1", expected_claim_revision=1,
            paper_id=pid, version_id=vid,
            excerpt=F.PRESENT[2][0], locator={"page": 1}, basis="fulltext", **mode,
        )  # fmt: skip
        assert e["quote_state"] == "verified"
        await call("get_novelty_state", project="demo", **mode)
        await call("export_review_packet", project="demo", **mode)
        await call("export_novelty_report", project="demo", **mode)
        await call("get_dossier", label=LABEL, kind="survey", **mode)
    assert spy.calls == []


# -- the quote fixture: 20+ present, 10+ absent -----------------------------------------------------
def test_present_quotes_verify_on_their_page_and_absent_ones_stay_pending_offline(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes
) -> None:
    assert len(F.PRESENT) >= 20 and len(F.ABSENT) >= 10
    r = ingest(lib, v3_bytes)
    vid = r["version_id"]
    text = "\n".join(cite(q, f"{ARX}v3", p) for q, p in F.PRESENT)
    text += "\n" + "\n".join(cite(q, f"{ARX}v3") for q in F.ABSENT) + "\n"
    out = audit.audit_text(lib, text, evidence_mode="local_only")
    states = [
        (q["state"], q["detail"].get("pages_found"), q["detail"].get("reason"))
        for q in out["quotes"]
    ]
    for (quote, page), got in zip(F.PRESENT, states, strict=False):
        assert got[:2] == ("verified", [page]), (quote, got)
    for quote, got in zip(F.ABSENT, states[len(F.PRESENT) :], strict=True):
        assert got == ("pending", None, "native_miss"), (quote, got)
    assert out["summary"]["strict_problems"] == 0  # a native miss is never proof of absence
    # with the complete index of the same version, an absent quote is a conclusive miss
    index_version(lib, fake_rf, vid, page_chunks())
    out = audit.audit_text(lib, text, evidence_mode="available_index", checkpoint=True)
    assert out["summary"]["quotes"] == {"verified": len(F.PRESENT), "not_found": len(F.ABSENT)}
    for q in out["quotes"][len(F.PRESENT) :]:
        assert q["detail"]["conclusive_for"] == "this extraction only"


# -- N1: a pinned, indexed misquote ---------------------------------------------------------------
def test_an_indexed_misquote_is_never_cleared_by_a_draft_or_by_omission(
    lib: Library,
    fake_rf: FakeRagflow,
    v3_bytes: bytes,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    r = ingest(lib, v3_bytes)
    index_version(lib, fake_rf, r["version_id"], page_chunks())
    text = "# Survey\n\n" + cite(F.ABSENT[1], f"{ARX}v3") + "\n"
    draft = audit.audit_text(lib, text, evidence_mode="local_only")
    assert draft["quotes"][0]["state"] == "pending" and draft["summary"]["strict_problems"] == 0
    assert draft["summary"]["draft_only"] is True
    with pytest.raises(LibraryError) as e:  # a local-only confirmation is refused
        dossiers.save_dossier(
            lib, LABEL, "survey", text, cutoff_date="2026-12-01", confirmed=True,
            evidence_mode="local_only",
        )  # fmt: skip
    assert e.value.code == "checkpoint_required"
    with pytest.raises(LibraryError) as e:  # ... and so is omitting the checkpoint
        dossiers.save_dossier(lib, LABEL, "survey", text, cutoff_date="2026-12-01", confirmed=True)
    assert e.value.code == "checkpoint_required"
    strict = audit.audit_text(lib, text, checkpoint=True)
    assert [p["kind"] for p in strict["problems"] if p["strict"]] == ["quote_not_found"]
    for confirmed in (False, True):
        with pytest.raises(LibraryError) as e:
            dossiers.save_dossier(
                lib, LABEL, "survey", text, cutoff_date="2026-12-01", confirmed=confirmed,
                checkpoint=True,
            )  # fmt: skip
        assert e.value.code == "audit_failed" and "quote_not_found" in e.value.message
    assert dossiers.list_dossiers(lib)["dossiers"] == []
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    f = tmp_path / "s.md"
    f.write_text(text)
    res = runner.invoke(cli.app, ["audit", str(f), "--checkpoint"])
    assert res.exit_code == 1 and "checkpoint complete" in res.output
    res = runner.invoke(
        cli.app,
        ["dossier", "save", LABEL, "--kind", "survey", "--file", str(f), "--cutoff", "2026-12-01",
         "--confirmed"],
    )  # fmt: skip
    assert res.exit_code == 1 and "checkpoint_required" in res.output


def test_a_native_match_survives_an_index_miss_with_a_warning(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes
) -> None:
    r = ingest(lib, v3_bytes)
    quote = F.PRESENT[3][0]  # the hyphenated sentence: the index here lost it
    index_version(lib, fake_rf, r["version_id"], page_chunks(drop=("demon", "strated")))
    out = audit.audit_text(lib, cite(quote, f"{ARX}v3"), checkpoint=True)
    [q] = out["quotes"]
    assert q["state"] == "verified" and q["detail"]["source"] == "native"
    assert q["detail"]["index"] == "not_found" and "disagreement" in q["detail"]
    assert out["summary"]["strict_problems"] == 0
    assert [p["kind"] for p in out["problems"]] == ["quote_source_disagreement"]
    assert out["summary"]["checkpoint"]["complete"]


def test_an_unpinned_read_takes_the_native_text_of_the_newest_edition(
    lib: Library, fake_rf: FakeRagflow, v1_bytes: bytes, v3_bytes: bytes
) -> None:
    """An older edition that has an index does not stand in for one that has none yet."""
    old, new = ingest(lib, v1_bytes, f"{ARX}v1"), ingest(lib, v3_bytes, f"{ARX}v3")
    index_version(lib, fake_rf, old["version_id"])
    out = retrieval.read_paper(lib, new["paper_id"], page=2, project=LABEL)
    assert (out["version_id"], out["text_source"]) == (new["version_id"], "native")
    assert out["version_unpinned"] and out["text"] and out["read_scope"] == "sections"
    pinned = retrieval.read_paper(lib, new["paper_id"], version_id=new["version_id"], page=2)
    assert pinned["text"] == out["text"]


def test_a_genuinely_unindexed_pin_is_pending_not_strict_with_zero_remote_calls(
    lib: Library, v3_bytes: bytes, forbid: Any
) -> None:
    ingest(lib, v3_bytes, extract=False)  # neither native text nor an index yet
    spy = forbid()
    text = cite(F.PRESENT[0][0], f"{ARX}v3") + "\n"
    out = audit.audit_text(lib, text, checkpoint=True)
    [q] = out["quotes"]
    assert q["state"] == "pending" and q["detail"]["reason"] == "native_text_not_ready"
    ck = out["summary"]["checkpoint"]
    assert ck["complete"] and ck["index_reads"] == 0 and out["summary"]["strict_problems"] == 0
    saved = dossiers.save_dossier(
        lib, LABEL, "survey", text, cutoff_date="2026-12-01", checkpoint=True
    )
    assert saved["audit"]["quotes"] == {"pending": 1}
    assert spy.calls == []


# -- incomplete checkpoints ---------------------------------------------------------------------------
@contextlib.contextmanager
def hung_server() -> Iterator[str]:
    """Accepts connections and never answers (an upload or listing that hangs)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)
    srv.settimeout(0.05)
    held: list[socket.socket] = []
    stop = threading.Event()

    def accept() -> None:
        while not stop.is_set():
            try:
                held.append(srv.accept()[0])
            except TimeoutError:
                continue
            except OSError:
                return

    t = threading.Thread(target=accept, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.getsockname()[1]}"
    finally:
        stop.set()
        t.join(2)
        for s in held:
            s.close()
        srv.close()


def refused_url() -> str:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"


def two_indexed_versions(lib: Library, fake_rf: FakeRagflow, v1: bytes, v3: bytes) -> str:
    a = ingest(lib, v1, f"{ARX}v1", extract=False)
    b = ingest(lib, v3, f"{ARX}v3", extract=False)
    index_version(lib, fake_rf, a["version_id"], page_chunks("v1"))
    index_version(lib, fake_rf, b["version_id"], page_chunks("v3"))
    return cite(F.PRESENT[0][0], f"{ARX}v1") + "\n" + cite(F.PRESENT[1][0], f"{ARX}v3") + "\n"


@pytest.mark.parametrize("kind", ["hung", "refused"])
def test_an_unreadable_advertised_index_makes_the_checkpoint_incomplete_within_the_deadline(
    lib: Library,
    fake_rf: FakeRagflow,
    v1_bytes: bytes,
    v3_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    text = two_indexed_versions(lib, fake_rf, v1_bytes, v3_bytes)
    monkeypatch.setattr(audit, "CHECKPOINT_DEADLINE_S", 1.0)
    with contextlib.ExitStack() as stack:
        url = stack.enter_context(hung_server()) if kind == "hung" else refused_url()
        client = RagflowClient(url, "test-key", timeout=60.0)
        stack.callback(client.close)
        monkeypatch.setattr(lib, "_ragflow", client)
        started = time.monotonic()
        out = audit.audit_text(lib, text, checkpoint=True)
        elapsed = time.monotonic() - started
        assert elapsed < 3.0  # one shared deadline, no retries, no polling
        ck = out["summary"]["checkpoint"]
        assert not ck["complete"] and len(ck["incomplete"]) == 2
        assert {q["state"] for q in out["quotes"]} == {"pending"}
        assert "checkpoint_incomplete" in [p["kind"] for p in out["problems"] if p["strict"]]
        with pytest.raises(LibraryError) as e:
            dossiers.save_dossier(
                lib, LABEL, "survey", text, cutoff_date="2026-12-01", checkpoint=True
            )
        assert e.value.code == "checkpoint_incomplete"
        # the draft itself can still be kept (unconfirmed, without the checkpoint)
        kept = dossiers.save_dossier(
            lib, LABEL, "survey", text, cutoff_date="2026-12-01", evidence_mode="local_only"
        )
        assert kept["revision"] == 1 and kept["confirmed"] is False


def test_deadline_exhaustion_is_incomplete_not_a_miss(
    lib: Library,
    fake_rf: FakeRagflow,
    v1_bytes: bytes,
    v3_bytes: bytes,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = two_indexed_versions(lib, fake_rf, v1_bytes, v3_bytes)
    real = fake_rf.list_chunks

    def slow(*a: Any, timeout: float | None = None, **k: Any) -> Any:
        time.sleep(min(timeout or 0.0, 0.6))  # uses up the budget, then answers
        return real(*a, timeout=timeout, **k)

    monkeypatch.setattr(fake_rf, "list_chunks", slow)
    monkeypatch.setattr(audit, "CHECKPOINT_DEADLINE_S", 0.5)
    out = audit.audit_text(lib, text, checkpoint=True)
    reasons = {i["reason"] for i in out["summary"]["checkpoint"]["incomplete"]}
    assert "deadline_exhausted" in reasons
    assert "not_found" not in {q["state"] for q in out["quotes"]}


def test_an_index_that_changes_during_the_checkpoint_is_stale_clearance(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    index_version(lib, fake_rf, r["version_id"], page_chunks())
    real = fake_rf.list_chunks

    def reindexed(*a: Any, **k: Any) -> Any:
        with lib.registry.write() as c:  # a reindex replaces the document meanwhile
            c.execute(
                "UPDATE index_documents SET ragflow_doc_id='replaced' WHERE version_id=?",
                (r["version_id"],),
            )
        return real(*a, **k)

    monkeypatch.setattr(fake_rf, "list_chunks", reindexed)
    with pytest.raises(LibraryError) as e:
        dossiers.save_dossier(
            lib, LABEL, "survey", cite(F.PRESENT[0][0], f"{ARX}v3"), cutoff_date="2026-12-01",
            checkpoint=True,
        )  # fmt: skip
    assert e.value.code == "stale_checkpoint"
    assert dossiers.list_dossiers(lib)["dossiers"] == []


def test_a_checkpoint_is_bound_to_the_exact_bytes(lib: Library, tmp_path: Path) -> None:
    f = tmp_path / "s.md"
    f.write_bytes(b"# Survey\r\nNo citations.\r\n")
    out = audit.audit_files(lib, [f], checkpoint=True)
    saved = dossiers.save_dossier(
        lib, LABEL, "survey", f.read_text(encoding="utf-8"), cutoff_date="2026-12-01",
        checkpoint=True,
    )  # fmt: skip
    assert out["files"][0]["digest"] == saved["digest"]  # what save stores is what was checked
    f.write_text("# Survey\nNo citations, changed.\n")
    assert audit.audit_files(lib, [f], checkpoint=True)["files"][0]["digest"] != saved["digest"]


# -- per-citation version pins -----------------------------------------------------------------------
def test_v1_and_v3_are_checked_against_their_own_text(
    lib: Library, fake_rf: FakeRagflow, v1_bytes: bytes, v3_bytes: bytes
) -> None:
    a = ingest(lib, v1_bytes, f"{ARX}v1")
    b = ingest(lib, v3_bytes, f"{ARX}v3")
    v1, v3 = a["version_id"], b["version_id"]
    retrieval.read_paper(lib, a["paper_id"], version_id=v1, source="native", project=LABEL)
    text = "\n".join(
        [
            cite(F.V3_ONLY, f"{ARX}v3", 3),
            cite(F.V1_ONLY, f"{ARX}v1", 3),
            cite(F.V3_ONLY, f"{ARX}v1", 3),  # cited against the wrong revision
            cite(F.V1_ONLY, f"{ARX}v3", 3),
            cite(F.PRESENT[0][0], f"{ARX}v3", 1),  # a repeated selector
        ]
    )
    out = audit.audit_text(lib, text, project=LABEL, evidence_mode="local_only")
    got = [(q["selector"], q["state"], q["checked_version_id"]) for q in out["quotes"]]
    assert got == [
        (f"{ARX}v3", "verified", v3),
        (f"{ARX}v1", "verified", v1),
        (f"{ARX}v1", "pending", v1),  # never "verified" from v3's text
        (f"{ARX}v3", "pending", v3),
        (f"{ARX}v3", "verified", v3),
    ]
    sels = {s["selector"]: s for s in out["selectors"]}
    assert sels[f"{ARX}v1"]["read_scope"] == "sections" and sels[f"{ARX}v3"]["read_scope"] is None
    assert len(sels[f"{ARX}v3"]["occurrences"]) == 3
    assert (
        out["summary"]["read_scopes"]["sections"] == 1
        and out["summary"]["read_scopes"]["none"] == 1
    )
    saved = dossiers.save_dossier(
        lib, LABEL, "survey", text, cutoff_date="2026-12-01", evidence_mode="local_only"
    )
    d = dossiers.get_dossier(lib, LABEL, "survey", saved["revision"], evidence_mode="local_only")
    rows = {c["ref"]: c for c in d["citations"]}
    assert rows[f"{ARX}v1"]["version_id"] == v1 and rows[f"{ARX}v3"]["version_id"] == v3
    assert rows[f"{ARX}v3"]["detail"]["checked"] and rows[f"{ARX}v3"]["detail"]["pinned"]
    assert rows[f"{ARX}v3"]["detail"]["quotes"] == {"verified": 2, "pending": 1}
    # with v1's complete index, the wrong-revision quote is a conclusive (strict) miss for v1
    index_version(lib, fake_rf, v1, page_chunks("v1"))
    strict = audit.audit_text(lib, text, checkpoint=True)
    assert [p["line"] for p in strict["problems"] if p["kind"] == "quote_not_found"] == [3]


def test_missing_ambiguous_contradictory_and_unpinned_selectors(
    lib: Library, fake_rf: FakeRagflow, v1_bytes: bytes, v3_bytes: bytes
) -> None:
    a = ingest(lib, v1_bytes, f"{ARX}v1")
    b = ingest(lib, v3_bytes, f"{ARX}v3")
    index_version(lib, fake_rf, a["version_id"], page_chunks("v1"))  # only v1 is indexed
    other = ingest(lib, F.sparse_pdf(), "arxiv:2402.99999v1", extract=False)
    text = "\n".join(
        [
            cite(F.V3_ONLY, f"{ARX}v2", 3),  # not archived: unresolved, the quote pending
            cite(F.V3_ONLY, ARX, 3),  # unpinned: the newest edition, though only v1 is indexed
            cite(F.V3_ONLY, f"{ARX}v1, version_id={b['version_id']}", 3),  # contradictory
            cite(F.V3_ONLY, f"{ARX}, version_id={other['version_id']}", 3),  # another paper's
            cite(F.V3_ONLY, f"{ARX}, version_id={b['version_id']}", 3),  # an explicit token
        ]
    )
    out = audit.audit_text(lib, text, checkpoint=True)
    by_line = {q["line"]: q for q in out["quotes"]}
    assert by_line[1]["state"] == "pending" and by_line[1]["detail"]["reason"] == "pin_not_archived"
    assert by_line[2]["state"] == "verified" and by_line[2]["checked_version_id"] == b["version_id"]
    assert by_line[3]["state"] == "unverifiable" and by_line[4]["state"] == "unverifiable"
    assert by_line[5]["state"] == "verified" and by_line[5]["checked_version_id"] == b["version_id"]
    kinds = [(p["kind"], p["line"], p["strict"]) for p in out["problems"]]
    assert ("citation_pin_unresolved", 1, False) in kinds
    assert ("quote_version_unpinned", 2, False) in kinds
    assert ("citation_pin_invalid", 3, True) in kinds and ("citation_pin_invalid", 4, True) in kinds
    assert "quote_not_found" not in [k for k, _, _ in kinds]  # never strict on an older version
    facts = audit._paper_facts(lib, lib.registry.get_paper(a["paper_id"]))
    assert facts["latest_version_id"] == b["version_id"] and not facts["indexed"]
    # a second archive under the label v3 with other bytes makes the label ambiguous
    ingest(lib, F.image_only_pdf(), f"{ARX}v3", extract=False)
    amb = audit.audit_text(lib, cite(F.V3_ONLY, f"{ARX}v3", 3), evidence_mode="local_only")
    [p] = [p for p in amb["problems"] if p["kind"] == "citation_pin_invalid"]
    assert p["reason"] == "ambiguous_pin" and p["strict"]
    pinned = audit.audit_text(
        lib,
        cite(F.V3_ONLY, f"{ARX}v3, version_id={b['version_id']}", 3),
        evidence_mode="local_only",
    )
    assert pinned["quotes"][0]["state"] == "verified"  # the token resolves the ambiguity


def test_an_abstract_match_is_not_a_check_of_a_version(
    lib: Library, fake_rf: FakeRagflow, tmp_path: Path
) -> None:
    from tests.unit.test_novelty import ABSTRACT, index_version, make_paper

    pid, vid = make_paper(lib, "2401.00001")
    quote = " ".join(ABSTRACT.split()[:8])
    # no full text of the pinned version: pending, with the abstract match as context only
    out = audit.audit_text(lib, cite(quote, "arxiv:2401.00001v1", 9), evidence_mode="local_only")
    [q] = out["quotes"]
    assert q["state"] == "pending" and q["detail"]["abstract_match"]["version_specific"] is False
    assert q["checked_version_id"] is None  # selected, but no text of it was searched
    # an unpinned legacy citation without any full-text result keeps the abstract fallback
    out = audit.audit_text(lib, cite(quote, "arxiv:2401.00001", 9), evidence_mode="local_only")
    [q] = out["quotes"]
    assert q["state"] == "verified" and q["detail"]["source"] == "abstract"
    assert q["checked_version_id"] is None and q["detail"]["version_specific"] is False
    # the complete index of the pinned version lacks it: the conclusive miss stands (strict)
    index_version(lib, fake_rf, vid)
    text = cite(quote, "arxiv:2401.00001v1", 9)
    out = audit.audit_text(lib, text, checkpoint=True)
    [q] = out["quotes"]
    assert q["state"] == "not_found" and q["checked_version_id"] == vid
    assert q["detail"]["abstract_match"]["state"] == "verified"
    assert "quote_not_found" in {p["kind"] for p in out["problems"] if p["strict"]}
    with pytest.raises(LibraryError) as e:
        dossiers.save_dossier(
            lib, "domain-b.abs", "survey", text, cutoff_date="2026-01-01",
            confirmed=True, checkpoint=True,
        )  # fmt: skip
    assert e.value.code == "audit_failed"


# -- stored results are monotone; both arrival orders ------------------------------------------------
def test_native_first_then_index(lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    pid, vid = r["paper_id"], r["version_id"]
    claims(lib)
    e = evidence(lib, pid, vid, F.PRESENT[1][0], evidence_mode="local_only")
    assert e["quote_state"] == "pending" and e["quote_detail"]["reason"] == "native_text_not_ready"
    Worker(lib, types=["native_extract"]).run_once()  # publication re-checks it, locally
    row = novelty.get_novelty_state(lib, "demo", evidence_mode="local_only")["evidence"][0]
    assert row["quote_state"] == "verified" and row["quote_source"] == "native"
    index_version(lib, fake_rf, vid, page_chunks())
    novelty.verify_pending_for_version(lib, vid)
    row = novelty.get_novelty_state(lib, "demo")["evidence"][0]
    assert row["quote_state"] == "verified" and row["quote_source"] == "native"  # not rechecked


def test_index_first_then_native_upgrades_only_with_a_positive(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes
) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    pid, vid = r["paper_id"], r["version_id"]
    index_version(lib, fake_rf, vid, page_chunks(drop=("demon", "strated")))
    claims(lib)
    lost = evidence(lib, pid, vid, F.PRESENT[3][0])  # the index lost this sentence
    absent = evidence(lib, pid, vid, F.ABSENT[0])
    assert lost["quote_state"] == "not_found" and absent["quote_state"] == "not_found"
    Worker(lib, types=["native_extract"]).run_once()
    rows = {
        e["evidence_id"]: e
        for e in novelty.get_novelty_state(lib, "demo", evidence_mode="local_only")["evidence"]
    }
    assert rows[lost["evidence_id"]]["quote_state"] == "verified"
    assert (
        rows[absent["evidence_id"]]["quote_state"] == "not_found"
    )  # a native miss changes nothing
    with lib.registry.read() as c:
        detail = json.loads(
            c.execute(
                "SELECT quote_detail_json FROM novelty_evidence WHERE evidence_id=?",
                (lost["evidence_id"],),
            ).fetchone()[0]
        )
    assert detail["source"] == "native" and detail["previous"]["state"] == "not_found"


def test_simultaneous_callbacks_never_downgrade(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes
) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    pid, vid = r["paper_id"], r["version_id"]
    claims(lib)
    ids = [
        evidence(lib, pid, vid, q, evidence_mode="local_only")["evidence_id"]
        for q, _ in F.PRESENT[:6]
    ]
    index_version(lib, fake_rf, vid, page_chunks(drop=("Confidence-gated",)))
    Worker(lib, types=["native_extract"]).run_once()
    errors: list[BaseException] = []

    def hammer(fn: Any) -> None:
        try:
            for _ in range(5):
                fn()
        except BaseException as e:  # noqa: BLE001
            errors.append(e)

    threads = [
        threading.Thread(
            target=hammer,
            args=(lambda: native_text.recheck_after_publication(lib, version(lib, vid)["digest"]),),
        ),
        threading.Thread(
            target=hammer, args=(lambda: novelty.verify_pending_for_version(lib, vid),)
        ),
        threading.Thread(
            target=hammer,
            args=(lambda: novelty.verify_pending(lib, states=("pending", "not_found")),),
        ),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    with lib.registry.read() as c:
        states = {
            row[0]: row[1]
            for row in c.execute("SELECT evidence_id, quote_state FROM novelty_evidence")
        }
    assert all(states[i] == "verified" for i in ids)


def test_index_failure_and_cache_loss_never_erase_a_verification(
    lib: Library, v3_bytes: bytes
) -> None:
    r = ingest(lib, v3_bytes)
    pid, vid = r["paper_id"], r["version_id"]
    claims(lib)
    good = evidence(lib, pid, vid, F.PRESENT[1][0], evidence_mode="local_only")
    assert good["quote_state"] == "verified"
    with lib.registry.write() as c:  # the index job failed for good
        c.execute("UPDATE jobs SET state='permanent_failure' WHERE job_id=?", (r["index_job_id"],))
    miss = evidence(lib, pid, vid, F.ABSENT[2])
    assert miss["quote_state"] == "pending"
    assert miss["quote_detail"]["reason"] == "native_miss_index_failed"
    shutil.rmtree(lib.cfg.native_dir)  # derived data is gone
    rows = {
        e["evidence_id"]: e
        for e in novelty.get_novelty_state(lib, "demo", evidence_mode="local_only")["evidence"]
    }
    assert rows[good["evidence_id"]]["quote_state"] == "verified"
    fresh = audit.audit_text(lib, cite(F.PRESENT[1][0], f"{ARX}v3"), evidence_mode="local_only")
    assert fresh["quotes"][0]["state"] == "pending"
    assert fresh["quotes"][0]["detail"]["reason"] == "native_cache_missing"
    assert native_text.backfill(lib)["requeued"] == 1
    Worker(lib, types=["native_extract"]).run_once()
    again = audit.audit_text(lib, cite(F.PRESENT[1][0], f"{ARX}v3"), evidence_mode="local_only")
    assert again["quotes"][0]["state"] == "verified"


def test_an_index_failure_reported_by_ragflow_leaves_quotes_pending(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    index_version(lib, fake_rf, r["version_id"], page_chunks())

    def down(*a: Any, **k: Any) -> Any:
        raise RagflowError("GET chunks: HTTP 503", status=503, retryable=True)

    monkeypatch.setattr(fake_rf, "list_chunks", down)
    claims(lib)
    e = evidence(lib, r["paper_id"], r["version_id"], F.ABSENT[0])
    assert e["quote_state"] == "pending" and e["quote_detail"]["reason"] == "ragflow_unavailable"
