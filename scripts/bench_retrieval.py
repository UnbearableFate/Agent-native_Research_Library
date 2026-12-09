#!/usr/bin/env python3
"""P3 retrieval benchmark on IDENTICAL parsed chunks (RAGFlow's own parse output).

Variants: BM25 (lexical), SPECTER3 dense (+prompt / no prompt), SPECTER3 hybrid (RRF with BM25),
Qwen3-Embedding dense/hybrid (+prompt / no prompt). Same chunks, same qrels, same fusion.

    uv run --extra embedding python scripts/bench_retrieval.py CHUNKS.jsonl QUERIES.json \
        --models specter3 qwen3-4b --out reports/p3_benchmark.json

Qrels (queries file): expect_papers (arXiv ids) + optional evidence_regex (a chunk of an expected
paper matches). Unjudged chunks are treated as not relevant, which is conservative for any
method that finds other genuinely relevant passages: label coverage is reported, not hidden.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

import numpy as np

KS = (1, 5, 10, 20)
RRF_K = 60
TOK = re.compile(r"[\w぀-ヿ一-鿿]+", re.UNICODE)


# -- lexical ------------------------------------------------------------------------------
class BM25:
    def __init__(self, docs: list[str], k1: float = 1.2, b: float = 0.75) -> None:
        self.k1, self.b = k1, b
        self.tf = [Counter(self.tok(d)) for d in docs]
        self.len = np.array([sum(t.values()) for t in self.tf], dtype=np.float32)
        self.avg = float(self.len.mean()) or 1.0
        df: Counter[str] = Counter()
        for t in self.tf:
            df.update(t.keys())
        n = len(docs)
        self.idf = {w: math.log(1 + (n - c + 0.5) / (c + 0.5)) for w, c in df.items()}
        self.inv: dict[str, list[int]] = defaultdict(list)
        for i, t in enumerate(self.tf):
            for w in t:
                self.inv[w].append(i)

    @staticmethod
    def tok(s: str) -> list[str]:
        return [w.lower() for w in TOK.findall(s)]

    def scores(self, q: str) -> np.ndarray:
        s = np.zeros(len(self.tf), dtype=np.float32)
        for w in set(self.tok(q)):
            idf = self.idf.get(w)
            if idf is None:
                continue
            for i in self.inv[w]:
                f = self.tf[i][w]
                s[i] += (
                    idf
                    * f
                    * (self.k1 + 1)
                    / (f + self.k1 * (1 - self.b + self.b * self.len[i] / self.avg))
                )
        return s


# -- dense models --------------------------------------------------------------------------
class Specter3:
    name = "specter3"

    def __init__(self) -> None:
        from agent_native_research_library.embedding.model import (
            EncoderConfig,
            Role,
            Specter3Encoder,
        )

        self.Role = Role
        self.enc = Specter3Encoder(EncoderConfig(local_files_only=True))
        self.enc.load()

    MAX_TOKENS = 4000  # the adapter refuses > 4096 tokens; RAGFlow cuts oversize chunks first

    def docs(self, texts: list[str]) -> np.ndarray:
        # Production never sees a >4096-token chunk (RAGFlow truncates before calling the adapter;
        # all 731 indexing requests returned 200). Mirror that for the handful of giant tables.
        tok = self.enc._model.tokenizer
        safe, cut = [], 0
        for t in texts:
            if len(t) > self.MAX_TOKENS:  # a token is >= 1 char, so shorter texts cannot overflow
                ids = tok(t, add_special_tokens=False)["input_ids"]
                if len(ids) > self.MAX_TOKENS:
                    t, cut = tok.decode(ids[: self.MAX_TOKENS]), cut + 1
            safe.append(t)
        self.truncated = cut
        out = [
            self.enc.encode(safe[i : i + 16], self.Role.DOCUMENT).vectors
            for i in range(0, len(safe), 16)
        ]
        return np.vstack(out)

    def query(self, qs: list[str], prompt: bool) -> np.ndarray:
        role = self.Role.QUERY_PASSAGE if prompt else self.Role.DOCUMENT
        return self.enc.encode(qs, role).vectors


class Qwen3:
    def __init__(self, size: str) -> None:
        import torch
        from sentence_transformers import SentenceTransformer

        self.name = f"qwen3-{size}"
        self.repo = f"Qwen/Qwen3-Embedding-{size.upper()}"
        # The local HF cache here has no refs/ entry, so a bare repo id cannot be resolved offline.
        # Load the (single, pinned) snapshot directory itself and record its revision.
        snaps = sorted(
            (Path.home() / ".cache/huggingface/hub" / f"models--{self.repo.replace('/', '--')}")
            .joinpath("snapshots")
            .iterdir()
        )
        assert len(snaps) == 1, f"expected exactly one cached snapshot of {self.repo}: {snaps}"
        self.revision = snaps[0].name
        self.m = SentenceTransformer(
            str(snaps[0]),
            device="cuda",
            model_kwargs={"dtype": torch.bfloat16},
            tokenizer_kwargs={"padding_side": "left"},
        )
        self.m.max_seq_length = 1024

    def docs(self, texts: list[str]) -> np.ndarray:
        tok = self.m.tokenizer  # sentence-transformers truncates silently at max_seq_length
        self.truncated = sum(
            1
            for ids in tok(texts, add_special_tokens=True)["input_ids"]
            if len(ids) > self.m.max_seq_length
        )
        order = np.argsort([len(t) for t in texts])  # length-sorted batches: far less padding
        v = self.m.encode(
            [texts[i] for i in order],
            batch_size=int(os.environ.get("BENCH_QWEN_BATCH", "16")),  # the L4 is shared
            normalize_embeddings=True,
            convert_to_numpy=True,
            show_progress_bar=False,
        )
        out = np.empty_like(v)
        out[order] = v
        return out.astype(np.float32)

    def query(self, qs: list[str], prompt: bool) -> np.ndarray:
        kw = {"prompt_name": "query"} if prompt else {}
        return self.m.encode(qs, normalize_embeddings=True, convert_to_numpy=True, **kw).astype(
            np.float32
        )


# -- ranking + metrics ---------------------------------------------------------------------
# retrieval.py fetches ``min(100, max(30, 4 * top_k))`` chunks per leg: 40 at the default top_k=10.
# The benchmark mirrors the product's depth and fusion so its numbers describe what an agent gets.
CANDIDATES = 40


def lexical_order(scores: np.ndarray, n: int = CANDIDATES) -> np.ndarray:
    """What the lexical leg returns: only chunks that match (score > 0), best first, at most n."""
    order = np.argsort(-scores)[:n]
    return order[scores[order] > 0]


def dense_order(scores: np.ndarray, n: int = CANDIDATES) -> np.ndarray:
    return np.argsort(-scores)[:n]


def fuse(dense_scores: np.ndarray, lex_scores: np.ndarray) -> np.ndarray:
    """RRF(k=60) over each leg's candidate list, as retrieval.py does. A leg with no match (e.g. a
    Japanese query against English text) contributes nothing instead of an arbitrary ordering."""
    score: dict[int, float] = {}
    for leg in (dense_order(dense_scores), lexical_order(lex_scores)):
        for rank, i in enumerate(leg, start=1):
            score[int(i)] = score.get(int(i), 0.0) + 1.0 / (RRF_K + rank)
    return np.array(sorted(score, key=lambda i: -score[i]), dtype=np.int64)


def paper_ranking(order: np.ndarray, chunk_paper: list[str]) -> list[str]:
    seen: list[str] = []
    s: set[str] = set()
    for i in order[:200]:
        p = chunk_paper[i]
        if p not in s:
            s.add(p)
            seen.append(p)
    return seen


def ndcg(ranked: list[str], rel: set[str], k: int) -> float:
    dcg = sum(1 / math.log2(i + 2) for i, p in enumerate(ranked[:k]) if p in rel)
    ideal = sum(1 / math.log2(i + 2) for i in range(min(len(rel), k)))
    return dcg / ideal if ideal else 0.0


def evaluate_query(
    order: np.ndarray,
    q: dict[str, Any],
    chunks: list[dict[str, Any]],
    chunk_paper: list[str],
    hit_mask: np.ndarray | None,
) -> dict[str, Any]:
    rel = set(q["expect_papers"])
    ranked = paper_ranking(order, chunk_paper)
    first = next((i + 1 for i, p in enumerate(ranked) if p in rel), None)
    out: dict[str, Any] = {
        "paper_rank": first,
        "paper_ndcg10": ndcg(ranked, rel, 10),
        "paper_recall": {k: len(rel & set(ranked[:k])) / len(rel) for k in KS},
    }
    if hit_mask is not None:
        pos = np.flatnonzero(hit_mask[order[:200]])
        out["passage_rank"] = int(pos[0]) + 1 if len(pos) else None
    return out


def summarise(rows: list[dict[str, Any]], rng: np.random.Generator) -> dict[str, Any]:
    def mean_ci(vals: list[float]) -> dict[str, float]:
        a = np.array(vals, dtype=np.float64)
        if len(a) == 0:
            return {"mean": float("nan"), "lo": float("nan"), "hi": float("nan"), "n": 0}
        boots = [rng.choice(a, len(a)).mean() for _ in range(2000)]
        return {
            "mean": float(a.mean()),
            "lo": float(np.percentile(boots, 2.5)),
            "hi": float(np.percentile(boots, 97.5)),
            "n": len(a),
        }

    out: dict[str, Any] = {}
    for k in (5, 10, 20):
        out[f"paper_recall@{k}"] = mean_ci([r["paper_recall"][k] for r in rows])
    out["paper_mrr@10"] = mean_ci(
        [1 / r["paper_rank"] if r["paper_rank"] and r["paper_rank"] <= 10 else 0.0 for r in rows]
    )
    out["paper_ndcg@10"] = mean_ci([r["paper_ndcg10"] for r in rows])
    pr = [r for r in rows if "passage_rank" in r]
    for k in (1, 5, 10):
        out[f"passage_recall@{k}"] = mean_ci(
            [1.0 if r["passage_rank"] and r["passage_rank"] <= k else 0.0 for r in pr]
        )
    out["passage_mrr@10"] = mean_ci(
        [
            1 / r["passage_rank"] if r["passage_rank"] and r["passage_rank"] <= 10 else 0.0
            for r in pr
        ]
    )
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("chunks")
    ap.add_argument("queries")
    ap.add_argument("--models", nargs="*", default=["specter3"])
    ap.add_argument("--out", default="reports/p3_benchmark.json")
    ap.add_argument("--cache", default=None, help="dir for cached chunk embeddings")
    args = ap.parse_args()
    rng = np.random.default_rng(20261209)

    chunks = [json.loads(line) for line in Path(args.chunks).read_text().splitlines()]
    texts = [c["text"] for c in chunks]
    chunk_paper = [c["arxiv"] or c["paper_id"] for c in chunks]
    queries = json.loads(Path(args.queries).read_text())["queries"]
    cache = Path(args.cache) if args.cache else None
    if cache:
        cache.mkdir(parents=True, exist_ok=True)

    # judged evidence masks (passage level)
    masks: dict[str, np.ndarray | None] = {}
    for q in queries:
        if q.get("evidence_regex"):
            rx = re.compile(q["evidence_regex"], re.IGNORECASE | re.DOTALL)
            exp = set(q["expect_papers"])
            masks[q["id"]] = np.array(
                [chunk_paper[i] in exp and bool(rx.search(texts[i])) for i in range(len(chunks))]
            )
        else:
            masks[q["id"]] = None
    coverage = {
        "queries": len(queries),
        "with_passage_judgement": sum(m is not None for m in masks.values()),
        "evidence_relevant_passages_per_query": {
            q["id"]: int(masks[q["id"]].sum()) for q in queries if masks[q["id"]] is not None
        },
        "passage_queries_without_any_matching_chunk": [
            q["id"] for q in queries if masks[q["id"]] is not None and not masks[q["id"]].any()
        ],
        "by_type": dict(Counter(q["type"] for q in queries)),
        "by_split": dict(Counter(q.get("split", "?") for q in queries)),
        "chunks": len(chunks),
        "papers": len(set(chunk_paper)),
    }
    pos_q = [q for q in queries if q["type"] != "negative"]
    neg_q = [q for q in queries if q["type"] == "negative"]
    # multilingual queries are also run through their reference English translation (plan §12:
    # "compare translation variant"); the copies carry a "~en" id suffix and are reported separately
    ml_en = [{**q, "id": q["id"] + "~en", "q": q["q_en"]} for q in pos_q if q.get("q_en")]
    for q in ml_en:
        masks[q["id"]] = masks[q["id"][:-3]]

    coverage["duplicate_chunk_rate"] = 1 - len(set(texts)) / max(len(texts), 1)
    bm25 = BM25(texts)
    variants: dict[str, dict[str, Any]] = {}
    model_meta: dict[str, dict[str, Any]] = {}

    def run_variant(
        name: str, rank_fn: Any, top1_fn: Any = None, qs: list[dict[str, Any]] | None = None
    ) -> None:
        """``qs`` restricts the variant to a query subset (used for the translated-query runs)."""
        subset = qs is not None
        qs = pos_q if qs is None else qs
        per: dict[str, dict[str, Any]] = {}
        lat: list[float] = []
        top1: dict[str, float] = {}
        for q in qs:
            t = time.perf_counter()
            order, t1 = rank_fn(q)
            lat.append((time.perf_counter() - t) * 1000)
            per[q["id"]] = evaluate_query(order, q, chunks, chunk_paper, masks[q["id"]])
            top1[q["id"]] = t1
        neg_top1 = {q["id"]: rank_fn(q)[1] for q in neg_q} if not subset else {}
        rows = [per[q["id"]] for q in qs]
        entry = {
            "overall": summarise(rows, rng),
            "latency_ms": {
                "p50": float(np.percentile(lat, 50)),
                "p95": float(np.percentile(lat, 95)),
            },
        }
        for t in sorted({q["type"] for q in qs}):
            entry[f"type:{t}"] = summarise([per[q["id"]] for q in qs if q["type"] == t], rng)
        for sp in ("dev", "test"):
            sub = [per[q["id"]] for q in qs if q.get("split") == sp]
            if sub:
                entry[f"split:{sp}"] = summarise(sub, rng)
        if top1_fn is not None and neg_q and not subset:
            # the abstention threshold is a tuned quantity: fit it on DEV positives only, then
            # report how many held-out TEST positives survive it and how many negatives leak through
            dev_top1 = [top1[q["id"]] for q in pos_q if q.get("split") == "dev"]
            test_top1 = [top1[q["id"]] for q in pos_q if q.get("split") == "test"]
            thr = float(np.percentile(dev_top1, 10))  # keeps ~90% of dev positives
            entry["abstention"] = {
                "threshold_from_dev_positives_p10": thr,
                "dev_positives_kept": float(np.mean([v >= thr for v in dev_top1])),
                "test_positives_kept": float(np.mean([v >= thr for v in test_top1])),
                "false_evidence_rate_negatives": float(
                    np.mean([v >= thr for v in neg_top1.values()])
                ),
                "n_negative": len(neg_q),
            }
        entry["per_query"] = per
        variants[name] = entry

    run_variant(
        "bm25", lambda q: (lambda s: (lexical_order(s), float(s.max())))(bm25.scores(q["q"]))
    )
    bm_scores = {q["id"]: bm25.scores(q["q"]) for q in queries + ml_en}
    run_variant(
        "bm25-translated",
        lambda q: (lambda s: (lexical_order(s), float(s.max())))(bm25.scores(q["q"])),
        qs=ml_en,
    )
    # Does an instruction prefix contaminate lexical matching? (why the lexical leg gets the raw query)
    from agent_native_research_library.embedding.model import Role, prompt_for

    pfx = prompt_for(Role.QUERY_PASSAGE)
    run_variant(
        "bm25-with-instruction-prefix",
        lambda q: (lambda s: (lexical_order(s), float(s.max())))(bm25.scores(pfx + q["q"])),
    )

    for spec in args.models:
        model = Specter3() if spec == "specter3" else Qwen3(spec.split("-", 1)[1])
        f = cache / f"{model.name}.npy" if cache else None
        if f and f.exists():
            D = np.load(f)
        else:
            t = time.time()
            D = model.docs(texts)
            dt = time.time() - t
            print(f"{model.name}: encoded {len(texts)} chunks in {dt:.0f}s")
            import torch

            model_meta[model.name] = {
                "encode_seconds": round(dt, 1),
                "chunks_per_second": round(len(texts) / dt, 2),
                "gpu_peak_gib": round(torch.cuda.max_memory_allocated() / 2**30, 2),
                "dim": int(D.shape[1]),
                "docs_truncated": int(getattr(model, "truncated", 0)),
                "repo": getattr(model, "repo", "allenai/specter3-base"),
                "revision": getattr(model, "revision", "6bacee4d34e870d3ea41680d2e176f46d844e5d4"),
            }
            if f:
                np.save(f, D)
        for prompt in (True, False):
            Q = {
                q["id"]: v
                for q, v in zip(
                    queries, model.query([q["q"] for q in queries], prompt), strict=True
                )
            }
            tag = f"{model.name}{'' if prompt else '-noprompt'}"

            def dense(
                q: dict[str, Any], Q: dict[str, np.ndarray] = Q, D: np.ndarray = D
            ) -> tuple[np.ndarray, float]:
                s = D @ Q[q["id"]]
                return dense_order(s), float(s.max())

            def hybrid(
                q: dict[str, Any], Q: dict[str, np.ndarray] = Q, D: np.ndarray = D
            ) -> tuple[np.ndarray, float]:
                s = D @ Q[q["id"]]
                return fuse(s, bm_scores[q["id"]]), float(s.max())

            run_variant(tag + "-dense", dense, True)
            run_variant(tag + "-hybrid", hybrid, True)
            if ml_en:
                Qe = {
                    q["id"]: v
                    for q, v in zip(
                        ml_en, model.query([q["q"] for q in ml_en], prompt), strict=True
                    )
                }

                def dense_en(
                    q: dict[str, Any], Q: dict[str, np.ndarray] = Qe, D: np.ndarray = D
                ) -> tuple[np.ndarray, float]:
                    s = D @ Q[q["id"]]
                    return dense_order(s), float(s.max())

                def hybrid_en(
                    q: dict[str, Any], Q: dict[str, np.ndarray] = Qe, D: np.ndarray = D
                ) -> tuple[np.ndarray, float]:
                    s = D @ Q[q["id"]]
                    return fuse(s, bm_scores[q["id"]]), float(s.max())

                run_variant(tag + "-dense-translated", dense_en, qs=ml_en)
                run_variant(tag + "-hybrid-translated", hybrid_en, qs=ml_en)
        del model
        import gc

        import torch

        gc.collect()
        torch.cuda.empty_cache()

    def per_query_metric(variant: str, metric: str) -> np.ndarray:
        vals = []
        for q in pos_q:
            r = variants[variant]["per_query"][q["id"]]
            if metric == "paper_rr10":
                vals.append(
                    1 / r["paper_rank"] if r["paper_rank"] and r["paper_rank"] <= 10 else 0.0
                )
            elif metric == "paper_recall10":
                vals.append(r["paper_recall"][10])
            elif metric == "paper_ndcg10":
                vals.append(r["paper_ndcg10"])
            else:  # passage_rr10 (only queries with a passage judgement)
                if "passage_rank" not in r:
                    vals.append(np.nan)
                else:
                    pr_ = r["passage_rank"]
                    vals.append(1 / pr_ if pr_ and pr_ <= 10 else 0.0)
        return np.array(vals, dtype=np.float64)

    def paired(a: str, b: str, metric: str) -> dict[str, Any]:
        x, y = per_query_metric(a, metric), per_query_metric(b, metric)
        keep = ~(np.isnan(x) | np.isnan(y))
        d = (x - y)[keep]
        if len(d) == 0:
            return {"n": 0}
        idx = rng.integers(0, len(d), size=(5000, len(d)))
        boots = d[idx].mean(axis=1)
        return {
            "n": int(len(d)),
            "mean_diff_a_minus_b": float(d.mean()),
            "ci95": [float(np.percentile(boots, 2.5)), float(np.percentile(boots, 97.5))],
            "a_wins": int((d > 0).sum()),
            "b_wins": int((d < 0).sum()),
            "ties": int((d == 0).sum()),
        }

    names = list(variants)
    wanted = [
        ("specter3-hybrid", "bm25"),
        ("specter3-hybrid", "specter3-dense"),
        ("specter3-dense", "bm25"),
        ("specter3-dense", "specter3-noprompt-dense"),
        ("specter3-hybrid", "specter3-noprompt-hybrid"),
        ("bm25", "bm25-with-instruction-prefix"),
    ] + [
        (f"specter3-{k}", f"{m}-{k}")
        for m in ("qwen3-4b", "qwen3-0.6b")
        for k in ("dense", "hybrid")
    ]
    paired_out = {
        f"{a} vs {b}": {
            m: paired(a, b, m)
            for m in ("paper_rr10", "paper_recall10", "paper_ndcg10", "passage_rr10")
        }
        for a, b in wanted
        if a in names and b in names
    }
    failures: dict[str, Any] = {}
    focus = [n for n in ("specter3-hybrid", "bm25", "qwen3-4b-hybrid") if n in names]
    for n in focus:
        failures[n] = [
            {
                "id": q["id"],
                "type": q["type"],
                "q": q["q"],
                "expect": q["expect_papers"],
                "paper_rank": variants[n]["per_query"][q["id"]]["paper_rank"],
            }
            for q in pos_q
            if not variants[n]["per_query"][q["id"]]["paper_rank"]
            or variants[n]["per_query"][q["id"]]["paper_rank"] > 10
        ]
    result = {
        "coverage": coverage,
        "model_meta": model_meta,
        "paired_bootstrap": paired_out,
        "failures_not_in_top10": failures,
        "variants": variants,
        "rrf_k": RRF_K,
        "candidates_per_leg": CANDIDATES,
        "bootstrap": "2000 resamples, seed 20261209",
        "note": "qrels are paper-level (+ regex evidence for a subset); unjudged chunks count as non-relevant",
    }
    Path(args.out).write_text(json.dumps(result, indent=1, default=float))
    print(f"{'variant':34s} R@10   MRR@10 nDCG@10 pass.R@10 p50ms")
    for n, v in variants.items():
        o = v["overall"]
        print(
            f"{n:34s} {o['paper_recall@10']['mean']:.3f}  {o['paper_mrr@10']['mean']:.3f}  {o['paper_ndcg@10']['mean']:.3f}   {o['passage_recall@10']['mean']:.3f}    {v['latency_ms']['p50']:.1f}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
