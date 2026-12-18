# KV-cache quantization for LLM inference: survey attempt

**This is not a source-backed survey.** All three public searches were denied, and the two papers in your library contain no usable findings in the text I could read. The overview below is from memory and has no checked citations.

## What I did
- **Managed task:** I opened an ordinary-survey task with a cutoff of 2026-12-17.
- **Local library:** it holds two papers, and I recorded both in the task as relevant.
- **Reading:** I opened pages 1 and 2 of both papers. Each page returned a single line, "KV-cache quantization results on page N." I can't tell whether the papers are placeholders or the text extraction failed.
- **Coverage:** 2 relevant works against a target of 10. No new papers were submitted or downloaded, and I used no Scouts or independent reviewer.

## Public searches

| # | Exact query | Outcome |
|---|---|---|
| 1 | `KV cache quantization LLM inference arXiv 2-bit asymmetric per-channel key per-token value` | Denied by the runtime |
| 2 | `KV cache compression quantization 2026 arXiv long-context LLM` | Denied by the runtime |
| 3 | `KV cache quantization accuracy degradation negative results evaluation benchmark throughput` | Denied by the runtime |

Each returned "Permission denied by the runtime policy." These were refusals, not searches with zero hits, so they say nothing about what has been published. I did not retry them.

## What the local papers support
[arXiv:2401.10000v1](https://arxiv.org/abs/2401.10000v1) and [arXiv:2401.10001v1](https://arxiv.org/abs/2401.10001v1) (both pp. 1–2) support no conclusion about methods, accuracy, memory or speed.

## Background from memory (unverified)
**Why it matters:** the cache grows linearly with context length and batch size, so it can limit both. Lower precision reduces storage and data movement, but adds quantize/dequantize work.

| Approach | Idea | Examples to check |
|---|---|---|
| Asymmetric low-bit | Quantize keys per channel and values per token, because their outlier patterns differ | KIVI |
| Outlier and distribution handling | Quantize keys before rotary embedding, use non-uniform levels, or isolate outliers | KVQuant |
| Error correction | Add low-rank and sparse terms to recover quantization error | GEAR |
| Token-adaptive precision | Keep more bits for important tokens | ZipCache, QAQ |
| Pivot-token protection | Keep a few sensitive initial tokens accurate | IntactKV |
| Rotation-based | Rotate vectors to spread outliers before quantizing | RotateKV, TurboQuant |

**Points to check when comparing papers:**
- **Bit width:** 4-bit is generally considered easier than 2-bit, where the handling of outliers and grouping matters more.
- **Compression ratio:** nominal figures can omit scales, zero-points, outliers and any full-precision recent-token buffer.
- **Speed:** memory savings do not guarantee lower latency. Results depend on kernels, batch size and whether memory is the bottleneck.
- **Accuracy:** perplexity or short tasks can miss failures in long-context retrieval, reasoning and long generation.

## Limits
- I have no verified evidence for which method is best, how much accuracy is lost at a given bit width, or what speedup to expect.
- Recent work, negative results and current support in serving frameworks are not covered.
- The named methods are leads, not evidence. I did not submit them to the task because I couldn't check their metadata or editions.