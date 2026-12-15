# Cross-search and overnight Prefill for four research workflows

**Design decision · 2026-12-15 · `critical-path` · supervised implementation available; live overnight acceptance pending.** See the [implementation and acceptance plan](research-skills-cross-search-implementation.md). This extends [Gate C](research-skills-critical-path.md#gate-c--measure-before-adding-orchestration-p6-e4-e6), not the library's responsibility for running agents.

## Decision

Use additional Scouts to search for **different ways to find the same important evidence**, not simply to split a reading list. Cross keyword families with search channels, let Scouts develop their own queries, and use observed gaps to direct a second pass. The agent producing a research answer remains accountable for original-source checks and judgement. Split discovery and acquisition out of Deep as an optional, independently runnable `research-prefill` skill. Move that work and background indexing to idle hours, **not** the interpretation of evidence. Deep still works from a cold library.

| Active skill | Current default | New default maximum simultaneous search Scouts | Scope of work |
|---|---:|---:|---|
| `ordinary-research-survey` | 5 | **5** | Direct for a narrow lookup; usually 2–3 complementary assignments for a broader question. No mandatory ledger. |
| `research-prefill` | Not installed | **16** | Share slots across the domain, sources and rounds. Screen abstracts, prepare originals and report readiness. No reviewer. |
| `deep-research` | 5 | **16** | Share slots across all RQs and lenses; preserve Build, Refresh and Patch boundaries. |
| `novelty-check` | 5 | **16** | Share slots across the proposal, not 16 per claim, revision, route or source. |

These are ceilings on **live search children**, not required fan-out, lifetime totals, provider request rates or permission to delegate. Preserve independent main and reviewer quotas. Finish or cancel and account for the main search children before independent review; do not combine two pools into a 32-Scout wave. A reviewer is not a search Scout. Reviewer Scouts additionally require `review.allow_scout` and actual host permission. Scouts never delegate. A smaller host, owner, cost or provider limit wins. An unavailable pool means direct work or an explicit gap, not a failed research run by itself.

At the baseline, the shared guide allows direct search and the policy returns a single limit. The Ordinary pilot split paper and implementation work, but the Muon Gate B run used zero Scouts. Neither demonstrates systematic cross-search. For a broad task, **prefer parallel dispatch when authorized, supported and useful**. Explain a direct-only Deep, Novelty or Prefill run. The library returns policy and preserves evidence; it does not spawn processes, grant tools, operate a queue or certify coverage.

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

**Prefill.** Prioritize broad discovery and recall. Cross terminology and sources, expand new names and citation links from public metadata, and screen for topical relevance only. Do not ask Scouts to skim papers, extract evidence or judge methods. [Overnight Prefill](#overnight-prefill) defines the stopping and handoff rules.

**Deep.** Keep mainstream, negative results, adjacent formulations, evaluation and engineering visible for every RQ. A keyword family is not a replacement for a lens. Build establishes definitions, lineage and strong baselines, then follows citations, missing terminology and result reversals. Refresh executes the existing replay/retry plan unchanged and adds separate back-searches for new terms. Patch expands only the named gap at the original cutoff. Preserve the RQ × lens report and distinguish independent original experiments from multiple routes to one paper.

**Novelty.** Try to refute each current claim. Cover `window` (recent two years through cutoff), `unbounded` (mechanism, no start year), `rephrase` and `citation` (both directions); add recent six-month preprint checks for fast fields. Cross direct wording with mechanisms and alternate terminology. Search public components separately if their combination is private. Never transmit a private proposal, distinctive combination, project identifier or internal hypothesis to a provider or Scout without specific authorization. Withhold unsafe searches and report the resulting gap. The main agent checks the earliest qualifying version against every necessary condition. A missing decisive condition still means insufficient evidence.

## Adaptive second pass and stopping

Accept completed work as it arrives. Preserve route attribution while deduplicating original versions and tracing repeated experiments to their origin. Separate discovery from acquisition: reuse pinned copies, avoid redundant downloads and surface byte conflicts. In workflows that verify evidence, start reading the first decisive original before the slowest Scout returns.

After initial results, compare the plan with **actual attempts**. For Prefill, follow the discovery rules below rather than looking for contradictions in full texts. Prioritize failed required routes, families seen through only one channel, contradictory evidence and terminology that could alter the outcome. For example, give a newly discovered historical name to a *different* Scout on another index. Retain the initial plan and label additions by round. Deep and Novelty require a second-pass decision: perform the applicable follow-ups or record why none can proceed. Ordinary follows up only when useful.

For research answers, stop at the budget or when required routes are accounted for and a supplemental pass no longer changes the answer, taxonomy, problem rank or closest prior art. Accounted for is not the same as successfully searched. Report material gaps; keep Deep provisional or narrow the Novelty verdict as applicable. Late evidence cannot silently change frozen review inputs.

## Overnight Prefill

### What the user gets in the morning

The user supplies a public topic, inclusions/exclusions, cutoff, authorized channels, budget and stop time. A host may start the run manually at night or through a separately authorized timer. Prefill does not have to know tomorrow's RQs. For example, an optimizer run can collect method names, matrix algorithms, historical baselines and implementation references before Deep chooses a training setting. No confirmed dossier is required.

```text
Night:   scope → cross-search → deduplicate → title/abstract screen → select downloads
                                    │                                  │
                                    └─ candidate list + provenance     └─ intake → native text / index
Morning: freeze Deep scope → inspect matching runs and current holdings → fill gaps → read originals
                         → compare evidence → draft domain knowledge → review
```

The output is a reusable **candidate list and operations report**, not a literature summary. Record actual routes, work/version identities, screening basis, receipt references, archive and search readiness, unresolved failures, cost and resume point. Do not generate structured full-text notes, interpretations, comparisons, problem cards, novelty assessments, review records or confirmed knowledge. Automated parsing and indexing are allowed; neither implies a human or model read the paper.

### Modes

| Mode | Starting point | Work and boundary |
|---|---|---|
| Bootstrap | New scope, with local holdings as seeds | Search the initial families broadly, then add promising synonyms, adjacent methods and citation routes. |
| Refresh | Named earlier Prefill, compatible scope and later cutoff | Replay successful routes over the new interval with boundary overlap, retry unfinished routes over their missed windows, check new versions and back-search new names. Preserve earlier gaps. This is not Deep's dossier Refresh. |
| Expand | Named earlier Prefill plus a specific gap | Search only the requested extension. Preserve parent scope and cutoff history; never report the entire domain as refreshed. |

Resume continues the same interrupted run and budget. Refresh and Expand create linked new runs. Stop when the budget is exhausted, on request, or when required routes are accounted for and another pass yields no material new candidates, aliases or gaps. A partial run is useful and must be labeled partial. No minimum number of downloads or requirement to keep all slots busy.

### Screening contract

Use the actual title and abstract, not model memory, snippets presented as abstracts or full-text inspection. Preserve verbatim source metadata and attach a short English relevance reason tied to the topic, not a paper summary. An absent or ambiguous abstract is **not** negative evidence. Use only bibliographic, access, identifier, file-integrity and version checks needed for safe acquisition. Follow references via available citation metadata, not by reading the paper.

| Tier | Screening rule | Default disposition |
|---|---|---|
| `core` | Direct target method, setting or phenomenon | First priority for an authorized original and background indexing. |
| `related` | Adjacent mechanism, baseline, engineering work or potential counterexample | Acquire after core within the remaining budget. |
| `uncertain` | Missing abstract, ambiguous match or conflicting classifications | Retain metadata and any abstract; defer download unless explicitly budgeted. Keep non-paper leads without abstracts here. |
| `excluded` | Clear scope mismatch | Keep a run-local identifier and reason only. Do not hide it from later re-screening. |

An inaccessible core paper remains core with an acquisition gap. Relevance never implies correctness, quality or independence. Preserve multiple discovery routes, distinguish editions, and flag conflicting bytes. A title match alone cannot merge two works. Reuse archived versions before fetching. Storing metadata, archiving bytes, indexing, reading, checking evidence and synthesizing are separate facts.

### Resource boundary

Bound time, search attempts, candidates, new files, transfer bytes, model spend and retries. Limit per-provider traffic and active downloads separately from the 16 search slots. Native extraction, parsing and embedding use existing worker limits. Pause acquisition on high backlog or low disk, and yield to foreground research. Do not increase worker concurrency just because more Scouts are available. Do not bypass access restrictions. A deadline stops new work; durable intake already accepted may finish later. A report must distinguish that backlog from failed or never submitted items. Unattended operation requires host-enforced limits and restart support, not a promise in a prompt.

### Morning handoff and trust boundary

Prefer a named run. Otherwise find compatible runs only in an authorized location, show the scope, dates, parent chain and missing channels, and pin the chosen snapshot. Reconcile actual library state at use time. An overnight report can be stale even if its candidate list is unchanged. Reuse an incomplete run without waiting for every index; search available native text and recover missing items on demand. If no matching run exists, use the normal workflow.

| Consumer | What transfers | What must still happen |
|---|---|---|
| Ordinary | Likely originals and local search leads | Read decisive passages before answering. |
| Deep | Candidate versions, terminology and actual route history | Freeze RQs, map applicable routes to lenses, supplement gaps, check cutoff and versions, and verify originals. Keep reused attempts separate from new Deep receipts. Retain Deep's own Refresh lineage. |
| Novelty | Public leads and already archived originals | Run fresh, independent searches for the exact claim revision and cutoff. No Prefill receipt counts toward claim coverage. |

The handoff may save repeated discovery and acquisition, never the obligation to verify evidence. A candidate missing from Prefill is not evidence of absence. No automatic dossier change, implicit approval or private proposal data in a public search.

## How to judge the change

Report executed required cells / planned required cells, unresolved cells and decisive families reached by multiple searchers and channels. Count a valid zero-result search as executed, not as positive evidence. Report new cells separately from the initial denominator. Track distinct verified relevant works, counterexamples, first qualifying versions, search calls, duplicate downloads, time to first verified evidence, wall time and model cost. Compare under a matched budget. Only a benchmark with known targets supports a measured recall claim; neither Scout count nor a full matrix does.

For Prefill, measure screening and retrieval separately from subsequent evidence verification. Compare **morning wait** and **total work including the night** for matched cold and prefilled Deep runs. Count reused versions, relevant known targets retained or wrongly excluded, readiness at handoff and additional searches needed. Do not subtract raw indexing times from Deep latency: indexing already overlaps other work.
