---
name: deep-research
description: Build, refresh or patch reusable research knowledge for a target domain, including a comparative survey and an evidence-backed problem inventory. Use for in-depth research on a field or method family, not quick lookups or proposal novelty verdicts.
---

# Deep research: target domain

Read `../ordinary-research-survey/evidence.md` relative to this skill before starting. Follow its language, dispatch, intake, review and search receipt protocol. Use English for persisted work and the user's language in conversation. The main agent synthesizes and checks decisive originals. Do not generate cross-domain ideas here.

## 1. Freeze and resume

Create a durable run directory. In `brief.md` record run ID, domain label `domain-b.<slug>`, baseline (BASE_SOTA), TARGET_SETTING (task, scale, resources, metrics), 2–3 answerable RQs, inclusions, exclusions, cutoff, budget and checkpoints. State reasonable defaults to the user; clarify only material ambiguities. Track inputs, output paths, pending receipts and first incomplete step in `overview.md`. Respect requested stop points. On restart verify artifacts rather than trusting headings.

Read `list_dossiers`: its `latest_confirmed_pair` names the confirmed inventory and the confirmed survey revision it pins (both revisions and digests); never join the per-kind `confirmed` or `latest` entries. Read that inventory revision with `get_dossier` and follow its stored `base_survey` pin to the survey revision; check both digests and that `pair_state` is `confirmed_pair`. A `legacy_unpaired`, `invalid_pin` or missing pair is a gap: use only independently valid parts. Also compare `latest` drafts, audit_now (`evidence_mode="local_only"` for a quick look) and staleness. Record all input pins before changes.

- **Build** if no matching confirmed scope, RQs, baseline or setting, an earlier requested cutoff or unrecoverable coverage. Use old sources as seeds only. Use a distinct label for incompatible settings that need to coexist.
- **Refresh** matching knowledge: run `research-library refresh plan "$label" --run "$run" --cutoff "$cutoff" --out "$run_dir/refresh_plan.json" --json` and keep the file. Each item is a receipt template for a replay over the new interval (the boundary year repeated) or a retry of a failure over its original window; run it, add `status` and `count`/`hits` (or `detail`), keep the attempt in the run directory and record each task's receipts with `record_search_receipts` (at most 100 per call). On resume, flush unrecorded attempts first, then rerun the plan: a changed `plan_id` means its inputs changed; item status comes from stored receipts, and `receipt_id` already names the next free attempt. `errors` block the run; `needs_from_run` means pass `--from-run`. List `bounded` searches and decide them yourself. Back-search new terms as ordinary receipts and check `cited_versions` (and the sources) for newer versions. Reuse valid answers and archived copies. Staleness only describes library observations. For identical scope and date with no gaps, return the pinned pair after checks rather than republishing it.
- **Patch** a named gap or novelty handoff: compare its base revision to current, rebase differences, reread relevant originals and update only affected comparisons/cards. Keep the original global cutoff. Queue later evidence separately for refresh. A patch cannot certify broader coverage.

## 2. Investigate and challenge

For each RQ log separate tasks `<run>/<RQ>/<view>` under the domain label. Search locally then collect public sources through five lenses: mainstream, negative results, adjacent formulations, evaluation and engineering. In round one establish definitions, lineage and strongest baselines. In round two trace references and citations, historical names, omissions and counterexamples. Search specifically for conditions reversing the apparent result. Record unavailable channels. Flush each completed task's receipts as one batch. Accept completed Scout batches as they arrive and submit their items incrementally; reuse versions already bound. Verify key versions and locations yourself from pinned reads (`read_paper` with `version_id`, `source="native"` when the index is not ready).

For each decisive comparison align task, training tokens, model size, tuning, wall time, hardware, metric definition and uncertainty as applicable. Mark incomparable rows and explain conflicts. Stop when a supplemental round no longer changes taxonomy, baseline or problem rank, or at the budget. Every RQ needs an answer or a bounded gap. If gaps affect a central conclusion, deliver a draft, not a complete field survey.

## 3. Produce two views of the same evidence

Write `survey.md`: frozen scope and cutoff; per RQ a synthesis of aliases, equivalent mechanisms, lineages, strong baselines, matched comparisons, counterevidence and missing tests. Include tables:

- RQ × lens | exact public query / receipt task | source and window | status/count | representative original and location | gap / next action
- Method | conditions | metric and value | experiment/team | version and locator | difference vs baseline | limits

Write `problem_inventory.md` starting with the one line `Base survey: <label> <survey digest>` (the digest `audit` reports for the frozen survey; never a revision number), then the same scope and cutoff, then stable cards `P01`, `P02`, …: status and change reason; affected setting and baseline; measured symptom and scale trend; workaround and cost; original teams/experiments, locations, counterexamples, uncertainty and falsifier. Main problems need quantitative symptoms and independent evidence from at least two teams. Single-team or unquantified evidence is exploratory. Exclude unsupported problems; an empty inventory is valid. Preserve mitigated, closed and reopened IDs with reasons. Never turn a failed search into a problem.

Include actual paper_id, version_id, dates and page/table/section or snapshot lines in both files. Cite the version you read, inline and in References: an arXiv label (`[arxiv:2401.00001v3, p. 1]`) or, for other aliases or an ambiguous label, an explicit token (`[doi:10.5555/example.2024.1, version_id=<32-hex version id>, p. 4]`). A malformed pin or two different pins is a strict error, never "no pin". An unpinned citation is checked against an index-dependent version and warned. Manually verify web links and reasoning.

## 4. Review, save and hand off

While drafting, check each file without the index: `research-library audit "$file" --evidence-mode local_only --all --project "$label"` (draft only: it can leave a misquote pending, never clear it). Pending quotes from unindexed versions stay disclosed gaps; qualify or withhold unresolved decisive claims.

Before review, freeze the drafts and run the strict checkpoint on those exact bytes: `research-library audit "$file" --checkpoint --all --project "$label" --json` (survey and inventory). It reads the complete same-version index of every quoted indexed version within one bounded deadline. A conclusive miss blocks review; an incomplete checkpoint (index unreachable, timeout, incomplete listing) keeps the draft and is retried later, never passed over. Keep each file's reported digest. Request independent review under the shared protocol with scope, comparison evidence and draft cards, then record it with `record_research_review`, inputs = the frozen digests. Resolve challenges against originals and record dispositions and limitations.

Save both drafts with one CLI command on the same library configuration as MCP; it stores both revisions or neither:

```sh
research-library dossier save-pair "$label" --survey survey.md --inventory problem_inventory.md --cutoff "$cutoff" --task-id "$run" --expected-survey "$survey_head" --expected-inventory "$inventory_head" --review-id "$review" --checkpoint --json
```

Omit `--review-id` when no review was recorded. Stop on failure: nothing is half-saved. An incomplete checkpoint keeps the local drafts for a later retry (`--evidence-mode local_only` without `--checkpoint` stores them as draft-only revisions). `stale_head` means another revision was written: read it, rebase, refreeze and save again; a survey edited after review needs a new `Base survey:` line. After an interruption rerun the same command: a stored pair comes back unchanged (`duplicate`); never regenerate. To finish a save interrupted between two single-file saves, pass the survey head you now observe. Without the CLI or a successful audit keep local drafts. Unattended saves are unconfirmed. Only after explicit owner approval of the exact bytes confirm, one file at a time: `research-library dossier save "$label" --kind survey --file survey.md --cutoff "$cutoff" --task-id "$run" --expected-latest "$survey_head" --confirmed --checkpoint --json` (the confirming save runs the checkpoint again; no earlier audit counts). Confirming the survey may create a new survey revision with the same bytes: repin the inventory explicitly to that confirmed revision (`--kind problem_inventory --base-survey "$survey_rev:$survey_digest"`); its `Base survey:` line names the digest, so its text does not change. Obtain approval of that exact inventory and confirm it separately with `--confirmed --checkpoint`; until then the previous confirmed pair, or none, stays the published pair. Read back `list_dossiers` and pin both revisions and digests in `overview.md`. Report what changed, strongest findings, counterexamples, gaps, publication and review status, and how to resume.
