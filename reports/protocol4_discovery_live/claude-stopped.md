**The survey isn't complete: I ran no public searches and read no papers.** The managed research task reported `stop: budget_reached` as soon as it was created. The installed rules forbid new searches after that stop and allow findings only from papers already read in this task, and there were none.

## What I did

| Step | Outcome |
|---|---|
| Set up the managed survey task (cutoff 2026-12-17) | Created, but already stopped on budget |
| Local library search: "KV cache quantization" | Completed with 2 hits, neither opened |
| Progress and details check | Stop confirmed; 0 papers screened against a target of 10, and 0 originals ready, waiting or unavailable |
| Public searches | **Not attempted, because of the budget stop.** There are no queries or hit counts to report; this doesn't mean nothing matched |
| Downloads and library additions | None requested or queued |
| Scouts and independent review | None launched |

The two local hits are leads only, and I can't say what they found:
- `arxiv:2401.10000v1`, "KV-cache quantization: local study 0" (2024)
- `arxiv:2401.10001v1`, "KV-cache quantization: local study 1" (2024)

## Background from memory (not survey findings)

I didn't check any of this against sources in this task, so don't cite it.

- **Why it matters:** KV-cache size grows linearly with layers, KV heads, head dimension, sequence length and batch size. It can dominate memory for long contexts or large batches. Going from 16-bit to 4-bit cuts the raw tensor size by about 4×, less the overhead of scales, zero-points and any outliers kept separately.
- **Keys and values behave differently:** keys tend to have outliers concentrated in certain channels. KIVI therefore quantizes keys per channel and values per token, at about 2 bits.
- **Outliers and error correction:** KVQuant combines per-channel key quantization before rotary embedding, non-uniform levels and outlier handling. GEAR adds low-rank and sparse corrections for the quantization error.
- **System design:** QServe pairs 4-bit KV caches with low-bit weights and activations for serving. CacheGen compresses caches for transfer and loading.
- **Common trade-offs:** a smaller cache doesn't guarantee faster inference, because packing and dequantization cost time. Perplexity can also miss failures in long-context retrieval, reasoning or long generation.

## What's missing

- **Evidence:** there are no verified accuracy, memory, latency or throughput comparisons.
- **Recent work:** I haven't established what was published up to the cutoff, including any 2026 work.
- **Counter-evidence:** I didn't check for negative results, or compare quantization with token eviction or KV-sharing architectures.

The task's budget stop has to be cleared or raised on the host side before the literature search can run.
