# Cross-search for Ordinary, Deep and Novelty

**Design decision · 2026-12-15 · `critical-path` at `9c2d034` · not yet implemented.** See the [implementation and acceptance plan](research-skills-cross-search-implementation.md). This extends [Gate C](research-skills-critical-path.md#gate-c--measure-before-adding-orchestration-p6-e4-e6), not the library's responsibility for running agents.

## Decision

Use additional Scouts to search for **different ways to find the same important evidence**, not simply to split a reading list. Cross keyword families with search channels, let Scouts develop their own queries, and use observed gaps to direct a second pass. The main agent remains accountable for original-source checks and judgement.

| Active skill | Current default | New default maximum simultaneous search Scouts | Scope of work |
|---|---:|---:|---|
| `ordinary-research-survey` | 5 | **5** | Direct for a narrow lookup; usually 2–3 complementary assignments for a broader question. No mandatory ledger. |
| `deep-research` | 5 | **16** | Share slots across all RQs and lenses; preserve Build, Refresh and Patch boundaries. |
| `novelty-check` | 5 | **16** | Share slots across the proposal, not 16 per claim, revision, route or source. |

These are ceilings on **live search children**, not required fan-out, lifetime totals, provider request rates or permission to delegate. Preserve independent main and reviewer quotas. Finish or cancel and account for the main search children before independent review; do not combine two pools into a 32-Scout wave. A reviewer is not a search Scout. Reviewer Scouts additionally require `review.allow_scout` and actual host permission. Scouts never delegate. A smaller host, owner, cost or provider limit wins. An unavailable pool means direct work or an explicit gap, not a failed research run by itself.

At the baseline, the shared guide allows direct search and the policy returns a single limit. The Ordinary pilot split paper and implementation work, but the Muon Gate B run used zero Scouts. Neither demonstrates systematic cross-search. For a broad task, **prefer parallel dispatch when authorized, supported and useful**. Explain a direct-only Deep or Novelty run. The library returns policy and preserves evidence; it does not spawn processes, grant tools, operate a queue or certify coverage.

## What gets crossed

Start with local holdings and notes. For each unresolved question or claim revision, identify:

- **Families:** concepts with public seed terms, aliases, historical terminology and meaning boundaries. A family is not a literal query. `A, B` means try A and B separately; also try a conjunction when useful. A single `A AND B` is not two independent searches.
- **Channels:** actual search interfaces suited to the question, e.g. arXiv, OpenReview, a citation index, a proceedings archive, GitHub or a general search engine. A general web query restricted to a site is not that site's own search. Record both the engine and the restriction. Two interfaces may index the same corpus; they are not two independent experiments.
- **Scope:** RQ and lens or claim ID, revision and purpose; cutoff, window and exclusions. Separate required comparisons from optional leads. Never use a survey receipt as claim coverage.

A planned cell is one scope × family × channel × window. A Scout can own several cells. Write the important cells down **before** execution, including required but unavailable channels. Mark irrelevant combinations out of scope with a reason. Do not demand a full Cartesian product or silently shrink the plan when a channel fails.

### Example: three families, three channels

For a public optimizer question let A be the method name, B the mathematical operation and C a historical formulation. Here all nine combinations are useful. Numbers identify Scouts, not numbers of queries.

| Family | arXiv | OpenReview | Citation index |
|---|---|---|---|
| A | 1 | 2 | 5 |
| B | 1 | 4 | 3 |
| C | 4 | 2 | 3 |

Scouts 1–3 start with **A+B on arXiv, A+C on OpenReview, B+C on the citation index**. That is six planned cells. Scout 4 takes C on arXiv and B on OpenReview; Scout 5 takes A on the citation index. With only three slots, the remaining work can follow in later waves. With sixteen slots and no other useful work, do not repeat nine cells to fill the pool. Nine successful cells would show plan execution, not 100% literature recall.

### How to allocate spare capacity

1. Cover missing required scopes first. Rotate across RQs or live claims before spending the budget on the most prolific one. Give each assignment a distinct primary responsibility.
2. For decisive families, target **two different searchers and two suitable channels** where feasible. Rotate pairings as in the table. Use different terms, dates or retrieval methods when a second channel is unavailable; disclose the remaining channel gap. Repeating the same query on the same interface is normally a retry, not extra breadth.
3. When there is room beyond essential coverage, give at least one Scout an independent discovery task. Supply the authorized public problem, constraints and deadline, not a required vocabulary, candidate ranking or expected verdict. Collect its terms before showing other Scouts' findings. It is not the independent reviewer.
4. Allocate remaining capacity to historical names, adjacent fields, negative results, citation chains, independent challenges or newly identified gaps. Stop adding work when the next assignment would only duplicate an existing route. Avoid simultaneous bursts against a single provider.

An illustrative **16-slot** Deep wave might use ten assignments for two RQs × five lenses, three for cross-channel checks of decisive families, two for backward/forward citation work on known seeds and one for independent discovery. A Novelty wave might use twelve for three claims × four search purposes, three for cross-channel challenges and one for discovery. These examples assume independent, ready work and sufficient budget. Wait for seed papers where necessary. A sixteenth Scout is never an acceptance condition for a research answer.

## Differences by workflow

**Ordinary.** Split the unresolved question by complementary evidence, e.g. controlled trials versus implementation defaults. Cross the decisive term on another channel when it can change the answer. Keep the plan transient; return sources, limits and conflicts. Do not introduce dossiers, mandatory receipts or a review step.

**Deep.** Keep mainstream, negative results, adjacent formulations, evaluation and engineering visible for every RQ. A keyword family is not a replacement for a lens. Build establishes definitions, lineage and strong baselines, then follows citations, missing terminology and result reversals. Refresh executes the existing replay/retry plan unchanged and adds separate back-searches for new terms. Patch expands only the named gap at the original cutoff. Preserve the RQ × lens report and distinguish independent original experiments from multiple routes to one paper.

**Novelty.** Try to refute each current claim. Cover `window` (recent two years through cutoff), `unbounded` (mechanism, no start year), `rephrase` and `citation` (both directions); add recent six-month preprint checks for fast fields. Cross direct wording with mechanisms and alternate terminology. Search public components separately if their combination is private. Never transmit a private proposal, distinctive combination, project identifier or internal hypothesis to a provider or Scout without specific authorization. Withhold unsafe searches and report the resulting gap. The main agent checks the earliest qualifying version against every necessary condition. A missing decisive condition still means insufficient evidence.

## Adaptive second pass and stopping

Accept completed work as it arrives. Preserve route attribution while deduplicating original versions and tracing repeated experiments to their origin. Separate discovery from acquisition: reuse pinned copies, avoid redundant downloads and surface byte conflicts. Do not wait for all sixteen children to read the first decisive original.

After initial results, compare the plan with **actual attempts**. Prioritize failed required routes, families seen through only one channel, contradictory evidence and terminology that could alter the outcome. For example, give a newly discovered historical name to a *different* Scout on another index. Retain the initial plan and label additions by round. Deep and Novelty require a second-pass decision: perform the applicable follow-ups or record why none can proceed. Ordinary follows up only when useful.

Stop at the budget or when required routes are accounted for and a supplemental pass no longer changes the answer, taxonomy, problem rank or closest prior art. Accounted for is not the same as successfully searched. Report material gaps; keep Deep provisional or narrow the Novelty verdict as applicable. Late evidence cannot silently change frozen review inputs.

## How to judge the change

Report executed required cells / planned required cells, unresolved cells and decisive families reached by multiple searchers and channels. Count a valid zero-result search as executed, not as positive evidence. Report new cells separately from the initial denominator. Track distinct verified relevant works, counterexamples, first qualifying versions, search calls, duplicate downloads, time to first verified evidence, wall time and model cost. Compare under a matched budget. Only a benchmark with known targets supports a measured recall claim; neither Scout count nor a full matrix does.
