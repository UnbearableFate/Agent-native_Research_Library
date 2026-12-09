#!/usr/bin/env python3
"""Load + crash test against the real stack: several worker processes race on one queue while a chaos
loop SIGKILLs random workers and fires duplicate reindex / fetch requests. Afterwards: exactly N
indexed documents, no duplicate remote documents, every job succeeded, nothing lost.

    RESEARCH_LIBRARY_CONFIG=<cfg with a FRESH primary_dataset> \
        uv run python scripts/load_chaos.py N_DOCS N_WORKERS KILL_EVERY_S OUT.json

The configured home must already hold >= N archived papers (e.g. the benchmark home); only the
derived index is built, so no downloads happen. Use a short ``library.lease_seconds`` (e.g. 25)
and a ``ragflow.primary_dataset`` that starts with ``papers-load-chaos`` (a fresh name per run).

    ... scripts/load_chaos.py --cleanup     # delete that dataset and its registry rows afterwards

Pass criteria (``ok``): exactly N jobs; every one succeeded, except inputs that also fail in a
quiet (non-chaos) dataset such as the corrupt 2 KB PDF the P1 tests left in the benchmark home; the registry holds one
indexed row per version; remote document names, remote ids and registry rows are 1:1 with no
duplicates; the dataset exists exactly once in RAGFlow. ``reindex --limit N`` queues the oldest N
papers *not yet indexed*, so a naive repeat mid-run advances the window. The script therefore
re-stages with N minus the number already indexed (the same set), and expects no new jobs; the
check ``initial_concurrent_stage_made_n_jobs`` and ``jobs_total == n`` encode that.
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

TERMINAL = ("succeeded", "permanent_failure")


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


def remote_documents(lib: Library, dataset_id: str) -> list[dict[str, Any]]:
    docs: list[dict[str, Any]] = []
    rf = lib.ragflow()
    for page in range(1, 50):
        body = rf._call(  # noqa: SLF001 (test script: list every document, 100 per page)
            "GET", f"/datasets/{dataset_id}/documents", params={"page": page, "page_size": 100}
        )
        got = (body.get("data") or {}).get("docs") or []
        docs += got
        if len(got) < 100:
            break
    return docs


def cleanup() -> int:
    """Delete this run's dataset (name must start with papers-load-chaos) and its registry rows."""
    lib = Library(load_config())
    name = lib.cfg.ragflow.primary_dataset
    if not name.startswith("papers-load-chaos"):
        print(f"refusing: {name!r} is not a load-test dataset")
        return 2
    rf = lib.ragflow()
    body = rf._call("GET", "/datasets", params={"page_size": 100})  # noqa: SLF001
    ids = [d["id"] for d in body.get("data") or [] if d.get("name") == name]
    if ids:
        rf.delete_datasets(ids)
    with lib.registry.write() as c:
        c.execute("DELETE FROM jobs WHERE type='index' AND idempotency_key LIKE ?", (f"%:{name}",))
        c.execute("DELETE FROM index_documents WHERE dataset_name=?", (name,))
        c.execute("DELETE FROM datasets WHERE name=?", (name,))
    print(f"deleted {len(ids)} remote dataset(s) named {name} and its registry rows")
    return 0


def main() -> int:
    if sys.argv[1:] == ["--cleanup"]:
        return cleanup()
    n, workers, kill_every, out = (
        int(sys.argv[1]),
        int(sys.argv[2]),
        float(sys.argv[3]),
        sys.argv[4],
    )
    lib = Library(load_config())
    dataset = lib.cfg.ragflow.primary_dataset
    assert dataset.startswith("papers-load-chaos"), "use a fresh papers-load-chaos* dataset name"
    rng = random.Random(20261209)  # noqa: S311
    t0 = time.time()

    # 1. simultaneous stage requests (and the dataset bootstrap race) must queue each paper once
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
    jobs_after_staging = sum(first["index_jobs"].values())

    # 2. workers race on the queue; chaos SIGKILLs one at random and re-stages meanwhile
    procs = [spawn() for _ in range(workers)]
    kills = dup_requests = 0
    log: list[str] = []
    deadline = time.time() + 4 * 3600
    last_kill = time.time()
    timed_out = False
    try:
        while True:
            time.sleep(5)
            c = counts(lib, dataset)
            open_jobs = sum(v for k, v in c["index_jobs"].items() if k not in TERMINAL)
            if open_jobs == 0 and sum(c["index_jobs"].values()) >= n:
                break
            if time.time() > deadline:
                timed_out = True
                break
            if time.time() - last_kill >= kill_every:
                victim = rng.randrange(len(procs))
                procs[victim].send_signal(signal.SIGKILL)
                procs[victim].wait()
                procs[victim] = spawn()
                kills += 1
                last_kill = time.time()
                # same stage request again: the oldest (n - already indexed) unindexed papers are
                # exactly the ones already queued, so a correct system adds nothing
                still = n - c["index_documents"].get("indexed", 0)
                r = maintenance.reindex(Library(load_config()), limit=max(still, 0))
                dup_requests += 1
                log.append(
                    f"t+{int(time.time() - t0)}s kill worker#{victim}; re-stage -> "
                    f"{r['newly_queued']} new, {r['requeued']} requeued, "
                    f"{r['skipped_active_jobs']} skipped (leased)"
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
    rf = lib.ragflow()
    body = rf._call("GET", "/datasets", params={"page_size": 100})  # noqa: SLF001
    same_name = [d for d in body.get("data") or [] if d.get("name") == dataset]
    remote = remote_documents(lib, ds["ragflow_id"]) if ds else []
    names = [d.get("name") for d in remote]
    with lib.registry.read() as c:
        rows = [
            dict(r)
            for r in c.execute(
                "SELECT version_id, doc_filename, ragflow_doc_id, state, chunk_count "
                "FROM index_documents WHERE dataset_name=?",
                (dataset,),
            )
        ]
    jobs_total = sum(final["index_jobs"].values())
    with lib.registry.read() as c:
        # inputs that also fail in a quiet, non-chaos dataset (e.g. the corrupt 2 KB PDF left by
        # the P1 tests): a deterministic failure is correct behaviour, not a chaos casualty
        baseline_failed = {
            r[0]
            for r in c.execute(
                "SELECT DISTINCT version_id FROM index_documents "
                "WHERE state='parse_failed' AND dataset_name != ?",
                (dataset,),
            )
        }
    failed_rows = [r for r in rows if r["state"] != "indexed"]
    checks = {
        "no_timeout": not timed_out,
        "dataset_exists_exactly_once": len(same_name) == 1,
        "exactly_n_jobs": jobs_total == n,
        "every_job_succeeded_or_failed_deterministically": all(
            r["state"] == "indexed" or r["version_id"] in baseline_failed for r in rows
        )
        and final["index_jobs"].get("permanent_failure", 0) == len(failed_rows)
        and set(final["index_jobs"]) <= {"succeeded", "permanent_failure"},
        "initial_concurrent_stage_made_n_jobs": jobs_after_staging == n,
        "one_row_per_version": len({r["version_id"] for r in rows}) == len(rows),
        "every_indexed_row_has_chunks": all(
            (r["chunk_count"] or 0) > 0 for r in rows if r["state"] == "indexed"
        ),
        "failures_are_only_known_deterministic_ones": all(
            r["version_id"] in baseline_failed and r["state"] == "parse_failed" for r in failed_rows
        ),
        "rows_equal_jobs": len(rows) == jobs_total,
        "remote_document_names_unique": len(names) == len(set(names)),
        "remote_documents_equal_rows": len(remote) == len(rows)
        and {d["id"] for d in remote} == {r["ragflow_doc_id"] for r in rows},
    }
    result = {
        "n_staged": n,
        "workers": workers,
        "kill_every_s": kill_every,
        "seconds": round(time.time() - t0, 1),
        "concurrent_stage_requests": len(reports),
        "initial_stage_newly_queued_per_request": [r["newly_queued"] for r in reports],
        "jobs_after_initial_staging": jobs_after_staging,
        "kills_sigkill": kills,
        "restage_requests_during_run": dup_requests,
        "jobs_total": jobs_total,
        "final": final,
        "remote_documents": len(remote),
        "datasets_with_this_name": len(same_name),
        "deterministic_failures": [r["version_id"] for r in failed_rows],
        "checks": checks,
        "log": log,
        "ok": all(checks.values()),
    }
    Path(out).write_text(json.dumps(result, indent=1))
    print(json.dumps({k: v for k, v in result.items() if k != "log"}, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
