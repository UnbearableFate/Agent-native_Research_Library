#!/usr/bin/env python3
"""Export every indexed chunk (text + page + paper identity) from a library's dataset to JSONL.

The chunks are RAGFlow's own parse output, so every model/lexical variant in the benchmark is
evaluated on *identical* candidates.   usage: bench_export_chunks.py OUT.jsonl [CORPUS.json ...]

BENCH_ALL_VERSIONS=1 also exports older versions (used to look up chunks returned by live search).

With one or more CORPUS.json ({"papers": {arxiv_id: title}}) only those papers are exported, and only the newest
indexed version of each (the dataset may hold other test documents).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library


def main() -> int:
    out = Path(sys.argv[1])
    only = (
        {a for f in sys.argv[2:] for a in json.loads(Path(f).read_text())["papers"]}
        if len(sys.argv) > 2
        else None
    )
    lib = Library(load_config())
    ds = lib.registry.get_dataset(lib.cfg.ragflow.primary_dataset)
    assert ds, "dataset not found"
    rf = lib.ragflow()
    n = 0
    with lib.registry.read() as c:
        docs = c.execute(
            "SELECT d.ragflow_doc_id, d.version_id, v.paper_id FROM index_documents d "
            "JOIN versions v ON v.version_id = d.version_id WHERE d.state='indexed' "
            "AND d.dataset_name=? ORDER BY v.created_at DESC",
            (ds["name"],),
        ).fetchall()
    done: set[str] = set()
    ndocs = 0
    with out.open("w") as f:
        for d in docs:
            if d["paper_id"] in done and not os.environ.get("BENCH_ALL_VERSIONS"):
                continue  # an older version of a paper already exported
            arx = lib.registry.get_paper(d["paper_id"])["identifiers"].get("arxiv", [None])[0]
            if only is not None and arx not in only:
                continue
            done.add(d["paper_id"])
            ndocs += 1
            page = 1
            while True:
                chunks, total = rf.list_chunks(
                    ds["ragflow_id"], d["ragflow_doc_id"], page=page, page_size=100
                )
                for ch in chunks:
                    pos = ch.get("positions") or []
                    f.write(
                        json.dumps(
                            {
                                "chunk_id": ch["id"],
                                "paper_id": d["paper_id"],
                                "arxiv": arx,
                                "page": pos[0][0] if pos and pos[0] else None,
                                "text": ch.get("content") or "",
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
                    n += 1
                if page * 100 >= total or not chunks:
                    break
                page += 1
    print(json.dumps({"docs": ndocs, "chunks": n, "out": str(out)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
