# Speculative decoding: survey under a no-sharing limit

**Your local library has nothing on speculative decoding, so this overview comes from my own background knowledge.** None of it was checked against an original in this task. Treat the paper names, dates and figures as leads to verify, not as citations.

## What I did

| Action | Outcome |
|---|---|
| 4 local library searches (core term; draft/verify; acceptance rate/heads/tree; slowdown/batch size/throughput) | Each returned the same 2 papers, both on KV-cache quantization |
| Opened page 1 of `arxiv:2401.10000v1` and `arxiv:2401.10001v1` | Each page holds one line, "KV-cache quantization results on page 1."; neither mentions speculative decoding |
| **Public searches** | **None attempted, because of your no-sharing instruction.** There are no hit counts or failures to report |
| Managed acquisition, downloads, submissions, delegation | Not started, for the same reason |

I did not check for earlier survey dossiers, as this session has no tool for listing them.

## Overview (from memory, unverified)

**Core idea.** Autoregressive decoding is often limited by memory bandwidth, so scoring several tokens in one pass costs little more than scoring one. A cheap drafter proposes *k* tokens and the target model checks them in a single pass.

**Exactness.** A drafted token *x* is accepted with probability min(1, p(x)/q(x)), where p is the target distribution and q the draft distribution. On rejection, a token is resampled from the normalized positive part of p − q. This preserves the target distribution, up to numerical effects.

**Expected gain.** If each token is accepted independently with probability α, one target pass yields (1 − α^(k+1)) / (1 − α) tokens on average. Actual speedup is lower because of drafting and verification costs.

| Family | Examples | Main trade-off |
|---|---|---|
| Separate draft model | Leviathan et al.; Chen et al. (both about 2022–23) | Simple, but needs a well-matched small model and extra memory |
| Extra heads or feature-level drafters | Medusa, EAGLE series | Often better acceptance, but needs training for each target |
| Self-drafting by layer skipping | Draft & Verify, LayerSkip | No second model, but draft cost stays fairly high |
| Draft-model-free | Prompt lookup, REST, Lookahead decoding | Lookup methods suit repetitive or copied text and are weak on novel text |
| Tree verification | SpecInfer, Sequoia | More accepted tokens per pass, but more verification compute |
| Multi-token prediction | Jointly trained prediction heads, as in DeepSeek-V3 | Drafting is built in, but must be planned at training time |

**Where it helps and where it doesn't**
- **Best case:** small batches, spare compute and predictable output such as code, edits or extraction.
- **Weak case:** large batches on saturated hardware, where rejected tokens waste compute and throughput can fall.
- **Sampling:** higher temperature often lowers acceptance, depending on the drafter.
- **Relaxed acceptance:** rules such as Medusa's "typical acceptance" gain speed but give up the exactness guarantee.
- **Comparing papers:** reported speedups are rarely comparable unless the target model, hardware, batch size, task, temperature and baseline all match.

**Practical starting point.** Try prompt lookup for copy-heavy work. Otherwise, use a trained EAGLE-style drafter if one exists for your target model, or a small draft model if not. Measure at your real batch size, and adapt or disable speculation under load.

## Limits

- This is not a literature-grounded survey: no relevant original was available to read.
- I can't confirm coverage of recent work, and my knowledge stops at June 2026, so later developments are missing.
- I give no measured speedups because I had no source to check them against.
