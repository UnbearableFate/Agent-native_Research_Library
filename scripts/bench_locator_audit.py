#!/usr/bin/env python3
"""Audit evidence locators: for a random sample of indexed chunks, does the chunk's words appear on
the PDF page the index claims? Independent of the retrieval models (pdftotext vs MinerU).

    RESEARCH_LIBRARY_CONFIG=<config> uv run python scripts/bench_locator_audit.py CHUNKS.jsonl OUT.json [N]
"""

from __future__ import annotations

import json
import random
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library

WORD = re.compile(r"[a-z]{4,}")


def words(text: str) -> set[str]:
    return set(WORD.findall(text.lower().replace("ﬁ", "fi").replace("ﬂ", "fl")))


def main() -> int:
    chunks = [json.loads(line) for line in Path(sys.argv[1]).read_text().splitlines()]
    n = int(sys.argv[3]) if len(sys.argv) > 3 else 80
    lib = Library(load_config())
    rng = random.Random(20261209)  # noqa: S311 (sampling, not security)
    pool = [
        c
        for c in chunks
        if c["page"] is not None
        and not c["text"].lstrip().startswith("<table")
        and len(words(c["text"])) >= 40
    ]
    sample = rng.sample(pool, min(n, len(pool)))
    pages_cache: dict[str, list[set[str]]] = {}
    rows = []
    for c in sample:
        paper = lib.registry.get_paper(c["paper_id"])
        ver = sorted(paper["versions"], key=lambda v: v["created_at"])[-1]
        path = ver["path"]
        if path not in pages_cache:
            txt = subprocess.run(  # noqa: S603 (fixed command, path from our own registry)
                ["pdftotext", "-q", path, "-"],  # noqa: S607
                capture_output=True,
                text=True,
                check=True,
            ).stdout
            pages_cache[path] = [words(p) for p in txt.split("\f")]
        pg = pages_cache[path]
        cw = words(c["text"])
        start = words(
            " ".join(c["text"].split()[:30])
        )  # a locator names the page the chunk starts on
        cov = [len(cw & p) / len(cw) for p in pg]
        claimed = c["page"]  # 1-based in the index
        best = max(range(len(cov)), key=lambda i: cov[i]) + 1
        rows.append(
            {
                "arxiv": c["arxiv"],
                "claimed_page": claimed,
                "best_page": best,
                "coverage_claimed": cov[claimed - 1] if 1 <= claimed <= len(cov) else None,
                "start_on_claimed_page": (
                    len(start & pg[claimed - 1]) / max(len(start), 1)
                    if 1 <= claimed <= len(pg)
                    else None
                ),
                "start_on_other_page": max(
                    (
                        len(start & p) / max(len(start), 1)
                        for i, p in enumerate(pg)
                        if i != claimed - 1
                    ),
                    default=0.0,
                ),
                "coverage_best": max(cov),
                "pages_in_pdf": len(cov),
                "tokens": len(cw),
            }
        )
    ok_cov = [r for r in rows if r["coverage_claimed"] is not None and r["coverage_claimed"] >= 0.8]
    exact = [r for r in rows if r["best_page"] == r["claimed_page"]]
    start_ok = [r for r in rows if (r["start_on_claimed_page"] or 0) >= 0.8]
    start_wrong = [r for r in rows if r["start_on_other_page"] > (r["start_on_claimed_page"] or 0)]
    near = [r for r in rows if abs(r["best_page"] - r["claimed_page"]) <= 1]
    offsets = Counter(r["best_page"] - r["claimed_page"] for r in rows)
    out = {
        "sample": len(rows),
        "chunk_start_found_on_claimed_page (>=80% of first 30 words)": len(start_ok) / len(rows),
        "chunk_start_fits_another_page_better": len(start_wrong) / len(rows),
        "claimed_page_has_>=80%_of_chunk_words": len(ok_cov) / len(rows),
        "claimed_page_is_best_page": len(exact) / len(rows),
        "claimed_within_1_page_of_best": len(near) / len(rows),
        "best_minus_claimed_page_histogram": dict(sorted(offsets.items())),
        "method": "pdftotext per page; words >= 4 letters; chunks with >= 40 distinct words, no tables; seed 20261209",
        "worst": sorted(rows, key=lambda r: r["coverage_claimed"] or 0)[:6],
    }
    Path(sys.argv[2]).write_text(json.dumps(out, indent=1))
    print(json.dumps({k: v for k, v in out.items() if k != "worst"}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
