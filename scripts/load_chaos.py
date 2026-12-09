#!/usr/bin/env python3
"""Load + crash test against the real stack: several worker processes race on one queue while a chaos
loop SIGKILLs random workers and fires duplicate reindex / fetch requests. Afterwards: exactly N
indexed documents, no duplicate remote documents, every job succeeded, nothing lost.

    RESEARCH_LIBRARY_CONFIG=<cfg with a FRESH primary_dataset> \
        uv run python scripts/load_chaos.py N_DOCS N_WORKERS KILL_EVERY_S OUT.json

The configured home must already hold >= N archived papers (e.g. the benchmark home); only the
derived index is built, so no downloads happen. Use a short ``library.lease_seconds`` (e.g. 25).
"""

from __future__ import annotations

import json
import os
import random
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from agent_native_research_library import maintenance
from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library


def spawn() -> subprocess.Popen[bytes]:
    exe = str(Path(sys.executable).with_name("research-library"))
    return subprocess.Popen(  # noqa: S603 (our own entry point)
        [exe, "worker"], env=os.environ.copy(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )


def counts(lib: Library, dataset: str) -> dict[str, Any]:
    with lib.registry.read() as c:
        states = dict(
            tuple(r)
            for r in c.execute(
                "SELECT state, COUNT(*) FROM index_documents WHERE dataset_name=? GROUP BY state",
                (dataset,),
            )
        )
        jobs = dict(
            tuple(r)
            for r in c.execute(
                "SELECT state, COUNT(*) FROM jobs WHERE type='index' AND idempotency_key LIKE ? GROUP BY state",
                (f"%:{dataset}",),
            )
        )
        distinct = c.execute(
            "SELECT COUNT(DISTINCT ragflow_doc_id), COUNT(*) FROM index_documents "
            "WHERE dataset_name=? AND ragflow_doc_id IS NOT NULL",
            (dataset,),
        ).fetchone()
    return {
        "index_documents": states,
        "index_jobs": jobs,
        "distinct_remote_ids": distinct[0],
        "rows_with_remote_id": distinct[1],
    }


def main() -> int:
    n, workers, kill_every, out = (
        int(sys.argv[1]),
        int(sys.argv[2]),
        float(sys.argv[3]),
        sys.argv[4],
    )
    lib = Library(load_config())
    dataset = lib.cfg.ragflow.primary_dataset
    rng = random.Random(20261209)  # noqa: S311
    t0 = time.time()

    # 1. duplicate stage requests from several threads at once must queue each paper exactly once
    reports: list[dict[str, Any]] = []
    threads = [
        threading.Thread(
            target=lambda: reports.append(maintenance.reindex(Library(load_config()), limit=n))
        )
        for _ in range(4)
    ]
    [t.start() for t in threads]
    [t.join() for t in threads]
    first = counts(lib, dataset)
    queued_jobs = sum(first["index_jobs"].values())

    # 2. workers race; chaos kills them
    procs = [spawn() for _ in range(workers)]
    kills = restarts = dup_requests = 0
    log: list[str] = []
    deadline = time.time() + 3 * 3600
    last_kill = time.time()
    try:
        while time.time() < deadline:
            time.sleep(5)
            c = counts(lib, dataset)
            if c["index_documents"].get("indexed", 0) >= n:
                break
            if time.time() - last_kill >= kill_every:
                victim = rng.randrange(len(procs))
                procs[victim].send_signal(signal.SIGKILL)
                procs[victim].wait()
                procs[victim] = spawn()
                kills += 1
                restarts += 1
                last_kill = time.time()
                # a duplicate staging request while workers are mid-flight and jobs are leased
                r = maintenance.reindex(Library(load_config()), limit=n)
                dup_requests += 1
                log.append(
                    f"t+{int(time.time() - t0)}s kill worker#{victim}; reindex again -> {r['newly_queued']} new, {r['requeued']} requeued, {r['skipped_active_jobs']} skipped active"
                )
    finally:
        for p in procs:
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
        for p in procs:
            try:
                p.wait(timeout=30)
            except subprocess.TimeoutExpired:
                p.kill()

    final = counts(lib, dataset)
    ds = lib.registry.get_dataset(dataset)
    remote_docs = lib.ragflow().get_dataset(ds["ragflow_id"]).get("document_count") if ds else None
    result = {
        "n_docs": n,
        "workers": workers,
        "kill_every_s": kill_every,
        "seconds": round(time.time() - t0, 1),
        "concurrent_stage_requests": len(reports),
        "stage_request_newly_queued": [r["newly_queued"] for r in reports],
        "index_jobs_after_staging": queued_jobs,
        "kills": kills,
        "duplicate_reindex_during_run": dup_requests,
        "final": final,
        "remote_document_count": remote_docs,
        "log": log,
        "ok": (
            final["index_documents"].get("indexed", 0) == n
            and sum(final["index_documents"].values()) == n
            and final["distinct_remote_ids"] == n
            and remote_docs == n
            and final["index_jobs"] == {"succeeded": n}
            and queued_jobs == n
        ),
    }
    Path(out).write_text(json.dumps(result, indent=1))
    print(json.dumps({k: v for k, v in result.items() if k != "log"}, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
