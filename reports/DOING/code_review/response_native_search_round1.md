# Response to implementation review round 1 (gpt-6.3-astra, 1ffebd2)

Review: `reports/DOING/code_review/gpt-6.3-astra_1ffebd2_261214-1536.md`. All findings were accepted and fixed. Each has a regression test that fails on 1ffebd2 (the M2 test also because the hooks it patches did not exist).

| Finding | Disposition | Fix | Tests |
|---|---|---|---|
| H1 refresh misidentifies pins and omits arXiv aliases | Accepted | `refresh._cited_versions` reads each selector's stored detail. `pins` holds written pins (label, written id, resolution, source, error); `unpinned` holds fallback and legacy selections, never promoted. arXiv identity comes from `identifiers` as well as archived bytes and refs. `newer_archived` compares against the highest written arXiv pin and is `null` without one. All of these facts are in `plan_id`. | `test_refresh_plan.py`: `test_written_pins_and_fallback_selections_stay_apart`, `test_an_arxiv_alias_registered_later_lists_the_paper`, updated `test_cited_versions_order_numerically_and_change_the_plan_id` |
| M1 save → confirm → refresh loses its project | Accepted | The skill passes `--project "$label"` to `save-pair`, both confirming saves and `refresh plan`. It sets both heads from `save-pair`'s result before confirming and passes `--expected-latest` to the inventory repin. The project is not guessed. | `test_save_pair.py::test_the_documented_cli_sequence_reaches_a_refresh_plan` (the literal CLI sequence with a recorded receipt) |
| M2 repair can delete a newly indexed PDF | Accepted | `reconcile` clears (rebuild) or snapshots `entries` (repair) before it reads the registry. `_drop_orphan` deletes under the side write lock only if the row still names the observed publication and the registry still lacks the bytes. No registry write is held across page work. | `test_native_search.py::test_repair_beside_a_worker_keeps_a_newly_indexed_pdf` (both modes, import between registry read and orphan pass), `test_an_orphan_is_removed_only_if_the_registry_still_lacks_its_bytes` |
| M3 refill can attach a withdrawn publication | Accepted | `_pool` records how many of a digest's passages its last positive check covered, and rechecks every digest that gained passages since. A mismatch drops all of that digest's hits. Negative caching, the batch bound and reranking of survivors are kept. | `test_native_search.py::test_a_refill_rechecks_a_digest_whose_pages_were_read_after_its_check` (A1, B1, A2; A and B withdrawn and A re-extracted at B's check) |
| M4 outage decision discards proven hits or counts a failed leg | Accepted | Validated native hits prove a local corpus. Otherwise the native leg counts only with status `ok`, and `covers` pages through every scoped entry (200 per page) until one is served or none is left. | `test_native_search.py::test_an_outage_decision_trusts_the_leg_not_a_prefix` (250 earlier stale entries, a hit and a zero-hit query, postings dropped with metadata intact) |
| M5 a damaged side file breaks progress and masks the primary error | Accepted | `_reader` turns any `sqlite3.Error` from schema inspection or a query into `Unavailable("search_index_unreadable")`. `_schema_ok` treats only a missing table as "no schema". Readers never reset the file. | `test_native_search.py::test_a_damaged_side_file_is_unavailable_everywhere` (progress, `local_only`, and hybrid search keeping `ragflow_unavailable`) |
| L1 pair replay omits audit summaries | Accepted | A replay returns `audit_at_save` (stored summary, evidence mode, checkpoint) for both rows, without auditing. A fresh audit stays under `audit`. | `test_save_pair.py::test_a_pair_is_saved_together_and_replayed_without_an_audit` |

Test priorities named in the review that were added:
- A reused checkpoint-strength survey with a changed inventory, where native text is withdrawn between the two audits: `stale_checkpoint`, nothing written.
- A CJK round trip through `passages_fts`.
- Rollback when the second review link fails: no rows, citations, pins or links remain.

Not added:
- DELETE-journal and separate-connection races. The writer and cleanup paths are serialized by `BEGIN IMMEDIATE` in both modes, and the barrier tests above force the interleavings.
- Concurrent backfill, stale-prefix and large-page measurements. These stay listed as not measured in the plan's status.

Offline suite after the fixes: 915 passed, 3 skipped, 9 deselected; ruff clean.
