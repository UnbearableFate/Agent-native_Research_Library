"""Gate A, extraction side: native PDF text is extracted by the worker in a bounded subprocess,
published atomically, served from an immutable cache, and never launched from a read path."""

from __future__ import annotations

import json
import os
import shutil
import signal
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from agent_native_research_library import native_text, quotes, retrieval, service
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.schemas import JobState
from agent_native_research_library.worker import IMPORT_RUN_CAP, LOCAL_RUN_CAP, Worker
from tests import native_fixtures as F
from tests.conftest import FakeRagflow, submit_pdf


@pytest.fixture(scope="session")
def paper_bytes() -> bytes:
    return F.paper_pdf()


def ingest(
    lib: Library, data: bytes, ident: str = "arxiv:2402.12345v3", *, extract: bool = True
) -> dict[str, Any]:
    """Bind a PDF through survey intake (local lane only) and, optionally, extract its text."""
    r = submit_pdf(lib, ident, data=data)
    assert Worker(lib, types=["survey_import"]).run_once([r["job_id"]])
    result = lib.registry.get_job(r["job_id"])["result"]
    if extract:
        Worker(lib, types=["native_extract"]).run_once([result["native_job_id"]])
    return result


def version(lib: Library, vid: str) -> dict[str, Any]:
    v = lib.registry.get_version(vid)
    assert v is not None
    return v


def cache_dirs(lib: Library, digest: str) -> list[Path]:
    d = lib.cfg.native_dir / "pdfium" / digest[:2] / digest
    return sorted(p for p in d.iterdir()) if d.is_dir() else []


# -- the fixture and its rendered pages --------------------------------------------------------
def test_native_text_matches_every_rendered_line(lib: Library, paper_bytes: bytes) -> None:
    r = ingest(lib, paper_bytes)
    text = native_text.load(lib, version(lib, r["version_id"])["digest"])
    assert text is not None and text.current
    m = text.manifest
    assert m["page_count"] == 4 and m["engine"] == "pypdfium2" and not m["truncated"]
    for page, (left, right) in F.PAGES.items():
        page_text = text.page_text(page) or ""
        for line in left + right:  # each drawn line is on its own page, in the native text
            if len(line) >= 15:
                assert quotes.find_in_text(line, page_text)[0] == "verified", (page, line)
    assert "confidence threshold" in quotes.unicodedata.normalize("NFKC", text.page_text(1) or "")
    table = text.page_text(3) or ""
    assert all(cell in table for row in F.TABLE for cell in row)  # cells, order not guaranteed
    gaps = {p["page"]: p["gap"] for p in m["pages"]}
    assert gaps == {1: None, 2: None, 3: None, 4: "image_only"}
    assert m["pages"][3]["images"] >= 1 and m["pages"][3]["chars"] == 0
    for p in m["pages"]:  # page files are read-only once published
        if p.get("file"):
            assert (text.root / p["file"]).stat().st_mode & 0o222 == 0


def test_status_and_provenance_are_reported_with_the_intake(
    lib: Library, paper_bytes: bytes
) -> None:
    r = ingest(lib, paper_bytes, extract=False)
    assert r["native_state"] == "queued" and r["index_state"] == "queued"
    st = native_text.status(lib, version(lib, r["version_id"]))
    assert st["state"] == "pending" and st["reason"] == "native_text_not_ready"
    Worker(lib, types=["native_extract"]).run_once()
    st = native_text.status(lib, version(lib, r["version_id"]))
    assert st["state"] == "ready" and st["build_current"] and st["gap_pages"] == [4]
    shown = service.status(lib, r["version_id"])
    assert shown["native"]["state"] == "ready"


def test_import_pdf_enqueues_native_text_before_the_index(lib: Library, paper_bytes: bytes) -> None:
    inbox = lib.cfg.library.import_dirs[0]
    inbox.mkdir(parents=True, exist_ok=True)
    (inbox / "a.pdf").write_bytes(paper_bytes)
    out = service.import_pdf(lib, str(inbox / "a.pdf"), project="p")
    native = lib.registry.get_job(out["native_job_id"])
    assert native["type"] == "native_extract" and native["state"] == "queued"
    assert lib.registry.get_job(out["index_job_id"])["state"] == "queued"


# -- gaps and failures ---------------------------------------------------------------------------
def test_image_only_and_sparse_pages_are_gaps_and_never_a_read(lib: Library) -> None:
    img = ingest(lib, F.image_only_pdf(), "arxiv:2402.11111v1")
    sparse = ingest(lib, F.sparse_pdf(), "arxiv:2402.22222v1")
    for r, gap in ((img, "image_only"), (sparse, "sparse")):
        text = native_text.load(lib, version(lib, r["version_id"])["digest"])
        assert text is not None and [p["gap"] for p in text.pages] == [gap]
        out = retrieval.read_paper(
            lib, r["paper_id"], version_id=r["version_id"], source="native", project="p"
        )
        assert out["read_scope"] == "unknown" and "nothing was recorded" in out["note"]
        assert out["coverage"]["gaps"] == [{"page": 1, "reason": gap}]
        obs = service.get_paper(lib, r["paper_id"])["observations"]
        assert not [o for o in obs if o["action"] == "read"]


def test_a_corrupt_pdf_fails_the_native_job_only(lib: Library) -> None:
    r = ingest(lib, F.corrupt_pdf(), "arxiv:2402.33333v1")
    job = lib.registry.get_job(r["native_job_id"])
    assert job["state"] == JobState.PERMANENT_FAILURE.value
    assert job["error_code"] == "native_unreadable"
    v = version(lib, r["version_id"])
    assert v["state"] == "archived"  # the version and its index job are untouched
    assert lib.registry.get_job(r["index_job_id"])["state"] == "queued"
    st = native_text.status(lib, v)
    assert st["state"] == "failed" and st["reason"] == "native_extraction_failed"
    out = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], source="native")
    assert out["text"] is None and out["reason"] == "native_extraction_failed"
    assert out["pdf_path"] == v["path"]


def _script(tmp_path: Path, body: str) -> list[str]:
    path = tmp_path / "child.py"
    path.write_text(body)
    return [sys.executable, "-I", str(path)]


def test_a_hung_extraction_is_killed_and_the_worker_goes_on(
    lib: Library, paper_bytes: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pidfile = tmp_path / "pid"
    argv = _script(
        tmp_path,
        "import os, time, subprocess, sys\n"
        f"child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pidfile)!r}, 'w').write(f'{{os.getpid()}} {{child.pid}}')\n"
        "time.sleep(60)\n",
    )
    monkeypatch.setattr(native_text, "child_argv", lambda *a: argv)
    lib.cfg.native.timeout_s = 1.0
    first = ingest(lib, paper_bytes, extract=False)
    second = ingest(lib, F.sparse_pdf(), "arxiv:2402.22222v1", extract=False)
    w = Worker(lib, types=["native_extract"])
    started = time.monotonic()
    assert w.run_once([first["native_job_id"]])
    assert time.monotonic() - started < 10
    job = lib.registry.get_job(first["native_job_id"])
    assert (
        job["state"] == JobState.PERMANENT_FAILURE.value and job["error_code"] == "native_timeout"
    )
    for pid in map(int, pidfile.read_text().split()):  # the whole process group is gone
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            pytest.fail(f"process {pid} survived the timeout")
    monkeypatch.undo()
    assert w.run_once([second["native_job_id"]])  # the same worker continues
    assert lib.registry.get_job(second["native_job_id"])["state"] == "succeeded"
    assert not list((lib.cfg.native_dir / "pdfium" / ".staging").iterdir())


def test_a_killed_or_crashing_extraction_does_not_kill_the_worker(
    lib: Library, paper_bytes: bytes, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    argv = _script(tmp_path, "import os, signal\nos.kill(os.getpid(), signal.SIGKILL)\n")
    monkeypatch.setattr(native_text, "child_argv", lambda *a: argv)
    r = ingest(lib, paper_bytes)
    job = lib.registry.get_job(r["native_job_id"])
    assert job["error_code"] == "native_resource_limit" and "SIGKILL" in job["error"]
    argv[:] = _script(tmp_path, "import sys\nsys.exit(3)\n")
    other = ingest(lib, F.sparse_pdf(), "arxiv:2402.22222v1")
    assert lib.registry.get_job(other["native_job_id"])["error_code"] == "native_crashed"


@pytest.mark.parametrize("mb", [24, 48])
def test_the_memory_limit_is_enforced(lib: Library, paper_bytes: bytes, mb: int) -> None:
    # PDFium can fit into 48 MiB on WSL. Force a real allocation beyond the address
    # space limit, independently of interpreter size, with valid padding before startxref.
    if mb == 48:
        paper_bytes = paper_bytes.replace(b"startxref", b" " * (mb * 1024**2) + b"startxref")
    object.__setattr__(lib.cfg.native, "memory_mb", mb)
    r = ingest(lib, paper_bytes)
    job = lib.registry.get_job(r["native_job_id"])
    assert job["state"] == JobState.PERMANENT_FAILURE.value
    assert job["error_code"] == "native_resource_limit", job["error"]
    assert native_text.load(lib, version(lib, r["version_id"])["digest"]) is None


def test_page_and_output_limits_truncate_honestly(lib: Library, paper_bytes: bytes) -> None:
    lib.cfg.native.max_pages = 2
    r = ingest(lib, paper_bytes)
    text = native_text.load(lib, version(lib, r["version_id"])["digest"])
    assert text is not None and text.manifest["truncated"]
    assert [p["gap"] for p in text.pages] == [None, None, "truncated", "truncated"]
    assert text.page_text(3) is None
    out = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], source="native")
    assert out["read_scope"] == "sections"  # never full_text with missing pages


def _local_state(lib: Library, vid: str, excerpt: str) -> tuple[str, dict[str, Any]]:
    return quotes.check_in_version(quotes.IndexCache(lib, mode="local_only"), vid, excerpt, None)


@pytest.mark.parametrize("limit", ["max_page_chars", "max_output_bytes"])
def test_a_cut_page_never_ends_in_a_partial_word(lib: Library, limit: str) -> None:
    r = ingest(lib, F.lines_pdf([F.TRUNCATION_PAGE]))
    v = version(lib, r["version_id"])
    full = native_text.load(lib, v["digest"])
    assert full is not None
    body = full.page_text(1) or ""
    at = body.index("37") + 1  # just after the "3"
    cut = at if limit == "max_page_chars" else len(body[:at].encode("utf-8"))
    object.__setattr__(lib.cfg.native, limit, cut)
    native_text.extract(lib, v)  # the new settings are a new generation
    text = native_text.load(lib, v["digest"])
    assert text is not None and text.current and text.pages[0]["gap"] == "truncated"
    assert (text.page_text(1) or "").rstrip().endswith("decreased by")
    state, detail = _local_state(lib, v["version_id"], "The observed error rate decreased by 3")
    assert state == "pending" and detail["reason"] == "native_miss"  # "3" is not on the page
    state, _ = _local_state(lib, v["version_id"], "The observed error rate decreased by")
    assert state == "verified"


def test_gaps_regions_and_pages_are_hard_borders(lib: Library, paper_bytes: bytes) -> None:
    r = ingest(lib, F.lines_pdf(F.SPARSE_GAP_PAGES), "arxiv:2402.11111v1")
    v = version(lib, r["version_id"])
    text = native_text.load(lib, v["digest"])
    assert text is not None and [p["gap"] for p in text.pages] == [None, "sparse", None]
    for quote in (
        "On the training set our method ... improve the average accuracy",
        "On the training set our method does not improve the average accuracy",
    ):
        state, detail = _local_state(lib, v["version_id"], quote)
        assert state == "pending" and detail["reason"] == "native_miss", quote
    paper = ingest(lib, paper_bytes)
    vid = paper["version_id"]
    t = native_text.load(lib, version(lib, vid)["digest"])
    assert t is not None
    assert all(p["breaks"] for p in t.pages if p["gap"] is None)  # two columns: two regions
    assert not [c for c in t.chunks() if c["positions"][0][0] == F.IMAGE_PAGE]
    left, right = F.PAGES[1]
    for quote in (
        f"{left[-1]} {right[0]}",  # the end of the left column and the top of the right one
        f"{right[-1]} {F.PAGES[2][0][0]}",  # the end of page 1 and the start of page 2
        "nativetextgapbarrier nativetextgapbarrier",
    ):
        state, detail = _local_state(lib, vid, quote)
        assert state == "pending" and detail["reason"] == "native_miss", quote
    state, detail = _local_state(lib, vid, f"{left[3]} {left[4]}")
    assert state == "verified" and detail["pages_found"] == [1]


# -- publication, crashes and replay ---------------------------------------------------------------
def test_a_crash_before_publication_leaves_no_cache_and_replay_repairs_it(
    lib: Library, paper_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, paper_bytes, extract=False)
    real = native_text._publish

    def killed(*a: Any, **k: Any) -> None:
        raise KeyboardInterrupt  # the worker dies between staging and the atomic rename

    monkeypatch.setattr(native_text, "_publish", killed)
    with pytest.raises(KeyboardInterrupt):
        Worker(lib, types=["native_extract"]).run_once([r["native_job_id"]])
    digest = version(lib, r["version_id"])["digest"]
    assert native_text.load(lib, digest) is None and cache_dirs(lib, digest) == []
    monkeypatch.setattr(native_text, "_publish", real)
    with lib.registry.write() as c:  # the dead worker's lease expires
        c.execute("UPDATE jobs SET lease_expires='2000-01-01T00:00:00Z' WHERE state='leased'")
    assert Worker(lib, types=["native_extract"]).run_once()
    assert native_text.load(lib, digest) is not None
    assert len(lib.registry.get_paper(r["paper_id"])["versions"]) == 1  # no duplicate version
    assert lib.registry.get_job(r["index_job_id"])["state"] == "queued"  # index job not lost


def test_a_cache_write_failure_is_retried(
    lib: Library, paper_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, paper_bytes, extract=False)
    real = native_text._publish

    def disk_full(*a: Any, **k: Any) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(native_text, "_publish", disk_full)
    Worker(lib, types=["native_extract"]).run_once([r["native_job_id"]])
    job = lib.registry.get_job(r["native_job_id"])
    assert job["state"] == "retry_wait" and job["error_code"] == "native_cache_io"
    monkeypatch.setattr(native_text, "_publish", real)
    with lib.registry.write() as c:
        c.execute("UPDATE jobs SET next_run='2000-01-01T00:00:00Z' WHERE state='retry_wait'")
    assert Worker(lib, types=["native_extract"]).run_once()
    assert lib.registry.get_job(r["native_job_id"])["state"] == "succeeded"


def test_corrupt_or_tampered_entries_are_rejected(lib: Library, paper_bytes: bytes) -> None:
    r = ingest(lib, paper_bytes)
    v = version(lib, r["version_id"])
    text = native_text.load(lib, v["digest"])
    assert text is not None
    page = text.root / text.pages[0]["file"]
    os.chmod(page, 0o600)
    page.write_text(
        "forged text of the same length?"[: page.stat().st_size].ljust(page.stat().st_size)
    )
    (fresh,) = native_text.candidates(lib, v["digest"])  # the manifest still passes
    with pytest.raises(native_text.NativeCorrupt):
        fresh.page_text(1)
    assert native_text.load(lib, v["digest"]) is None  # never served
    assert native_text.status(lib, v)["state"] != "ready"
    out = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], source="native")
    assert out["text"] is None and out["native"]["state"] == "corrupt"
    manifest = text.root / "manifest.json"
    os.chmod(manifest, 0o600)
    body = json.loads(manifest.read_text())
    body["page_count"] = 5
    manifest.write_text(json.dumps(body))
    assert native_text.load(lib, v["digest"]) is None  # a manifest that fails its check


def test_extraction_is_idempotent_and_keeps_an_intact_entry(
    lib: Library, paper_bytes: bytes
) -> None:
    r = ingest(lib, paper_bytes)
    v = version(lib, r["version_id"])
    again = native_text.extract(lib, v)
    assert again["reused"] is True and len(cache_dirs(lib, v["digest"])) == 1


# -- builds, revocation, backfill --------------------------------------------------------------------
def test_a_new_build_keeps_serving_the_old_entry_until_it_publishes(
    lib: Library, paper_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, paper_bytes)
    v = version(lib, r["version_id"])
    old = native_text.generation(lib)
    lib.cfg.native.max_page_chars = 150_000  # an output-affecting setting: a new generation
    new = native_text.generation(lib)
    assert new != old
    served = native_text.load(lib, v["digest"])
    assert served is not None and not served.current and served.generation == old
    st = native_text.status(lib, v)
    assert (
        st["state"] == "ready" and st["build_current"] is False and "backfill" in st["next_action"]
    )
    out = native_text.backfill(lib)
    assert out["queued"] == 1 and out["generation"] == new
    assert native_text.backfill(lib)["active"] == 1  # running it again queues nothing twice
    Worker(lib, types=["native_extract"]).run_once()
    served = native_text.load(lib, v["digest"])
    assert served is not None and served.current and served.generation == new
    assert native_text.backfill(lib)["current"] == 1


def test_revocation_withdraws_an_entry_and_backfill_restores_it(
    lib: Library, paper_bytes: bytes
) -> None:
    r = ingest(lib, paper_bytes)
    v = version(lib, r["version_id"])
    out = native_text.revoke(lib, v["digest"])
    assert len(out["revoked"]) == 1
    assert native_text.load(lib, v["digest"]) is None
    st = native_text.status(lib, v)
    assert st["state"] == "missing" and st["reason"] == "native_cache_missing"
    assert native_text.backfill(lib)["requeued"] == 1  # a succeeded job with no entry
    Worker(lib, types=["native_extract"]).run_once()
    assert native_text.load(lib, v["digest"]) is not None


def test_a_lost_cache_is_recoverable(lib: Library, paper_bytes: bytes) -> None:
    r = ingest(lib, paper_bytes)
    v = version(lib, r["version_id"])
    shutil.rmtree(lib.cfg.native_dir)
    assert native_text.status(lib, v)["reason"] == "native_cache_missing"
    assert native_text.backfill(lib)["requeued"] == 1
    Worker(lib, types=["native_extract"]).run_once()
    assert native_text.status(lib, v)["state"] == "ready"


def test_backfill_queues_old_archives_and_respects_failures_and_leases(
    lib: Library, paper_bytes: bytes
) -> None:
    a = ingest(lib, paper_bytes, extract=False)
    b = ingest(lib, F.corrupt_pdf(), "arxiv:2402.33333v1")  # fails for good
    with lib.registry.write() as c:  # an archive from before native text: no job at all
        c.execute("DELETE FROM jobs WHERE job_id=?", (a["native_job_id"],))
    out = native_text.backfill(lib)
    assert (out["queued"], out["failed_left"]) == (1, 1)
    job = lib.registry.find_job_by_key(
        native_text.job_key(a["version_id"], native_text.generation(lib))
    )
    leased = lib.registry.lease_job("other-worker", 600, job_ids=[job["job_id"]])
    assert leased is not None
    out = native_text.backfill(lib, retry_failed=True)
    assert out["active"] == 1 and out["requeued"] == 1  # never steals the active lease
    assert lib.registry.get_job(job["job_id"])["lease_owner"] == "other-worker"
    assert lib.registry.get_job(b["native_job_id"])["state"] == "queued"
    assert native_text.backfill(lib, limit=0)["queued"] == 0


def test_cli_native_commands(
    lib: Library, paper_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typer.testing import CliRunner

    from agent_native_research_library import cli

    monkeypatch.setattr(cli, "_lib", lambda: lib)
    r = ingest(lib, paper_bytes, extract=False)
    runner = CliRunner()
    res = runner.invoke(cli.app, ["native", "backfill", "--json"])
    assert res.exit_code == 0 and json.loads(res.output)["active"] == 1
    res = runner.invoke(cli.app, ["worker", "--once", "--type", "native_extract", "--json"])
    assert res.exit_code == 0 and json.loads(res.output)["processed"] == 1
    res = runner.invoke(cli.app, ["native", "status", r["version_id"], "--json"])
    assert json.loads(res.output)["state"] == "ready"
    digest = version(lib, r["version_id"])["digest"]
    res = runner.invoke(cli.app, ["native", "revoke", digest, "--json"])
    assert res.exit_code == 0 and len(json.loads(res.output)["revoked"]) == 1
    res = runner.invoke(cli.app, ["worker", "--once", "--type", "nonsense"])
    assert res.exit_code == 1


# -- worker lanes -----------------------------------------------------------------------------
def _queue(lib: Library, kind: str, n: int) -> list[str]:
    return [
        lib.registry.enqueue_job(kind, f"{kind}:{i}:{time.monotonic_ns()}", {"n": i})[0]["job_id"]
        for i in range(n)
    ]


def _recording_worker(lib: Library, order: list[str], **kw: Any) -> Worker:
    def handler(kind: str):  # type: ignore[no-untyped-def]
        def run(lib_: Library, job: dict[str, Any]) -> dict[str, Any]:
            order.append(kind)
            return {}

        return run

    handlers = {k: handler(k) for k in ("index", "survey_import", native_text.JOB_TYPE)}
    return Worker(lib, handlers=handlers, **kw)


def test_a_mixed_worker_takes_imports_then_native_text_before_older_index_jobs(
    lib: Library,
) -> None:
    _queue(lib, "index", 10)
    _queue(lib, native_text.JOB_TYPE, 1)
    _queue(lib, "survey_import", 1)
    order: list[str] = []
    w = _recording_worker(lib, order)
    while w.run_once():
        pass
    assert order[:2] == ["survey_import", native_text.JOB_TYPE] and order[2:] == ["index"] * 10


def test_bounded_fairness_between_lanes(lib: Library) -> None:
    _queue(lib, "survey_import", IMPORT_RUN_CAP + 2)
    _queue(lib, native_text.JOB_TYPE, 2)
    order: list[str] = []
    w = _recording_worker(lib, order)
    while w.run_once():
        pass
    imp, nat = "survey_import", native_text.JOB_TYPE
    assert order == [imp] * IMPORT_RUN_CAP + [nat] + [imp] * 2 + [nat]
    order.clear()
    _queue(lib, native_text.JOB_TYPE, LOCAL_RUN_CAP + 3)
    _queue(lib, "index", 1)
    w = _recording_worker(lib, order)  # a fresh worker: no local run carried over
    while w.run_once():
        pass
    assert order.index("index") == LOCAL_RUN_CAP  # an index job is never starved


def test_type_filters_and_job_ids_are_respected(lib: Library) -> None:
    idx = _queue(lib, "index", 2)
    imp = _queue(lib, "survey_import", 1)
    order: list[str] = []
    local = _recording_worker(lib, order, types=["survey_import", native_text.JOB_TYPE])
    while local.run_once():
        pass
    assert order == ["survey_import"]
    remote = _recording_worker(lib, order, types=["index"])
    assert remote.run_once([idx[1]]) and not remote.run_once(imp)
    assert lib.registry.get_job(idx[0])["state"] == "queued"
    with pytest.raises(LibraryError):
        Worker(lib, types=["bogus"])
    with pytest.raises(LibraryError):
        Worker(lib, types=[])


def test_an_expired_lease_is_reclaimed_by_a_lane_worker(lib: Library) -> None:
    [jid] = _queue(lib, native_text.JOB_TYPE, 1)
    assert lib.registry.lease_job("dead", 600, types=[native_text.JOB_TYPE]) is not None
    order: list[str] = []
    w = _recording_worker(lib, order, types=[native_text.JOB_TYPE])
    assert not w.run_once()
    with lib.registry.write() as c:
        c.execute("UPDATE jobs SET lease_expires='2000-01-01T00:00:00Z' WHERE job_id=?", (jid,))
    assert w.run_once() and order == [native_text.JOB_TYPE]


def test_the_native_job_never_contacts_ragflow(
    lib: Library, fake_rf: FakeRagflow, paper_bytes: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, paper_bytes, extract=False)

    class Forbidden:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"the local lane called RAGFlow ({name})")

    monkeypatch.setattr(lib, "_ragflow", Forbidden())
    monkeypatch.setattr(
        Library, "embedding_health", lambda self, **kw: pytest.fail("embedding call")
    )
    assert Worker(lib, types=["native_extract"]).run_once([r["native_job_id"]])
    assert lib.registry.get_job(r["native_job_id"])["state"] == "succeeded"


def test_signal_names_are_reported(lib: Library) -> None:
    assert signal.SIGKILL.name == "SIGKILL"  # used in the stored error message


def test_the_pages_a_damaged_file_claims_are_bounded(lib: Library) -> None:
    data = F.pdf_of("An ordinary sentence.").replace(b"/Count 1", b"/Count 1000000")
    assert b"/Count 1000000" in data
    r = ingest(lib, data)
    text = native_text.load(lib, version(lib, r["version_id"])["digest"])
    assert text is not None and text.manifest["page_count"] == 50_000
    assert "An ordinary sentence." in (text.page_text(1) or "")


def test_a_small_page_limit_cuts_a_long_paper_and_refuses_none(lib: Library) -> None:
    lib.cfg.native.max_pages = 1
    r = ingest(lib, F.lines_pdf([[f"Page number {n} of the paper."] for n in range(11)]))
    text = native_text.load(lib, version(lib, r["version_id"])["digest"])
    assert text is not None and text.manifest["truncated"]
    assert [p["gap"] for p in text.pages] == [None] + ["truncated"] * 10


def test_a_file_with_more_pages_than_are_listed_is_not_all_read(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    small = "from agent_native_research_library import native_child as n; n.MAX_LISTED = 2; "
    boot = native_text._BOOT.replace("from agent_native", small + "from agent_native", 1)
    monkeypatch.setattr(native_text, "_BOOT", boot)
    r = ingest(lib, F.lines_pdf([[f"Page number {n} of the paper."] for n in range(3)]))
    text = native_text.load(lib, version(lib, r["version_id"])["digest"])
    assert text is not None and [p["gap"] for p in text.pages] == [None, "truncated"]
    out = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], source="native")
    assert out["read_scope"] == "sections"


def test_a_long_list_of_gaps_is_cut_and_counted(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = ingest(lib, F.lines_pdf([["7"], ["8"], ["9"]]))
    monkeypatch.setattr(native_text, "MAX_GAPS", 1)
    out = retrieval.read_paper(lib, r["paper_id"], version_id=r["version_id"], source="native")
    assert [g["page"] for g in out["coverage"]["gaps"]] == [1]
    assert out["coverage"]["gaps_more"] == 2
