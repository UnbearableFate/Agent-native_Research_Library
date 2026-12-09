"""P0 embedding gate: compare the running adapter against the upstream reference.

Reference = plain SentenceTransformer (fp32, CPU) exactly as in the pinned model card,
independent of the adapter's code. Usage:

    uv run --extra embedding python scripts/p0_model_gate.py --url http://127.0.0.1:8610 \
        --out reports/p0_model_gate_bf16.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import time

import httpx
import numpy as np
import torch

from agent_native_research_library.embedding.model import (
    MODEL_ID,
    PAPER_INSTRUCTION,
    PASSAGE_INSTRUCTION,
    PINNED_REVISION,
)

TEXTS = [
    "Muon",
    "Title: Shampoo: Preconditioned Stochastic Tensor Optimization\n\nAbstract: Preconditioned "
    "gradient methods are among the most general and powerful tools in optimization.",
    "Title: SOAP: Improving and Stabilizing Shampoo using Adam\n\nAbstract: There is growing "
    "evidence of the effectiveness of Shampoo, a higher-order preconditioning method.",
    "The Kronecker factorization gives L = sum G G^T and R = sum G^T G; the update is "
    "W <- W - eta * L^{-1/4} G R^{-1/4}, with the inverse roots refreshed every f steps.",
    "We refresh the preconditioner every 10 steps and use grafting; ablations in Table 3 show "
    "the update interval of 10 gives 1.2x wall-clock speedup.",
    "最適化手法の曲率情報を利用した前処理行列の更新頻度を下げることで計算コストを削減する。",
    "自适应优化器通过二阶曲率信息对梯度进行预处理，从而加速大模型训练的收敛。",
    "Ελάχιστα τετράγωνα και βελτιστοποίηση: ∇f(x) = 0 ⇒ x* = argmin f(x); ‖x‖₂ ≤ 1, α ∈ ℝ.",
    "emoji & symbols 🚀 → ∑_{i=1}^{n} x_i² ≥ (∑ x_i)²/n; naïve café résumé; tab\tand\nnewline.",
    "```python\nfor p in params:\n    p.grad = precondition(p.grad, L, R)\n```",
    "| Method | Steps | Perplexity |\n|---|---|---|\n| AdamW | 100k | 18.4 |\n| Muon | 100k | 17.6 |",
    "Biological homeostasis maintains stable internal conditions through negative feedback loops, "
    "analogous to adaptive step-size control in optimizers.",
    "Short.",
    "a",
    "Distributed training with ZeRO-3 shards optimizer states, gradients and parameters across "
    "data-parallel ranks to reduce per-GPU memory.",
    "Title: Deep Residual Learning for Image Recognition\n\nAbstract: Deeper neural networks are "
    "more difficult to train. We present a residual learning framework to ease the training.",
    (
        "Natural gradient descent preconditions updates with the inverse Fisher information matrix. "
        "K-FAC approximates the Fisher with a Kronecker product of layer-wise factors. "
    )
    * 8,
    ("Long passage about second-order optimization and its distributed implementation. " * 60),
    ("Another long mixed passage with math $\\nabla^2 f(x) \\succeq \\mu I$ and tables. " * 120),
    "Query-like text: what update interval was used for the preconditioner in the experiments?",
    "arXiv:2402.12345v2 doi:10.1145/3593013.3594088 https://example.org/a?b=c&d=e#frag",
    "   leading and trailing whitespace   ",
    "Mixed 日本語 English 中文 العربية русский text in a single passage about Muon optimizers.",
    "The quick brown fox. " * 200,
    "Sequence of numbers: " + " ".join(str(i) for i in range(400)),
]

QUERIES = [
    "curvature-aware preconditioner refresh",
    "methods reducing preconditioner update cost",
    "what update interval was used in a particular experiment?",
    "factorization and inverse-root formulas",
    "前処理行列の更新コストを下げる手法",
    "adaptive optimizer biological homeostasis analogy",
]


def cos(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    return (a * b).sum(1) / (np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1))


def post(client: httpx.Client, path: str, body: dict) -> dict:
    r = client.post(path, json=body)
    r.raise_for_status()
    return r.json()


def embed(client: httpx.Client, texts: list[str], input_type: str | None) -> np.ndarray:
    body: dict = {"model": MODEL_ID, "input": texts}
    if input_type:
        body["input_type"] = input_type
    d = post(client, "/v1/embeddings", body)
    assert [x["index"] for x in d["data"]] == list(range(len(texts))), "order changed"
    return np.asarray([x["embedding"] for x in d["data"]], dtype=np.float32)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8610")
    ap.add_argument("--out", required=True)
    ap.add_argument("--api-key", default=None)
    args = ap.parse_args()

    headers = {"Authorization": f"Bearer {args.api_key}"} if args.api_key else {}
    client = httpx.Client(base_url=args.url, timeout=300, headers=headers)
    health = client.get("/healthz").json()
    result: dict = {"healthz": health, "checks": {}}

    # -- reference: upstream documented usage, fp32 CPU, pinned revision
    from sentence_transformers import SentenceTransformer

    ref = SentenceTransformer(
        MODEL_ID, revision=PINNED_REVISION, device="cpu", model_kwargs={"dtype": torch.float32}
    )
    ref.max_seq_length = 4096
    t0 = time.perf_counter()
    ref_doc = ref.encode(TEXTS, convert_to_numpy=True)  # no instruction on documents
    ref_qp = ref.encode(
        QUERIES + TEXTS[:14],
        prompt=f"Instruct: {PASSAGE_INSTRUCTION}\nQuery: ",
        convert_to_numpy=True,
    )
    ref_qpaper = ref.encode(
        QUERIES + TEXTS[:14],
        prompt=f"Instruct: {PAPER_INSTRUCTION}\nQuery: ",
        convert_to_numpy=True,
    )
    result["reference_seconds"] = round(time.perf_counter() - t0, 1)

    qtexts = QUERIES + TEXTS[:14]
    svc_doc = embed(client, TEXTS, None)
    svc_qp = embed(client, qtexts, "query_passage")
    svc_qpaper = embed(client, qtexts, "query_paper")

    def summarize(name: str, a: np.ndarray, b: np.ndarray) -> dict:
        c = cos(a, b)
        norms = np.linalg.norm(a, axis=1)
        return {
            "n": int(len(a)),
            "dim": int(a.shape[1]),
            "cos_min": float(c.min()),
            "cos_mean": float(c.mean()),
            "finite": bool(np.isfinite(a).all()),
            "norm_min": float(norms.min()),
            "norm_max": float(norms.max()),
            "norm_ok_1e-3": bool(np.abs(norms - 1).max() < 1e-3),
            "pass_cos_0.999": bool(c.min() >= 0.999),
        }

    result["checks"]["document_vs_reference"] = summarize("doc", svc_doc, ref_doc)
    result["checks"]["query_passage_vs_reference"] = summarize("qp", svc_qp, ref_qp)
    result["checks"]["query_paper_vs_reference"] = summarize("qpaper", svc_qpaper, ref_qpaper)

    # -- role separation: the same text under different roles must differ,
    #    and the document path must equal the *unprompted* reference (no hidden prefix).
    q_as_doc = embed(client, QUERIES, None)
    q_as_passage = embed(client, QUERIES, "query_passage")
    result["checks"]["roles_differ"] = {
        "cos_doc_vs_passage_max": float(cos(q_as_doc, q_as_passage).max()),
        "distinct": bool(cos(q_as_doc, q_as_passage).max() < 0.9999),
    }
    ref_q_raw = ref.encode(QUERIES, convert_to_numpy=True)
    result["checks"]["default_role_is_document_no_prefix"] = summarize("raw", q_as_doc, ref_q_raw)
    # double prompting guard: a pre-prefixed query sent as query_passage must NOT equal the
    # properly prefixed query (it is prefixed twice) -> proves adapter prefixes exactly once.
    pre = [f"Instruct: {PASSAGE_INSTRUCTION}\nQuery: {q}" for q in QUERIES]
    once_via_doc = embed(client, pre, None)  # caller pre-formatted, document role
    once_via_role = embed(client, QUERIES, "query_passage")
    twice = embed(client, pre, "query_passage")
    result["checks"]["prefix_exactly_once"] = {
        "doc_role_with_manual_prefix_equals_query_role_min_cos": float(
            cos(once_via_doc, once_via_role).min()
        ),
        "double_prefix_differs_max_cos": float(cos(twice, once_via_role).max()),
    }

    # -- repeatability and singleton/batch parity
    again = embed(client, TEXTS, None)
    result["checks"]["repeatability_min_cos"] = float(cos(svc_doc, again).min())
    single = np.vstack([embed(client, [t], None) for t in TEXTS])
    result["checks"]["singleton_vs_batch"] = summarize("single", single, svc_doc)
    shuffled = list(reversed(range(len(TEXTS))))
    rev = embed(client, [TEXTS[i] for i in shuffled], None)
    result["checks"]["order_preserved_min_cos"] = float(cos(rev, svc_doc[shuffled]).min())

    # -- bounded input: no silent truncation
    over = client.post("/v1/embeddings", json={"input": "word " * 6000})
    result["checks"]["overlong_rejected"] = {
        "status": over.status_code,
        "body": over.json().get("error", {}).get("code"),
    }
    empty = client.post("/v1/embeddings", json={"input": ["ok", "  "]})
    result["checks"]["empty_rejected"] = {"status": empty.status_code}
    big = client.post("/v1/embeddings", json={"input": ["x"] * 65})
    result["checks"]["batch_bound"] = {"status": big.status_code}

    # -- latency / throughput at representative chunk lengths
    def chunk(n_words: int) -> str:
        return " ".join(["optimizer"] * n_words)

    perf: dict = {}
    for label, words, batch in (("~256tok", 190, 16), ("~512tok", 380, 16), ("~1024tok", 760, 8)):
        texts = [chunk(words) + f" {i}" for i in range(batch)]
        embed(client, texts, None)  # warm
        times = []
        for _ in range(5):
            t = time.perf_counter()
            embed(client, texts, None)
            times.append(time.perf_counter() - t)
        perf[label] = {
            "batch": batch,
            "median_s": round(statistics.median(times), 3),
            "texts_per_s": round(batch / statistics.median(times), 1),
        }
    # query latency (single short query)
    lat = []
    for i in range(40):
        t = time.perf_counter()
        embed(client, [f"preconditioner update cost {i}"], "query_passage")
        lat.append((time.perf_counter() - t) * 1000)
    lat.sort()
    perf["query_latency_ms"] = {
        "p50": round(lat[len(lat) // 2], 1),
        "p95": round(lat[int(len(lat) * 0.95) - 1], 1),
    }
    result["perf"] = perf

    with open(args.out, "w") as f:
        json.dump(result, f, indent=1, default=str)
    print(json.dumps(result["checks"], indent=1))
    print(json.dumps(perf, indent=1))


if __name__ == "__main__":
    main()
