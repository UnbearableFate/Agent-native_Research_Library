"""Gate A latency measurements (provisional targets, not baselines).

1. Extraction of a large PDF (default: the 108-page Muon PDF) including process start-up, in the
   worker's own code path (``native_text.extract``): target p95 <= 2 s.
2. A cached native page read through ``read_paper(source="native")``: target p95 <= 300 ms.
3. Accepted single-PDF intake to the first known positive quote check on the isolated local lane
   (a worker running ``survey_import`` and ``native_extract`` only), while an index worker is
   stuck in an upload that hangs (a TCP server that accepts and never answers) or is refused,
   with ten more index jobs queued behind it: target <= 15 s. Also a batch of five at once
   (reported separately), and afterwards the index lane is released and must drain.
4. In the same setting (plus an unrelated PDF already indexed in the primary dataset), accepted
   single-PDF intake to the first ``search_local(local_only=True)`` hit that names the new
   version, the expected physical page and ``text_source=native`` (a unique marker per trial):
   target p95 <= 15 s. The search library's remote client and embedding probe refuse every call
   (counted). Then native query latency over all entries (rare and common terms): target p95
   <= 300 ms, with the side-index size and peak memory.

Everything runs in a temporary library home; the remote side of the index lane is the test fake
except for the upload, which goes to a real local socket. The source PDF is only read.

    uv run python scripts/native_gate_latency.py --pdf PATH --quote "a sentence on the PDF" \
        --out /path/to/latency.json [--trials 20] [--mode hung|refused|both]
"""

from __future__ import annotations

import argparse
import contextlib
import json
import random
import resource
import shutil
import socket
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from agent_native_research_library import native_text, retrieval, survey_intake  # noqa: E402
from agent_native_research_library.config import Config  # noqa: E402
from agent_native_research_library.library import Library  # noqa: E402
from agent_native_research_library.quotes import IndexCache, check_in_version  # noqa: E402
from agent_native_research_library.ragflow import RagflowClient  # noqa: E402
from agent_native_research_library.worker import Worker  # noqa: E402
from tests import native_fixtures as F  # noqa: E402
from tests.conftest import PINNED, FakeRagflow  # noqa: E402


def stats(xs: list[float]) -> dict[str, Any]:
    s = sorted(xs)
    if not s:
        return {"n": 0}
    p95 = s[min(len(s) - 1, max(0, round(0.95 * len(s) + 0.5) - 1))]
    return {
        "n": len(s),
        "min": round(s[0], 4),
        "p50": round(statistics.median(s), 4),
        "p95": round(p95, 4),
        "max": round(s[-1], 4),
    }


def config(home: Path, inbox: Path) -> Config:
    return Config.model_validate(
        {
            "library": {"home": str(home), "journal_mode": "WAL", "import_dirs": [str(inbox)]},
            "ragflow": {"poll_interval_s": 0, "request_timeout_s": 600},
        }
    )


def unique(data: bytes) -> bytes:
    return data + f"\n% trial {uuid.uuid4().hex}\n".encode()


# -- 1 and 2 ---------------------------------------------------------------------------------------
def extraction_and_reads(pdf: Path, trials: int, work: Path) -> dict[str, Any]:
    inbox = work / "inbox-a"
    inbox.mkdir()
    lib = Library(config(work / "home-a", inbox))
    shutil.copyfile(pdf, inbox / "a.pdf")
    from agent_native_research_library import service

    imp = service.import_pdf(lib, str(inbox / "a.pdf"), project="latency")
    v = lib.registry.get_version(imp["version_id"])
    times, failures = [], []
    for _ in range(trials):
        shutil.rmtree(lib.cfg.native_dir, ignore_errors=True)  # a cold cache: extract again
        t0 = time.monotonic()
        try:
            native_text.extract(lib, v)
        except native_text.ExtractionFailed as e:
            failures.append(e.code)
        times.append(time.monotonic() - t0)
    text = native_text.load(lib, v["digest"])
    assert text is not None
    pages = text.manifest["page_count"]
    rng = random.Random(7)  # noqa: S311 - a reproducible page sample
    reads = []
    for _ in range(trials):
        n = rng.randint(1, pages)
        t0 = time.monotonic()
        out = retrieval.read_paper(
            lib, imp["paper_id"], version_id=v["version_id"], source="native", page=n,
            project="latency",
        )  # fmt: skip
        reads.append(time.monotonic() - t0)
        assert out["text_source"] == "native"
    return {
        "pdf_pages": pages,
        "extraction_seconds": stats(times),
        "extraction_failures": failures,
        "cached_page_read_seconds": stats(reads),
    }


# -- 3 ------------------------------------------------------------------------------------------------
@contextlib.contextmanager
def hung_server() -> Iterator[tuple[str, threading.Event]]:
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(64)
    srv.settimeout(0.05)
    held: list[socket.socket] = []
    stop = threading.Event()
    release = threading.Event()

    def accept() -> None:
        while not stop.is_set():
            if release.is_set():
                for s in held:
                    with contextlib.suppress(OSError):
                        s.close()
                held.clear()
            try:
                held.append(srv.accept()[0])
            except TimeoutError:
                continue
            except OSError:
                return

    t = threading.Thread(target=accept, daemon=True)
    t.start()
    try:
        yield f"http://127.0.0.1:{srv.getsockname()[1]}", release
    finally:
        stop.set()
        t.join(2)
        for s in held:
            with contextlib.suppress(OSError):
                s.close()
        srv.close()


def refused_url() -> str:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return f"http://127.0.0.1:{port}"


class IndexRemote:
    """The index lane's RAGFlow: the fake, except the upload, which goes to a real socket until
    ``released`` (then to the fake as well)."""

    def __init__(self, fake: FakeRagflow, url: str) -> None:
        self.fake = fake
        self.real = RagflowClient(url, "latency-test", timeout=600.0)
        self.released = False
        self.upload_attempts = 0

    def upload_document(self, *a: Any, **k: Any) -> Any:
        self.upload_attempts += 1
        if self.released:
            return self.fake.upload_document(*a, **k)
        return self.real.upload_document(*a, **k)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.fake, name)


def loop(worker: Worker, stop: threading.Event, errors: list[str]) -> None:
    while not stop.is_set():
        try:
            if not worker.run_once():
                time.sleep(0.01)
        except Exception as e:  # noqa: BLE001 - recorded, the measurement goes on
            errors.append(f"{type(e).__name__}: {e}"[:200])
            time.sleep(0.05)


def submit(lib: Library, inbox: Path, data: bytes, n: str) -> str:
    path = inbox / f"{n}.pdf"
    tmp = inbox / f".{n}.part"
    tmp.write_bytes(data)
    tmp.replace(path)
    item = {
        "item_id": "pdf",
        "source_kind": "paper",
        "media_type": "application/pdf",
        "source_url": f"https://example.org/latency/{n}.pdf",
        "title": f"Latency trial {n}",
        "path": str(path),
    }
    receipt = survey_intake.submit_survey(lib, f"latency-{n}", "latency", [item])["items"][0]
    assert receipt["status"] == "accepted", receipt
    return str(receipt["job_id"])


def first_positive(
    lib: Library, job_id: str, quote: str, t0: float | None = None, deadline_s: float = 120.0
) -> float:
    """Seconds from ``t0`` (default: now) until a local-only check of ``quote`` is positive."""
    t0 = time.monotonic() if t0 is None else t0
    while time.monotonic() - t0 < deadline_s:
        job = lib.registry.get_job(job_id)
        vid = (job.get("result") or {}).get("version_id")
        if vid:
            state, _ = check_in_version(IndexCache(lib, mode="local_only"), vid, quote, None)
            if state == "verified":
                return time.monotonic() - t0
        time.sleep(0.01)
    return float("inf")


class Refuse:
    """A remote client for the search library: every call is counted and refused."""

    def __init__(self) -> None:
        self.calls = 0

    def __getattr__(self, name: str) -> Any:
        self.calls += 1
        raise RuntimeError(f"local-only search called the remote client ({name})")


class SearchLibrary(Library):
    """The library a local-only search runs in: the embedding probe and dataset use refuse."""

    remote_calls = 0

    def embedding_health(self, **kw: Any) -> dict[str, Any]:  # type: ignore[override]
        SearchLibrary.remote_calls += 1
        raise RuntimeError("local-only search probed the embedding service")

    def ensure_dataset(self, name: str, *, claim: bool = True) -> dict[str, Any]:
        SearchLibrary.remote_calls += 1
        raise RuntimeError("local-only search touched the RAGFlow dataset")


def marker_pdf() -> tuple[bytes, str]:
    word = "mk" + "".join(random.choice("bcdfghjklmnpqrstvwxz") for _ in range(10))  # noqa: S311 -- a test marker
    filler = "This sentence pads the page beyond the sparse-page threshold of the extractor."
    pages = [
        ["Front matter of the trial paper.", filler],
        [f"The {word} marker.", filler],
        [filler],
    ]
    return F.lines_pdf(pages), word


def first_native_hit(
    search: Library, lib: Library, job_id: str, word: str, deadline_s: float = 120.0
) -> float:
    """Seconds from now until a local-only search finds ``word`` on page 2 of the job's version,
    from native text."""
    t0 = time.monotonic()
    while time.monotonic() - t0 < deadline_s:
        vid = (lib.registry.get_job(job_id).get("result") or {}).get("version_id")
        if vid:
            env = retrieval.search_local(search, word, local_only=True)
            if any(
                h["version_id"] == vid and h["page"] == 2 and h.get("text_source") == "native"
                for h in env["results"]
            ):
                return time.monotonic() - t0
        time.sleep(0.01)
    return float("inf")


def query_latency(search: Library, quote: str, runs: int = 20) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for name, q in (("quote_terms", quote), ("common_term", "the"), ("zero_hit", "zzqxjv")):
        xs = []
        for _ in range(runs):
            t = time.monotonic()
            env = retrieval.search_local(search, q, local_only=True, top_k=10)
            xs.append(time.monotonic() - t)
        out[name] = {**stats(xs), "results": len(env["results"]), "leg": env["legs"]["lexical"]}
    return out


def intake(pdf: Path, quote: str, trials: int, work: Path, mode: str) -> dict[str, Any]:
    inbox = work / f"inbox-{mode}"
    inbox.mkdir()
    cfg = config(work / f"home-{mode}", inbox)
    fake = FakeRagflow()
    Library.embedding_health = lambda self, **kw: {"status": "ok", "fingerprint": dict(PINNED)}  # type: ignore[method-assign]
    data = pdf.read_bytes()
    setup = Library(cfg, ragflow=fake)  # type: ignore[arg-type]
    # an unrelated PDF already indexed in the primary dataset (a hybrid search would go remote)
    jid = submit(setup, inbox, unique(data), "indexed-0")
    Worker(setup).run_until([jid], 60, poll_s=0.01)
    ijob = setup.registry.get_job(jid)["result"]["index_job_id"]
    Worker(setup, types=["native_extract", "index"]).run_until([ijob], 60, poll_s=0.01)
    assert setup.registry.get_job(ijob)["state"] == "succeeded"
    for i in range(11):  # eleven archived PDFs whose index jobs wait; their native text is done
        jid = submit(setup, inbox, unique(data), f"queued-{i}")
        w = Worker(setup, types=["survey_import", "native_extract"])
        while w.run_once():
            pass
        assert setup.registry.get_job(jid)["state"] == "succeeded"
    with contextlib.ExitStack() as stack:
        if mode == "hung":
            url, release = stack.enter_context(hung_server())
        else:
            url, release = refused_url(), threading.Event()
        remote = IndexRemote(fake, url)
        index_lib = Library(cfg, ragflow=remote)  # type: ignore[arg-type]
        local_lib = Library(cfg, ragflow=fake)  # type: ignore[arg-type]
        stop_index, stop_local = threading.Event(), threading.Event()
        errors: list[str] = []
        ti = threading.Thread(
            target=loop, args=(Worker(index_lib, types=["index"]), stop_index, errors)
        )
        tl = threading.Thread(
            target=loop,
            args=(Worker(local_lib, types=["survey_import", "native_extract"]), stop_local, errors),
        )
        ti.start()

        def shut_down() -> None:  # on every exit, a failed setup included: no thread outlives it
            remote.released = True
            release.set()
            stop_local.set()
            stop_index.set()
            if tl.is_alive():
                tl.join(10)
            ti.join(30)

        stack.callback(shut_down)
        t0 = time.monotonic()
        while remote.upload_attempts == 0 and time.monotonic() - t0 < 30:
            time.sleep(0.01)  # the index worker is now inside its first upload
        if remote.upload_attempts == 0:
            raise RuntimeError("the index worker never started an upload: nothing was blocked")
        tl.start()
        queued_index = _count(local_lib, "index", ("queued", "retry_wait", "leased"))
        singles = []
        for i in range(trials):
            jid = submit(local_lib, inbox, unique(data), f"single-{i}")
            singles.append(first_positive(local_lib, jid, quote))
        refuse = Refuse()
        search_lib = SearchLibrary(cfg, ragflow=refuse)  # type: ignore[arg-type]
        SearchLibrary.remote_calls = 0
        searches = []
        for i in range(trials):
            body, word = marker_pdf()
            jid = submit(local_lib, inbox, body, f"search-{i}")
            searches.append(first_native_hit(search_lib, local_lib, jid, word))
        queries = query_latency(search_lib, quote)
        side = side_index(local_lib)  # native sources leave the index once a PDF is indexed
        t0 = time.monotonic()  # each batch latency counts from the start of the batch submit
        jobs = [submit(local_lib, inbox, unique(data), f"batch-{i}") for i in range(5)]
        batch = [first_positive(local_lib, j, quote, t0) for j in jobs]
        batch_all = max(batch)
        blocked_attempts = remote.upload_attempts  # before release: attempts at the blocked server
        # release the index lane and check that index work resumes and drains (retries are
        # forced due here, so the drain time is not production back-off latency)
        remote.released = True
        release.set()
        with local_lib.registry.write() as c:
            c.execute("UPDATE jobs SET next_run='2000-01-01T00:00:00Z' WHERE state='retry_wait'")
        t0 = time.monotonic()
        left = None
        while time.monotonic() - t0 < 300:
            left = _count(local_lib, "index", ("queued", "retry_wait", "leased"))
            if left == 0:
                break
            with local_lib.registry.write() as c:
                c.execute(
                    "UPDATE jobs SET next_run='2000-01-01T00:00:00Z' WHERE state='retry_wait'"
                )
            time.sleep(0.2)
        drained = time.monotonic() - t0
        stop_local.set()
        stop_index.set()
        tl.join(10)
        ti.join(30)
        succeeded = _count(local_lib, "index", ("succeeded",))
    return {
        "mode": mode,
        "index_jobs_waiting_at_start": queued_index,
        "upload_attempts_while_blocked": blocked_attempts,
        "upload_attempts_total": remote.upload_attempts,
        "single_intake_to_first_positive_seconds": stats(singles),
        "single_failures": sum(1 for s in singles if s == float("inf")),
        "single_intake_to_first_native_search_hit_seconds": stats(searches),
        "search_failures": sum(1 for s in searches if s == float("inf")),
        "remote_calls_during_local_only_search": refuse.calls + SearchLibrary.remote_calls,
        "native_query_seconds": queries,
        "side_index": side,
        "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 1),
        "batch_of_5_per_item_seconds_from_submit": stats(batch),
        "batch_of_5_all_positive_seconds": round(batch_all, 3),
        "index_lane_after_release": {
            "left": left,
            "succeeded": succeeded,
            "seconds_to_drain": round(drained, 2),
            "note": "retry_wait jobs were forced due; not production back-off latency",
        },
        "worker_errors": errors[:10],
    }


def side_index(lib: Library) -> dict[str, Any]:
    from agent_native_research_library import search_index

    path = search_index.path(lib)
    with contextlib.closing(sqlite3.connect(path)) as c:
        entries, passages = c.execute(
            "SELECT COUNT(*), COALESCE(SUM(units), 0) FROM sources WHERE kind='native'"
        ).fetchone()
        pages_with_text = c.execute(
            "SELECT COUNT(DISTINCT u.source || ':' || u.page) FROM units u "
            "JOIN sources s ON s.id=u.source WHERE s.kind='native'"
        ).fetchone()[0]
    size = path.stat().st_size
    wal = Path(f"{path}-wal")
    return {
        "entries": entries,
        "passages": passages,
        "bytes": size,
        "wal_bytes": wal.stat().st_size if wal.exists() else 0,
        "bytes_per_page_with_text": round(size / max(1, pages_with_text)),
    }


def _count(lib: Library, kind: str, states: tuple[str, ...]) -> int:
    with lib.registry.read() as c:
        return int(
            c.execute(
                f"SELECT COUNT(*) FROM jobs WHERE type=? AND state IN ({','.join('?' * len(states))})",  # noqa: S608
                (kind, *states),
            ).fetchone()[0]
        )


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", type=Path, required=True)
    ap.add_argument("--quote", required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--trials", type=int, default=20)
    ap.add_argument("--mode", choices=("hung", "refused", "both"), default="both")
    args = ap.parse_args(argv)
    work = Path(tempfile.mkdtemp(prefix="native-latency-"))
    try:
        report: dict[str, Any] = {
            "pdf": args.pdf.name,
            "trials": args.trials,
            "engine": native_text.engine_identity(),
        }
        report["extraction"] = extraction_and_reads(args.pdf, args.trials, work)
        modes = ("hung", "refused") if args.mode == "both" else (args.mode,)
        report["intake"] = [intake(args.pdf, args.quote, args.trials, work, m) for m in modes]
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=1))
        print(json.dumps(report, indent=1))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
