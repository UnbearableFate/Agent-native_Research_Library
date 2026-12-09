#!/usr/bin/env python3
"""Fetch + index a corpus listed in a JSON fixture ({"papers": {arxiv_id: title}}) via the real
worker. Resumable and idempotent. Used for the P3 benchmark corpus.

    RESEARCH_LIBRARY_CONFIG=<config> uv run python scripts/ingest_corpus.py tests/fixtures/bench_corpus.json
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

from agent_native_research_library import service
from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library
from agent_native_research_library.worker import Worker


def main() -> int:
    corpus = json.loads(Path(sys.argv[1]).read_text())["papers"]
    lib = Library(load_config())
    jobs = [
        service.fetch_paper(lib, f"arxiv:{a}", project="bench", agent="ingest_corpus")["job_id"]
        for a in corpus
    ]
    t0 = time.time()
    rows = Worker(lib).run_until(jobs, timeout_s=6 * 3600, poll_s=3)
    states: dict[str, int] = {}
    for r in rows.values():
        k = (r or {}).get("state", "?")
        states[k] = states.get(k, 0) + 1
    with lib.registry.read() as c:
        idx = dict(
            tuple(r)
            for r in c.execute("SELECT state, COUNT(*) FROM index_documents GROUP BY state")
        )
    print(
        json.dumps(
            {"fetch_jobs": states, "index_documents": idx, "elapsed_s": round(time.time() - t0)}
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
