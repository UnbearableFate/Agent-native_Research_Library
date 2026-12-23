# Response to the retrieval review of a5aeb35 (round 2)

Review: `gpt-6.3-astra_a5aeb35_261223-0634.md`. All seven Medium findings were checked against the code and accepted. Each has a regression test in `tests/unit/test_search_index.py`; the seven tests fail on a5aeb35 and pass after the fix.

| Finding | Fix |
| --- | --- |
| 1 A missing old dataset blocks backfill | `claim_dataset` keeps RAGFlow's own error. A dataset-specific miss skips that dataset for the pass, is reported as `dataset_unavailable` and takes no attempt; a retryable error still ends the pass. |
| 2 Runtime switch between planning and encoding | A batch made by another runtime than the one the work was selected for raises `embedding_drift` before anything is written. |
| 3 Unreadable native corpus masks an outage | `searchable` requires a passage that can be read now, stopping at the first one. |
| 4 Failed pages use up the source cap | SQL caps paper and chunk units only; native units are returned in rank order and count towards the per-source and overall bounds once their page has passed the check. |
| 5 Equal counts keep the wrong partial index | A partial entry is `current` only when the same windows survive. |
| 6 Shared bytes inherit one paper's title | Native units carry a title only when every version of the bytes agrees on it. |
| 7 CLI exits 0 after native failures | The native report counts `failed` and `partial` entries and either makes `search-index sync` exit 1. |

Checks: `uv run pytest`, `ruff check` and `mypy src` pass. The three benchmark sets give the same ranked papers and passage ranks for every query as before these fixes, with unchanged latency.

This was the second and last review round allowed for this change (AGENTS.md). The round-two fixes were verified by the tests above, not by a further review.
