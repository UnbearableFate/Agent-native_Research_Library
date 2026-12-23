#!/usr/bin/env python3
"""Run benchmark queries through the real product retrieval (``search_local``) and score them.

    RESEARCH_LIBRARY_CONFIG=<config> uv run python scripts/bench_e2e.py QUERIES.json OUT.json CHUNKS.jsonl

CHUNKS.jsonl (from bench_export_chunks.py) supplies the full chunk text: results only carry an
excerpt, and an evidence regex can match anywhere in the chunk.

Each query is searched twice, as an agent would: ``level="paper"`` (which papers?) and
``level="passage"`` (which text?). Reported per query type:

* paper_recall@k, paper_mrr@10, paper_ndcg@10: the expected papers in the paper-level ranking;
* passage_hit@10: a passage of an expected paper is among the 10 passages (with
  ``evidence_regex``: one whose full chunk text matches it);
* visible_hit@10: the same, but the regex must match the text that was actually returned
  (queries with ``evidence_regex`` only).

It never writes to the library; run it against a copy when the code under test differs from the
code that owns the library.
"""

from __future__ import annotations

import json
import math
import re
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

from agent_native_research_library import retrieval
from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library


def name_of(r: dict[str, Any], rel: set[str]) -> str:
    """One returned paper at its rank: an expected arXiv id it has, else its first one, else its
    library id, so that no result is skipped."""
    ids = (r.get("identifiers") or {}).get("arxiv") or []
    return next((a for a in ids if a in rel), ids[0] if ids else r["paper_id"])


def ndcg10(ranked: list[str], rel: set[str]) -> float:
    dcg = sum(1 / math.log2(i + 2) for i, p in enumerate(ranked[:10]) if p in rel)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(len(rel), 10)))
    return dcg / ideal if ideal else 0.0


def corpus_of(r: dict[str, Any]) -> str:
    if r.get("text_source") == "native":
        return "native"
    return "text" if r["chunk_id"].startswith("text:") else "pdf_index"


def mean_ci(vals: list[float], rng: np.random.Generator) -> dict[str, float]:
    a = np.array(vals, dtype=np.float64)
    boots = rng.choice(a, (2000, len(a))).mean(axis=1)
    return {
        "mean": float(a.mean()),
        "lo": float(np.percentile(boots, 2.5)),
        "hi": float(np.percentile(boots, 97.5)),
        "n": len(a),
    }


def summarise(rows: list[dict[str, Any]], rng: np.random.Generator) -> dict[str, Any]:
    out = {
        f"paper_recall@{k}": mean_ci([r["recall"][str(k)] for r in rows], rng) for k in (5, 10, 20)
    }
    out["paper_mrr@10"] = mean_ci(
        [1 / r["rank"] if r["rank"] and r["rank"] <= 10 else 0.0 for r in rows], rng
    )
    out["paper_ndcg@10"] = mean_ci([r["ndcg10"] for r in rows], rng)
    out["passage_hit@10"] = mean_ci([1.0 if r["passage_rank"] else 0.0 for r in rows], rng)
    judged = [r for r in rows if "visible_rank" in r]
    if judged:
        out["visible_hit@10"] = mean_ci([1.0 if r["visible_rank"] else 0.0 for r in judged], rng)
    return out


def main() -> int:
    queries = json.loads(Path(sys.argv[1]).read_text())["queries"]
    with Path(sys.argv[3]).open() as f:
        full_text = {c["chunk_id"]: c["text"] for c in map(json.loads, f)}
    lib = Library(load_config())
    rng = np.random.default_rng(20261209)
    rows: list[dict[str, Any]] = []
    slots: Counter[str] = Counter()
    latency: dict[str, list[float]] = defaultdict(list)

    def search(level: str, text: str, top_k: int) -> list[dict[str, Any]]:
        t = time.perf_counter()
        found = retrieval.search_local(lib, text, top_k=top_k, level=level)["results"]
        latency[level].append((time.perf_counter() - t) * 1000)
        return found

    for q in queries:
        variants = [("orig", q["q"])] + ([("translated", q["q_en"])] if q.get("q_en") else [])
        for tag, text in variants:
            papers = search("paper", text, 20)
            passages = search("passage", text, 10)
            rel = set(q.get("expect_papers") or [])
            ranked = [name_of(r, rel) for r in papers]
            slots.update(corpus_of(r) for r in passages)
            row: dict[str, Any] = {
                "id": q["id"],
                "type": q["type"],
                "split": q.get("split"),
                "variant": tag,
                "ranked": ranked,
                "top_score": papers[0]["score"] if papers else None,
            }
            if q["type"] != "negative":
                row.update(
                    rank=next((i + 1 for i, p in enumerate(ranked) if p in rel), None),
                    recall={str(k): len(rel & set(ranked[:k])) / len(rel) for k in (5, 10, 20)},
                    ndcg10=ndcg10(ranked, rel),
                )
                rx = q.get("evidence_regex")
                rx = re.compile(rx, re.IGNORECASE | re.DOTALL) if rx else None
                own = [(i + 1, r) for i, r in enumerate(passages) if name_of(r, rel) in rel]
                row["passage_rank"] = next(
                    (
                        i
                        for i, r in own
                        if not rx or rx.search(full_text.get(r["chunk_id"], r["text"]))
                    ),
                    None,
                )
                if rx:
                    row["visible_rank"] = next((i for i, r in own if rx.search(r["text"])), None)
            rows.append(row)

    pos = [r for r in rows if r["type"] != "negative" and r["variant"] == "orig"]
    by_type: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in pos:
        by_type[r["type"]].append(r)
    translated = [r for r in rows if r["variant"] == "translated"]
    result = {
        "what": "real product retrieval (search_local), paper and passage level",
        "queries": sys.argv[1],
        "home": str(lib.cfg.home),
        "n_positive": len(pos),
        "overall": summarise(pos, rng),
        "by_type": {t: summarise(v, rng) for t, v in by_type.items()},
        "multilingual_translated": summarise(translated, rng) if translated else None,
        "passage_slots_by_corpus": dict(slots),
        "latency_ms": {
            level: {"p50": float(np.percentile(v, 50)), "p95": float(np.percentile(v, 95))}
            for level, v in latency.items()
        },
        "negative_top_scores": [r["top_score"] for r in rows if r["type"] == "negative"],
        "per_query": rows,
    }
    Path(sys.argv[2]).write_text(json.dumps(result, indent=1, default=float) + "\n")
    columns = (
        "paper_recall@10",
        "paper_mrr@10",
        "paper_ndcg@10",
        "passage_hit@10",
        "visible_hit@10",
    )
    print(f"{'type':24s} {'n':>3s} " + " ".join(f"{c:>15s}" for c in columns))
    for name, group in [("all", result["overall"]), *sorted(result["by_type"].items())]:
        cells = [f"{group[c]['mean']:15.3f}" if c in group else f"{'-':>15s}" for c in columns]
        print(f"{name:24s} {group['paper_mrr@10']['n']:3d} " + " ".join(cells))
    print("passage slots:", dict(slots))
    print(
        "latency ms:",
        {k: {p: round(x) for p, x in v.items()} for k, v in result["latency_ms"].items()},
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
