# KV-cache quantization for LLM inference: survey result

**This isn't a source-backed survey.** All eight public searches failed, and no original I opened had usable content. The overview below is from my background knowledge, with no citations checked in this task.

## Overview (from memory, unverified)

**Why it matters.** Cache size is roughly 2 × layers × KV heads × head dimension × tokens × bytes per value. For example, with 32 layers, 8 KV heads, head dimension 128 and 131,072 tokens:

| Precision | Cache per sequence, before quantization metadata |
|---|---|
| FP16 | 16 GiB |
| 4-bit | 4 GiB |
| 2-bit | 2 GiB |

**Main approaches**

| Approach | Example | Core idea |
|---|---|---|
| Asymmetric, tuning-free | KIVI (2402.02750) | 2-bit: keys per channel, values per token, with recent tokens kept at higher precision |
| Outlier-aware, non-uniform | KVQuant (2401.18079) | Quantizes keys before rotary embedding, uses calibrated non-uniform levels and stores outliers separately |
| Error-correcting | GEAR (2403.05527) | Adds low-rank and sparse corrections to a quantized cache |
| Rotation-based | QuaRot | Rotates activations to spread outliers before low-bit quantization |

**Practical points**
- **Keys and values behave differently:** keys tend to have strong channel outliers, so one scheme for both often works poorly at very low bit widths.
- **4-bit is usually the safer start:** 2-bit generally needs extra handling, such as outlier storage or a high-precision recent window.
- **Less memory doesn't guarantee lower latency:** gains show up mainly when memory capacity or bandwidth is the bottleneck. Packing and dequantization can cancel them.
- **Perplexity isn't enough:** also test long-context retrieval, reasoning and long generations on your own workload.
- **Tooling:** llama.cpp has cache-type settings, and Hugging Face Transformers has offered a quantized cache. Check current versions for support.

## What I did
- **Local library:** it held two matching papers, `2401.10000v1` and `2401.10001v1`. I opened pages 1 and 2 of each and found only one placeholder-like sentence per page, with no methods or results.
- **Known papers:** I submitted KIVI, KVQuant and GEAR (v1 of each) using IDs and titles from memory. All three were **pending** at last check, with no job receipt, so they aren't confirmed as queued or archived.
- **Reading those three:** each returned only "KV-cache quantization text", under the same reference, `provisional-1`. That doesn't confirm even their titles.
- **Coverage:** five works were screened against a target of 10. I didn't publish a summary to the library.

## Public search outcomes
Every attempt **failed with HTTP 503**. These are failures, not zero-hit results.

| # | Exact query | Outcome |
|---|---|---|
| 1 | `KV cache quantization LLM inference arXiv` | Failed, 503 |
| 2 | `KIVI asymmetric 2bit quantization KV cache per-channel key per-token value` | Failed, 503 |
| 3 | `KVQuant GEAR QAQ low-bit key-value cache compression outliers long context` | Failed, 503 |
| 4 | `rotation vector quantization KV cache QuaRot TurboQuant RotateKV` | Failed, 503 |
| 5 | `KV cache quantization accuracy degradation negative results reasoning long context evaluation 2025 2026` | Failed, 503 |
| 6 | `quantized KV cache implementation vLLM llama.cpp Hugging Face transformers throughput latency` | Failed, 503 |
| 7 | `KV cache quantization LLM inference arXiv` (retry of 1) | Failed, 503 |
| 8 | `KV cache quantization` | Failed, 503 |

## Limits
- **Recent work is missing:** I couldn't check 2025–2026 developments, and my background knowledge stops at June 2026.
- **No evidence on the hard questions:** I have no verified accuracy, speed or memory measurements, negative results, or head-to-head comparisons.
