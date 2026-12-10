# Response to review round 1 (`claude-opus-5-5_105d74f_261210-1236.md`)

All findings were accepted. Each fix has a test that fails on 105d74f and passes now, except N1, N2
and N5 (text and validation only). Offline suite: 1006 passed, 9 deselected; ruff, ruff format and
mypy clean.

| ID | Fix | Test |
| --- | --- | --- |
| M1 | Migration 0008 derives `library_id` for a registry that already knows datasets: BLAKE2b over the sorted (name, ragflow_id, created_at) of its dataset rows (`registry._initial_library_id`). A registry without datasets keeps a random id. Every pre-0008 copy and backup of a registry therefore gets the id the original got. `doctor` checks the fingerprint with `ensure_dataset(claim=False)`: it reports the marker and never writes one. The compare-and-set race between two different ids is documented as a precondition (RAGFlow has no CAS); copies of production now share its id. Re-rehearsed on two independent copies of the production registry: same id `c160051c…`, integrity ok, 17 tables unchanged | `test_a_pre_upgrade_backup_upgraded_again_still_owns_its_dataset` (upgrade, rollback to the version-7 backup, upgrade again; `doctor` on a pre-0008 copy leaves the dataset unmarked) |
| M2 | `_annotate_and_cache` is back to its pre-M3 form (identical to dcb11f6): a discovery is an observation without a project. A search with a project stores all its hit paper ids in the new table `search_run_papers` (migration 0008, unreleased). Staleness reads the label's hits plus the label's observations, so it no longer depends on which search first discovered a paper. Field renamed `papers_seen_under_label_after_cutoff` | `test_an_attributed_search_records_its_hits_without_making_them_project_members` (export selection and observations); `test_staleness_counts_every_hit_of_the_labels_searches_whoever_found_it_first` |
| L1 | The dossier block now sits above `main()` | `test_every_cli_command_exists_under_python_dash_m` (every top-level command and every group's subcommands under `python -m`) |
| L2 | A re-run with the same target finds a complete copy (same library id, `relocated_from` = old home, no marks) and only writes `moved_to` (`resumed: true`). `--cancel` is refused once the copy at the target is complete | `test_a_move_that_stopped_after_the_copy_was_in_place_is_finished_by_a_rerun` |
| L3 | The state file keeps the next free start and the start of the latest request. A process starts no earlier than its own interval after anyone's latest request. An interval of 0 now goes through the file, so it honours a push | `test_each_process_keeps_its_own_interval_and_zero_still_honours_a_push` (through `async with`) |
| L4 | References are only the entries of a section whose whole heading is a references heading (numbered allowed), and wrapped lines are joined. Outside such a section, a `[n]` line counts only with a quoted title, an identifier or a link. `TEXT_ID_RE` adds arXiv `/html/` links and DOIs in publisher `/doi/` paths. Publisher pages without a DOI in the path stay `web`; this is documented as a limit in the ADR notes | `test_reference_detection_does_not_fail_on_prose_and_joins_wrapped_entries` |
| N1 | README says 20 tools | — |
| N2 | `operations.md` says that production reads the config file only if it exists, and otherwise uses the defaults. For a defaults-only library, `relocate`'s next step says to create `~/.config/research-library/config.yaml` | — |
| N3 | `read_paper` on a moving or moved home returns the text with `read_not_recorded` | `test_relocate_copies_checks_and_stops_writes_to_the_old_home` now reads through `read_paper` on the moved home |
| N4 | `quotes.normalise_for_match` is removed; its test now checks the same normalisation through `find_in_text` | `test_matching_ignores_case_whitespace_ligatures_and_quote_marks` |
| N5 | A dossier label uses `novelty.project_label` (at most 64 characters), the same rule as `search_online(project=…)` and the ledger | existing invalid-label test |

Not taken from the simplification list:

- `query_ledger`'s three filters;
- building the proposal index once per report;
- passing the limiter overrides at provider construction.

They are not defects and do not change behaviour; I left them out to keep the fix set small.

The ADR implementation notes (D2, D3, D8, D9, D10) and `docs/operations.md` describe the new
behaviour.
