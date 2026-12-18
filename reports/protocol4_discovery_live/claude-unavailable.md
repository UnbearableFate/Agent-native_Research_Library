# KV-cache quantization for LLM inference: partial survey

**This survey has no source-verified findings.** I had no public-search tool, and every paper I opened returned only placeholder text. The overview below comes from my background knowledge, so treat it as leads to check, not cited evidence.

## Overview (unverified)

**Why it matters:** The KV cache grows linearly with context length, batch size and layer count. At long context or large batch it can dominate memory, and reading it can limit decoding speed.

| Approach | Main idea | Lead |
|---|---|---|
| Asymmetric low-bit | Quantizes keys per channel and values per token, because key outliers cluster in fixed channels | [KIVI](https://arxiv.org/abs/2402.02750v1) |
| Calibrated low-bit for long context | Per-channel keys quantized before rotary embedding, non-uniform levels, separate outlier handling | [KVQuant](https://arxiv.org/abs/2401.18079v1) |
| Error correction | Adds low-rank and sparse terms to repair quantization error | [GEAR](https://arxiv.org/abs/2403.05527v1) |
| Saliency-based mixed precision | Gives more bits to tokens judged important | [ZipCache](https://arxiv.org/abs/2405.14256v1) |
| Rotation | Spreads outliers so simple uniform quantizers work; also covers weights and activations | [QuaRot](https://arxiv.org/abs/2404.00456v1) |
| Online vector quantization | Random rotation plus data-independent quantization, with distortion guarantees | [TurboQuant](https://arxiv.org/abs/2504.19874v1) |
| Compression for transfer | Quantizes and entropy-codes the cache to send it over a network | [CacheGen](https://arxiv.org/abs/2310.07240v1) |

**Practical expectations**
- **Bit width:** 8-bit is usually low risk and 4-bit is often workable. Around 2-bit generally needs structure-aware methods.
- **Speed:** smaller caches don't guarantee faster inference. Gains depend on kernels, dequantization cost and whether memory is the bottleneck.
- **Compression ratios:** check whether they include scales, outliers and any full-precision recent-token buffer.
- **Evaluation:** perplexity can hide failures in long-context retrieval, reasoning and long generation. Compare methods on the same model, context length and effective bits.

## What I did

- **Local library:** both the library search and the managed search returned the same two papers, `2401.10000v1` and `2401.10001v1`. I opened pages 1–2 of each and found only lines like "KV-cache quantization results on page 1."
- **Recalled papers:** I submitted the seven papers in the table using arXiv IDs from memory. Opening each returned only "KV-cache quantization text", so their titles and IDs remain unconfirmed.
- **Downloads:** all seven are pending, with no job receipts. They are not confirmed as queued or archived.
- **Saved record:** I saved a status snapshot that states these limits.

## Public search outcomes

| Searches attempted | Outcome |
|---|---|
| None | **Tool unavailable:** no query was issued, so there are no hit counts, and this is not a "zero results" finding |

## Gaps

- The nine papers screened are one short of the library's breadth target of 10. They reflect local holdings and my recall, not a systematic search.
- Work after mid-2025 is not covered, and I did not check for later versions of these papers.
- I can't support any numerical comparison or ranking of the methods.
