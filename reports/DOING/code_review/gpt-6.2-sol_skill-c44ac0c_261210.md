# Cross-family review, round 2: cross-domain-ideation `f43e6e8..c44ac0c` and the video-world-models profile

- Reviewer: GPT-6.2 Sol (`codex exec --model gpt-6.2-sol`, reasoning effort high, read-only sandbox), 2026-12-10.
- Material: round-1 report and response, ADR 0011 D7/D8 and owner decisions, interfaces, the skill files in full, the diff, the evidence report behind the profile.

## Findings

File paths are relative to `cross-domain-ideation/`.

| ID | Severity | File:line | Finding |
|---|---|---|---|
| R2-01 | Medium | `SKILL.md:45–48` | The run-tag check misses earlier runs that wrote files without creating search or proposal records. |
| R2-02 | Medium | `references/library.md:34,88–94,155` | WebSearch records omit information needed to replay searches and report failures. |
| R2-03 | High | `references/library.md:120`; `SKILL.md:93` | Refresh still selects label-wide queries, and an older A ledger can mix RQ1 with bridge searches. |
| R2-04 | High | `references/library.md:120–122` | The refresh date filter can discard historical backfill and admit evidence after the new cut-off. |
| R2-05 | Medium | `SKILL.md:172–178`; `references/library.md:119,146` | The snapshot exemption conflicts with the strict gate for every deliverable. |
| R2-06 | Medium | `references/domain-b/_template.md:27`; `references/domain-b/llm-optimizers.md:3,13`; `references/domain-b/video-world-models.md:3` | Seed retirement can follow a save in the wrong library, and the LLM threshold rationale still conflates timing and token savings. |
| R2-07 | Medium | `references/library.md:63–84,149–153` | The prescribed audit commands omit per-reference facts required by the grading and identifier rules. |
| R2-08 | Medium | `references/library.md:53–57,73` | A match in a stored abstract can receive VERIFIED even when the cited PDF page was never checked. |
| R2-09 | Medium | `references/library.md:39`; `references/problem-inventory.md:43` | The inventory treats a missing indexed read record as proof that the abstract was read. |
| R2-10 | Low | `SKILL.md:116,138` | The F1 handoff relies on the ledger for online candidate identities that it does not return. |
| R2-11 | Medium | `references/library.md:15,146` | The two attribution rules assign different labels to `survey_a_rq1.md`. |
| R2-12 | Medium | `SKILL.md:42,47` | Project-name normalization can produce an invalid empty label or merge unrelated repository histories. |
| R2-13 | Medium | `references/domain-b/video-world-models.md:11,105` | The baseline row overstates the evidence for hybrid Muon parameter groups and AdamW with EMA. |
| R2-14 | Medium | `references/domain-b/video-world-models.md:15` | The threshold rationale transfers a wall-clock result for intermediate loss to sample quality. |
| R2-15 | High | `references/domain-b/video-world-models.md:16,21,84,88–94` | The P1 estimate omits required branches and reuses a calibration run in the confirmatory seed count. |
| R2-16 | Medium | `references/domain-b/video-world-models.md:13,16` | The cost conversion assumes an unsupported L4 multiplier and omits the separately trained autoencoder. |
| R2-17 | High | `references/domain-b/video-world-models.md:14,23,31,83` | The checkpoint ban conflicts with time-to-target, and P0b provides no measurement for that endpoint. |
| R2-18 | High | `references/domain-b/video-world-models.md:9,29,50,91` | The fairness rules can erase an in-scope intervention, and the standard form assumes a false equivalence. |
| R2-19 | High | `references/domain-b/video-world-models.md:54–61` | The invariance rules can eliminate mechanisms that still change the optimizer trajectory or endpoint. |
| R2-20 | Medium | `references/domain-b/video-world-models.md:17`; `references/screening.md:7,62` | Step 7 code verification comes too late for F3 and leaves a step-6 pilot without it. |
| R2-21 | Medium | `references/domain-b/video-world-models.md:14,84` | The mandatory controllability guardrail has no defined implementation for some permitted P1 datasets. |
| R2-22 | Low | `references/domain-b/video-world-models.md:94,102–104` | Several evidence notes change the measurement unit or elevate a reported recipe or explanation to an established result. |

## Details

**R2-01 — Run identity.** A `STOP_AFTER: 1` run can leave `brief.md` and `overview.md` without a ledger entry or proposal. A second run for the same pair on the same day then selects the occupied default directory, which the skill also forbids it to reuse. Include existing run directories in the tag check and reserve the selected directory for the new run. On resume, read the recorded tag from the brief.

**R2-02 — WebSearch provenance.** The instructions retain query text, execution date and resulting papers. They omit the perspective, publication window and outcome. A failed WebSearch and a successful search with zero hits can therefore look identical on refresh, and the delivery ledger cannot distinguish them. Record those fields in the supplementary search record, retain RQ1 and bridge attribution, and include fallback failures in `overview.md`.

**R2-03 — Confirmed revision scope.** Filtering on `/survey-b/` and deduplicating by text and perspective still pulls in searches from unconfirmed runs and different target settings. Deduplication can also discard a distinct source or historical window. For A, old RQ2 entries already use `/survey-a/`, and the generic RQ1 wording can remain the same when `DOMAIN_A_SCOPE` changes. Persist the confirmed revision’s query set or task selectors, preserving distinct windows and source coverage. Reuse A only when its scope matches, and rebuild RQ1 when legacy entries cannot be attributed.

**R2-04 — Refresh date bounds.** The scout is told to return only papers after the old cut-off, even when retrying an original window that never received a successful response. A 2023 paper recovered from that retry can disappear again. The wording also excludes papers published on the new cut-off day while the staleness review can surface later papers or versions. Use `(old CUTOFF, new CUTOFF]` for incremental results, retain the original publication bounds for historical backfill, and enforce the new cut-off on every intake path, including version updates. Carry forward unresolved date or source gaps.

**R2-05 — Snapshot audit.** A formerly pending quote can become `quote_not_found`. The library reference says to deliver the unchanged snapshot without audit, while `SKILL.md:178`, `README.md:143` and ADR D7.8 require strict audit of every deliverable. Repairing the new inventory leaves the old file in conflict with that gate. Check current eligibility before relying on a revision. If an invalid export is needed for the owner’s diff, keep it as a comparison input outside the audited deliverables and record why the revision was ineligible.

**R2-06 — Seed retirement and evidence migration.** The template still retires seeds after the first save, while the profiles require a first confirmation without identifying the intended library. An unconfirmed save under the template or a confirmation in the pilot’s test library can remove shared leads before a reusable production revision exists. Also, the LLM rule still uses a reported wall-clock speedup trend to suggest that token savings disappear with scale. Align retirement on confirmed migration in the intended library. Keep the threshold rule and link its verified evidence, distinguishing wall-clock speed from token efficiency.

**R2-07 — Audit output.** The default human-readable audit prints summaries and problems. A `close` title and a reference classified as `web` need no problem entry, so the prescribed command can exit successfully without identifying the reference that requires action. For example, a NeurIPS proceedings URL can survive the strict pass as `web`. Require `--json` or `--all` for the per-reference review and use `--strict` for the exit gate.

**R2-08 — Quote grading.** The audit can return `verified` from the stored abstract without checking the supplied PDF page. A correct abstract sentence with a wrong page can therefore qualify as VERIFIED under the new table. Distinguish text matches in abstracts from page-verified excerpts. Require an independently checked page for a page citation, or attribute the statement explicitly to the abstract.

**R2-09 — Read provenance.** Audit reports the widest indexed read scope recorded for a paper under the project. It does not establish what this run read or which version it read. An indexed read that returned only a PDF path leaves an empty scope, just as a paper whose abstract was never opened does. Record abstract inspection separately, report an empty scope as no indexed read recorded, and verify the relevant version and passages before assigning the inventory’s evidence level. The documented `--json` command does expose the per-paper scopes.

**R2-10 — F1 candidates.** `get_search_ledger` returns queries, windows and source outcomes. It does not return candidate identities. If the main session preserves only the scout’s local candidates, an online near-match can be lost at handoff even though step 6 correctly reruns all claim windows. Pass the scout’s online and local candidate lists with the ledger details.

**R2-11 — Reconciliation label.** The attribution table sends `survey_a_rq1.md` to `PROJECT` through “all other files,” while the delivery section sends it to the A label. Following the table leaves its citation observations outside A’s domain history. Use one file-to-label mapping for both audit and reconciliation and reference it from the table.

**R2-12 — Project labels.** A repository named `世界模型` sanitizes to an empty string, which the library rejects. Two long names with the same first 64 characters also produce the same project and expose each run to the other’s proposal history. Validate the resolved label before step 0’s first MCP call. For an empty or overlong result, record and reuse a stable valid alias that preserves repository identity.

**R2-13 — Baseline evidence.** Evidence report §§1.1–1.3 supports the specific non-matrix and projection split for WDDQ. HunyuanVideo 1.5 and MiniWorld report Muon without establishing that same split. The report supports common use of AdamW, but did not find EMA in Wan, CogVideoX, Open-Sora 2.0 or MAGI-1. A run could reproduce a nominal strong control using parameter groups or EMA settings those reports never disclosed. Separate the documented recipes from proposed controls, and bound the negative search claims to the reviewed set and its recorded coverage gaps.

**R2-14 — Meaningful-effect evidence.** Scaling Muon’s 12.9–19.1% result is for best observed image FD-DINO at equal steps. Its wall-clock comparison concerns intermediate validation loss. Bolatov’s −0.57 ± 0.57 is one paired MARS-M versus AdamW comparison on CelebA FID, and the evidence report cites Wen only secondhand for optimizer gaps shrinking with scale. Using these as measured video quality or timing effects can miscalibrate screening. State each result with its metric and setting, and present the proposed FVD and wall-clock thresholds as owner choices.

**R2-15 — P1 design and cost.** The estimate covers two branches, three learning-rate trials and two extra seeds. The profile requires both baseline families, the candidate, shams and resource-matched controls where applicable. It also requires tuning weight decay and the auxiliary AdamW rate for hybrid Muon. The two extra seeds imply counting a tuning run among three confirmatory pairs, contrary to `references/plan-and-gates.md:36–38`. Even three branches with three tuning runs and three separate validation runs each cost about **310 GPU-h** under the profile’s own linear extrapolation, before controls or evaluation. Price the full run matrix, with fresh confirmatory seeds, before applying the cap in 5e.

**R2-16 — Compute basis.** The evidence report gives under 24 hours on one GH200 for WDDQ’s world-model stage and under 16 additional hours for its autoencoder. It supplies no L4-to-H100 timing ratio or cross-size scaling law. A from-scratch run can underbudget the autoencoder or be screened out using an unsupported hardware conversion. Specify whether the VAE is fixed and pretrained or trained within the experiment, count its cost accordingly, and estimate throughput from a relevant measurement on the brief’s hardware.

**R2-17 — Time-to-target.** Endpoint (b) needs intermediate FVD evaluations, yet rule 3 forbids using intermediate checkpoints as evidence of benefit. P0b evaluates only at training end. A method whose advantage is reaching the same FVD sooner can therefore pass or fail screening on an unrelated final-quality difference. Permit preregistered intermediate evaluations for time-to-target on runs that finish the full schedule. Freeze the target, evaluation cadence, EMA policy, censoring horizon and clock accounting. For P0b, measure the timing endpoint or specify a mechanism-only gate.

**R2-18 — Testing the changed factor.** Clipping is explicitly in scope, but rule 5 requires the same clipping change in the baseline or sends it to another hypothesis governed by the same rule. A clipping hypothesis can lose its treatment contrast. Separately, a noise-conditioned update need not equal loss weighting or a step-size change when gradients are mixed before momentum or nonlinear preconditioning. Hold nuisance factors fixed, make the proposed factor the treatment, and use loss weighting as a sham unless equivalence is derived for the actual optimizer and batch construction.

**R2-19 — Invariance and screening.** Scaling the input of ideal orthogonalization by a positive scalar is distinct from changing one gradient before it enters momentum. Adam’s scaling argument likewise needs conditions on gradient history, clipping and numerical precision. In a normalized network, applying decay before adding a tangential update can still change the resulting direction after renormalization. Finally, EDM2’s 10% FID band over one image-model schedule sweep is sensitivity evidence, not an invariance. State the conditions for each mathematical claim and treat the EDM2 observations as reasons to measure the interaction. Otherwise 5b can discard an intervention that changes the actual update.

**R2-20 — Implementation timing.** The profile defers verifying the open model and data pipeline to step 7. F3 requires a concrete usable base implementation during screening, and 5e needs it to estimate the lowest credible cost. A step-6 pilot can select a candidate whose baseline code cannot train the chosen setting. Verify the base implementation and data access during screening. Step 7 can freeze the exact configuration.

**R2-21 — Controllability guardrail.** The report supports discrete-action F1 and mouse L1 for Minecraft through a VPT inverse model, and Δt PSNR in Genie. A DROID or RE10K run can lack the required labels, evaluator or counterfactual protocol. Its mandatory guardrail then has no executable gate under `references/plan-and-gates.md:42–46`. Require a dataset-specific evaluator, inputs and threshold before selection, or restrict P1 to a dataset for which that gate can be implemented.

**R2-22 — Evidence notes.** Schaipp’s 1.45× figure is epoch timing on a PDE U-Net. Bolatov’s 2.90× is step timing on a CelebA U-Net. MAGI-1 reports using QK-Norm, while the cited evidence explicitly attributes stability interventions to Softcap and longer warmup. Cosmos offers smaller video gradients as an explanation for its convergence observation. Preserve those units, settings and attributions. Otherwise a run can use an adjacent benchmark as a video throughput estimate or migrate a proposed explanation into the inventory as a measured symptom.

I checked the skill and plan text at `c44ac0c`, inspected the relevant local library implementation, and checked the profile against the supplied evidence report. I did not run the pilot or independently reproduce the paper results. Every template field is present, and the profile’s cited arXiv IDs agree with the supplied report where it identifies the work. The issues above concern what the sources establish and whether the rules can be executed together.

## Round 1 disposition

- F01 — **partly**. Tagged directories still need a collision check against earlier directories.
- F02 — **fixed**. Detailed ledger entries and summary counts are requested separately.
- F03 — **partly**. WebSearch queries are retained, but their replay and failure metadata are incomplete.
- F04 — **partly**. The new bridge namespace helps, but replay still lacks confirmed-revision scope.
- F05 — **partly**. The backward-cut-off guard is present, but refresh and backfill date handling still conflict.
- F06 — **fixed**. Refresh now produces and audits an incremental `survey_b.md`.
- F07 — **fixed**. Full redos now specify and export a comparison revision.
- F08 — **partly**. The working inventory can be repaired, but the snapshot exemption conflicts with the delivery gate.
- F09 — **partly**. Fetch and read are required, but retirement and the threshold rationale still need correction.
- F10 — **partly**. The original grade overlap and abstract-miss handling are fixed. Per-item audit and page verification still need correction.
- F11 — **partly**. Recorded scopes are documented, but an empty scope is still misclassified.
- F12 — **partly**. Identifier spellings and the `web` rule are explicit, but the prescribed audit omits per-reference output.
- F13 — **fixed**. Numeric web evidence and derived numbers have usable formats.
- F14 — **partly**. F1 no longer replaces novelty searches, but the handoff misidentifies the source of online candidates.
- F15 — **fixed**. The scout cap covers surveys, F1 and refreshes.
- F16 — **declined**. ADR 0011 D7.9 records the owner’s decision.
- F17 — **partly**. The delivery commands agree, but the attribution table omits `survey_a_rq1.md`.
- F18 — **partly**. The final overview is audited and library failures are scoped. Out-of-band failures remain uncovered.
- F19 — **fixed**. Reports depend on completed steps, and screening records defenses without writing plans.
- F20 — **partly**. Slug lengths are bounded, but project-name validation and identity collisions remain.
- F21 — **fixed**. The saved RQ1 extract is self-contained and audited with its references.
- F22 — **fixed**. Step 0 reads the state of relevant named proposals.

**Overall verdict — Changes required before relying on dossier refresh or using the video profile to screen and plan experiments.**
