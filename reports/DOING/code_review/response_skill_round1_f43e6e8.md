# Response to the cross-family skill review, round 1 (`gpt-6.2-sol_skill-f43e6e8_261210.md`)

The fixes are in skill commit `c44ac0c` (branch `m3-library`), together with the new profile
`references/domain-b/video-world-models.md`. 21 of the 22 findings were accepted; F16 was not.

| ID | Fix |
| --- | --- |
| F01 | The default run directory is `ideation/<RUN_TAG>-<a>-x-<b>/`. An existing directory is reused only to resume the same run (`SKILL.md` input item 3, `brief.md`, `README.md`) |
| F02 | The Methodology section reads the entries (queries, windows, cut-off, per-source status) and, separately, the `summary=true` counts |
| F03 | WebSearch queries are listed in the survey's Methodology and in a new "库外检索" line at the top of the problem inventory. A refresh re-runs them |
| F04 | The refresh replays only survey entries (`/survey-b/`), deduplicated by query text and perspective. A's RQ2 (the A→B bridge) moves to its own task namespace `<RUN_TAG>/bridge-<b>/<perspective>`, so an RQ1 refresh replays only `/survey-a/` |
| F05 | Refresh window: `year_from` = the dossier cut-off's year, `year_to` = the new `CUTOFF`'s year, `purpose=window`. Scouts report only candidates first public between the two cut-offs. Entries with no `last_full_run` are also re-run in their original window. A `CUTOFF` earlier than the dossier's is not reused |
| F06 | On refresh, `survey_b.md` is the incremental survey (new papers, their bearing, Methodology, references) and passes the audit |
| F07 | The diff baseline is the reused revision; on a full redo it is the latest confirmed revision, else the latest revision, exported first. With no revision at all, the whole inventory is shown |
| F08 | The snapshot is an unchanged copy and is not part of the delivery audit. Strict problems in the dossier's current audit facts are fixed or removed in the new inventory |
| F09 | Seed problems need the supporting papers fetched and read through `read_paper`. The LLM profile's seed list is removed after the first *confirmed* revision. The Wen et al. basis stays in the minimum-effect row: the template asks each rule to state its basis |
| F10 | VERIFIED: exact title, consistent author and year, and verified quotes where there are quotes. MINOR: close title or author/year/page differences. `quote_not_in_abstract` is "fetch the full text first"; it becomes PAYWALL only when the full text cannot be obtained |
| F11 | The read scope is `sections` or `full_text` from `read_paper`, or empty (abstract only). The inventory's 核实程度 maps from it; per-reference scopes come from `audit --json` |
| F12 | Accepted identifier spellings are listed (`arXiv:`, arXiv links, DOIs and DOI-bearing URLs, `openreview:<id>`, OpenReview forum links). A paper reference reported as `web` must get an identifier or is treated as UNVERIFIABLE |
| F13 | The quote format applies to paper excerpts. Numbers from web sources are written `"原文" [URL]` and checked by hand; derived numbers are marked as derived, with their inputs |
| F14 | F1 queries, per-source outcomes and candidates are leads only. The novelty check still runs every claim-scoped window |
| F15 | The `max_parallel` cap applies to every scout batch: survey perspectives, F1 candidates and refreshes |
| F16 | **Not taken.** ADR 0011 D7.9 records the owner's decision: the privacy rules stay as they are, and the 5d critique sends idea cards by design. The skill already says that a user who does not allow outside transmission gets "跨家族批判未完成" |
| F17 | `audit` and `reconcile` use the same per-file label: B's label for `survey_b.md` and `problem_inventory.md`, A's label for `survey_a.md` and `survey_a_rq1.md`, `PROJECT` for the rest |
| F18 | `overview.md` is written last and then audited and reconciled. Failed sources are collected per scope: the B and A survey prefixes, the bridge prefix, the F1 prefix and each proposal's novelty coverage |
| F19 | Report items depend on the steps completed. Before step 7, defences and stage gates live on the idea cards and in `critique_log.md` (`SKILL.md` 5a, `screening.md`) |
| F20 | Labels are at most 64 characters: the A slug at most 55, the B slug likewise, and an over-long project name is shortened and recorded in `brief.md` |
| F21 | The A dossier is a self-contained `survey_a_rq1.md`: RQ1, scope, cut-off, body, Methodology and renumbered references. It is audited before it is saved, with `--task-id <RUN_TAG>/survey-a` |
| F22 | Step 0 reads the `proposals` index, then the state of each relevant proposal by `proposal_id` |
