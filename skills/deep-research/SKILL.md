---
name: deep-research
description: Build, refresh or patch reusable research knowledge for a target domain, including a comparative survey and an evidence-backed problem inventory. Use for in-depth research on a field or method family, not quick lookups or proposal novelty verdicts.
---

# Deep research: target domain

First obtain the managed task in the shared guide's order: none under a no-sharing instruction, else a supplied operator handle used directly (also after reconnect), else `acquisition(run="auto", command={op:"bind", workflow:"deep-research", ...})`. Without a matching `deep-research` host task still search with permitted runtime tools and report the missing managed acquisition. For the managed task follow [acquisition.md](../ordinary-research-survey/acquisition.md). Reuse local originals, collect all relevant lawful editions, choose reading depth per question. Preserve inventory links and pinned evidence; provisional reads alone do not satisfy saved-artifact checks. At budget stop finish partial findings, no new reviewer launch; already identified transfers remain eligible under host authority.

Follow [evidence.md](../ordinary-research-survey/evidence.md). Infer the mode and deliverable. For **analysis alone**, check existing knowledge, investigate (§2) and answer with sources, counterexamples and limitations. No dossier, run directory or review required. For **reusable knowledge**, follow the full workflow. Keep private novelty work separate. Do not generate cross-domain ideas here.

## 1. Scope and reuse

Before rebuilding, check `list_dossiers`. When authorized and available, prefer `select_working_pair` with exact public scope, project, library and cutoff. Pin the usable inventory and its survey, check both IDs, digests and link; distinguish validation, independent review and confirmation. Recheck selection and plan ID before resume. A seed is not clearance. For working writes freeze `freeze_working_brief` before searching, use `plan_working_refresh` instead of the legacy planner, stage survey then inventory with `## P01` headings, save drafts with expected heads, and `validate_working_pair` with card-to-selector links and explicit gaps. Recover by operation receipt before retrying. Never infer approval. If working tools are unavailable, use the legacy path below; with a known eligibility failure rebuild rather than claiming coverage.

Legacy selection: Use `latest_confirmed_pair`, never combine per-kind latest or confirmed entries. Read the named inventory revision with `get_dossier`, then follow its `base_survey` pin. Verify both digests and `pair_state=confirmed_pair`. Compare latest drafts, `audit_now` (`evidence_mode="local_only"` for a quick look) and staleness. Missing pairs, `legacy_unpaired` or `invalid_pin` are gaps: reuse only independently verified parts. With unchanged scope, cutoff and no gaps, return the checked pair rather than republishing.

For reusable work keep an authorized run directory. Record run ID, label `domain-b.<slug>`, baseline, target setting (task, scale, resources, metrics), answerable questions, inclusions, exclusions, cutoff, budget and stops in `brief.md`. Track pins, expected heads, paths, pending receipts and first incomplete step in `overview.md`. Verify artifacts on resume. If trusted storage or matching CLI and MCP libraries cannot be established, return analysis with persistence gaps rather than guessing.

- **Build** for incompatible scope, questions, setting, baseline, earlier cutoff or unrecoverable coverage. Use old sources as seeds only. Use separate labels for incompatible settings that must coexist.
- **Refresh** matching knowledge: keep the output of `research-library refresh plan "$label" --run "$run" --cutoff "$cutoff" --project "$label" --out "$run_dir/refresh_plan.json" --json`. Each item is a receipt template for replay over the new interval (repeat boundary year) or retry over the original failed window. Assign exact items. Add actual `status` and `count`/`hits` or `detail`, retain attempts and flush receipts per task. On resume flush outstanding attempts first, then rerun planning. A changed `plan_id` means inputs changed; item status comes from stored receipts and `receipt_id` names the next free attempt. Resolve `errors` before replay; for `needs_from_run` supply the verified `--from-run`. Decide and document `bounded` routes. Back-search new terms and check `cited_versions` and originals for updates; staleness reflects library observations only.
- **Patch** a named gap or public novelty handoff: rebase against current pins, reread affected sources and update only those comparisons and cards. Keep the original global cutoff; queue later evidence separately. Never certify broader coverage from a patch.

## 2. Investigate and challenge

Use [search-strategy.md](../ordinary-research-survey/search-strategy.md) with `workflow="deep-research"`. Start locally. Choose relevant views per question: mainstream, negative results, adjacent formulations, evaluation or engineering. Establish definitions, lineage and strongest baselines. Follow citations, historical terms and omissions where useful. Seek conditions reversing the apparent result.

For replayable work log `<run>/<RQ>/<view>` tasks under the label. Record the provenance, scope and cutoff of any compatible exported leads. Distinguish prior routes, actual attempts and gaps by question, view, dates and exclusions. Never copy attempts; repeat required searches or flag missing coverage. Reconcile receipts before synthesis.

Submit permitted sources incrementally; reuse bound versions. Check decisive originals yourself. Align task, tokens, model size, tuning, time, hardware, metric and uncertainty as applicable. Mark incomparable results. Stop at sufficient support, diminishing returns or budget. Give each question an answer or bounded gap. Central gaps mean draft, not complete coverage.

## 3. Reusable pairs only

Write `survey.md` with frozen scope and cutoff; synthesize aliases, equivalent mechanisms, lineages, baselines, matched comparisons, counterevidence and missing tests. Include tables:

- Question × view | exact public query / receipt task | source and window | status/count | representative original and location | gap / next action
- Method | conditions | metric and value | experiment/team | version and locator | difference vs baseline | limits

Follow [save-pair.md](save-pair.md) for audit and digest handling. Begin `problem_inventory.md` with `Base survey: <label> <survey digest>` (never a revision), same scope and cutoff, then stable cards `P01`, `P02`, …: status and change reason, setting, baseline, symptom and scale trend, workaround and cost, teams, experiments, locations, counterexamples, uncertainty and falsifier. Preserve mitigated, closed and reopened IDs. Grade support separately from importance: strong (independent matched replication), moderate (direct but limited), preliminary (early signal), hypothesized (testable inference from documented observations) or contested (material conflict). Explain the grade. Exclude unsupported conjectures. An empty inventory is valid; a failed search is not evidence of a problem.

Include paper_id, version_id, dates and locations in both files. Cite the version read inline and in References: `[arxiv:2401.00001v3, p. 1]` or for other aliases or ambiguous labels `[doi:10.5555/example.2024.1, version_id=<32-hex version id>, p. 4]`. Malformed or conflicting pins are strict errors; unpinned citations get index-dependent checks and warnings. Verify web links and reasoning manually.

Use the linked save protocol for checkpoints, independent review when available, atomic draft saving and recovery. Routine work ends with checked draft pins; do not solicit confirmation. Only confirm explicitly owner-approved exact bytes. Report changes, strongest findings, counterexamples, gaps, publication and review status and how to resume.
