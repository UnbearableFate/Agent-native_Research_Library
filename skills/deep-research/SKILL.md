---
name: deep-research
description: Investigate a field or method family in depth. For reusable knowledge build, refresh or patch a comparative survey and linked problem inventory. Not a quick lookup or proposal verdict.
---

# Deep research: analysis or a reusable pair

Choose the deliverable first. Use [acquisition.md](../ordinary-research-survey/acquisition.md) with `deep-research`, [search-strategy.md](../ordinary-research-survey/search-strategy.md) and [evidence.md](../ordinary-research-survey/evidence.md). **Analysis alone** checks prior knowledge and investigates by question, then returns a comparative answer with sources, counterexamples and limitations. No required dossier, run directory or review. Only reusable work follows the freeze and save steps.

## Inspect prior knowledge

Check `list_dossiers`. When authorized use `select_working_pair` with the exact public scope, library, project and cutoff. Check current usability, pair IDs, revisions, digests and inventory link. A seed is not validation. For confirmed knowledge select `latest_confirmed_pair`, never two per-kind latest entries. Open the named inventory revision via `get_dossier`, follow its `base_survey` pin and verify both digests and `pair_state=confirmed_pair`. Check current audit, staleness, conflicts and draft differences. Missing, divergent or invalid pins are gaps, not reasons to skip original evidence. For unchanged scope and cutoff with no gaps, return the checked result rather than republishing.

## Freeze reusable work before discovery

Use an authorized private artifact workspace. Keep reads and receipts under the domain label (e.g. `domain-b.<slug>`) as project. Fix a unique study segment (`$run` in the commands below, never a private capability), baseline, setting and resources, questions, hypotheses to check, inclusion rules, exclusions, cutoff, route assignments, parent and expected heads. Choose:

- **Build** for incompatible scope, earlier cutoff or no usable history. Old sources are leads only. Use explicit required routes under the study segment. Use separate labels for incompatible settings that must coexist.
- **Refresh** a compatible pair to a later cutoff. For working mode use `plan_working_refresh`; for confirmed-only planning use `plan_refresh` or its matching CLI `research-library refresh plan "$label" --run "$run" --cutoff "$cutoff" --project "$label" --out "$run_dir/refresh_plan.json" --json`. Never mix planners or bypass an eligibility failure. Replay the boundary year, retry original failed windows, account for bounded routes, back-search new terms and check cited versions for updates. Resolve planner errors first. Reconcile stored attempts and recheck `plan_id` on resume; a change means inputs changed.
- **Patch** only a named gap or verified public amendment at the existing cutoff. Rebase on current pins and reread affected sources. No new required routes; list changed card IDs. Keep later evidence separate; a patch cannot certify wider coverage.

For working mode reselect and pin the current parent, then call `freeze_working_brief` with the same scope, study, parent and routes **before the first study receipt**. Recheck lineage on resume. Without trusted storage or a matching library, limit the deliverable to analysis and disclose the persistence gap.

## Investigate and compare

Use views suited to each question: mainstream, negative evidence, adjacent mechanisms, evaluation, implementation. Follow historical terms, citations and omissions. Seek conditions reversing the apparent result. Align task, tokens, model size, tuning, time, hardware, metric and uncertainty where relevant. Compare independent experiments, mark incomparable settings, explain disagreements and identify missing tests. Answer each question or give a bounded gap. Prior searches, exports and provisional reads are not durable evidence.

## Write reusable pairs only

Write `survey.md` first with frozen scope, cutoff, definitions, lineage, strongest baselines, matched comparisons and counterevidence. Include:

- Question × view | public query / receipt task | source and window | status/count | representative original and location | gap
- Method | conditions | metric and value | experiment/team | version and locator | difference vs baseline | limits

Begin `problem_inventory.md` with `Base survey: <label> <survey digest>` (never a revision), same scope and cutoff. Use stable `## P01`-style cards linked to evidence selectors. Preserve mitigated, closed and reopened IDs. Give status, change reason, setting, baseline, symptom and scale trend, workaround and cost, teams, experiments, locations, counterexamples, uncertainty and falsifier. Explain support separately from importance: strong (independent matched replication), moderate (direct but limited), preliminary, hypothesized from documented observations, or contested. Never invent cards: an empty inventory can be an honest draft but does not meet working validation.

Include paper IDs, version IDs, dates and locations in both files. Cite the version read inline and in References: `[arxiv:2401.00001v3, p. 1]` or `[doi:10.5555/example.2024.1, version_id=<32-hex version id>, p. 4]`. Put that bracket directly after a quotation, `"exact words" [arxiv:2401.00001v3, p. 1]`: in another form it is not checked and the audit lists it as `quote_not_checked`. Resolve malformed and conflicting pins. Verify web links and reasoning manually.

Follow [save-pair.md](save-pair.md) for checks, review, atomic save and recovery. Report changes, strongest evidence, counterexamples, gaps and draft, validation, review and confirmation states separately.
