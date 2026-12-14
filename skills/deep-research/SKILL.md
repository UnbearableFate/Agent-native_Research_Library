---
name: deep-research
description: Build, refresh or patch reusable research knowledge for a target domain, including a comparative survey and an evidence-backed problem inventory. Use for in-depth research on a field or method family, not quick lookups or proposal novelty verdicts.
---

# Deep research: target domain

Read `../ordinary-research-survey/evidence.md` relative to this skill before starting. Follow its language, dispatch, intake, review and search receipt protocol. Use English for persisted work and the user's language in conversation. The main agent synthesizes and checks decisive originals. Do not generate cross-domain ideas here.

## 1. Freeze and resume

Create a durable run directory. In `brief.md` record run ID, domain label `domain-b.<slug>`, baseline (BASE_SOTA), TARGET_SETTING (task, scale, resources, metrics), 2–3 answerable RQs, inclusions, exclusions, cutoff, budget and checkpoints. State reasonable defaults to the user; clarify only material ambiguities. Track inputs, output paths, pending receipts and first incomplete step in `overview.md`. Respect requested stop points. On restart verify artifacts rather than trusting headings.

Use `list_dossiers` and `get_dossier` for both `survey` and `problem_inventory`, comparing `confirmed` with `latest`. Check audit_now, staleness and open drafts. Pin the exact survey revision and digest named by the inventory; never splice two latest revisions. If missing or mismatched, use only independently valid parts. Record all input pins before changes.

- **Build** if no matching confirmed scope, RQs, baseline or setting, an earlier requested cutoff or unrecoverable coverage. Use old sources as seeds only. Use a distinct label for incompatible settings that need to coexist.
- **Refresh** matching knowledge: replay successful queries over the new interval with overlap, retry failures over their original windows, back-search new terms and check newer cited versions. Reuse valid answers and archived copies. Staleness only describes library observations. For identical scope and date with no gaps, return the pinned pair after checks rather than republishing it.
- **Patch** a named gap or novelty handoff: compare its base revision to current, rebase differences, reread relevant originals and update only affected comparisons/cards. Keep the original global cutoff. Queue later evidence separately for refresh. A patch cannot certify broader coverage.

## 2. Investigate and challenge

For each RQ log separate tasks `<run>/<RQ>/<view>` under the domain label. Search locally then collect public sources through five lenses: mainstream, negative results, adjacent formulations, evaluation and engineering. In round one establish definitions, lineage and strongest baselines. In round two trace references and citations, historical names, omissions and counterexamples. Search specifically for conditions reversing the apparent result. Record unavailable channels. Archive once via the shared manifest; verify key versions and locations yourself.

For each decisive comparison align task, training tokens, model size, tuning, wall time, hardware, metric definition and uncertainty as applicable. Mark incomparable rows and explain conflicts. Stop when a supplemental round no longer changes taxonomy, baseline or problem rank, or at the budget. Every RQ needs an answer or a bounded gap. If gaps affect a central conclusion, deliver a draft, not a complete field survey.

## 3. Produce two views of the same evidence

Write `survey.md`: frozen scope and cutoff; per RQ a synthesis of aliases, equivalent mechanisms, lineages, strong baselines, matched comparisons, counterevidence and missing tests. Include tables:

- RQ × lens | exact public query / receipt task | source and window | status/count | representative original and location | gap / next action
- Method | conditions | metric and value | experiment/team | version and locator | difference vs baseline | limits

Write `problem_inventory.md`: survey label/revision/digest, same scope and cutoff, then stable cards `P01`, `P02`, …: status and change reason; affected setting and baseline; measured symptom and scale trend; workaround and cost; original teams/experiments, locations, counterexamples, uncertainty and falsifier. Main problems need quantitative symptoms and independent evidence from at least two teams. Single-team or unquantified evidence is exploratory. Exclude unsupported problems; an empty inventory is valid. Preserve mitigated, closed and reopened IDs with reasons. Never turn a failed search into a problem.

Include actual paper_id, version_id, dates and page/table/section or snapshot lines in both files. Cite public identifiers inline and in References; e.g. `[arxiv:2401.00001, p. 1]` with the real identifier. The citation summary may point to a newer archive; check against the actual read version. Manually verify web links and reasoning.

## 4. Review, save and hand off

Request independent review under the shared protocol using scope, comparison evidence and draft cards. Resolve challenges against originals, record limitations and review status. Recheck the current base before each write; if changed, diff and rebase first. Use the CLI with the same library configuration as MCP. For each file run (survey first):

```sh
research-library audit "$file" --strict --all --project "$label"
research-library dossier save "$label" --kind "$kind" --file "$file" --cutoff "$cutoff" --task-id "$run" --strict --json
```

Stop on failure. Read back the survey via `get_dossier` and insert its exact revision and digest before saving the inventory. Read back and pin both revisions and digests in `overview.md`. Without CLI or successful audit keep local drafts. Unattended saves are unconfirmed. Only after explicit owner approval of the exact changes add `--confirmed`; confirmation may create a new survey revision, so repin and obtain approval for the corresponding inventory. Report what changed, strongest findings, counterexamples, gaps, publication and review status, and how to resume.
