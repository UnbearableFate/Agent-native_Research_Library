| ID | Severity | File:line | Finding |
|---|---|---|---|
| C3-01 | High | [references/problem-inventory.md:49](/home/yu/agents/skill-m3/cross-domain-ideation/references/problem-inventory.md:49) | An unfinished-perspective entry can lose the original search scope and historical window. |
| C3-02 | High | [references/library.md:134](/home/yu/agents/skill-m3/cross-domain-ideation/references/library.md:134) | A scout report can close a perspective gap while planned searches remain unattempted. |
| C3-03 | Low | [SKILL.md:82](/home/yu/agents/skill-m3/cross-domain-ideation/SKILL.md:82) | Step 2 dispatches scouts for every refresh perspective, conflicting with the documented replay workflow. |
| C3-04 | Medium | [references/domain-b/video-world-models.md:106](/home/yu/agents/skill-m3/cross-domain-ideation/references/domain-b/video-world-models.md:106) | The P1 cost table can misclassify designs with overhead-matched shams or shams from different families. |
| C3-05 | Medium | [references/domain-b/video-world-models.md:105](/home/yu/agents/skill-m3/cross-domain-ideation/references/domain-b/video-world-models.md:105) | Power-driven increases in confirmation seeds leave the fixed-resource comparison at three pairs. |
| C3-06 | Medium | [references/domain-b/video-world-models.md:106](/home/yu/agents/skill-m3/cross-domain-ideation/references/domain-b/video-world-models.md:106) | The P1 estimate omits costs for required controllability evaluation and interrupted-run replacement. |
| C3-07 | Medium | [references/domain-b/video-world-models.md:33](/home/yu/agents/skill-m3/cross-domain-ideation/references/domain-b/video-world-models.md:33) | The controllability guardrail still applies only to P1 after the larger-scale check moves to P2. |

### C3-01

**Problem.** The gap line stores the task ID and stop date. A scout also needs the perspective’s question, keyword patterns, and year windows. The ledger records searches that ran, so it cannot reconstruct an assignment that stopped before its first call. The scout’s normal `last_full_run` behavior can also resume from a recent incremental query under the new task ID. [Scout instructions](/home/yu/workspace/Agent-native_Research_Library-m3/integrations/claude/agents/literature-scout.md:11)

**Failure scenario.** `critics-2` stops before searching for older replication failures. The next run can identify the perspective by name but searches only the refresh window, leaving those older failures out of the inventory.

**Minimal fix.** Save the frozen scout assignment with the gap or at a durable reference in the dossier. Re-run its original windows through the new cutoff, and use ledger entries to skip only coverage they establish.

### C3-02

**Problem.** The new closure rule uses receipt of a report as its criterion. A scout report can explicitly list failures and gaps, and the refresh carries forward only recorded source failures and old gaps that are still open.

**Failure scenario.** A replacement scout returns after searching one keyword group and reports that it ran out of turns before attempting another. The untouched group has no failed call in the ledger. Closing the perspective drops that group from the next refresh.

**Minimal fix.** Check the report against the planned keyword groups and windows before closing the gap. Record the closing coverage in Methods. Carry forward any remaining perspective gap or specific query/source/window gaps.

### C3-03

**Problem.** `SKILL.md` assigns a scout to every perspective in both paths. `library.md` assigns routine refresh replay to the main session and dispatches a scout for an unfinished perspective. The README also describes refresh as replaying only recorded queries. [Refresh workflow](/home/yu/agents/skill-m3/cross-domain-ideation/references/library.md:132) · [README](/home/yu/agents/skill-m3/cross-domain-ideation/README.md:90)

**Failure scenario.** A refresh of five completed perspectives launches five scouts in addition to replay, consuming the same rate-limited source capacity needed for backfill.

**Minimal fix.** Make Step 2’s dispatch explicit for full surveys and refreshes, and update the README to include gap backfill.

### C3-04

**Problem.** The table prices every sham at the candidate family’s base rate. Screening can require a sham that matches the candidate’s overhead, and the profile says to price a sham by its own family.

**Failure scenario.** At `x = 0.2`, a SOAP candidate with one overhead-matched SOAP sham costs **204.88 GPU-h** under the stated model, versus the printed upper bound of about 196. Conversely, a SOAP candidate with one base-cost sham from each family comes to **196.56–226.04 GPU-h**, so screening should mark it cost-uncertain. The two-sham row would mark it infeasible.

**Minimal fix.** Label the table as an estimate for same-family, base-cost shams. Use each required sham’s family and overhead in the screening estimate and P0a recheck.

### C3-05

**Problem.** The matrix allows more confirmation seeds for power, but fixes the extended baseline at three seeds and says to increase cost proportionally. Rule 7 calls for paired differences. The five tuning runs stay fixed.

**Failure scenario.** A design powered for four paired comparisons gets only three pairs at equal resources. Scaling the entire one-sham Muon upper estimate by `4/3` also gives **207.65 GPU-h**, while four confirmation seeds and four matching extended-baseline runs cost **178.04 GPU-h** under the stated model.

**Minimal fix.** Run the extended baseline on the same seed set required for the fixed-resource comparison. Recompute costs using five tuning runs plus the planned confirmation count per branch and the corresponding extended runs.

### C3-06

**Problem.** The estimate adds 8% for FVD, but the P1 matrix also mandates controllability evaluation, and rule 7 requires replacement runs after external interruption. The budget instructions give neither cost an explicit allowance.

**Failure scenario.** The typical SOAP design reaches **195.80 GPU-h** before these costs. If a failed run has already consumed 6 GPU-h, completing the required replacement takes the design to **201.80 GPU-h** before controllability evaluation.

**Minimal fix.** Include the required evaluation work and any needed pilot in the stage estimate. Preregister the retry allowance and stage outcome if a replacement would exceed the cap.

### C3-07

**Problem.** Rule 4 limits controllability evaluation to P1, while Rule 8’s second-scale evidence now comes from P2.

**Failure scenario.** The 400M model improves FVD while becoming less responsive to actions. The plan can report a favorable scale trend and generalize the practical benefit without checking the guardrail that qualified the 100M result.

**Minimal fix.** Carry the controllability guardrail into any P2 comparison used to generalize the P1 benefit, with a prespecified comparable protocol.

### Overall verdict

**Request changes.** The `Write` change matches the pilot’s tool allowlist. The printed P0 and P1 ranges, cap-row summaries, and fixed-resource arithmetic reconcile under the nominal assumptions. The generic stage table supports one-scale P1, and the remaining explicit two-scale P1 requirement belongs to the LLM optimizer profile. Validation was static against `91ef814` and the M3 library source.