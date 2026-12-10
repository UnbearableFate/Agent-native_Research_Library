# Response to review round 2 (`claude-opus-5-5_9de8b2e_261210-0709.md`)

Author's answer, finding by finding. Tests are in `tests/unit/test_novelty_round2.py` unless stated.
Offline checks after the fixes: 942 tests pass, ruff and mypy clean. The reviewer's 12 defect
probes (B1–B11) were turned into regression tests; the 17 "fixed behaviour" probes (A) stay green.
**This response is not re-reviewed**: AGENTS.md allows two review rounds per cycle, and this is the
end of that cycle. The fixes below are covered by tests and the mutation script, nothing more.

| ID | Status | What changed |
| --- | --- | --- |
| R2-M1 | fixed | The parts of an elided quote must start within 60 tokens of the end of the previous part (`MAX_ELISION_TOKENS`, `_chain`), so two phrases on different pages are `not_found`. A match through an ellipsis is still `verified`, but it is marked: `quote_detail.elided_parts`, evidence flag `quote_elided` in `get_novelty_state`, "text check: verified (elided …)" in the review packet. Elided quotes alone no longer satisfy the "verified excerpt" assessment warning (a specific warning says an ellipsis can hide a negation). An ellipsis inside one sentence can still remove a word such as "not": that cannot be checked by the library, so it is flagged instead of trusted. Tests: `test_elided_parts_pages_apart_are_not_found`, `…close_together_verify_and_are_marked_elided`, `…contiguous_quote_is_not_marked_elided`, `…only_elided_verified_excerpts_do_not_satisfy…`. |
| R2-M2 | fixed | `get_novelty_state` and `export_novelty_report` recompute the warnings of each latest assessment from the current records (same function as at save time; the claim revision of the assessment is used, so a stale assessment is judged on what it was about). The warnings given at save time are kept as `warnings_at_save`. `save_assessment` re-checks the project's pending quotes before it computes warnings. Tests: `test_assessment_warnings_are_recomputed_after_a_quote_is_verified`, `…not_to_be_in_the_text_reaches_the_warnings`, `test_save_assessment_checks_pending_quotes_first`, `test_a_date_that_arrives_later_changes_the_warnings`. |
| R2-M3 | fixed | (1) A header row is only the line directly above a `\|---\|` separator, so a data row that mentions "query" is data. (2) The run date comes from a heading or from a line with 执行 / executed / run / date; date ranges (`A 至 B`, `A to B`, `A–B`) and `after:`/`before:` filters are removed first. (3) `不限…` is `unbounded`. (4) A warning when rows have a run date before their own cut-off. Dry parse of the six real directories, before → after (read-only): `latent-branch-recovery` 50 rows dated 2024-11-25 → 2026-11-25; `latent-branch-recovery-smr` 84 rows (50 dated 2024-11-25, 24 without claim/window/hits) → 87 rows, all dated 2026-11-25/28 with claim and window; the other four directories are unchanged. Nothing was applied anywhere. Tests: `test_a_window_start_is_not_the_run_date`, `test_a_data_row_that_mentions_query_is_not_a_header`, `test_unrestricted_wording_is_unbounded`, `test_a_run_date_before_the_cutoff_is_reported`. |
| R2-L1 | fixed | `<`, `>`, `=`, `≤`, `≥`, `≠`, `≈`, `±`, `×`, `÷`, `%` and a `+`/`-` in front of a number are tokens; U+2212 is folded to `-`. "p > 0.05" and "+0.3" no longer verify against "p < 0.05" / "−0.3"; compound hyphens (`COVID-19`, `3-layer`) are not signs. Cost: a quote that writes a symbol differently from MinerU's output (for example a LaTeX command for `≤`) is now `not_found` instead of `verified` (the safe direction). Tests: `test_flipped_signs_and_comparisons_do_not_verify`, `test_a_compound_hyphen_is_not_a_sign`. |
| R2-L2 | fixed | A result equal to the stored one is not written again (except retries that need RAGFlow). The read-path re-check leaves a row alone for 30 s after a check that needed RAGFlow failed (`RECHECK_BACKOFF_S`); the index hook, `save_assessment`'s own re-check on a fresh row, and `research-library novelty verify` never back off. A hung RAGFlow now costs one timeout per 30 s per project instead of one per read. Unused `RETRYABLE` replaced by `NETWORK_REASONS`. A non-retryable error of one version (e.g. unknown dataset) no longer stops the run for other versions (`index_unavailable`, nit 5). Not done: the cap of 200 rows per run still starves rows beyond the first 200 on the read path (the hook handles per-version batches); a cap on `verification_error` retries (the back-off bounds their cost). Tests: `test_reads_do_not_ask_a_hung_ragflow_on_every_call`, `test_an_unchanged_pending_row_is_not_rewritten_on_every_read`, `test_a_version_that_cannot_be_read_does_not_block_the_others`. |
| R2-L3 | fixed | The reading orders and token streams are kept per version in the run's `_IndexCache` (`memo`); matching is a `str.find` per row. Test: `test_the_document_is_tokenised_once_for_many_rows` (12 rows, two reading orders: 2 whole-document tokenisations instead of 24+). |
| R2-L4 | fixed | `ledger_fields` takes `year_to`; `purpose=unbounded` with `year_to` before the cut-off year is rejected, and the "unbounded search answered" warning also needs `window_to` empty or ≥ the cut-off year. `service.search_online` passes `year_to`. Tests: `…unbounded_search_that_ends_before_the_cutoff_year_is_rejected`, `…recorded_unbounded_run_that_ended_early…`, `test_search_online_passes_the_end_year_to_the_ledger_check`. |
| R2-L5 | fixed (text) | SKILL.md, the state's `notes` and docs/novelty.md now say: to continue an entry, search again with the same window; other year filters are another entry. `last_full_run` stays "the date from which every source answered in that window". |
| N1 | fixed | An abstract-basis quote with no stored abstract is `pending / no_stored_abstract` and verifies when an abstract arrives (`test_abstract_quote_without_stored_abstract_waits_for_one`, replacing the old "unverifiable" test). |
| N2 | fixed | An empty claim label is stored as NULL (shown as `(unlabelled)`); `adopt` refuses an empty label. Test: `test_an_empty_claim_label_is_stored_as_unlabelled_and_cannot_be_adopted`. |
| N3 | fixed (docstring) | `verify_evidence_row` says what it does: a failed check never raises, a database that cannot be written does (a retry deduplicates). |
| N4 | fixed | `record_dates` checks in a read transaction first and takes the writer lock only when a date or the first-public columns would change (`test_recording_known_dates_does_not_write`). |
| N5 | fixed | See R2-L2 (per-version error). |
| N6 | fixed (docs) | The PDF export is not covered by the behavioural privacy test (passport and BibTeX are); docs/novelty.md now says no export module reads the novelty tables, that a test scans the passport and BibTeX files, and that the PDF export (it copies archived papers) is not covered by that test. |
| N7 | not changed | Migration 0007 stays edited in place: it was never released, the live gate uses a throw-away home, and production is at migration 3. If any persistent home applied the old 0007 during development it must be recreated. |
| N8, N9 | not done | Project-level searches without `claim_id` are still not in the report's coverage block; `_URL` still stops only at ASCII delimiters (neither occurs in the real data). |
| Simplification | partly | `RETRYABLE` removed. Not done: reuse of the state's assessments in the report (the report now reads their warnings from the state, the SQL is still repeated), one validators module. |

## Claims of the first response that the reviewer corrected

- "Every unread line is reported": true after R2-M3 (the three rows taken as headers are rows again).
- "A search over known papers no longer writes": true now (N4).
- The docs said the PDF export was guarded by a test: corrected (N6).

## Mutation notes

`mutate_m2.py` was extended with the round-2 behaviours and its stale patterns were fixed.
78 mutations now (54 before + 24 for the round-2 behaviours: elision bound and order, sign and symbol
tokens, elided-only warning, recomputed warnings, re-check before assessing, back-off, unchanged
result not rewritten, one tokenisation per version, per-version error, abstract that arrives later,
unbounded `year_to` in the ledger and in the warning, `search_online` passing `year_to`, empty label,
header lookahead, run-date rules, `不限`, early run-date warning, no writer lock for known dates).
First run: 74 killed, 4 survived. Three survivors were real test gaps and now have tests (a known
date rewritten while another is new; a single date without a run word; a range next to a run date).
After that: 77 killed, 1 survivor, which is the equivalent mutant of round 1 (`(kept text, kept
quote)` replaced by `(joined text, joined quote)`; the other two combinations cover the same
cases). The script stays in the session scratchpad, not in the repository.

## Not changed on purpose

- The cross-family review still sends the packet to the other provider by default; the owner decides.
- An ellipsis that removes a single word inside a sentence verifies when the remaining parts occur
  within 60 tokens. The library cannot tell a legitimate elision from one that changes the meaning;
  it marks the match and does not count it alone as a verified excerpt.
