# Response to the retrieval review of 7a0d904 (round 1)

Review: `gpt-6.3-astra_7a0d904_261223-0601.md`. All eleven findings were checked against the code and accepted. Each fix has a regression test in `tests/unit/test_search_index.py` unless noted.

| Finding | Fix |
| --- | --- |
| H1 reused row ids bypass the scope | `_reader` reads one snapshot, so selection, MATCH and statistics agree; `search_local` reads its registry scope in one transaction too. |
| H2 backfill bypasses ownership | `Library.claim_dataset` (the rule `ensure_dataset` uses, without the embedding check and without creating anything) runs before any chunk listing in `index_document`. A refused dataset is skipped, reported as `documents.error`, and `search-index sync` exits 1. |
| H3 drift treated as an outage | `Library.encode` checks the pinned runtime, keeps the service's `embedding_drift` code and rejects a response made by another runtime. `sync` only records outage codes for the vector step; anything else is raised. |
| M1 withdrawn publication votes and masks outages | The paper ranking is derived from the candidates that survived the publication check. Whether an outage may degrade is decided by `search_index.searchable`, which checks the publication of native-only corpora. |
| M2 one indexed version hides another paper with the same bytes | Exclusion at query time is per version; the native source stays until every version of the bytes is indexed; progress reports each version. |
| M3 cached matrix survives a schema repair | The vector write counter starts at a random value in every newly created schema, so a recreated index cannot repeat a cached count. |
| M4 one long text truncates its batch | A refused batch is split; only a refused single text is cut. The stamp format is unchanged: the previous policy was never deployed. |
| M5 partial entries spin, unbounded document attempts | A partial entry that fails the same pages is `current`, not progress. A bounded pass counts document attempts and tries previously failed ones after the others. |
| M6 raw cutoff before diversity and caps | BM25 keeps at most the per-paper cap of units from one source before the overall limit. |
| L1 non-arXiv results lose their rank position | Every returned paper keeps its position. Both sides of `reports/R1.md` were measured again. |
| L2 one shared held-out target | `hix-14` replaced by another indexed paper; a test asserts the two target sets are disjoint. |

Not changed: `search-index status` and `doctor` still count stored rows; the help text and docstring now say so. Vectors of a replaced runtime are counted until the worker has remade them, and search reports them as `papers_without_vector` meanwhile.

Checks: `uv run pytest` (1143 passed, 9 deselected), `ruff check`, `mypy src`. The benchmark was rerun on the same library copies: with the old position counting the new results reproduce the earlier figures exactly (scale 0.924 recall@10, 0.825 MRR), so the fixes did not move the ranking on these sets.
