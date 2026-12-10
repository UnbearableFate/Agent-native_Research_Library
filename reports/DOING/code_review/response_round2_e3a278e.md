# Response to review round 2 (`claude-opus-5-5_e3a278e_261210-1302.md`)

The round found nothing of medium or higher severity, so this closes the review cycle; no third
round is requested. I fixed the three Low findings and most nits anyway, because each was cheap
and two of them (L1, N3) were recommended before migration 0008 reaches production.

Every behavioural fix has a test. The 9 new audit and library tests all fail against the
`e3a278e` sources (extracted with `git archive` and run with `PYTHONPATH`) and pass now. The N4
test pins the shared rule. Offline suite: 1015 passed, 9 deselected; ruff, ruff format and mypy are
clean. Gate B was re-run on the final commit (N3).

| ID | Fix | Test |
| --- | --- | --- |
| L1 | `relocate` writes `OLD_HOME/MOVED_TO` (the new home's path) when it marks the old registry moved. `Library.__init__` refuses with `library_moved` (done) when the configured home holds `MOVED_TO` and no registry, before creating any directory. The final next-step text and `operations.md` step 4 say to delete `archive/` and `metadata/` but keep `registry.sqlite3` and `MOVED_TO`. `MOVED_TO` is not listed in `left_in_old_home` | `test_a_stale_config_is_turned_away_after_the_old_home_was_cleaned_up` (relocate, delete everything except `MOVED_TO`, open with the old config: `library_moved` naming the new home, nothing recreated) |
| L2 | The audit counts a read only when it has the version read (`version_id IS NOT NULL`), which only `read_paper` records. `record_access` never sets a version, so its reads do not count, whatever their event id | `test_the_read_scope_counts_only_reads_through_read_paper` now also records `record_access(event_id="read:2401.00001", scope="full_text")` under the label |
| L3.1 | `TEXT_ID_RE` matches any http(s) URL whose path contains `/10.NNNN/…`. `paper_identifier` takes the DOI from the path when the URL is not itself a DOI or arXiv link, and drops a trailing `.pdf`. `doi.org` links and arXiv DOIs resolve as before; ACL Anthology links stay `web` | `test_identifiers_split_across_lines_or_in_publisher_paths_are_resolved` |
| L3.2 | The audit collects identifiers from the raw text and from every joined reference entry, so an identifier split across lines is resolved and reported like any other | same test (`arXiv:` + newline + number is an `unresolved_identifier`, strict) |
| L3.3 | A setext heading (`===` / `---` underline) or a line that is only bold text opens a references section when its text is a references heading. A bold line's section ends at the next heading of any level. A `[n]` or list line and the last line of a wrapped entry are never read as setext headings; a bare `---` line ends the current entry | `test_bold_and_setext_reference_headings_open_a_references_section` (3 cases; the unidentified entry is found, the rule after it is not joined) |
| L3.4 | `paper_identifier` strips `*` and `_` around a match | same test as L3.1 (`**10.1234/abcd**` resolves to `doi:10.1234/abcd`) |
| N1 | Inside the marking transaction, `relocate` re-reads the mark and refuses (`invalid_state`) when it changed since it was read | `test_a_relocate_that_raced_with_another_is_refused` |
| N2 | README describes the derived id; the ADR status is "accepted, phases A and B implemented on `m3-dev`" | — |
| N3 | Gate B re-run on the final commit; `reports/m3_gate_b.json` replaced | the gate itself |
| N4 | `ledger.optional_task_label` (None or blank means no task, else `task_label`) is used by `fetch_paper`, `read_paper`, `record_access`, `novelty.ledger_fields` and `dossier save` | `test_every_tool_checks_a_task_id_with_the_ledger_rule` |
| N5 | `dossier save` checks `project` with `project_label` and `agent` and `model` with the novelty `_label` rule | — (same validators as novelty, tested there) |
| N6 | The ADR D2 note says that hits without a paper id (`cache_discoveries: false`) are not stored | — |
| N7 | When a 429's `Retry-After` exceeds the in-request wait limit, `get_with_retry` pushes the shared slot (`push` caps it at 600 s) before raising | `test_a_long_retry_after_is_reported_and_still_pauses_every_process` |
| N8 | `audit._unindexed` gives the pending reason: `parse_failed` when the latest archived version's index documents all failed to parse, else `not_indexed_yet`, or `no_text_or_abstract` when nothing is archived. The skill's audit table has a `parse_failed` row (UNVERIFIABLE: use another source or drop the quote) | `test_a_paper_whose_parse_failed_is_pending_for_that_reason` |
| N9 | `operations.md`: the derived id holds only while the backup's `datasets` rows are those of the registry that upgraded first; do not reindex into a new dataset while rolled back | — |

Simplification taken:

- `dossier export` reads the stored text with the new `dossiers.dossier_text`, so it no longer runs
  the audit or lists RAGFlow chunks.

Not taken:

- **`top_hits_json`.** It is written by the ADR 0010 search path for every attributed search and
  predates M3. Removing it is not needed for any M3 decision.
- **Home path recorded in `library_meta`** (the architecture note). It is a larger design change:
  it would make a copy read-only for datasets until its config names its own dataset. The current
  guards (the marker, the derived id, `MOVED_TO`) cover the cases the owner asked for. I note it as
  a follow-up.
- The three simplifications carried over from round 1 are still not taken, for the same reason as
  before.
