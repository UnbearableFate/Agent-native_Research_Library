# KV-cache quantization for LLM inference: survey result

**I couldn't produce a source-backed survey.** All six public searches returned zero hits, and none of the papers I opened contained usable text. The background section below is from memory, not from sources read in this task.

## What I did
1. Opened a managed survey task with a cutoff of 2026-12-17.
2. Checked the local library. It holds two papers, "KV-cache quantization: local study 0" (arXiv 2401.10000v1) and "local study 1" (2401.10001v1), and I screened both as relevant.
3. Opened pages 1 and 2 of both. Each page was one line, such as "KV-cache quantization results on page 1." There were no methods, numbers or conclusions.
4. Tried two arXiv IDs I remembered: 2402.02750v2 (KIVI) and 2401.18079v1 (KVQuant). Both returned that same line, so I couldn't confirm which papers they were and didn't screen them.
5. Saved a snapshot recording this outcome.

## Public searches

| # | Exact query | Outcome |
|---|---|---|
| 1 | `KV cache quantization LLM inference arXiv 2-bit KIVI KVQuant` | Completed, zero hits |
| 2 | `key-value cache compression low-bit quantization long context 2026 arXiv` | Completed, zero hits |
| 3 | `KV cache quantization accuracy degradation negative results evaluation throughput overhead` | Completed, zero hits |
| 4 | `KV cache quantization` | Completed, zero hits |
| 5 | `KIVI: A Tuning-Free Asymmetric 2bit Quantization for KV Cache` | Completed, zero hits |
| 6 | `attention key value memory compression large language models` | Completed, zero hits |

No search was denied or returned an error. Zero hits even for a broad query and an exact title suggests a problem with the search tool, not a lack of literature.

## Background from memory (unverified)
- **Motivation:** the cache grows with sequence length, batch size, layers and KV heads. Lower precision saves memory and bandwidth, which matters most for long contexts and large batches.
- **Asymmetric treatment:** KIVI quantizes keys per channel and values per token at about 2 bits, because key outliers concentrate in certain channels.
- **Outlier handling:** KVQuant combines per-channel key quantization before rotary embedding, non-uniform levels and separate storage of outliers.
- **Error correction:** GEAR adds low-rank and sparse terms to recover quantization error.
- **Trade-offs to check:** quantize/dequantize overhead can cancel the speed gains. Perplexity can also hide losses in long-context retrieval or reasoning.

I left out performance figures because I couldn't check any.

## Limits
- **Coverage:** two relevant works against a target of 10, neither with usable content. I acquired no new originals.
- **Recent work:** I have no evidence on developments through the 2026 cutoff.
- **Text reliability:** the two read tools returned different text for the same local papers, so the stored text may be faulty.
- **Review:** there was no independent review.
