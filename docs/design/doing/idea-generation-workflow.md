# Research ideation on ANRL: from problems and observations to a portfolio of first tests

**Status: design proposal of 2027-01-01, not implemented.** This document authorizes nothing: no change to a running library, no review spending, no campaign and no experiment. [Illustrated walkthrough in Chinese](idea-generation-workflow.html).

If adopted, it replaces the unimplemented ideation stages (4–8) of [`cross-domain-ideation-skill-design.md`](../old/cross-domain-ideation-skill-design.md). Cross-domain transfer becomes one generation route here, not a skill of its own. The four existing skills and acquisition protocol 5 stay as they are; the library gains records for idea cards (§5.2).

**Continued in [`research-loop-workflow.md`](research-loop-workflow.md)** (proposal of 2027-01-01): how a round joins planning, launch and closeout. If that proposal is adopted it replaces §3.6, §3.8, §3.9 and the selection rule in §3.11 below.

**Revised on 2027-01-01 after the owner's review.** Two decisions of the owner are built in. Idea cards and the evidence for and against them are kept in the research library, so that a later run in any project meets what was already rejected. And confidentiality is set aside for now in favour of the most convenient arrangement: these records are shared with all users of the library, as notes are.

This repository is public. The design draws on a private research project of the owner; that project's name, methods, results and idea contents are deliberately left out. Only its working practice is described.

Terms used throughout:

- **Card**: one candidate research question with its first test.
- **Ledger**: the library's lasting record of all cards, including rejected ones, with the evidence for and against each.
- **Lane**: a source of starting points (literature problems, project observations, owner seeds).
- **Route**: an angle of attack used while generating (for example transfer of a mechanism, or dropping an assumption).
- **Dossier pair**: ANRL's stored survey plus linked problem inventory for one domain.
- **Owner**: the researcher who decides what is pursued.

## 1. Decision

**Spend on what discriminates, not on what generates.** The product is a small set of candidate questions. Each comes with its cheapest decisive test, its nearest known work and its cost, and is shown to the owner together with everything that was rejected and why. The workflow produces no novelty verdict by model opinion, no quality score and no experiment.

```text
Inputs    literature problems (Pxx)   project observations (Oxx)   owner seeds      ledger
              └────────────┬────────────────────┬──────────────────────┘             │ adopt or reject
Diverge       independent generators, one narrow cell (target × route) each  ◀───────┘
              → draft cards → merge by problem and prediction; nothing is screened out here
Screen        cheapest decisive check first:
              ledger → sharpen → reduce → blind derivation → premise → ceiling → nearest work → critique
              every card leaves with a typed state and a condition for reopening it
Portfolio     all cards visible; first tests ordered measurement → mechanism → method; the owner selects
Formal check  novelty-check Standard or Rigorous on selected claims only; the result rewrites the card
Handoff       idea brief: premise test → direction test → net-benefit test, fixed readouts, stop conditions
Feedback      executed results return as observations and as outcomes in the ledger
```

The arrows are dependencies, not a fixed sequence. A one-idea triage uses only the card and the screen. A lead noticed during other work is one ledger entry and nothing else.

### What changes and why

| Observation | Decision | What one would observe |
|---|---|---|
| In the M3 pilot generation took 6.6 of 427 minutes and $0.44 of $49.56 (§2.1). An over-generating agent produced 200 non-duplicates from 4,000 seed ideas per topic [arxiv:2409.04109v1, p. 13]. | Do not scale generation. Bound it by a coverage table of targets × routes, one card per cell. | A run reports cells covered and merges made, never "N ideas". |
| The pilot's search-based screen took 146 minutes and eliminated no card. The 9-minute reasoning step after it eliminated nine (§2.1). | Cheapest decisive check first. Public nearest-work search runs only for cards that survive derivation checks. | Public search calls scale with survivors, not with the pool. |
| The pilot's 1–10 scoring eliminated nothing; 14 of 30 scores stayed at the start value (§2.1). Scores given before execution predicted scores after execution weakly [arxiv:2506.20803v1, p. 7]. | No numeric score. Each card carries an evidence-state row and a typed verdict. | The portfolio shows what is measured, reported, derived, argued or unknown. |
| All eight claims of the two selected pilot hypotheses met known work at the formal check, after selection (§2.1). LLM novelty judges flip on prompt wording [arxiv:2610.02022v3, pp. 6–8]. Experts found 24% of 50 LLM-generated research documents paraphrased or significantly borrowed from existing work [arxiv:2502.16487v3, pp. 1–2]. | Novelty is a structured comparison against named, opened works. Nearest-work leads are gathered before selection; the formal comparison follows it and rewrites the card. | Fewer claims change after selection; no card says "novel" without a searched scope. |
| Idea diversity in multi-agent systems collapses through interaction structure [arxiv:2604.18005v2, pp. 1–2, 7–8]. | Generators work independently, on different inputs, without seeing each other. Critique comes afterwards. No consensus rounds, no tournament of model judgments. | Draft cards carry their cell and generator; merges are recorded. |
| In the owner's research project the registered leads came from the project's own results and the owner's analogies (§2.2). None of the reference systems reads project data (§2.3). | Project observations are a lane of equal standing with literature problems. | Cards cite an evidence pointer in the project, with what had already been seen. |
| The pilot's refresh repeated three stages because an intermediate survey had not been saved (§2.1). No reference system keeps a complete memory of rejected ideas (§2.3). | Every stage saves its output before the next starts. The ledger keeps every card with a typed reason and a reopening condition. | A rerun reuses earlier stages; a repeated idea is met by its earlier record. |
| Of the pilot's 16 cards only the two selected hypotheses were stored in the library, as novelty proposals; the nine rejected cards and their reasons stayed in run files (§2.1). A ledger inside one project is invisible from another project, and a new direction has no project repository yet. | The ledger lives in the library, as an extension of its novelty records: every card from capture on, its state, and the evidence for and against it (§4, §5.2). | A later run in any project, by any user of the library, finds the earlier card by its target or its terms. |
| In the research project, short tests reversed sign at the endpoint, and the usual screening rule had a false-positive rate above 10% in a scenario computation (§2.2). | A first test states its noise floor, horizon and what each outcome would mean before it may reject or promote a card. | "Inconclusive" and "not resolvable within budget" are recorded states, not negatives. |
| A pipeline where the model ranks, selects the top few and shows only those hides the choice from the researcher (§2.3). The pilot's autonomy setting skipped the owner checkpoint (§2.1). | The owner selects. All cards stay visible. Autonomy never skips saving or hides rejected cards. | The portfolio lists every card; the model's recommendation is labelled as such. |

## 2. Evidence

Four kinds of evidence were examined: one measured run of an earlier ideation design, the working practice of a real research project, five reference projects, and published evaluations. §2.5 lists what speaks against the choices above. §9 gives the exact versions and pages opened.

### 2.1 The M3 pilot: where time and money went

The pilot `R261210` ran the earlier eight-step design on a cross-domain topic, through step 6, in a test library [`reports/M3.md`](../../../reports/M3.md). Main session Claude Sonnet 5.5 at `xhigh`, sub-agents Haiku at `xhigh`, autonomy on. The step columns are from the report; the last column is from the run's own records, which are not in this repository.

| Step | Minutes | USD | What the step decided |
|---|---:|---:|---|
| 2–3 domain preparation (problem inventory and survey) | 106.7 | 25.96 | the inputs of generation |
| 4 generation on five routes | 6.6 | 0.44 | 16 cards |
| 5a search-based fatal-flaw screen | 146.2 | 6.39 | 15 cards searched, none eliminated |
| 5b six reasoning checks | 8.8 | 0.44 | 9 of 15 eliminated |
| 5c five-dimension scoring | 1.5 | 0.22 | none eliminated |
| 5d cross-family critique | 12.1 | 1.80 | 36 objections; all six surviving cards changed |
| 5e selection | 2.5 | 0.86 | 2 hypotheses |
| 6 formal novelty check | 138.4 | 11.64 | 8 claims: 5 partial overlap, 3 prior art |
| Total as reported | 427 | 49.56 | |

The step rows with the 0.1-minute brief sum to 422.9 minutes and $47.79; the report's totals are 427 minutes and $49.56.

1. **Generation was the cheapest step**: 1.5% of the time and 0.9% of the reported cost.
2. **Two search-heavy steps took two thirds of the time** (284.6 minutes) and 36% of the cost. The time share is not stable: most of it was waiting on outside sources, which was fixed afterwards, and the same screen took 30.7 minutes in the later refresh run.
3. **Domain preparation was 52% of the cost**, and the refresh repeated the survey and the stages after it, because the survey had been saved only at a checkpoint that autonomy skipped.
4. **The search-based screen eliminated nothing. The reasoning step eliminated nine cards.** Five fell primarily on derivations against the two domain documents: three because the property the borrowed mechanism depends on has no counterpart in the target, one because its best case could not reach the smallest effect that matters, one because the change is an algebraic no-op under the target's definition. Four reduced to known methods that the search step had surfaced from abstracts. So running the derivation checks first would have spared five of the fifteen per-card searches, not all of them (my arithmetic). Every eliminated card was given a condition for reopening it. The search sub-agents read no full text, and one provider failed on every task.
5. **Scoring did not discriminate.** Thirty scores lay between 3 and 6; fourteen equalled the start value of 5. The run itself marks every score above or below 5 as mechanism inference without data, and most scores of 5 as "no basis". No card was eliminated by score.
6. **Cross-family critique changed every surviving card.** Of 36 objections (27 marked major) 32 were accepted, 4 stayed open and became premise gates, none was rejected. The changes were corrected derivations, added sham controls, changed premise measurements and narrowed claims. The reviewer also proposed three new candidates; they were folded into baselines and controls without being screened, which the run records as a check not done.
7. **The formal novelty check changed the selected hypotheses after selection.** All eight claims met known work. The check also surfaced stronger baselines and new risks that the earlier control list did not contain, and a narrower contribution sentence.
8. **Neither selected hypothesis had direct evidence for its premise.** The run's selection record calls this its largest limitation and makes the premise measurement the first test.
9. **Only the selected hypotheses reached the library.** `R261210-H01` and `R261210-H02` were stored as novelty proposals with four claims each [`reports/M3.md`]. The other cards, among them the nine rejected ones with their reasons and reopening conditions, exist only in the run's files, where a later run in another project would not look.

This is one run, on one topic, with one model pairing and a slow-provider day. It shows where effort went and which steps changed decisions. It does not show whether the two selected hypotheses are good: none was executed.

### 2.2 Working practice in a real research project

The owner's private research project keeps a registry of research opportunities: 54 entries from 21 source routes at the snapshot read, one question per file, written by the route that found the lead. I read its rules and template, the index, the first status-bearing line of every entry, three entries in full, parts of its summary documents and the first half of one assessment of next directions. What follows is practice, not results.

1. **Leads come from the project's own work.** The entries sampled start from closing a route, a cross-route review, a review of plans, a re-analysis of stored measurements, or an analogy or idea proposed by the owner. I found none that started from a gap stated in a paper, though I did not read all 54 in full. Literature entered afterwards, as a check.
2. **Two-way routing at the moment of discovery.** A lead that answers the current question is tested at once within existing authorization and noted in the route log. A lead that stands apart from the current hypothesis is filed and gets no new compute. Registration is not approval.
3. **A new lead is not a new result.** Entries record negative cases, failure conditions, quantities not observed and explanations that cannot yet be excluded. They state what had already been seen when the question was posed (post hoc or prospective) and give traceable evidence pointers. Two observation windows of the same seed and trajectory are recorded as one observation, not two replications.
4. **The first test is often free of training.** Typical entries propose a read-only comparison on stored artifacts, with a stop threshold written beforehand that includes the value expected by chance. Existing data is checked before anything is run: one proposed pass criterion was tested on existing seeds first and failed in two of six.
5. **Attribution is built into the test.** Entries name matched-cost, mismatched, random and "read but do not write back" controls, and state which comparison would defeat the specific claim.
6. **The ceiling is stated in advance**: what the idea cannot exceed, and on which measure its value would then lie.
7. **Short tests do not rank.** In recorded comparisons the sign at an intermediate step was opposite to the sign at the endpoint, in both directions, and in one case a much simpler control reproduced most of the effect of the proposed change. The project uses short runs to check the implementation and whether the intervention happens at all.
8. **Statistical resolution is computed.** The project's own scenario computation found that its usual screening rule, three paired differences of the same sign, would call a null effect "better" in about 12% of cases at one assumed noise level, and that detecting the effect size it considered with 80% power needs about 14 pairs, against the three the rule uses. This is a scenario, not a measured error rate.
9. **A literature check can turn an idea into a tuning result.** In one case the original method's paper and code already exposed the two parameters in question. The recorded consequence was to pass the tuned baseline first.
10. **Merging and ranking are explicit.** At closeout the main session merges leads by problem and by distinguishable prediction, keeps differing sources and counterexamples, and ranks by value to the research goal, strength of evidence, smallest validation cost and dependencies. It writes down why each lead is prioritized, deferred, merged or dropped. Go and no-go are the owner's, and are recorded.
11. **Questions are also recorded in MREA**, the owner's public research-record tool, as `question` notes with ids that the registry entries cite.
12. **Status is prose.** The entries share no common status field: a search for a status label near the top of each file finds one in 16 of 54. Asking "what is waiting, and for what?" means reading the entries.

### 2.3 Reference projects

Versions are the local checkouts read. "Delegated" marks a reading done by a sub-agent whose load-bearing quotations I then checked in the primary files.

| Project and version | What it does for ideation | Taken into this design | Not taken, and why |
|---|---|---|---|
| **IdeaScientist** `82a98a0` (CC BY-NC 4.0); read directly, paper [arxiv:2610.04074v2, pp. 8–9] | Orchestrator that neither searches nor reads; gap finder, innovator, adversarial reviewer and report writer in fresh contexts; each file owned by one role. Rules: cite only what was read in this run; no gap from one paper unless at least two read papers share it; no novelty from mere absence; "NO FIXED COUNTS"; after 2–3 revise cycles stop rescuing. A two-call judge derives mechanisms without seeing the proposal, then grades the proposal against them. | Narrow briefs and file ownership; cite-only-what-you-opened; no gap from absence; no fixed counts; a bound on revise cycles; the proposal-blind derivation as a flag. | Depth-first search for one idea, and "methodological contribution only". The research project's best next steps were often measurements and diagnostics, which that rule rejects. |
| **ARIS** `676f77f` (MIT); delegated | Chain of literature survey, idea creation, novelty check, review, refinement. Generation by five lenses with a coverage receipt, then two GPT models; triage ranks without eliminating; "No named paper, no ABANDON"; objections become named risks, never added modules; automatic single-seed pilots re-rank ideas; a wiki stores failed ideas. | Lenses with coverage; annotate instead of eliminate; a duplicate needs a named work; an objection is answered or recorded as a named risk; a loop "can DRIVE; it cannot ACQUIT"; meaning of positive, negative and null outcomes written beforehand. | Triage runs on the thread that generated part of the pool. The acceptance gate checks a reviewer name and a verdict id supplied by the executor; it cannot tell whether a review took place. Ideas eliminated at ideation never reach the failed-idea list (stored as archived and pending; the list reads only negative and mixed). Fixed counts and time windows. Single-seed pilots with no noise floor re-rank ideas. Autonomy is the default. |
| **Supervisor-Skills** `364d962` (CC BY-NC-SA 4.0); delegated | An evaluator only; generation is out of scope. Fatal-flaw audit before any scoring, at most two flaws named; duplication requires failing to find even one differing axis among object, mechanism, granularity and setting; "not found" is reported as not found under these keywords; five 1–10 dimensions; a paradigm probe that is not a gate. | Flaw audit before anything else; the four difference axes; refuted is different from untested; the question "what result would prove the main claim?"; two failure modes written beforehand. | The 1–10 dimensions (the pilot used them; §2.1 item 5). It prescribes no record of rejected ideas. |
| **academic-research-skills** `90e4ea0`; delegated | Declines to generate hypotheses in its Socratic mode. Design notes on hidden ranking (model ranks, selects, shows survivors) and on an inquiry branch ledger with provenance, status and reopening conditions; "Pushback is not evidence"; novelty claims are bounded by the search actually made. | All candidates visible; provenance of each card (owner or model); reopening conditions; novelty limited to the searched scope; acceptance of an objection needs evidence as much as rejection does. | Its ledger is an opt-in design without run evidence, and the project states that its prompt-level effects are unmeasured. |
| **Research-Starter-Kit** `36ba390` | An index of external pages. | Nothing. | No ideation procedure in the repository. |

Three things appear in none of them: a procedure that derives ideas from a project's own measurements, a cheapest-first ladder of checks with stop conditions, and measured evidence that an ideation mechanism improves idea quality. The last gap applies to this design too (§2.5).

### 2.4 Published evaluations and systems

| Source | What the opened pages report | Consequence here |
|---|---|---|
| Si, Yang, Hashimoto [arxiv:2409.04109v1, pp. 1, 13–14] | Experts judged LLM ideas more novel than human ideas (p < 0.05) and slightly weaker on feasibility. Of 4,000 seed ideas per topic only 200 were non-duplicates (cosine similarity above 0.8 counted as duplicate). Human reviewers agreed at 56.1% (NeurIPS 2021: 66.0%); the best LLM ranker reached 53.3%. | Do not buy diversity with volume. Do not rank by a model judge. |
| Si, Hashimoto, Yang [arxiv:2506.20803v1, pp. 1, 7–8] | 43 experts executed ideas for over 100 hours each. Before execution LLM ideas scored higher on all four shared metrics; after execution the differences were not significant and the order had flipped. The drop for LLM ideas was 1.0 to 2.0 points on a 10-point scale; human ideas changed by between +0.08 and −0.63. The two gaps differ significantly on all four (FDR p ≤ 0.025). Changes during execution were all to experiment details: datasets, metrics, baselines, ablations. Correlation between ideation and execution scores was weak. | Pull execution-stage scrutiny into the card: strongest baseline, controls, resource cost. Prefer a check on existing data to an opinion. |
| Sternlicht et al. [arxiv:2610.02022v3, pp. 1, 6–8] | Six LLM novelty judges. Deleting one sentence from the prompt changed one judge's verdict on 55.8% of the same pairs. Retrieval helped some judges by at most 16 points and misled in both directions: a combination was dismissed once papers on each component were shown, and a low-novelty idea was called novel "relative to the provided related work". | A novelty judgment must name works and conditions, and a combination is its own claim. |
| Gupta, Pruthi [arxiv:2502.16487v3, pp. 1–2] | Thirteen experts told to presume plagiarism examined 50 LLM-generated research documents: 24% were paraphrased, with a one-to-one mapping of the method, or significantly borrowed from existing work, as cross-verified with the source authors. Automated detectors were inadequate. | Search with the stance "assume it exists; find it". |
| Chen et al. [arxiv:2604.18005v2, pp. 1–2, 7–8] | Over 10,000 proposals on 20 topics. Diversity collapse arises mainly from interaction structure. Authority-driven dynamics suppress diversity; a blind-writing phase gives the highest initial diversity. The authors do not claim transfer to other tasks. | Blind independent generation first, interaction later. |
| "How Do Agents Fail on AutoResearch" [arxiv:2608.14905v2, pp. 10, 23] | 12,712 failure hits in 800 analyses. Ideation-stage types include frame-lock, unfalsifiable hypothesis, redundant discovery and feasibility misjudgement. Awareness of an error that is not then corrected appears in 660 of the 800 analyses. | One guard per named failure (§3.5). Checks by a different context than the author. |
| Bao et al. [arxiv:2606.08251v5, p. 1] | 6,749 scientists, 25,139 rating sets. Models proposed substantive null hypotheses far less often than humans. LLM judges' ratings clustered in the upper-moderate range and favoured LLM-generated hypotheses for novelty. | A route for null and "do less" ideas. "No card worth testing" is a valid result. |
| Bansal et al. [arxiv:2610.22599v1, p. 1]; Wen et al. [arxiv:2506.00794v1, p. 1] | Predicting outcomes of 288 LLM-proposed ideas: best model R² = 0.49, all models underestimating the size of changes. A fine-tuned predictor with retrieval reached 64.4% on pairwise outcome prediction in NLP against 48.9% for human experts. | Record a forecast before testing, for calibration. Use it to order cheap tests, never as a gate. |
| Si, Yang et al. [arxiv:2601.14525v1, pp. 1, 6] | Search guided by executed results found better training recipes within ten search epochs; ideas saturated early; training a generator on execution reward collapsed to simple ideas. | Where a test costs minutes, run it instead of debating it. Evolution needs an executed signal. |
| Gottweis et al. [arxiv:2502.18864v2, pp. 3, 29–31, 45] | Generate, debate, evolve with an Elo tournament, proximity de-duplication and a meta-review, with a scientist steering. The paper supports its Elo score by concordance with accuracy on a multiple-choice benchmark and by wet-lab validation. | Keep: explicit goal configuration, de-duplication, steering, lessons from critique. Not the tournament (§5.3). |
| Wang [arxiv:2606.21024v1, pp. 1–3] | Typed failure records written by a separate curator, which the next agent must adopt or reject with a reason, raised a pass rate from 31.6 to 47.4 in a pilot-scale study (one author, workshop paper). | The ledger's adopt-or-reject step. |
| Abstracts only: Scideator [arxiv:2409.14634v7, p. 1]; MOOSE-Chem [arxiv:2410.07076v6, p. 1]; IDEAgent [arxiv:2607.22375v2, p. 1]; AutoDiscovery [arxiv:2507.00310v3, p. 1]; Think-Probe-Respond [arxiv:2608.25660v1, p. 1]; Zhang [arxiv:2607.14118v1, p. 1]; Luo et al. [arxiv:2509.08713v2, p. 1]; Ding et al. [arxiv:2608.05179v1, p. 1] | Facet recombination with a human choosing; hypotheses as background plus inspirations; the largest mutually diverse set above a quality bar as the objective; surprise as the shift from prior to posterior belief; a bias of LLM judges towards "medium novel"; refinement of a selected subset; post hoc selection bias visible in logs rather than papers; 38% of the systems coded report any novelty check. | Consistent with the choices above. Not relied on for any number. |

### 2.5 Evidence against these choices, and limits

- **Model judges are not useless.** In IdeaScientist's human study two annotators agreed at r = 0.56 and the best LLM judges correlated with their average at r = 0.51–0.59 [arxiv:2610.04074v2, pp. 8–9]. A fine-tuned predictor beat experts on pairwise outcome prediction [arxiv:2506.00794v1, p. 1]. So a model's view is kept as an ordering hint and as a source of objections. It is not kept as a gate, because the same literature shows instability and self-preference.
- **Tournaments can work where correctness is checkable.** The Co-Scientist paper reports concordance between its Elo score and benchmark accuracy [arxiv:2502.18864v2, p. 45]. That is a multiple-choice benchmark, not open-ended idea quality. The inference that it does not carry over is mine.
- **Retrieval-grounded pipelines do raise judged novelty.** IdeaScientist reports gains of up to 7.7% and 13.0% in novelty scores for two base models, and cross-domain retrieval raising in-domain novelty from 36.3% to 67.0% while mechanism non-obviousness moved only from 33.5% to 35.7% [arxiv:2610.04074v2, pp. 8–9]. The second pair of numbers is why the target-side reduction check exists: a transferred mechanism can look new in the target field and still be the obvious answer.
- **"Let pilots kill, not vibes"** is ARIS's rule, and a wrongly rejected idea is never seen again. This design agrees on the second half and answers it with the ledger. It departs on the first: §2.2 items 7 and 8 show what an uncontrolled single-seed pilot would have concluded in the research project.
- **No rule here has a measured effect on idea quality.** The pilot measured cost and which steps changed decisions. The research project's practice is one team's. The papers measure other systems on other tasks. §6 says what will be measured.
- **Several widely cited systems were not opened** and are treated as leads only: SciMON, ResearchAgent, Chain of Ideas, Nova, VirSci, HypoGeniC, the AI Scientist papers, ResearchBench. No statement above rests on them.

## 3. Workflow

### 3.1 Choose by the decision wanted

| Mode | When | What runs | Result |
|---|---|---|---|
| **Capture** | A lead appears during other work. | One ledger entry: claim, origin, evidence pointer, what had been seen, a first-test idea. No search, no delegation. | A card in state `candidate`. |
| **Triage** | The owner has one idea or a few. | The screen of §3.5 on those cards. Critique only if asked. | Sharpened cards with typed states. |
| **Round** | A route closes, or the owner asks what to do next. | Intake from project observations and the ledger, plus any dossier pair that already exists. Generation on a small board, screen, portfolio. | A portfolio. No new domain preparation. |
| **Campaign** | A new direction or a cross-domain question. | Dossier pairs built or refreshed through `deep-research`, both lanes, the full flow to the formal check and handoff. | A portfolio, formal novelty records, idea briefs. |

A lead that answers the question currently being worked on is not a Capture case: it is tested within existing authorization and noted in the route's own log. The skill is for what stands apart.

Costs are known for one Campaign-like run only (§2.1). The other modes are unmeasured.

### 3.2 Brief

Fix before any generation, in `brief.md`:

- the decision the work should change, and the target setting;
- the strongest tuned baseline and how it was tuned;
- the primary measure and the smallest effect that matters;
- the budget for a first test in the project's own units, and the noise floor if known;
- cutoff date;
- mode, stop point and autonomy (§3.11);
- pins: the dossier pair (label, revisions, digests) if one is used, the date of the ledger query, the project evidence commit.

`get_research_policy` supplies dispatch hints for generators and reviewers; the host decides how many sub-agents are admitted.

### 3.3 Intake board

`board.md` lists the starting points of this run, each with a stable pointer.

- **Lane L, literature problems (`Pxx`).** Cards of the problem inventory of a pinned, confirmed or working dossier pair, opened with `get_dossier`. They carry their own evidence, baseline, falsifier and support level. Without a pair the lane is empty: problem cards are not improvised from memory. A focused question goes through `ordinary-research-survey` and is cited by its sources.
- **Lane P, project observations (`Oxx`).** Read from the project's own summaries, closed-route reports, anomalies, negative results and open questions at the pinned commit. Each observation states what was measured, on how many independent units, with what resolution, what expectation it violates, whether it was seen post hoc, and where the evidence is. Observations sharing one trajectory are one observation.
- **Owner seeds.** Ideas and analogies given by the owner enter as cards with origin `owner` and pass the same screen.
- **Ledger.** Earlier cards relevant to the targets, found in the library with `search_ideas`: by target (the same `Pxx` or `Oxx`) and by the terms of the problem and the mechanism, across all projects and users. Before generating, the orchestrator writes for each relevant rejected or parked card whether its reason still holds, in one line. A card whose reopening condition is now met returns to the board.

An observation that matches a documented literature problem is marked on the board. It is the strongest kind of starting point: the problem is known to matter, and the project holds evidence that others do not.

### 3.4 Diverge

The orchestrator writes `coverage.md`: a table of chosen cells, each a target (`Pxx` or `Oxx`) combined with one route. Default routes:

| Route | Question asked of the target |
|---|---|
| **Transfer** | Who else has this difficulty, near or far, and what mechanism do they use? |
| **Assumption** | Which default assumption of the strongest baseline could be dropped or reversed? |
| **Measurement** | Which measurement would decide between two explanations, or show whether a premise holds? |
| **Contradiction** | Which conflicting findings, negative results or reopened ledger cards point at one question? |
| **Allocation** | At the same budget, would a different unit, regime or allocation change the outcome? |
| **Null** | Which accepted component might do nothing, and which simpler variant might match? |

A project may add a route of its own. Cells are chosen by support and importance of the target, with observation–problem matches and owner seeds first. There is no required number of cells and no quota of cards.

Each cell goes to one generator in a fresh context with a narrow packet: the target verbatim, the baseline, the pinned sources and their locators, the earlier cards on this target with their states and reasons, the card template. The rules of the packet:

- return one card, or none; a second only if it rests on a different mechanism;
- open every source cited, and cite the version and locator opened;
- do not read other generators' output;
- do not propose again what an earlier card on this target rejected, unless the card can say what has changed since;
- use the local library (`search_annotations`, `search_local`, `find_similar_papers`, then `read_paper`) and the pinned pair; report a thin library as a gap rather than searching publicly.

Public discovery for a cell is decided by the orchestrator and runs through `ordinary-research-survey` under its own rules, so that public queries have one owner.

After the generators return, one fresh agent reads all drafts once and may propose combinations or decompositions. A combination is a card and a claim of its own. Then the orchestrator merges drafts by problem and by distinguishable prediction, not by wording, keeps every origin, and saves each kept draft to the library under a stable id, in state `candidate`. From then on the library record is the only copy. Nothing is rejected during this stage.

### 3.5 Screen

Each check has a typed result. The default order is by cost; for a given card, run first whichever decisive check is cheapest.

| Check | Needs | May reject? | Result |
|---|---|---|---|
| **Ledger** | `search_ideas` in the library | only through an earlier rejection whose recorded scope covers this card | for each matching earlier card: adopted (the new card is merged into it, or dropped with a pointer to it) or overturned (with what has changed) |
| **Sharpen** | the card | no; may park as `untestable` | one-sentence claim, necessary conditions, the prediction that separates it from the strongest alternative, the stop condition |
| **Reduce** | the target's standard form and known invariances from the dossier; what the local library holds | yes: `known_form`, `mechanism_break` | the idea written in the target's terms; what remains different, on which axis (object, mechanism, granularity, setting) |
| **Blind derivation** | the target only, in a context that has not seen the card | no; sets a flag | `derivable` if the card's mechanism is among the natural answers; raises the priority of nearest-work search |
| **Premise** | project artifacts or reported measurements | yes: `premise_absent` | premise measured, reported, or unknown; if unknown, the premise measurement becomes the first test |
| **Ceiling and resolution** | baseline numbers, noise floor, budget | yes: `ceiling_too_low`; may park as `unresolvable` | best case against the strongest baseline; the effect the first test can resolve |
| **Nearest work** | `novelty-check` Quick: leads from local and public search | only `prior_art`, and only when a named, opened original meets every necessary condition of the core claim | nearest works with locators and the remaining difference; never a verdict |
| **Critique** | the library's review export of the surviving cards (claims, conditions and evidence, without states or verdicts) and the domain documents, sent to a reviewer of another model family | no | objections, each with a disposition |

How the checks answer the failures named in the literature (§2.4): several lanes and routes and owner seeds against frame-lock; Sharpen against unfalsifiable hypotheses; Reduce, Blind derivation and Nearest work against redundant discovery; Premise and Ceiling against feasibility misjudgement; a different context for checks and a disposition for every objection against uncorrected self-awareness; the Null route against never saying no.

Rules that apply to every check:

- **A rejection needs evidence of its own kind**: a named and opened work, a measurement, or a derivation shown on the card. Taste, crowdedness of the area and a missing search hit reject nothing. A search that found nothing is recorded as "no overlapping work retrieved under these queries and sources". The library refuses a rejection that has no evidence record of the required kind (§4.2).
- **An earlier rejection is met, not silently obeyed.** A new card that matches a rejected one is dropped with a pointer to it, unless the reopening condition is met or the recorded scope does not cover the new card; then the earlier card is reopened with one line on what changed. None of the pilot's nine rejections was tested by an experiment: five were derivations and four relied on abstracts (§2.1). A stored rejection can therefore be wrong, and a silent filter would repeat the error in every later run and for every user.
- **Weaker objections become named risks on the card.** An objection is answered, or recorded as a risk or as a gate of the first test. It is not absorbed by adding a component or a qualifier. If the claim shrinks, the earlier sentence stays in the log.
- **Accepting an objection needs checking too.** The pilot accepted 32 of 36 and rejected none. Before a card is changed, the objection is checked against the original or the derivation.
- **Reviewer-proposed candidates are new cards** with origin `reviewer` and state `candidate`. They are screened or left unscreened and labelled so.
- **At most two revise cycles** on the same objection; then the card is parked with the open point named.
- **Evidence state replaces scores.** For premise, mechanism, effect size, novelty and cost the card says `measured` (project evidence pointer), `reported` (opened source and locator), `derived` (derivation on the card), `argued`, or `unknown`. The row is not written by hand: the library reads it off the card's evidence records (§4.1).

### 3.6 Portfolio and the owner's selection

`portfolio.md` lists every card of the run, read from the library: claim in one sentence, kind, state, first-test cost, what each outcome would decide, evidence state, nearest work and remaining difference. Rejected and parked cards appear with reason and reopening condition. The default order is by card id.

After the table the orchestrator gives its recommendation, labelled as such, in terms of those columns:

1. measurements that decide several cards at once;
2. then by kind: measurement before mechanism before method, because a method claim rests on the other two;
3. then by cost of the first test;
4. a selected set should differ in the level of intervention and in the signal it relies on;
5. "nothing here is worth a test now" is a valid recommendation.

The owner selects. A card that passes but is not chosen is parked as `unselected`, which is not a negative.

### 3.7 Formal novelty check

For each selected card `novelty-check` Standard or Rigorous runs on its frozen claims. The card already is a proposal of the novelty store, so the check continues on the same record under the card's id; nothing is copied. The existing rules hold: a combination is its own mechanism claim; untested findings are marked as hypotheses; `no_equivalent_found` is limited to the searched scope.

What comes back rewrites the card:

- prior art on the core claim rejects the card as `prior_art`, or narrows it and returns it to the portfolio;
- partial overlap rewrites the contribution sentence and adds the baselines and risks found;
- a verified public correction of the domain knowledge becomes a separate lead for a `deep-research` Patch. "We found no precedent for our idea" is never written back as a domain gap.

### 3.8 Handoff

For each card still selected, `handoff/<id>.md` is an idea brief for planning:

- **Premise test**: is the assumed phenomenon there, and is the ceiling high enough? Preferably read-only on existing artifacts.
- **Direction test**: does the effect have the predicted sign at small scale, against matched-cost and mismatch controls?
- **Net-benefit test**: does it beat the tuned baseline at equal budget by the smallest effect that matters?

Each test has a readout and horizon fixed beforehand, the meaning of a positive, negative and null outcome, stop and narrow conditions, its cost, and the questions a reviewer is expected to ask. If the project uses MREA, the brief is linked from a `question` note that cites the observations it came from; planning continues with the `research-plan` skill. Ideation ends here. A question is not approval to start work.

### 3.9 Feedback

Executed results return in two places: as new observations for the next board, and as evidence records and a new state on the card in the library, with the scope actually tested. The outcome separates premise absent, mechanism refuted, implementation failed and underpowered. The card's forecast, written before any test, is compared with the outcome. Over time this is the only direct measure of whether the screen's judgments are worth anything.

### 3.10 Roles, isolation and review

- **Orchestrator (main agent)**: owns `brief.md`, `board.md`, `coverage.md`, `portfolio.md` and `overview.md`; merges; opens every passage that a surviving card relies on, itself. A sub-agent's summary is a lead, not a verification.
- **Generators**: fresh contexts, one cell each, write only their own draft.
- **Screeners**: may be the main agent, except Blind derivation, which needs a context that has not seen the card. A rejection written by the context that generated the card is labelled `self` and is cheap to reopen.
- **Critic**: another model family, chosen from the host's dispatch hints. The packet is the library's review export of each card plus the domain documents, without states or verdicts. The review is recorded with `record_research_review` against the digest of the packet, one disposition per objection; the library stores `completed` only for an attributable reviewer of another family. One cross-family opinion is the aim; repeated draws from one model are one opinion with error bars.
- All sub-agents together stay within the admitted Scout pool. With no admitted pool the main agent works through the cells itself, one at a time, and `overview.md` records the weaker independence.

### 3.11 Autonomy, stops and budget

- Parameters: `MODE`, `RUN_TAG`, `STOP_AFTER` (default: portfolio), `AUTONOMY` (default: off), and a soft token budget. There is no parameter for the number of ideas.
- Every stage saves its records and files before the next starts. Autonomy never skips saving. A skipped checkpoint is recorded in `overview.md`.
- Selection is the owner's. With autonomy the run may continue past the portfolio only by a selection rule the owner wrote into the brief, and the full portfolio is written first.
- At the soft budget the run starts no new exploration, finishes in-flight work and the synthesis, and reports the overrun. The host meters only bound acquisition tasks; generation, screening and critique are outside that meter and are accounted in `overview.md` as unmetered by the host.
- No stage launches an experiment.

## 4. Records

### 4.1 The card

One card is one proposal of the library's novelty store, with two kinds of record added to it. The library already stores four of the six rows below; the state record and the evidence records are new (§5.2).

| Part of the card | Stored as | In the library today |
|---|---|---|
| Id, title and body: why it might be true, the strongest alternative, the first test, the ceiling, named risks, the forecast | a proposal, `project / proposal_id`, every revision kept | yes (`save_claims`) |
| The claim and its necessary conditions C1…Cn | the claims of that proposal | yes (`save_claims`) |
| State, reason, scope, reopening condition, kind, origin, target | a state record, append-only: the newest is the card's state, the earlier ones are its log | new |
| Evidence for and against | evidence records, append-only: what the evidence bears on (premise, mechanism, effect size, novelty, cost), its stance (supports or contradicts), its basis (`measured`, `reported`, `derived`, `argued`), a statement of one or two sentences with the numbers, and its source: a paper excerpt saved with `save_evidence`, a pointer to a project result (project, commit, path), or a review | new; the paper excerpt itself is an existing record, and the library checks a verbatim quote against the original |
| Nearest known work, formal verdicts | paper evidence and assessments of the novelty store | yes |
| Critique | a review record with a disposition per objection; an objection that stands is also saved as a contradicting evidence record that cites the review | yes (`record_research_review`) |

The card id is the proposal id: at most 20 characters, unique within the library project, for example `I0042`, with claims `I0042.C1`, `I0042.C2`. The library project is the research project's label, or a topic label where no project exists yet.

The fields of a state record:

```text
state        candidate | screened | parked | rejected | selected | handed_off | closed | merged
reason       one of the closed list of §4.2; required for parked and rejected
scope        what was examined: setting, data, sources and queries
reopen_when  the condition under which the card should be looked at again; required for parked and rejected
merged_into  the id of the card this one was merged into
kind         measurement | mechanism | method
claim_level  tuned-baseline | finding | mechanism | method
targets      P03 of <label> (survey rev, inventory rev, digests) | O12 (<evidence pointer at commit>) | owner seed
origin       lane L | P | owner | reviewer · route · generator (model, context) · run · prospective | post hoc
checked_by   self (the generating context) | another context | another model family | executed test
```

The body of the card, stored as the proposal text, in English:

```markdown
# I0042 <claim in one sentence>

Decision it could change: …

## Claim
Necessary conditions C1…Cn. Results already seen when this was written: …

## Why it might be true
Mapping to the target's standard form. Key assumption.

## Strongest alternative, and the prediction that separates them

## First test
Smallest informative comparison. Reused artifacts. Controls (matched cost, mismatch, sham).
Readout and horizon, fixed now. Noise floor and the effect this test can resolve. Cost in project units.
Positive means …; negative means …; null means …. Stop if …; narrow if ….

## Ceiling
Best case against the strongest tuned baseline, and the measure on which value would lie.

## Named risks

## Forecast, before any test
```

What the body no longer holds: the state and its history, the sources, the nearest work and the evidence-state row. They are records, so that they can be searched and checked. The evidence-state row is computed: for each of premise, mechanism, effect size, novelty and cost, the strongest basis among the card's supporting records and among its contradicting ones, or `unknown`.

Capture saves the title, one claim, origin, target and a first-test idea. The rest is added as checks run.

### 4.2 Ledger, states and reasons

The ledger is the set of these records in the library. Reasons come from a closed list, so that counts mean something. A rejection is stored only with evidence of the kind named in the last column.

| Rejections | Meaning | Evidence the library requires |
|---|---|---|
| `prior_art` | A named, opened work meets every necessary condition of the core claim. | a `reported` record against novelty whose source is a paper excerpt, or a formal assessment `prior_art` |
| `known_form` | In the target's terms the idea is a known method or a parameter setting; nothing specific to the target remains. | a `reported` or `derived` record against novelty or mechanism |
| `mechanism_break` | The property the mechanism depends on has no counterpart in the target, or the change has no effect by construction. | a `derived` or `reported` record against the mechanism |
| `premise_absent` | The assumed phenomenon was measured and is absent within the stated scope. | a `measured` or `reported` record against the premise |
| `ceiling_too_low` | The best case cannot reach the smallest effect that matters. | a `derived` or `measured` record against the effect size |
| `refuted` | An executed test met the stop condition. | a `measured` record from that test |

The library checks that such a record exists, not that it is right. An `argued` record rejects nothing. A paper excerpt is shown with its quote state (verified, not found, pending) and with whether only the abstract was read, so that a later reader sees how firm the rejection is.

| Parked (not negatives) | Meaning |
|---|---|
| `untestable` | No separating prediction yet. |
| `unresolvable` | The budget cannot resolve the effect. |
| `blocked` | Data, access or authorization is missing. |
| `inconclusive` | A test ran but was underpowered, invalid or failed in implementation. |
| `unselected` | Passed the screen; not chosen this time. |
| `owner_parked` | The owner's decision. |

Every rejection and every park records the scope it covers and the condition under which it should be reopened. A rejection holds only within the scope actually examined.

`search_ideas` is the index. It filters by project, target, state and reason, and searches card text, claims, reasons and evidence statements with the trigram search that notes already use. Each hit shows owner, project, id, the claim, state, reason, scope, reopening condition and date, under a notice that these are earlier judgements, not evidence. How a hit is used is fixed in §3.5: it is adopted or overturned, in writing.

### 4.3 Where each record lives

| Record | Home | Note |
|---|---|---|
| Originals, native text, index, read logs | the library | as today |
| Domain knowledge: survey and problem inventory | library dossiers, written only by `deep-research` | as today; cards never enter them |
| Cards, their states, the evidence for and against, formal novelty records, critique records | the library: the novelty store and its extension | one copy, found from every project |
| Project results that evidence records point to | the research project's repository | they stay where they were produced; the record carries the finding and the pointer |
| `brief.md`, `board.md`, `coverage.md`, generator drafts, `portfolio.md`, `handoff/`, `overview.md` | the run's working directory: the project's repository if there is one | working files; they cite cards as `project / id @ revision` |
| Questions, plans, observations, judgments | MREA, where the project uses it | optional; the skill does not depend on it |

Capture and Triage need no run directory.

### 4.4 Sharing

Confidentiality is set aside for now, by the owner's decision of 2027-01-01, which is now the project's stated position ([README](../../../README.md#privacy)). Cards and their evidence are shared with every user of the library. Each record keeps its owner, and `search_ideas` reads across owners, as note search does.

This adds no exposure that the library does not already have. In a team home the library's database is one file that the team's Unix group reads and writes [`docs/deployment.md`], and `get_novelty_state` already accepts another owner's uid for a read-only view. Novelty records are separated by owner for bookkeeping, not for secrecy.

The existing skills keep their own rules; this design adds none. If confidentiality becomes a requirement later, it can be added as an owner-only mark on a card; nothing here depends on its absence. Under a user's no-storage limit the skill saves nothing, works from local files and says so.

## 5. Building on ANRL

### 5.1 Used as it is

| Need | Existing piece |
|---|---|
| Dispatch hints, cross-family first; Scout pool | `get_research_policy`, host admission |
| Find, pin and open domain knowledge | `list_dossiers`, `select_working_pair`, `get_dossier` |
| Build, refresh or patch domain knowledge | `deep-research` |
| "Who else has this difficulty?" | `search_annotations` (notes carry `problem`, `main_method` and `limitations`), `search_local`, `find_similar_papers`, then `read_paper` with a pinned version |
| A focused evidence question | `ordinary-research-survey` with managed acquisition |
| Nearest work as leads | `novelty-check` Quick |
| Formal comparison | `novelty-check` Standard or Rigorous and the novelty tools behind it |
| Originals for everything relevant, read or not | acquisition protocol 5, unchanged |
| A card and its claims, every revision kept | `save_claims` with `proposal` and `proposal_id` |
| Paper evidence whose quotation the library checks against the original | `save_evidence` |
| A packet for a reviewer, without verdicts and notes | `export_review_packet` |
| A critique with a disposition per objection, stored as completed only for an attributable reviewer of another family | `record_research_review` |

Three facts about the present state. On 2027-01-01 `list_dossiers` on the production library returned no dossier, so the literature lane has no ready input there; the pilot's inventory lives in the test library. Notes exist only for papers someone annotated; how many that is in production was not measured. And the novelty store knows a proposal only by its novelty: its verdicts are `prior_art`, `partial_overlap`, `no_equivalent_found` and `insufficient_evidence`, its evidence is paper excerpts without a stance, and no tool searches across proposals. A card rejected because its mechanism breaks, its premise is absent or its test failed has no place there yet.

### 5.2 Changes

1. **A new skill directory** `skills/research-ideation/` with `SKILL.md` (routing by mode, the rules of §3), `card.md` (the card's body, states and reasons) and `screen.md` (checks and their typed results). English, and as short as the existing skills.
2. **Registering the name**, so that the skill can pass its own name as `workflow`:
   - `src/agent_native_research_library/research_policy.py`: add the name to `Workflow` (the policy returned does not depend on the workflow);
   - `scripts/build_setup.py`: add the skill and its two guides to `REQUIRED`;
   - `integrations/install.sh`: add it to `skills`, and correct the message that says "all four skills";
   - `integrations/research-library.md`: one clause in "Choose by output";
   - `tests/unit/test_novelty.py`: the skill-presence test; a test for the new policy name;
   - `README.md` and `docs/deployment.md`: "four" becomes "five".
3. **Idea records in the library**, as an extension of the novelty store:
   - a migration (the next number, `0019`) with two append-only tables, card states and idea evidence, keyed like the novelty tables by owner, project and proposal, and a trigram index over card text, claims, reasons and evidence statements;
   - three tools in the novelty group. `save_idea_state` stores a state with its reason, scope, reopening condition, kind, origin and targets, and may take evidence records in the same call. It refuses a park or a rejection without reason and reopening condition, and a rejection without evidence of the required kind (§4.2). `save_idea_evidence` adds evidence for or against without changing the state. `search_ideas` is the index of §4.2;
   - `get_novelty_state` also returns a proposal's state history and evidence records, with the evidence-state row computed from them. Its index of proposals shows state and reason; today it lists every proposal of a project with its claims, so it must stay bounded as cards accumulate;
   - `export_novelty_report` for a whole project covers only the proposals that have formal records, so that unchecked cards do not appear as unfinished checks (its present behaviour was not read);
   - unit tests for these rules; the tool table in `README.md`; the migration and backup notes in `docs/deployment.md`.
4. **Nothing else in the library.** No change to acquisition, dossiers, notes or settings: the skill binds no acquisition task of its own and has no `min_papers`.

The table and tool names are proposals; the rules they enforce are the design. This is a schema change. It goes to a test library first, and to production only through the guarded release procedure, with a backup and the owner's approval.

The `anrl` client's own list of skills was not inspected and needs the same check.

### 5.3 Not built, and why

- **No tournament or Elo ranking of ideas by model judgment.** It needs a fitness signal that can be trusted. The evidence for such a signal concerns checkable answers and executed results (§2.5), not idea quality before execution.
- **No numeric idea score.** §2.1 item 5.
- **No pilots launched by the skill.** Execution belongs to the project's own authorization and planning. §2.2 items 7 and 8 show what an uncontrolled pilot concludes.
- **No dossier kind for ideas, and no cards in notes.** A card is a judgement about one proposal; dossiers and notes are knowledge about a field and about papers. An unsuccessful search is never written back as a domain gap.
- **No automatic filter on rejected ideas.** An earlier rejection is met and then adopted or overturned in writing (§3.5). It does not remove candidates silently.
- **No embedding service for duplicate ideas.** Earlier cards are found by target and by trigram search; whether two cards are the same idea is decided by the orchestrator, by problem and prediction. Revisit with a measured miss rate.
- **No "difficulty" index in the library.** Notes and local search serve the Transfer route for now. Revisit with a measured miss rate.
- **No separate evaluator skill.** Triage shares the card, the ledger and the screen with generation; a second skill would duplicate them.

## 6. Acceptance

What is measured in every run and kept in `overview.md`:

- cost and wall-clock per stage;
- cards by final state and reason;
- public search calls per surviving card;
- late surprises: selected claims that meet prior art or partial overlap at the formal check (pilot: 8 of 8);
- reuse: stages not repeated on a rerun;
- earlier cards met: new cards that matched an earlier record, and how many of those records were adopted and how many overturned;
- the owner's decisions on the portfolio;
- later: the share of premise tests passed, and forecast against outcome.

None of these measures idea quality. Execution is the only direct measure, and it arrives late.

Three acceptance runs, each needing the owner's go-ahead:

1. **Ledger load and Triage replay.** The pilot's 16 cards are saved with their recorded verdicts and reopening conditions; a search by each rejected card's target and terms must find it, and a rejection without evidence of the required kind must be refused. Then, from the private registry the owner picks cases whose fate is known, including one later shown to be a tuning result and one whose premise was later measured absent. A fresh agent runs Triage in a git worktree at a commit before the fate was recorded. Pass: it reaches the same typed result from evidence available at that commit, before any compute. This measures agreement with past decisions.
2. **Round on a project snapshot.** Compare the portfolio with the registry at a later date: overlap, cards the owner would have registered, cards wrongly rejected.
3. **Campaign on the pilot topic.** Compare with `R261210`: cost and time, public search calls, late surprises, and whether every stop point leaves reusable records.

## 7. Implementation order

1. The idea records in a test library, the card and the Triage path; the name registration of §5.2. Acceptance run 1.
2. Round: intake from project observations, independent generators, portfolio, cross-family critique. Acceptance run 2.
3. Campaign: the literature lane with dossier reuse, the formal check, handoff. Acceptance run 3.

Each step is usable without the next. The idea records reach production after step 1 is accepted. The cross-domain design's unimplemented stages are retired when step 3 is accepted, not before. Library support beyond §5.2 waits for a measured need.

## 8. Decisions for the owner

1. Adopt this design in place of the unimplemented stages of the cross-domain design? Recommended: yes, after acceptance run 1.
2. Skill name: `research-ideation` (recommended, it also covers triage of a given idea) or `idea-generation`.
3. One skill (recommended) or separate skills for generating and evaluating.
4. Decided on 2027-01-01: the ledger lives in the library, with the evidence for and against each card; confidentiality is set aside for now.
5. What is loaded into the ledger first: the pilot's 16 cards (recommended, as the first test of the records), and whether the research project's registry entries follow.
6. Approval of the schema change for production, after the test library.
7. Default stop at the portfolio (recommended), so that selection is always the owner's.
8. The cases and commits for acceptance run 1.

## 9. Sources and scope of reading

Read on 2027-01-01.

**Library originals**, opened through the research library under project `ideation-design`, pinned versions, native text of the pages listed. Numbers were taken from native PDF text; tables were not cross-checked against page images.

| Work | Edition | Pages opened |
|---|---|---|
| Si, Yang, Hashimoto, "Can LLMs Generate Novel Research Ideas?" | arXiv:2409.04109v1 | 1, 13, 14 |
| Si, Hashimoto, Yang, "The Ideation–Execution Gap" | arXiv:2506.20803v1 | 1, 7, 8, 9, 10 |
| Sternlicht et al., "Old Ideas, Novel Problems" | arXiv:2610.02022v3 | 1, 6, 7, 8 |
| Gupta, Pruthi, "All That Glitters is Not Novel" | arXiv:2502.16487v3 | 1, 2 |
| Chen et al., "Diversity Collapse in Multi-Agent LLM Systems" | arXiv:2604.18005v2 | 1, 2, 7, 8 |
| Liu et al., "IdeaScientist" | arXiv:2610.04074v2 | 8, 9 |
| Si, Yang et al., "Towards Execution-Grounded Automated AI Research" | arXiv:2601.14525v1 | 1, 6 |
| Gottweis et al., "Accelerating scientific discovery with Co-Scientist" | arXiv:2502.18864v2 | 3, 29, 30, 31, 45 |
| Wen et al., "Predicting Empirical AI Research Outcomes with Language Models" | arXiv:2506.00794v1 | 1 |
| Bansal et al., "Can LLMs predict the outcomes of machine learning experiments?" | arXiv:2610.22599v1 | 1 |
| Bao et al., "Thousands of scientists find AI rarely says no in science" | arXiv:2606.08251v5 | 1 |
| Luo, Kasirzadeh, Shah, "The More You Automate, the Less You See" | arXiv:2509.08713v2 | 1 |
| Ding et al., "Autonomous Research Agents: A Survey of AI Scientists and the Verification Gap" | arXiv:2608.05179v1 | 1 |
| "How Do Agents Fail on AutoResearch" | arXiv:2608.14905v2 | 10, 23 |
| Wang, "Negative Knowledge as Failure-aware Shared Memory for AutoResearch" | arXiv:2606.21024v1 | 1, 2, 3 |
| Zhang, "Budgeted Subset Refinement for Execution-Aware LLM Research Ideation" | arXiv:2607.14118v1 | 1 |
| Agarwal et al., "AutoDiscovery" | arXiv:2507.00310v3 | 1 |
| Gumma et al., "IDEAgent" | arXiv:2607.22375v2 | 1 |
| Schopf, Schreieder, Aizawa, "Think-Probe-Respond" | arXiv:2608.25660v1 | 1 |
| Radensky et al., "Scideator" | arXiv:2409.14634v7 | 1 |
| Yang et al., "MOOSE-Chem" | arXiv:2410.07076v6 | 1 |

The acquisition task registered 50 works; 49 originals were obtained and one failed on a metadata conflict (arXiv:2603.10303). Registered works not listed above were not opened.

**Repositories**: this repository at `27fe806` (skills, `research_policy.py`, `mcp_server.py`, `reports/M3.md`, the cross-domain design); the pilot run directory (overview, idea pool, the head of the prior-work record; its critique log and surveys were not read); IdeaScientist `82a98a0` read directly; ARIS `676f77f`, Supervisor-Skills `364d962`, academic-research-skills `90e4ea0` and Research-Starter-Kit `36ba390` read by sub-agents, with the quotations used here checked in the primary files; MREA `b088768` (the `mrea` and `research-plan` skills); the private research project at its commit of 2027-01-01, within the scope stated in §2.2. For the revision: migrations `0007`, `0008`, `0015` and `0017`, the read and write paths of `novelty.py`, the novelty and review tool signatures in `mcp_server.py`, note search in `annotations.py` and `registry.py`, and `docs/deployment.md` on how a registry is shared.

**Not done**: no cross-model review of this document; no run of any part of the design; no implementation of the proposed records and tools; no check of the file mode of the production library's database; no measurement of the production library's note coverage.
