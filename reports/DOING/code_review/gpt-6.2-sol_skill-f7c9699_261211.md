| ID | Severity | File:line | Finding |
|---|---|---|---|
| C3R2-01 | High | [references/library.md:134](/home/yu/agents/skill-m3/cross-domain-ideation/references/library.md:134) | Incremental replay can make a historical backfill look complete under the shared task ID. |
| C3R2-02 | High | [references/library.md:134](/home/yu/agents/skill-m3/cross-domain-ideation/references/library.md:134) | An unattempted keyword pattern can lack the query and source required for an ordinary gap. |
| C3R2-03 | Medium | [references/library.md:134](/home/yu/agents/skill-m3/cross-domain-ideation/references/library.md:134) | A ledger entry can pass the closure check even when the provider applied only an approximate year filter. |
| C3R2-04 | Medium | [references/domain-b/video-world-models.md:101](/home/yu/agents/skill-m3/cross-domain-ideation/references/domain-b/video-world-models.md:101) | The P0 estimate can still price an overhead-matched sham at the base rate. |
| C3R2-05 | Medium | [references/domain-b/video-world-models.md:36](/home/yu/agents/skill-m3/cross-domain-ideation/references/domain-b/video-world-models.md:36) | Replacing one interrupted run with a fresh seed can break the required pairing. |
| C3R2-06 | Medium | [references/domain-b/video-world-models.md:106](/home/yu/agents/skill-m3/cross-domain-ideation/references/domain-b/video-world-models.md:106) | The P1 evaluation recheck requires measurements that P0a does not schedule. |

### C3R2-01

**Problem.** Incremental replay and the replacement scout share a task ID. The scout’s `last_full_run` rule can treat a replayed query as already covered when the original and incremental searches have the same year filters. [Scout instructions](/home/yu/workspace/Agent-native_Research_Library-m3/integrations/claude/agents/literature-scout.md:18)

**Failure scenario.** A June dossier has an unfinished 2026 query. A December refresh replays it with `year_from=year_to=2026` and admits only July–December results. The scout sees a successful entry for the requested year and resumes from `last_full_run`. The closure check can then pass with January–June still missing.

**Minimal fix.** Give backfill a separate task ID under the original perspective and explicitly instruct the scout to search the frozen windows in full through the new cutoff. Check closure against backfill evidence.

### C3R2-02

**Problem.** The frozen assignment stores keyword patterns. The ledger stores executed query strings and source outcomes. The scout’s report does not have to map patterns to calls, and a pattern skipped before query construction has no exact query or source to copy into an ordinary gap. [Ledger implementation](/home/yu/workspace/Agent-native_Research_Library-m3/src/agent_native_research_library/ledger.py:107) · [Scout report contract](/home/yu/workspace/Agent-native_Research_Library-m3/integrations/claude/agents/literature-scout.md:31)

**Failure scenario.** A replacement scout searches the benchmark pattern and returns before building a query for older replication failures. The main session can tell that coverage is incomplete, but the prescribed ordinary gap would require inventing a query and source.

**Minimal fix.** Ask the scout to map each attempted pattern and window to its queries. Record successful coverage in Methods. Retain unresolved patterns and windows as an unfinished assignment wherever an exact query and source are unavailable.

### C3R2-03

**Problem.** The ledger exposes the requested window and whether a source answered. It drops the provider’s `unsupported_filters` information. OpenReview applies year filtering after retrieving a page and explicitly marks it approximate. [Ledger aggregation](/home/yu/workspace/Agent-native_Research_Library-m3/src/agent_native_research_library/ledger.py:144) · [OpenReview provider](/home/yu/workspace/Agent-native_Research_Library-m3/src/agent_native_research_library/search/openreview.py:124)

**Failure scenario.** OpenReview is the only source that answers. Its first page contains recent papers, which the client discards for an older window. The ledger still counts the source as answered, so the perspective can close before the scout reaches older hits.

**Minimal fix.** Require the scout to report filter limitations from the search response. Close the window using a source that applied the requested filter or documented pagination that covers the window.

### C3R2-04

**Problem.** The actual-sham-cost rule appears in the P1 estimate. The shared cost rule and P0 estimate can still be read as charging the sham’s family base rate.

**Failure scenario.** At 20M, a SOAP candidate with `x = 0.10`, a 2 GPU-h P0a, and one overhead-matched SOAP sham is estimated at **29.60 GPU-h** using the base-rate sham. Pricing the sham at its matched cost gives **30.41 GPU-h**, which changes the P0a decision.

**Minimal fix.** Apply actual sham family and per-step cost in the shared rule for both P0 and P1. Label the P0 nominal ranges with their sham assumptions.

### C3R2-05

**Problem.** Rule 7 calls for a fresh seed after an interruption, while the P1 matrix requires paired differences. The replacement rule does not say to replace the seed across the branches that share the pair.

**Failure scenario.** With four planned pairs, extended-baseline seed 2 is preempted and replaced by seed 5. Both branches have four completed runs, but only three seeds match. A cap check that prices only the interrupted branch can also understate the cost of restoring the fourth pair.

**Minimal fix.** Preregister fresh replacement seeds for the whole affected pair or block. Check the cost of the complete remaining matrix, including spent GPU-hours, and preregister an `INCONCLUSIVE` outcome if the cap prevents completion.

### C3R2-06

**Problem.** P1 requires measured controllability cost after P0a, but the P0a cost probe schedules training-step timing and throughput. It provides no measurement of rollouts or evaluator execution. [P0a probe](/home/yu/agents/skill-m3/cross-domain-ideation/references/domain-b/video-world-models.md:96)

**Failure scenario.** The nominal upper SOAP design uses **181.30 GPU-h** for training and reaches **195.80 GPU-h** with the 8% allowance. If the required evaluation takes 19 GPU-h, the design costs **200.30 GPU-h**. The prescribed P0a timing cannot detect the overrun.

**Minimal fix.** Budget a representative evaluation pilot and use its measurements with the planned sample counts and evaluation frequency to reprice FVD and controllability before P1.

### Verdicts

- **C3-01 — Partly fixed.** The assignment is preserved, but incremental replay can still interfere with historical backfill.
- **C3-02 — Partly fixed.** Closure now checks coverage, but unattempted work and approximate source coverage still need explicit handling.
- **C3-03 — Fixed.** Step 2 assigns routine replay to the main session and dispatches scouts for unfinished perspectives.
- **C3-04 — Partly fixed.** P1 prices shams correctly, but the shared and P0 cost rules remain ambiguous.
- **C3-05 — Partly fixed.** The nominal design scales to `n` pairs, but interruption replacement can break pairing.
- **C3-06 — Partly fixed.** Evaluation and cap-triggered stopping are explicit, but the measurement and replacement plans remain incomplete.
- **C3-07 — Fixed.** The controllability guardrail carries into later comparisons used to generalize P1.

**Overall verdict — Request changes.** Static review of `f7c9699` and the M3 library source found remaining gaps in historical coverage and experiment budgeting.