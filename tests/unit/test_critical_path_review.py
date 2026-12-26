"""Regression tests for the first cross-model review of the critical-path work: incomplete
checkpoints, explicit pins, resolution changes during an audit, evidence write merging, wall-clock
deadlines, duplicate saves, worker lanes, the native cache under I/O errors and corruption, the
progress snapshot, review booleans, stored pins and matcher memory."""

from __future__ import annotations

import contextlib
import errno
import json
import socket
import threading
import time
import tracemalloc
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agent_native_research_library import (
    audit,
    cli,
    dossiers,
    native_child,
    native_text,
    novelty,
    progress,
    quotes,
    retrieval,
    worker,
)
from agent_native_research_library.identifiers import TEXT_ID_RE, paper_identifier
from agent_native_research_library.ingest import Retry
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowClient, RagflowError
from agent_native_research_library.worker import Worker
from tests import native_fixtures as F
from tests.conftest import FakeRagflow, submit_pdf
from tests.unit.test_native_evidence import (
    ARX,
    cite,
    claims,
    evidence,
    hung_server,
    page_chunks,
)
from tests.unit.test_native_extraction import ingest, version
from tests.unit.test_novelty import index_version, make_paper
from tests.unit.test_release_b import review

LABEL = "domain-b.round1"
DAY = "2026-12-01"
runner = CliRunner()
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def v3_bytes() -> bytes:
    return F.paper_pdf("v3")


@pytest.fixture(scope="module")
def v1_bytes() -> bytes:
    return F.paper_pdf("v1")


def strict_kinds(out: dict[str, Any]) -> set[str]:
    return {p["kind"] for p in out["problems"] if p["strict"]}


# -- H1: a positive never certifies an incomplete checkpoint -----------------------------------------
def _unavailable(*a: Any, **k: Any) -> Any:
    raise RagflowError("503 service unavailable", retryable=True)


def _partial(real: Any) -> Any:
    def listing(*a: Any, **k: Any) -> Any:
        chunks, total = real(*a, **k)
        return chunks[:-1], total - 1  # a listing that ends early (fewer than chunk_count)

    return listing


@pytest.mark.parametrize(
    ("native", "failure"),
    [(True, "unavailable"), (True, "partial"), (False, "partial")],
)
def test_a_positive_never_certifies_an_incomplete_checkpoint(
    lib: Library,
    fake_rf: FakeRagflow,
    v3_bytes: bytes,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    native: bool,
    failure: str,
) -> None:
    r = ingest(lib, v3_bytes, extract=native)
    index_version(lib, fake_rf, r["version_id"], page_chunks())
    real = fake_rf.list_chunks
    monkeypatch.setattr(
        fake_rf, "list_chunks", _unavailable if failure == "unavailable" else _partial(real)
    )
    quote = F.PRESENT[1][0]
    text = cite(quote, f"{ARX}v3") + "\n"
    out = audit.audit_text(lib, text, checkpoint=True)
    [q] = out["quotes"]
    assert q["state"] == "verified"  # the hit itself stands ...
    if native:
        assert q["detail"]["source"] == "native"
    else:
        assert q["detail"]["source"] == "index" and q["detail"]["index_complete"] is False
    ck = out["summary"]["checkpoint"]  # ... but the consultation is incomplete
    assert not ck["complete"] and [i["version_id"] for i in ck["incomplete"]] == [r["version_id"]]
    assert "checkpoint_incomplete" in strict_kinds(out)
    with pytest.raises(LibraryError) as e:
        dossiers.save_dossier(
            lib, LABEL, "survey", text, cutoff_date=DAY, confirmed=True, checkpoint=True
        )
    assert e.value.code == "checkpoint_incomplete"
    assert dossiers.list_dossiers(lib)["dossiers"] == []
    f = tmp_path / "s.md"
    f.write_text(text)
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    res = runner.invoke(cli.app, ["audit", str(f), "--checkpoint"])
    assert res.exit_code == 1 and "checkpoint_incomplete" in res.output


def test_a_complete_listing_and_a_native_hit_complete_the_checkpoint(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes
) -> None:
    r = ingest(lib, v3_bytes)
    index_version(lib, fake_rf, r["version_id"], page_chunks())
    out = audit.audit_text(lib, cite(F.PRESENT[1][0], f"{ARX}v3"), checkpoint=True)
    [q] = out["quotes"]
    assert q["state"] == "verified" and q["detail"]["index"] == "verified"
    assert out["summary"]["checkpoint"]["complete"] and out["summary"]["strict_problems"] == 0
    assert [x["source"] for x in q["detail"]["examined"]] == ["native", "index"]


# -- H4: explicit pins bind wherever they are written ------------------------------------------------
def test_explicit_pins_bind_in_prose_brackets_and_references(
    lib: Library, v1_bytes: bytes, v3_bytes: bytes
) -> None:
    v1 = ingest(lib, v1_bytes, f"{ARX}v1")["version_id"]
    v3 = ingest(lib, v3_bytes, f"{ARX}v3")["version_id"]
    text = (
        f"The optimizer in {ARX}, version_id={v1} differs.\n\n"
        "## References\n\n"
        f"[1] A. Author. The paper. {ARX} version_id={v3}.\n"
    )
    out = audit.audit_text(lib, text, evidence_mode="local_only")
    sels = {s["selector"]: s for s in out["selectors"]}
    assert sels[f"{ARX}@{v1}"]["version_id"] == v1 and sels[f"{ARX}@{v1}"]["pinned"]
    assert sels[f"{ARX}@{v3}"]["version_id"] == v3
    assert {o["kind"] for o in sels[f"{ARX}@{v3}"]["occurrences"]} == {"reference"}
    assert not strict_kinds(out)


@pytest.mark.parametrize(
    ("bracket", "reason"),
    [
        ("{ARX}, version_id=zzz, p. 1", "malformed_pin"),
        ("{ARX}, version_id=, p. 1", "malformed_pin"),
        ("{ARX}, version_id={v1}, version_id={v3}, p. 1", "conflicting_pins"),
    ],
)
def test_malformed_and_conflicting_pins_are_strict_errors(
    lib: Library, v1_bytes: bytes, v3_bytes: bytes, bracket: str, reason: str
) -> None:
    v1 = ingest(lib, v1_bytes, f"{ARX}v1")["version_id"]
    v3 = ingest(lib, v3_bytes, f"{ARX}v3")["version_id"]
    sel = bracket.format(ARX=ARX, v1=v1, v3=v3)
    out = audit.audit_text(lib, f'"{F.PRESENT[1][0]}" [{sel}]\n', evidence_mode="local_only")
    [s] = out["selectors"]
    assert s["error"] == reason and s["version_id"] is None
    assert "citation_pin_invalid" in strict_kinds(out)
    [q] = out["quotes"]
    assert q["checked_version_id"] is None


def test_a_pin_belongs_to_the_identifier_it_follows() -> None:
    text = "[arxiv:2401.00001, version_id=" + "a" * 32 + "; doi:10.5555/example.2024.1]"
    ids = audit._ids_in(text)
    pins = audit._pins_by_position(text, ids)
    assert [pins[a] for _, a, _ in ids] == [["a" * 32], []]
    prose = "arxiv:2401.00001 is fast. Later: version_id=" + "b" * 32
    ids = audit._ids_in(prose)
    assert audit._pins_by_position(prose, ids)[ids[0][1]] == []  # not adjacent: not its pin


def test_the_skill_citation_example_parses() -> None:
    body = (ROOT / "skills/deep-research/SKILL.md").read_text()
    start = body.index("`[doi:")
    example = body[start + 1 : body.index("`", start + 1)]
    [m] = list(TEXT_ID_RE.finditer(example))
    assert paper_identifier(m.group(0)) is not None
    assert audit._PIN.search(example) is not None


# -- H5: a resolution change during the audit refuses the save ----------------------------------------
@pytest.mark.parametrize("checkpoint", [False, True])
def test_a_new_version_during_the_audit_refuses_the_save(
    lib: Library, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch, checkpoint: bool
) -> None:
    r = ingest(lib, v3_bytes)
    text = cite(F.PRESENT[1][0], ARX) + "\n"  # unpinned: resolved to the newest archived version
    real = audit._check_quote
    fired: list[bool] = []

    def racing(*a: Any, **k: Any) -> Any:
        if not fired:
            fired.append(True)  # another session archives a new version meanwhile
            lib.registry.ensure_pending_version(r["paper_id"], "arxiv", "v4", None, {})
        return real(*a, **k)

    monkeypatch.setattr(audit, "_check_quote", racing)
    with pytest.raises(LibraryError) as e:
        dossiers.save_dossier(lib, LABEL, "survey", text, cutoff_date=DAY, checkpoint=checkpoint)
    assert e.value.code == ("stale_checkpoint" if checkpoint else "stale_audit")
    assert dossiers.list_dossiers(lib)["dossiers"] == []
    saved = dossiers.save_dossier(lib, LABEL, "survey", text, cutoff_date=DAY)  # nothing races
    assert saved["revision"] == 1


# -- H6: evidence writes merge by precedence -----------------------------------------------------------
def _pending_row(lib: Library) -> str:
    pid, _ = make_paper(lib, abstract=None)
    claims(lib)
    row = novelty.save_evidence(
        lib, project="demo", claim_id="C1", expected_claim_revision=1,
        paper_id=pid, excerpt=F.ABSENT[0],
        locator={"page": 1}, basis="fulltext", evidence_mode="local_only",
    )  # fmt: skip
    assert row["quote_state"] == "pending"
    return str(row["evidence_id"])


def _stored(lib: Library, eid: str) -> tuple[str, dict[str, Any]]:
    with lib.registry.read() as c:
        r = c.execute(
            "SELECT quote_state, quote_detail_json FROM novelty_evidence WHERE evidence_id=?",
            (eid,),
        ).fetchone()
    return r[0], json.loads(r[1] or "null")


def _concurrent(lib: Library, eid: str, state: str, detail: dict[str, Any]) -> None:
    with lib.registry.write() as c:
        c.execute(
            "UPDATE novelty_evidence SET quote_state=?, quote_checked_at=?, quote_detail_json=? "
            "WHERE evidence_id=?",
            (state, "2099-01-01T00:00:00Z", json.dumps(detail), eid),
        )


@pytest.mark.parametrize(
    ("mine", "theirs", "final"),
    [
        ("verified", "not_found", "verified"),  # a positive wins over a concurrent negative
        ("not_found", "verified", "verified"),  # a negative never replaces a positive
        ("pending", "not_found", "not_found"),  # a weaker result never replaces a stronger one
        ("pending", "pending", "pending"),  # equally strong: the other writer's row stays
    ],
)
def test_a_concurrent_write_is_merged_by_precedence(
    lib: Library, monkeypatch: pytest.MonkeyPatch, mine: str, theirs: str, final: str
) -> None:
    eid = _pending_row(lib)

    def check(lib_: Library, row: Any, cache: Any) -> Any:
        _concurrent(lib, eid, theirs, {"source": "index", "reason": "theirs", "against": "x"})
        return mine, {"source": "native", "reason": "mine"}

    monkeypatch.setattr(novelty, "_check", check)
    novelty.verify_evidence_row(lib, eid)
    state, detail = _stored(lib, eid)
    assert state == final
    if mine == "verified":
        assert detail["reason"] == "mine" and detail["previous"]["state"] == "not_found"
    else:
        assert detail["reason"] == "theirs"


def test_callbacks_and_the_cli_reach_every_row_beyond_a_batch(
    lib: Library, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(novelty, "BATCH", 5)
    r = ingest(lib, v3_bytes, extract=False)
    pid, vid = r["paper_id"], r["version_id"]
    n = 12
    novelty.save_claims(
        lib,
        "demo",
        [
            {"claim_id": f"C{i}", "kind": "mechanism", "text": "Gate.", "conditions": ["a"]}
            for i in range(n)
        ],
    )
    for i in range(n):
        evidence(lib, pid, vid, F.PRESENT[1][0], claim_id=f"C{i}", evidence_mode="local_only")
        evidence(lib, pid, vid, F.ABSENT[0], claim_id=f"C{i}", evidence_mode="local_only")
    # the publication callback checks every row of the version, in batches of 5
    Worker(lib, types=["native_extract"]).run_once([r["native_job_id"]])
    with lib.registry.read() as c:
        states = dict(
            c.execute(
                "SELECT quote_state, COUNT(*) FROM novelty_evidence GROUP BY quote_state"
            ).fetchall()
        )
    assert states == {"verified": n, "pending": n}
    # the CLI pages with --limit / --after over the rows that stay pending
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    seen, after = 0, None
    for _ in range(5):
        args = ["novelty", "verify", "--evidence-mode", "local_only", "--limit", "5", "--json"]
        res = runner.invoke(cli.app, args + (["--after", after] if after else []))
        assert res.exit_code == 0, res.output
        out = json.loads(res.output)
        seen += out["checked"]
        after = out["next_after"]
        if after is None:
            break
    assert seen == n and after is None
    with pytest.raises(LibraryError):
        novelty.verify_pending(lib, after="not a cursor")


# -- H7: wall-clock deadlines and the back-off -----------------------------------------------------------
@contextlib.contextmanager
def trickling_server() -> Iterator[str]:
    """Answers every request with headers, then one body byte every 50 ms (a read timeout per
    read never fires)."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)
    srv.settimeout(0.05)
    stop = threading.Event()

    def serve(conn: socket.socket) -> None:
        with contextlib.suppress(OSError):
            conn.recv(65536)
            conn.sendall(
                b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                b"Content-Length: 100000\r\n\r\n"
            )
            while not stop.is_set():
                conn.sendall(b" ")
                time.sleep(0.05)
        conn.close()

    def accept() -> None:
        while not stop.is_set():
            try:
                conn = srv.accept()[0]
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=serve, args=(conn,), daemon=True).start()

    t = threading.Thread(target=accept, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.getsockname()[1]}"
    finally:
        stop.set()
        t.join(2)
        srv.close()


def test_a_trickling_listing_cannot_outlive_the_checkpoint_deadline(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    index_version(lib, fake_rf, r["version_id"], page_chunks())
    monkeypatch.setattr(audit, "CHECKPOINT_DEADLINE_S", 1.0)
    with trickling_server() as url:
        client = RagflowClient(url, "test-key", timeout=0.5)  # each read arrives within 0.5 s
        monkeypatch.setattr(lib, "_ragflow", client)
        started = time.monotonic()
        out = audit.audit_text(lib, cite(F.PRESENT[1][0], f"{ARX}v3"), checkpoint=True)
        elapsed = time.monotonic() - started
        client.close()
    assert elapsed < 2.5
    ck = out["summary"]["checkpoint"]
    assert not ck["complete"] and ck["incomplete"][0]["reason"] == "deadline_exhausted"


def test_save_evidence_has_a_deadline_and_reads_back_off(
    lib: Library, fake_rf: FakeRagflow, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, v3_bytes)  # native text: the absent quote is a native miss
    pid, vid = r["paper_id"], r["version_id"]
    index_version(lib, fake_rf, vid, page_chunks())
    claims(lib)
    monkeypatch.setattr(novelty, "CHECKPOINT_DEADLINE_S", 0.5)
    with hung_server() as url:
        client = RagflowClient(url, "test-key", timeout=60.0)
        monkeypatch.setattr(lib, "_ragflow", client)
        started = time.monotonic()
        row = evidence(lib, pid, vid, F.ABSENT[0])  # available_index by default
        assert time.monotonic() - started < 2.0
        client.close()
    assert row["quote_state"] == "pending"
    detail = row["quote_detail"]
    assert detail["reason"] == "native_miss"  # the displayed reason hides the outage ...
    assert novelty._network(detail)  # ... which the back-off still sees
    calls: list[str] = []

    def counting(*a: Any, **k: Any) -> Any:
        calls.append("list")
        raise RagflowError("down", retryable=True)

    monkeypatch.setattr(fake_rf, "list_chunks", counting)
    monkeypatch.setattr(lib, "_ragflow", fake_rf)
    novelty.get_novelty_state(lib, "demo")  # a read within the back-off: local check only
    assert calls == []


# -- M1: a duplicate save never answers a stronger request -------------------------------------------
def test_a_repeated_save_is_new_work_when_more_is_asked(lib: Library) -> None:
    text = "# Survey\n\nNo citations.\n"
    draft = dossiers.save_dossier(
        lib, LABEL, "survey", text, cutoff_date=DAY, evidence_mode="local_only"
    )
    assert draft["revision"] == 1
    ck = dossiers.save_dossier(lib, LABEL, "survey", text, cutoff_date=DAY, checkpoint=True)
    assert ck["revision"] == 2 and not ck.get("duplicate")  # the checkpoint ran and is stored
    again = dossiers.save_dossier(lib, LABEL, "survey", text, cutoff_date=DAY, checkpoint=True)
    assert again["duplicate"] and again["revision"] == 2
    weaker = dossiers.save_dossier(
        lib, LABEL, "survey", text, cutoff_date=DAY, evidence_mode="local_only"
    )
    assert weaker["duplicate"] and weaker["revision"] == 2
    rec = review(lib, ck["digest"])
    linked = dossiers.save_dossier(
        lib, LABEL, "survey", text, cutoff_date=DAY, checkpoint=True, review_id=rec["review_id"]
    )
    assert linked["duplicate"] and linked["review_link"]["relation"] == "reviewed_input"
    got = dossiers.get_dossier(lib, LABEL, "survey", 2)
    assert got["reviews"]["state"] == "reviewed_input"


def test_a_strict_repeat_of_bytes_with_strict_problems_is_refused(
    lib: Library, v3_bytes: bytes
) -> None:
    ingest(lib, v3_bytes)
    text = cite(F.PRESENT[1][0], f"{ARX}, version_id=zzz") + "\n"
    first = dossiers.save_dossier(lib, LABEL, "survey", text, cutoff_date=DAY)
    assert first["audit"]["strict_problems"] > 0
    with pytest.raises(LibraryError) as e:
        dossiers.save_dossier(lib, LABEL, "survey", text, cutoff_date=DAY, strict=True)
    assert e.value.code == "audit_failed"


# -- M4: the import cap holds after the local run cap ------------------------------------------------
def test_a_long_lived_mixed_worker_never_starves_native_work(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg = lib.registry
    real = reg.enqueue_job

    def later(type_: str, key: str, payload: Any, project: Any = None, delay_s: float = 0) -> Any:
        # the index lane is owed a turn but has nothing due (its jobs wait an hour)
        return real(
            type_, key, payload, project=project, delay_s=3600 if type_ == "index" else delay_s
        )

    monkeypatch.setattr(reg, "enqueue_job", later)
    for i in range(6):
        pdf = F.lines_pdf([[f"Distinct document number {i} for the worker lane test."]])
        submit_pdf(lib, f"arxiv:2402.{20000 + i}v1", data=pdf)
    w = Worker(lib, types=["survey_import", "native_extract", "index"])
    w._local_in_row = worker.LOCAL_RUN_CAP  # it has run local work for a long time
    order: list[str] = []
    for t, h in list(w.handlers.items()):

        def wrap(*a: Any, _h: Any = h, _t: str = t, **k: Any) -> Any:
            order.append(_t)
            return _h(*a, **k)

        w.handlers[t] = wrap
    for _ in range(6):
        assert w.run_once()
    assert order[: worker.IMPORT_RUN_CAP] == ["survey_import"] * worker.IMPORT_RUN_CAP
    assert order[worker.IMPORT_RUN_CAP] == "native_extract"


# -- M5: cache I/O errors in the child retry ------------------------------------------------------------
@pytest.mark.parametrize(
    ("err", "kind"), [(errno.ENOSPC, "cache_io"), (errno.EFBIG, "resource_limit")]
)
def test_a_cache_write_error_in_the_child_is_reported_by_kind(
    lib: Library,
    v3_bytes: bytes,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    err: int,
    kind: str,
) -> None:
    src = tmp_path / "p.pdf"
    src.write_bytes(v3_bytes)
    out = tmp_path / "out"
    out.mkdir()

    def full(path: Path, data: bytes) -> None:
        raise OSError(err, "injected")

    monkeypatch.setattr(native_child, "_limits", lambda settings: None)  # not on the test process
    monkeypatch.setattr(native_child, "_write", full)
    code = native_child.main([str(src), str(out), json.dumps(native_text.settings(lib))])
    assert code == 4 and json.loads(capsys.readouterr().out)["error"] == kind


def test_a_cache_write_error_retries_and_the_replay_publishes(
    lib: Library, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, v3_bytes, extract=False)
    job = lib.registry.get_job(r["native_job_id"])
    real = native_text._run_child
    monkeypatch.setattr(
        native_text,
        "_run_child",
        lambda argv, t: (4, json.dumps({"ok": False, "error": "cache_io", "detail": "28"}), ""),
    )
    with pytest.raises(Retry) as e:
        native_text.handle_native_extract(lib, job)
    assert e.value.code == "native_cache_io"
    monkeypatch.setattr(native_text, "_run_child", real)
    assert native_text.handle_native_extract(lib, job)["state"] == "ready"


# -- M6: same-size corruption of the current build -------------------------------------------------------
def test_same_size_corruption_falls_back_and_is_replaced(lib: Library, v3_bytes: bytes) -> None:
    r = ingest(lib, v3_bytes)
    pid, vid = r["paper_id"], r["version_id"]
    v = version(lib, vid)
    old = native_text.load(lib, v["digest"])
    assert old is not None
    object.__setattr__(lib.cfg.native, "max_page_chars", 150_000)  # a new build
    native_text.extract(lib, v)
    cur = native_text.load(lib, v["digest"])
    assert cur is not None and cur.current and cur.generation != old.generation
    page = cur.root / cur.manifest["pages"][1]["file"]
    data = page.read_bytes()
    page.chmod(0o600)
    page.write_bytes(data[::-1])  # same size, other bytes
    page.chmod(0o400)
    served = native_text.load(lib, v["digest"])
    assert served is not None and served.generation == old.generation and not served.current
    st = native_text.status(lib, v)
    assert st["state"] == "ready" and st["build_current"] is False and "next_action" in st
    read = retrieval.read_paper(lib, pid, version_id=vid, source="native", page=2)
    assert read["text_source"] == "native" and "Training uses AdamW" in read["text"]
    assert native_text.backfill(lib)["current"] == 0  # the corrupt current build is not current
    assert native_text.extract(lib, v).get("reused") is not True  # it is extracted again
    fixed = native_text.load(lib, v["digest"])
    assert fixed is not None and fixed.current


# -- M7: progress resolves the jobs in its snapshot --------------------------------------------------------
def test_progress_names_the_current_build_job_and_the_integrity(
    lib: Library, v3_bytes: bytes
) -> None:
    r = submit_pdf(lib, "arxiv:2402.12345v3", project=LABEL, data=v3_bytes)
    with lib.registry.read() as c:
        sid = c.execute(
            "SELECT submission_id FROM survey_items WHERE job_id=?", (r["job_id"],)
        ).fetchone()[0]
    Worker(lib, types=["survey_import"]).run_once()
    Worker(lib, types=["native_extract"]).run_once()
    first = lib.registry.get_job(r["job_id"])["result"]["native_job_id"]
    [item] = progress.get_progress(lib, LABEL, submission_ids=[sid])["items"]
    assert item["integrity"] == "ok"
    nat = item["native"]
    assert (nat["state"], nat["build_current"]) == ("ready", True)
    assert nat["job_id"] == nat["import_job_id"] == first
    object.__setattr__(lib.cfg.native, "max_page_chars", 150_000)  # a new build, not yet run
    [item] = progress.get_progress(lib, LABEL, submission_ids=[sid])["items"]
    assert (item["native"]["state"], item["native"]["build_current"]) == ("ready", False)
    native_text.backfill(lib)
    [item] = progress.get_progress(lib, LABEL, submission_ids=[sid])["items"]
    nat = item["native"]
    assert nat["job_id"] != first and nat["job_state"] == "queued"
    assert nat["import_job_id"] == first
    native_text.revoke(lib, version(lib, item["version_id"])["digest"])  # no entry served now
    [item] = progress.get_progress(lib, LABEL, submission_ids=[sid])["items"]
    nat = item["native"]
    assert (nat["state"], nat["job_state"]) == ("pending", "queued")  # one job, one snapshot


# -- M8: review booleans are booleans ------------------------------------------------------------------------
@pytest.mark.parametrize("flag", ["role_attributed", "allow_scout", "host_scout_permitted"])
def test_review_flags_must_be_json_booleans(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    with pytest.raises(LibraryError) as e:
        review(lib, "a" * 64, **{flag: "false"})
    assert e.value.code == "invalid_argument"
    body = {
        "project": LABEL,
        "inputs": [{"name": "survey.md", "digest": "a" * 64}],
        "status": "completed",
        "session_model": "claude-opus-5-5",
        "reviewer_model": "gpt-6.3-astra",
        "identity_evidence": "reported model",
        "observed_models": ["gpt-6.3-astra"],
        flag: "false",
    }
    f = tmp_path / "review.json"
    f.write_text(json.dumps(body))
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    assert runner.invoke(cli.app, ["review", "record", "--file", str(f)]).exit_code == 1


# -- M9: every stored pin field must agree -------------------------------------------------------------------
@pytest.mark.parametrize("column", ["label", "cutoff_date"])
def test_a_tampered_stored_pin_field_breaks_the_pair(lib: Library, column: str) -> None:
    def pair(text: str) -> dict[str, Any]:
        s = dossiers.save_dossier(
            lib, LABEL, "survey", f"# S {text}\n", cutoff_date=DAY, confirmed=True, checkpoint=True
        )
        return dossiers.save_dossier(
            lib, LABEL, "problem_inventory", f"# I {text}\n", cutoff_date=DAY, confirmed=True,
            checkpoint=True, base_survey=f"{s['revision']}:{s['digest']}",
        )  # fmt: skip

    first = pair("one")
    second = pair("two")
    latest = dossiers.list_dossiers(lib, LABEL)["dossiers"][0]["latest_confirmed_pair"]
    assert latest["inventory"]["revision"] == second["revision"]
    value = "domain-b.other" if column == "label" else "2026-11-30"
    with lib.registry.write() as c:
        c.execute(
            f"UPDATE dossier_pins SET {column}=? WHERE dossier_id=?",  # noqa: S608 -- test column
            (value, second["dossier_id"]),
        )
    assert dossiers.get_dossier(lib, LABEL, "problem_inventory")["pair_state"] == "invalid_pin"
    latest = dossiers.list_dossiers(lib, LABEL)["dossiers"][0]["latest_confirmed_pair"]
    assert latest["inventory"]["revision"] == first["revision"]  # the previous valid pair


# -- M10: bounded matcher memory and page-selective reads ------------------------------------------------------
def test_matching_a_dense_document_keeps_a_compact_index() -> None:
    words = [f"w{i % 5000}x" for i in range(400_000)]  # ~2.8 MB of text, 400k tokens
    text = " ".join(words)
    quote = " ".join(words[350_000:350_020])
    tracemalloc.start()
    try:
        state, _ = quotes.find_in_text(quote, text)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert state == "verified"
    assert peak < 40 * len(text)  # a compact token index, not Python objects per token


def test_a_one_page_native_read_reads_only_that_page(
    lib: Library, v3_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, v3_bytes)
    read_pages: list[int] = []
    real = native_text.NativeText.page_text

    def spy(self: native_text.NativeText, n: int) -> str | None:
        read_pages.append(n)
        return real(self, n)

    monkeypatch.setattr(native_text.NativeText, "page_text", spy)
    out = retrieval.read_paper(
        lib, r["paper_id"], version_id=r["version_id"], source="native", page=3
    )
    assert out["text_source"] == "native" and out["coverage"]["pages_in_selection"] == [3]
    assert set(read_pages) == {3}


# -- M2: selection is not inspection; every occurrence is kept ------------------------------------------
def test_a_selected_but_unread_version_is_not_checked_and_occurrences_are_all_kept(
    lib: Library, v3_bytes: bytes
) -> None:
    r = ingest(lib, v3_bytes, extract=False)  # extraction queued, no index
    quote = F.PRESENT[1][0]
    out = audit.audit_text(lib, cite(quote, f"{ARX}v3"), evidence_mode="local_only")
    [q] = out["quotes"]
    assert q["state"] == "pending" and q["detail"]["reason"] == "native_text_not_ready"
    assert q["checked_version_id"] is None and q["detail"]["examined"] == []
    [sel] = out["selectors"]
    assert sel["version_id"] == r["version_id"] and not sel["checked"]  # selected, not checked
    Worker(lib, types=["native_extract"]).run_once([r["native_job_id"]])
    text = "".join(cite(quote, f"{ARX}v3", page=1) + "\n" for _ in range(51))
    saved = dossiers.save_dossier(
        lib, LABEL, "survey", text, cutoff_date=DAY, evidence_mode="local_only"
    )
    with lib.registry.read() as c:
        detail = json.loads(
            c.execute(
                "SELECT detail_json FROM dossier_citations WHERE dossier_id=?",
                (saved["dossier_id"],),
            ).fetchone()[0]
        )
    occ = detail["occurrences"]
    assert len(occ) == 51 and detail["checked"]
    assert {(o["page"], o["source"], o["checked_version_id"]) for o in occ} == {
        (1, "native", r["version_id"])
    }
    assert occ[0]["examined"][0]["source"] == "native"


# -- M5: short writes ------------------------------------------------------------------------------------
def test_write_all_finishes_a_short_write(monkeypatch: pytest.MonkeyPatch) -> None:
    written: list[bytes] = []

    def short(fd: int, data: Any) -> int:
        chunk = bytes(data[:3])  # at most three bytes per call
        written.append(chunk)
        return len(chunk)

    monkeypatch.setattr(native_child.os, "write", short)
    native_child.write_all(7, b"0123456789")
    assert b"".join(written) == b"0123456789" and len(written) == 4
