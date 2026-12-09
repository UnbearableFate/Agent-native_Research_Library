#!/usr/bin/env python3
"""Run the benchmark queries through the real product retrieval (RAGFlow + SPECTER3 + RRF) and score
them with the same qrels. This is the measured production line the offline variants are compared to.

    RESEARCH_LIBRARY_CONFIG=<config> uv run python scripts/bench_e2e.py QUERIES.json OUT.json CHUNKS.jsonl

CHUNKS.jsonl (from bench_export_chunks.py) supplies the full chunk text: search results only carry a
700-character excerpt, and the passage judgement regexes can match anywhere in the chunk.
"""

from __future__ import annotations

import json
import math
import re
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from agent_native_research_library import retrieval
from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library


def arxiv_of(r: dict[str, Any]) -> str | None:
    return ((r.get("identifiers") or {}).get("arxiv") or [None])[0]


def ndcg10(ranked: list[str], rel: set[str]) -> float:
    dcg = sum(1 / math.log2(i + 2) for i, p in enumerate(ranked[:10]) if p in rel)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(len(rel), 10)))
    return dcg / ideal if ideal else 0.0


def main() -> int:
    queries = json.loads(Path(sys.argv[1]).read_text())["queries"]
    full_text = {
        c["chunk_id"]: c["text"]
        for c in (json.loads(line) for line in Path(sys.argv[3]).read_text().splitlines())
    }
    lib = Library(load_config())
    rng = np.random.default_rng(20261209)
    rows: list[dict[str, Any]] = []
    for q in queries:
        variants = [("orig", q["q"])] + ([("translated", q["q_en"])] if q.get("q_en") else [])
        for tag, text in variants:
            t = time.perf_counter()
            papers = retrieval.search_local(lib, text, top_k=20, level="paper")
            dt = (time.perf_counter() - t) * 1000
            ranked = [a for a in (arxiv_of(r) for r in papers["results"]) if a]
            passages = retrieval.search_local(lib, text, top_k=10, level="passage")["results"]
            row: dict[str, Any] = {
                "id": q["id"],
                "type": q["type"],
                "split": q["split"],
                "variant": tag,
                "latency_ms": dt,
                "ranked": ranked,
                "top_score": papers["results"][0]["score"] if papers["results"] else None,
            }
            rel = set(q["expect_papers"])
            if q["type"] != "negative":
                first = next((i + 1 for i, p in enumerate(ranked) if p in rel), None)
                row.update(
                    rank=first,
                    recall={k: len(rel & set(ranked[:k])) / len(rel) for k in (5, 10, 20)},
                    ndcg10=ndcg10(ranked, rel),
                )
                if q.get("evidence_regex"):
                    rx = re.compile(q["evidence_regex"], re.IGNORECASE | re.DOTALL)
                    hit = [
                        i + 1
                        for i, r in enumerate(passages)
                        if arxiv_of(r) in rel and rx.search(full_text.get(r["chunk_id"], ""))
                    ]
                    row["passage_rank"] = hit[0] if hit else None
            rows.append(row)

    def mean_ci(vals: list[float]) -> dict[str, float]:
        a = np.array(vals, dtype=np.float64)
        boots = [rng.choice(a, len(a)).mean() for _ in range(2000)]
        return {
            "mean": float(a.mean()),
            "lo": float(np.percentile(boots, 2.5)),
            "hi": float(np.percentile(boots, 97.5)),
            "n": len(a),
        }

    def summarise(rs: list[dict[str, Any]]) -> dict[str, Any]:
        out = {f"paper_recall@{k}": mean_ci([r["recall"][k] for r in rs]) for k in (5, 10, 20)}
        out["paper_mrr@10"] = mean_ci(
            [1 / r["rank"] if r["rank"] and r["rank"] <= 10 else 0.0 for r in rs]
        )
        out["paper_ndcg@10"] = mean_ci([r["ndcg10"] for r in rs])
        pr = [r for r in rs if "passage_rank" in r]
        if pr:
            out["passage_recall@10"] = mean_ci([1.0 if r["passage_rank"] else 0.0 for r in pr])
        return out

    pos = [r for r in rows if r["type"] != "negative" and r["variant"] == "orig"]
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in pos:
        by_type[r["type"]].append(r)
    lat = [r["latency_ms"] for r in rows]
    translated = [r for r in rows if r["variant"] == "translated"]
    neg = [r for r in rows if r["type"] == "negative"]
    result = {
        "what": "real product retrieval (RAGFlow dense+lexical RRF, SPECTER3), same queries/qrels",
        "n_positive": len(pos),
        "overall": summarise(pos),
        "by_type": {t: summarise(v) for t, v in by_type.items()},
        "multilingual_translated": summarise(translated) if translated else None,
        "latency_ms_end_to_end": {
            "p50": float(np.percentile(lat, 50)),
            "p95": float(np.percentile(lat, 95)),
            "n": len(lat),
            "note": "paper-level call: query embedding + RAGFlow retrieval x2 legs + RRF",
        },
        "negative_top_scores": [r["top_score"] for r in neg],
        "positive_top_scores_p10": float(
            np.percentile([r["top_score"] for r in pos if r["top_score"] is not None], 10)
        ),
        "per_query": rows,
    }
    Path(sys.argv[2]).write_text(json.dumps(result, indent=1, default=float))
    o = result["overall"]
    print(
        f"R@5 {o['paper_recall@5']['mean']:.3f} R@10 {o['paper_recall@10']['mean']:.3f} "
        f"R@20 {o['paper_recall@20']['mean']:.3f} MRR {o['paper_mrr@10']['mean']:.3f} "
        f"nDCG {o['paper_ndcg@10']['mean']:.3f} passR@10 {o['passage_recall@10']['mean']:.3f} "
        f"p50 {result['latency_ms_end_to_end']['p50']:.0f}ms p95 {result['latency_ms_end_to_end']['p95']:.0f}ms"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
