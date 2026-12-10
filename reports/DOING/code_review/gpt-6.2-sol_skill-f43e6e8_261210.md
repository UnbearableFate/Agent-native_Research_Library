# Cross-family review, round 1: cross-domain-ideation `db40a29..f43e6e8` (skill repo, branch m3-library)

- Reviewer: GPT-6.2 Sol (`codex exec --model gpt-6.2-sol`, reasoning effort high, read-only sandbox), 2026-12-10.
- Material: ADR 0011 D3, D4, D7, D8, implementation notes, phases, owner decisions; CLI help and MCP signatures; the changed skill files in full; the diff.

## 1. Findings

| ID | Severity | File and lines | Finding |
|---|---|---|---|
| F01 | High | `SKILL.md` 45–48, 169–178 | Two same-day runs for the same A/B pair share a directory even when they have different `RUN_TAG`s. |
| F02 | Medium | `references/library.md` 85–89 | The Methodology instructions request query and window details from the ledger’s counts-only mode. |
| F03 | Medium | `SKILL.md` 36; `references/library.md` 33–34, 85–91, 117 | WebSearch can supply survey evidence without leaving a query that can be reported or replayed. |
| F04 | High | `references/library.md` 114–119; `SKILL.md` 93 | Dossier refresh replays label-wide history without identifying which queries belong to the confirmed revision or to A’s RQ1. |
| F05 | High | `references/library.md` 117; `references/brief.md` 22–23 | The replay rule conflates a run date, a publication-date window and a cut-off. |
| F06 | Medium | `SKILL.md` 76–82; `references/library.md` 116–120 | The B refresh branch never defines `survey_b.md`, although step 2 requires it to pass audit. |
| F07 | Medium | `references/library.md` 116, 122–126 | The checkpoint diff needs a snapshot that the resurvey branch does not create. |
| F08 | Medium | `references/library.md` 99–120, 142–149 | A formerly valid confirmed snapshot can fail the current strict audit after it has already been reused. |
| F09 | Medium | `references/problem-inventory.md` 5; `references/domain-b/llm-optimizers.md` 3, 13, 83–98 | The LLM seed migration does not ensure the supporting papers are fetched before save and leaves a numerical evidence claim in the profile rules. |
| F10 | Medium | `references/library.md` 66–78 | The grading table gives `close` two grades, leaves ordinary references without quotes unclassified and treats an abstract miss as a paywall. |
| F11 | Medium | `references/library.md` 38, 60–64; `references/problem-inventory.md` 43 | The inventory requires an abstract-only read scope that the supplied `read_paper` interface does not provide. |
| F12 | Medium | `references/library.md` 42–56, 79–81 | An audit pass can let publisher-link-only papers through, and the citation format omits the recognized `openreview:` syntax for bare IDs. |
| F13 | Medium | `references/library.md` 51–56; `references/problem-inventory.md` 27–29, 38–39 | Required numeric evidence from permitted web sources has no valid citation format under the global quote rule. |
| F14 | High | `SKILL.md` 116, 138; `references/library.md` 13–14 | F1 searches can suppress proposal-level novelty searches without establishing equivalent claim coverage. |
| F15 | Medium | `SKILL.md` 116; `references/library.md` 22–29 | The scout parallelism cap applies explicitly to survey perspectives and is missing from F1 dispatch. |
| F16 | High | `SKILL.md` 122, 126; `references/screening.md` 29–35 | The 5d dispatch rule can send idea cards when the only recorded authorization covers the step 6 novelty packet. |
| F17 | Medium | `references/library.md` 15, 145–149 | The reconcile command and the attribution table disagree about where to record survey citations. |
| F18 | Medium | `references/library.md` 142–151 | Delivery can append to `overview.md` after its strict audit and omits how to collect failures from each search scope. |
| F19 | Medium | `SKILL.md` 51, 115, 180–187; `references/screening.md` 52–55 | Early stops still demand outputs from skipped steps, and screening tells the agent to edit plans before step 7. |
| F20 | Medium | `SKILL.md` 47–49; `references/brief.md` 9; `references/domain-b/_template.md` 10 | The documented project and slug rules allow labels the library will reject. |
| F21 | Medium | `references/library.md` 138; `SKILL.md` 86–93 | Extracting only RQ1 from the A survey can save a dossier with orphaned citations. |
| F22 | Medium | `SKILL.md` 42 | The step 0 state call does not retrieve evidence from the named proposals used by earlier runs. |

## 2. Failure scenarios and minimal fixes

**F01 — Run directories.** The default `ideation/<YYYY-MM-DD>-<a>-x-<b>/` lacks the `RUN_TAG` suffix assigned at line 48. A full run followed by a same-day `STOP_AFTER: 6` run can overwrite the first brief and leave its `plans/` and `gates.yaml` beside the second run’s files. Include `RUN_TAG` in new default directories and reserve reuse of an existing directory for an explicit resume.

**F02 — Methodology input.** Line 85 says `summary=true` returns `查询、窗口、各来源回答和失败的次数`. The tool says summary mode gives counts *instead* of the detailed entries. An agent cannot recover keywords and windows from those counts. Read the same run prefix with `summary=false` for query and window details and with `summary=true` for source counts.

**F03 — WebSearch provenance.** The fallback permits `search_online 或 WebSearch`, but the only required library action for a paper found through WebSearch is `fetch_paper`. A fetch records the paper, so the query that found it is absent from the Methodology and from the next refresh. Record out-of-band searches with their task, query, window and outcome in a supplementary survey record and carry them into refresh, or designate them as discovery leads and report the resulting coverage gap.

**F04 — Refresh scope.** `get_search_ledger(<label>)` followed by `每条记录过的查询` pulls entries from every task under the label. A refresh can replay the same query once per prior run and include searches from an unconfirmed or incompatible run. The same rule can pull old A→B bridge queries into an RQ1 refresh because both use the A survey namespace. Persist the query set or task selectors used by the confirmed revision, deduplicate equivalent queries across runs and identify RQ1 tasks separately within the A namespace.

**F05 — Refresh dates.** `从它的 last_full_run 重跑到新的 CUTOFF，用同样的窗口` gives conflicting instructions when the original window was 2020–2025 and the new cut-off is in 2026. Also, `search_online` exposes year bounds, so those bounds alone cannot enforce a refresh beginning or ending midyear. Define how each recorded window is extended, search the enclosing years and apply the exact first-public date bounds in the scout results. Specify the fallback for a query with no successful `last_full_run` and reject reuse when the requested cut-off precedes the dossier’s cut-off.

**F06 — Missing refresh artifact.** Step 2 says `survey_b.md` and `problem_inventory.md` must pass audit in both branches. The refresh procedure ends at `写成新的 problem_inventory.md`. A literal refresh can finish the inventory and still have no survey file to audit, deliver or hand to downstream steps. Define `survey_b.md` on refresh as the incremental survey, with its Methodology and references.

**F07 — Missing diff baseline.** The export of `problem_inventory.r<N>.md` occurs only under reuse, but the save procedure always prescribes `diff -u .../problem_inventory.r<N>.md .../problem_inventory.md` except on the first run. An existing confirmed dossier with a changed `TARGET_SETTING` triggers a resurvey and then a missing diff input. Specify which prior revision the owner sees, including when a newer unconfirmed revision exists, and export that revision for comparison even when it was not used as evidence.

**F08 — Snapshot audit.** The skill requires an exact snapshot of `用到的版本` and later applies the current strict audit to every delivered file. A quote accepted as pending when the confirmed revision was saved can become `not_found` after indexing. The refreshed inventory can fix the quote, but the immutable snapshot will still fail. Check the current audit before accepting a revision for reuse. If it fails strict, select an eligible revision that passes or resurvey, and record the reason.

**F09 — Seed migration.** `找到证据、审计通过后才写进清单` does not establish that the papers were fetched. A paper can pass a metadata-only audit and enter the first revision even though D7.5 requires its fetch. A first `AUTONOMY` save can then trigger `之后从本档案删去` even though later runs will not reuse that revision. Require successful fetch and audit for the migrated evidence, and retire the seed list after a reusable revision exists in the intended library. Move the separate Wen et al. speedup claim at line 13 with the evidence and retain the effect-size rule in the profile.

**F10 — Grading.** `标题 exact 或 close` qualifies for `VERIFIED`, while `标题只是 close` qualifies for `MINOR`. An exact qualitative reference with no quotation satisfies neither row because `VERIFIED` also requires `引文找到`. Separately, `quote_not_in_abstract` is classified as `PAYWALL` before the instructed fetch has been attempted. Define a single grade for each case, make the quote condition apply where a quote exists, and treat an abstract miss as a fetch-needed state until access is established.

**F11 — Read scope.** The skill says `read_paper` records `摘要、部分章节、全文` and the inventory must use its audit scope. The supplied interface describes `sections` and `full_text` for delivered text, and a PDF-path fallback does not record a text read. An agent that actually inspected an abstract cannot infer an abstract read from a missing scope. Record abstract inspection separately from the library’s observed text scope and use `audit --all` when collecting per-reference scopes.

**F12 — Paper identifiers.** The citation rules say `OpenReview id` without giving the supported `openreview:<id>` spelling or a recognized URL. The audit table also says verified web links can be retained. A bare OpenReview token can fail to resolve, while a NeurIPS proceedings URL can be classified as `web` and pass strict even though it is a paper reference without a recognized identifier. Give the accepted spellings and explicitly check paper entries classified as `web` against the mandatory paper-ID rule.

**F13 — Numeric citations.** `正文里带数字的陈述` must use `"原文" [标识, p. 页码]`, but the problem inventory explicitly allows an issue or engineering blog to establish the quantified symptom. A GitHub issue reporting a 2× slowdown has neither a paper ID nor a PDF page. Scope the quote format to paper excerpts. Use a stable URL and a verified location for web figures, and label derived numbers with their inputs.

**F14 — F1 handoff.** `不必重复已经查过的窗口` permits skipping an entire novelty window because of a quick F1 search. A source could have failed in F1, or the F1 phrasing could have targeted the mechanism broadly rather than a necessary condition of the claim. F1 is stored under a task and the proposal report draws on claim-scoped records. Pass the scout’s queries, per-source outcomes and candidates, including local results, as leads. Complete claim-scoped searches wherever F1 does not establish equivalent coverage.

**F15 — F1 parallelism.** The cap is introduced as `几个视角并行跑，并行数不超过 ...`, while 5a tells the agent to dispatch one scout per candidate. An agent can launch all 20 default F1 scouts at once while following both instructions as written. Apply the configured cap to every scout batch, including F1 and refreshes.

**F16 — Critique authorization.** 5d sends the idea cards unless `用户不允许外发`, and it runs before the checkpoint. ADR D7.9 explicitly limits the December 10 decision to the novelty packet. With that decision as the only recorded authorization, the agent can send the idea cards in 5d. Check the applicable authorization for the critique packet before dispatch and state explicitly that step 6 authorization and `AUTONOMY` do not grant it.

**F17 — Citation attribution.** The table says `同审计时的 project`, the example uses `--project <PROJECT>`, and line 149 audits surveys under their domain labels. Copying the example for `problem_inventory.md` records the citations only under the repository project, so those cited observations are unavailable to B-label staleness checks. Use an explicit per-file mapping for both commands, with the matching domain label for survey and dossier files and the repository project for run-level files.

**F18 — Final gate and failure report.** The procedure says `先审计，再记录引用`, then tells the agent to put the audit and failure summary in `overview.md`. Any citations added with that summary can reach delivery without a strict check. Also, `get_search_ledger(…, summary=true)` gives no scope, so a single repository summary can miss both surveys, and a run task-prefix filter misses claim-scoped novelty searches. Re-audit the final overview before completing reconciliation. Collect failures from the current A, B and F1 task prefixes and from each run proposal’s novelty coverage.

**F19 — Stop-dependent requirements.** The final report unconditionally asks for `每个入选假设一句话` and `最接近的先例和剩余差异`, and points all stops below 7 to `5e 的 P0 成本估计`. A step 2 stop has none of those outputs. At step 5, `写进计划的防御手段` and `修改想法卡和计划` also invite plan writing during the step 6 pilot. Condition report fields on completed steps and record defenses and future gate requirements in the idea cards or critique log until step 7.

**F20 — Label validation.** `DOMAIN_A_SLUG` allows lowercase letters, digits and hyphens without a length bound, while B uses the profile filename and `PROJECT` is only sanitized. A 56-character A slug makes `domain-a.<slug>` 65 characters, exceeding D8’s limit. An overlong repository name has the same problem. Validate complete labels before the first MCP call and allow a stable valid alias when the derived value fails.

**F21 — RQ1 dossier extraction.** The saved file is `从 survey_a.md 抽出的 RQ1 部分`. If the references are at the end of the full survey, the excerpt can retain `[3]` while dropping its bibliography entry. D3 does not check that bare marker, so a strict save can succeed without storing the paper citation for that revision. Save a self-contained RQ1 document with its scope, cut-off and cited bibliography entries.

**F22 — Named proposal history.** Step 0 tells the agent to find previous novelty records using `get_novelty_state(project)`. That call returns the default proposal’s state plus an index of named proposals. A previous run whose evidence exists only under `R261209-H01` can therefore appear to offer no prior evidence for the brief. Read the index first, then request the state of relevant named proposals by `proposal_id`.

## 3. ADR D7.3–D7.10 coverage

| Requirement | Status | Where implemented and remaining gap |
|---|---|---|
| **D7.3 — Surveys** | Partly | `SKILL.md` steps 2–3 and `references/library.md` cover domain attribution, scouts, fetches, reads, citation syntax and the strict gate. Methodology input, read scope and grading need correction. |
| **D7.4 — B dossier reuse** | Partly | `references/library.md` 93–138 implements confirmed reads, query replay, new phrasings, snapshots, checkpoints and confirmed or unconfirmed saves. Replay scope and dates, the diff baseline and snapshot eligibility are incomplete. |
| **D7.5 — Rule-only profiles** | Partly | The B template and LLM profile carry labels and F3 baseline candidates. The LLM evidence migration lacks a fetch requirement and leaves an evidence claim in the rules. |
| **D7.6 — F1** | Partly | `SKILL.md` 116 assigns one library-first scout per idea with the required task ID and leaves the decision to the main session. The cap and handoff need correction. |
| **D7.7 — Proposal-scoped novelty** | Partly | `SKILL.md` 138–152 supplies proposal IDs, B phrasings, revision and replacement rules, exports and background reviews. The F1 shortcut can bypass claim-level coverage. |
| **D7.8 — Delivery** | Partly | `SKILL.md` 178–187 and `references/library.md` 140–151 prescribe strict audit, reconciliation and reporting. Final-file audit order, attribution and source-failure scope remain unresolved. |
| **D7.9 — Privacy** | Partly | `SKILL.md` 122 and `references/screening.md` 25–35 identify the second packet, specify its contents and handle refusal. They do not establish the scope of authorization before 5d sends it. |
| **D7.10 — Stop point** | Partly | `references/brief.md` 26 and `SKILL.md` 51 implement the field, default and stop. Early-stop reporting and screening instructions conflict with the boundary. `README.md` 142 illustrates step 6. The actual Phase D brief and video-world-models profile were outside the supplied files. |
