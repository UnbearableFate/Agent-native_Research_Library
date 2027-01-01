# From idea to result and back: how `research-ideation` joins the research loop

**Status: design proposal of 2027-01-01, not implemented.** This document authorizes nothing: no change to a skill, a library or a research project, and no experiment. [Illustrated walkthrough in Chinese](research-loop-workflow.html).

It builds on [`idea-generation-workflow.md`](idea-generation-workflow.md), called the ideation design below. If adopted, it replaces that design's §3.6 (portfolio), §3.8 (handoff) and §3.9 (feedback) and the selection rule in §3.11. Everything else there stands.

This repository is public. The design draws on two private research projects of the owner. Their names, methods, sites and results are left out; only their working rules are described.

Terms used throughout:

- **Line**: one research direction inside a project, followed over several rounds.
- **Round**: one pass of ideation on a line (the Round and Campaign modes of the ideation design).
- **Report**: the short paper written for the owner at the end of a round. `report.md` is the text; `report.html` is a view of it.
- **Seam**: a place where a public skill hands work to a private skill, or takes it back.
- **Handoff packet**: what planning receives for one selected card.
- **Return**: the step that writes finished results back into the ledger.
- **Card**, **ledger**, **owner**: as in the ideation design.

## 1. Proposal

**One document grows with the evidence, and two seams carry it through the private skills.**

```text
            public: research-ideation                          private: the project's skills
  ┌──────────────────────────────────────────────┐        ┌──────────────────────────────────┐
  │ Round → cards → REPORT → choice → packets  ──┼──────► │ plan → [owner: launch] → execute │
  │   ▲                      (owner, or all)     │ seam 1 │                    → closeout    │
  │   └────────────── Return ◄───────────────────┼─────── │                         │        │
  └──────────────────────────────────────────────┘ seam 2 └──────────────────────────────────┘
        ANRL: literature, cards, evidence             MREA: plans, grants, observations, decisions
```

1. Every round ends in a report. It tells the story of each idea in five questions before a test and five more after it (§4.2).
2. The owner chooses from the report, or sets `SELECT=all` for a run (§3.3).
3. Planning, launch and closeout stay private skills of the research project. The public side defines only what crosses the two seams (§3.4, §3.6).
4. After closeout, Return writes each result into the ledger and collects the leads noticed during execution. The next round starts from there (§3.6, §3.7).
5. ANRL, MREA and the project repository each keep one kind of fact. The others point to it (§5).

| The owner's point | In this design | Assessment |
|---|---|---|
| 1. Generate ideas and tell the whole story: background of the field, the hypothesis, the problem and goal, where it came from, whether it is important and new. | A report at the end of every round, with five fixed questions per idea (§4). | Agreed. Of the reference systems, IdeaScientist's proposal comes closest to these five questions; ARIS's idea report has no field for where an idea came from (§2.3). |
| 2. The owner picks, or nobody picks and all are taken. Then a plan. | `SELECT=owner` by default, or `all` (§3.3). The project's plan skill writes the plan (§3.4). | Agreed, with two conditions. `all` is set by the owner for a run and is never read from silence. `all` means every card that passed the screen. |
| 3. Start the research and the experiments. | The project's launch skill, unchanged (§3.5). | Agreed. No public skill starts anything. Under the project's own rule only the owner's launch order commits resources. |
| 4. New ideas from the results, and the explanation gains the implementation, the experiments and their reasons, the results, and why they support or refute. | Return, then a round on the new board (§3.6, §3.7). Five more questions for each tested idea (§4.2). | Agreed. The private project's report skill already asks nearly these questions (§2.1). ARIS has an optional path from failures back to ideation; what it carries back is a list of ideas to avoid (§2.3). |
| 5. The explanation is like a short paper. Borrow a paper skill, or the visual explainer. | Both, at different layers: the discipline of paper writing for the text, the visual explainer for the view (§4.6). | Partly agreed. The paper skills are written to persuade reviewers; a report for an owner must show defeats in the main text. Three of the four have non-commercial licences, so their text cannot be copied here. |
| 6. Plan, launch and closeout stay private. | They do. | Agreed. They carry site and protocol rules that belong to one project. |
| 7. ANRL and MREA work together, each with its own job. | One fact, one home (§5). | Agreed. MREA needs no code change; a text convention for card ids is enough to start. |

## 2. What this rests on

### 2.1 The private project's rules and skills

The owner's second private research project has standing rules and four project skills: plan, launch, closeout and report. I read all of them on 2027-01-01. What matters for the loop:

1. **Three skills by task**: one to design or revise a plan, one to launch, execute or resume, one to hand off, archive or clean up.
2. **A plan is not a launch.** Writing, registering or reading a plan starts nothing.
3. **One launch order is the grant.** The owner's explicit request to launch authorizes the named scope through acceptance, delivery and archival. It does not cover independent new research.
4. **Leads that stand apart are recorded, not run.** During execution such a lead goes into MREA with its source, evidence, value, mechanism, alternative explanation and smallest falsifying experiment. Only reasoning and checks on existing data are allowed. Leads are handed over when the route ends; the coordinator removes duplicates and ranks them across routes.
5. **The plan skill fixes each hypothesis before outcomes are seen**: its class, the primary method, the required controls, and the rule and action for support, refutation and valid but inconclusive evidence. It asks for the strongest alternative explanation, the smallest discriminating experiment and the result that would change the decision. It requires a statement of the results already seen.
6. **Closeout gives every item a disposition**: supported, refuted, valid but inconclusive, reused, not selected, not triggered, pending, untested or paused. Not run is not negative.
7. **Scores of a formal comparison stay sealed** until the executor of the route releases them.
8. **The report skill explains results route by route**, in the requester's language, with six questions per route: what was hypothesized, why that guess, what was actually run, what came out, why it came out that way, and what was learned. It forbids telling a later explanation as the original motivation. It ends with next steps marked as proposals, and renders the Markdown to offline HTML. A report request authorizes no experiment.
9. **Literature work uses the research library.** Plans, grants, experiments and conclusions are recorded in MREA.

### 2.2 MREA

MREA is the owner's public research-record tool [commit `b088768`]. A project has one store. Notes have four kinds: `plan`, `question`, `observation` and `judgment`. `--about` names the subject, `--from` a source or inspiration, `--based-on` the evidence for a judgment. A note can keep an original with `--file` or `--git COMMIT:PATH`. Every note has revisions, cited as `ID@REV`. `find` "matches literal, case-sensitive substrings". The skill states: "A question is not approval to start work."

Its generic planning, launch and closeout skills draw the same lines as the private ones: "Planning does not authorize starting agents, reserving resources, or running experiments", and "An answer to one question, a delivered handoff, completion of the whole plan and permission to delete resources are four separate decisions."

### 2.3 Reference projects

Two sub-agents read the files named in §9. I checked every sentence quoted here against its file.

| Project, licence | Before an experiment | After an experiment | From results back to ideation | Memory of failures |
|---|---|---|---|---|
| **ARIS** `676f77f`, MIT | An idea report with a landscape section, ranked ideas, eliminated ideas and a refined proposal. Per idea: method, hypothesis, minimum experiment, novelty with the closest work, risk, the likely objection, and "Why we should do this" in one or two sentences. No field for where the idea came from. "Lead every recommended idea with its method, in plain language." The default is `AUTO_PROCEED = true`: checkpoints are informational, and the run reports the selected option and continues. | A narrative report (core story, claims, experiments, figures, known weaknesses), rendered to HTML; the pipeline calls it "an internal handoff doc to `/paper-writing`". A research contract for the selected idea, with a section "Current Results": "Updated as experiments complete. Start empty, fill in as you go." It is written for the agent: "This is what the LLM reads on session recovery". | Two paths. In the pipeline: "Pivot only when a fair test with adequate confidence defeats the primary prediction", then "Return to Gate 1 with the best untried viable alternative" from the list made before the experiment. `MAX_PIVOTS = 1`. "Do not pivot on an inconclusive comparison." With the optional wiki: after "≥3 new failed/partial ideas since last ideation", among other triggers, it suggests running ideation again, which then "treat[s] failed ideas as banlist" and top gaps as search seeds. "The system suggests but does not auto-trigger. User decides." | The optional wiki. The banlist takes only ideas with outcome negative or mixed. Ideas eliminated at ideation keep outcome pending, so they are not on it. In the pipeline's checkpoint mode the result judge is told to "Skip downstream actions and wiki updates in this mode." For an unsupported claim it records a postmortem: what was tested, what failed, and "what NOT to try again". |
| **IdeaScientist** `82a98a0`, CC BY-NC 4.0 | A candidate card whose centre is the origin: "Source inspiration (THE CENTERPIECE: which source paper(s) by id, what mechanism/principle they use, and why it works there". The final proposal has sections for the problem and why it matters, key novelty, related work, the method, the proposed evaluation under the banner "Planned experiments — not yet run; no measured results.", and falsifiable predictions in a table with the columns Pillar, Prediction and Kill condition. | None: "Research ideation can be trained and evaluated on its own, separately from implementation." | None. | Not found in the files read. |
| **Supervisor-Skills** `364d962`, CC BY-NC-SA 4.0 | Evaluates an idea the user brings. | Paper-writing skills. The introduction has six ordered moves, from background and motivation to contributions. Rules: "Model memory is never a source." "Claim strength never exceeds evidence strength." "Real results and planned or expected results are phrased differently and never mixed." | No experiment stage in the files read. | Not found. |
| **academic-research-skills** `90e4ea0`, CC BY-NC 4.0 | A research-question brief with scope and sub-questions. "After each stage completion, the system must proactively prompt the user and wait for confirmation." | Writes the paper from the user's materials: "The Methods section must describe ONLY what is documented in the user's materials". Experiments enter as records with `planned_vs_executed`, a result file, and `negative_results`, a key that must be present even when empty. "ARS never runs experiments". | Not found. | Not found. |

Every part of the owner's idea has a precedent here, and ARIS goes furthest. In the files read I did not find four things, and this design adds them:

1. one document written for the owner that tells an idea's story before its test and continues it after the test;
2. new ideas derived from where the evidence stopped, and not only from a list of failed ideas and open gaps;
3. leads noticed during execution collected for the next round;
4. ideas rejected during ideation on the list that the next ideation must meet.

ARIS also shows the input a paper needs. Each experiment in its narrative report has what was tested and why, a table and an interpretation. Its paper plan holds a matrix with the columns Claim, Evidence, Status and Section, under the rule "every claim must map to evidence, every experiment must support a claim". Its claim audit uses a "Zero-context, fresh reviewer" who receives only the paper files and the raw result files. Its renderer follows the rule "MD / JSON is canonical, HTML is generated view."

### 2.4 Evidence reused from the ideation design

These were opened for the ideation design; pages and versions are in its §2.4.

- **Ratings before execution say little about results.** In a study where 43 experts executed ideas, LLM ideas scored higher on all four shared metrics before execution; after execution the differences were not significant and the order had flipped [arxiv:2506.20803v1, pp. 1, 7–8]. The owner's choice at the report is such a rating. So the report leads with the cheapest test of each idea, and the loop must bring results back.
- **A written forecast can be checked.** Models predicting the outcomes of proposed ideas reached R² = 0.49 at best [arxiv:2610.22599v1, p. 1]. The card's forecast, compared with the outcome in every report, is the one direct measure of how good the ideation is.
- **Typed failure records help the next attempt** when the next agent must adopt or reject each with a reason [arxiv:2606.21024v1, pp. 1–3; pilot scale, one author]. Return makes these records.
- **The formal novelty check changed both selected hypotheses after selection** in this project's pilot (ideation design §2.1, finding 7). The report therefore states at which level novelty was checked.

### 2.5 Limits

- No part of this design has been run. The cost of writing a report each round is unknown.
- "Private skills" means the skills of one project. Another project's skills may need more at the seams.
- For the reference projects, "not found" means not found in the files read (§9), not absent from the project.
- No new literature search was made for this document.

## 3. The loop

### 3.1 Stations

| # | Station | Skill | Lives in | Writes | Owner |
|---|---|---|---|---|---|
| 1 | Round or Campaign | `research-ideation` | this repository | cards, states and evidence in the ledger | — |
| 2 | Report | `research-ideation`, report guide | this repository | `report.md` and its view, in the project | reads it |
| 3 | Choice | the owner, or `SELECT=all` | — | card states; one MREA note with the report attached | **chooses**, unless `all` |
| 4 | Formal novelty check | `novelty-check` | this repository | assessments on the same cards | — |
| 5 | Plan | the project's plan skill | the project, private | plan package; MREA `plan` | — |
| 6 | Launch and execution | the project's launch skill | the project, private | MREA grant, observations, questions | **gives the launch order** |
| 7 | Closeout | the project's closeout skill | the project, private | dispositions and handoff in MREA | only for cleanup |
| 8 | Return | `research-ideation` | this repository | evidence and states in the ledger; links in MREA | — |

After station 8 the line is back at station 1.

Each station ends by naming the next one and what it needs. No station calls the next by itself across a seam: a packet is not a plan, and a plan is not a launch.

### 3.2 Round and report

A round works as in the ideation design: intake, independent generation, cheapest-first screen. Two things change.

- Its intake includes what Return wrote (§3.6): results as observations, harvested leads, and earlier cards whose reopening condition is now met.
- It ends with the report (§4). The report replaces `portfolio.md` as what the owner reads; the portfolio table is its last part.

Capture and Triage write no report. They answer in the conversation and leave cards.

### 3.3 Choice

- **`SELECT=owner`** (default). The run stops after the report. The owner names the cards. A card that passed and was not named is parked as `unselected`.
- **`SELECT=all`**. Every card in state `screened` is selected. The state record says it was selected by rule, not by the owner. The report is written first in any case.
- **Silence is not a choice.** ARIS states the rule well: "Never implement auto-proceed as “ask, then continue if there is no response.”"
- **`all` has a price.** Each selected card takes a formal novelty check. In the pilot that check cost 138 minutes for two hypotheses (ideation design §2.1). The report states the number of checks that `all` would start.
- **The choice is recorded once**: as card states in the ledger, and as one MREA note that names the cards and attaches the report the choice was made from.

### 3.4 Seam 1: from card to plan

For each selected card the skill writes `handoff/<card id>.md` from the card. The plan skill reads it as its question.

| Planning needs | Taken from the card |
|---|---|
| the decision the study should change | "Decision it could change" |
| a falsifiable question per hypothesis | the claim and its necessary conditions C1…Cn |
| the strongest alternative explanation and the comparison that separates it | "Strongest alternative, and the prediction that separates them" |
| the smallest discriminating experiment and its controls | "First test", and the ladder premise, direction, net benefit |
| rules for support, refutation and inconclusive evidence | the card's meaning of positive, negative and null. This is a draft: the plan freezes the rule. |
| results already seen | "Results already seen when this was written", and whether the card is prospective or post hoc, with record ids |
| evidence and baselines that can be reused | the card's `measured` evidence records with their pointers; reused artifacts |
| reasons it may not be worth doing | ceiling, named risks, nearest work and the remaining difference |
| class of hypothesis | kind: measurement, mechanism or method |

Planning returns three things: the plan's MREA id and revision, the package path at its commit, and a map from hypothesis ids to card ids. The card then moves to `handed_off` with that pointer.

Rules at this seam:

- **A card written after seeing a result is post hoc for that result.** The packet says so with the record id. The plan may use that result for development, not as confirmation.
- **The plan's frozen rule replaces the card's draft** in the prediction table of later reports (§4.3). The card's forecast stays as written.
- **The card does not decide** staffing, the experiment matrix, seeds or cost. The plan does.

### 3.5 Launch and execution

Unchanged, and private. The public skill respects three limits:

- It starts no experiment and reserves nothing.
- It reads project results only through released records. No generator packet contains a sealed score.
- A lead noticed during execution stays an MREA `question` written by the executor, as the project's rule says. Executors do not write cards while their results are sealed. The ledger is shared with every user of the library.

### 3.6 Seam 2: Return

Return runs after the closeout of a route, or at any later time. It generates nothing and is cheap. It can run alone (`STOP_AFTER=return`), so that the ledger is current even when no new round follows.

It reads the closeout handoff, the map from hypotheses to cards, and released results. It does five things.

**1. Write each result onto its card.**

| Closeout disposition | Card state | Evidence record |
|---|---|---|
| supported under the frozen rule | `closed`, outcome supported, with the scope tested | `measured`, supports |
| refuted under the frozen rule | `rejected: refuted`, or `rejected: premise_absent` when the premise measurement was the refuting test | `measured`, contradicts |
| valid but inconclusive | `parked: inconclusive`; the scope names the test and its record; reopen when a test that can resolve the effect exists | none |
| not selected for the final comparison | unchanged, with a note that it was not selected. Not a negative. | none |
| not triggered | unchanged | none |
| pending, untested, invalid or under repair | stays `handed_off` | none. Not run is not negative. |
| paused by a hard barrier | `parked: blocked`; reopen at the recorded wake event | none |
| reused evidence | no change by itself | a pointer only; never counted as new confirmation |

Each evidence record holds one or two sentences with the decisive numbers and the scope, and points to the MREA judgment or observation (`ID@REV`) and to the result at its commit and path.

**2. Compare the forecast with the outcome** and store the comparison with the state.

**3. Carry the evidence to sibling cards.** Cards of any project that need the same premise or share the target receive the same evidence record. Their state does not change; the report lists them.

**4. Harvest leads.** MREA `question` notes written on this line since the last Return, and not yet linked to a card, each become a card in state `candidate` whose origin is that note. Return then adds a note about the question that names the card. It does not edit the executor's note.

**5. Check reopening conditions.** Parked and rejected cards on the same targets whose condition the new evidence meets are listed for the next board.

Return writes under the agent's own MREA identity, as the project assigns it, and only after the route's release.

### 3.7 New ideas from results

The next round uses the same routes and blind generators as before. What changes is the board, and one question asked of every tested card: **at which link did the evidence stop?**

A card's chain is: the premise holds, the mechanism acts, an intermediate quantity changes, the endpoint changes by a useful amount.

| Where the chain broke | What the round puts on the board |
|---|---|
| The premise is absent. | Evidence against every card that needs the same premise. At most one measurement card on why the premise was expected. |
| The mechanism did not act. | A measurement card on whether the intervention fired. Variants that reach the mechanism another way. |
| The mechanism acted; the endpoint did not move. | A card on the link in between: what absorbs the effect. Often the most informative case. |
| The endpoint moved by less than the useful amount. | `ceiling_too_low` evidence for siblings with the same ceiling. Cards for a scope where the ceiling is higher. |
| Supported. | The next rung of the same card's ladder. That is continuation, not a new idea. Separating tests for the alternative explanations that remain. |
| Inconclusive. | Nothing new, unless a cheaper separating test exists. |
| Something unexpected was seen. | The harvested lead. |

The private report skill already asks for this chain in its fifth question. ARIS has two paths back (§2.3): a pivot to "the best untried viable alternative" from the list made before the experiment, and, with its optional wiki, a suggestion to run ideation again with the failed ideas as a list to avoid. Its postmortem records "hypotheses for why" a claim failed; I found no step that turns them into new candidates.

### 3.8 Who acts, and how far a run may go

| Level | The owner acts at | Runs without the owner |
|---|---|---|
| 0, default | choice and launch | round, report, formal check after the choice, packets, plan when asked, Return |
| 1, `SELECT=all` | launch | the above, and the choice by rule |
| 2, a launch that covers several cycles | once | everything |

Level 2 is not proposed. The project's rule excludes independent new research from a launch grant, and an idea born from a result is new research. Two further reasons: choices made before execution relate weakly to outcomes (§2.4), and each round would build on the last round's reading of its results with nobody checking it.

Any run stops at the soft token budget, when a round leaves no card that passed the screen, or when the owner says so. "Nothing here is worth a test now" is a valid report.

## 4. The report

### 4.1 One report per round

A report belongs to one line and one round. It is a short paper for one reader: ten to fifteen minutes to read. Identifiers, large tables and pointers go to the appendix.

| Part | Content |
|---|---|
| 1. In one paragraph | What was learned since the last report, what is proposed now, and the most important limit. |
| 2. Background | What the field tries to do, the standard approach, the open problems, where the project stands. Written once per line and updated. |
| 3. The story so far | From the second round on: earlier ideas with their outcome in one line each, and which idea came from which result. |
| 4. Tested ideas | For each idea tested since the last report: its proposal as it was written, then questions 6 to 10. |
| 5. New ideas | For each new card that passed the screen: questions 1 to 5, the first test and the prediction table. |
| 6. Not pursued | Cards rejected or parked in this round, and earlier cards met in the ledger, each with its reason in one line. |
| 7. Choose | The table of candidates: first test, cost, what each outcome would decide, evidence state. The orchestrator's recommendation, labelled as such. The price of `all`. |
| Appendix | Claim and evidence matrix, ids of cards and MREA notes, sources opened, checks run, limits of this report. |

A report is frozen once the owner has chosen from it. Later corrections are dated amendments.

### 4.2 Ten questions

Before a test, from the owner's list:

1. **Background.** What is the field trying to do, how is it done today, and what is the open problem?
2. **The idea.** What would be done, in plain steps, and what is claimed in one sentence? What would disprove it?
3. **Purpose.** Which problem does it address, and what is reached if it holds?
4. **Origin.** Where did it come from: a documented problem, a project result, the owner, a reviewer? By which route? What had already been seen? Why might it be true, and what is the strongest other explanation?
5. **Weight.** Is it important enough: which decision or number changes, what is the best case against the tuned baseline, what does the first test cost? Is it new enough: the nearest works, the axis of difference, what was searched, and at which level (lead, opened, formally compared)?

After a test, adapted from the private project's report skill:

6. **Built.** How was the idea implemented: what changed, what stayed matched?
7. **Run.** Which experiments and controls ran, and what does each rule out? What was planned and not run?
8. **Result.** What came out for each prediction, beside its comparator, with unit, count, uncertainty and threshold?
9. **Reading.** Why does this support or refute the idea? At which link does the evidence stop, what else could explain it, and how did the forecast compare?
10. **Next.** What should be believed differently now, what is the narrowest idea ruled out, what remains possible, and which new ideas follow?

### 4.3 The prediction table

One table joins the two halves. Before the test it has four columns. After the test it gains two. The first four are never edited once a result exists.

An illustration with invented content; no experiment was run:

| Condition | Prediction | Would refute it | Forecast | Observed | Verdict |
|---|---|---|---|---|---|
| C1 premise: upload dominates backup time on slow links | over 70% of the time is upload | under 50% | likely | 82% | holds |
| C2 mechanism: these logs compress well | ratio of 3 or more | under 2 | likely | 3.4 | holds |
| C3 effect: total backup time falls | by 20% or more | by under 5% | even odds | by 3% | refuted at the tested scale |

Here the chain breaks between the mechanism and the endpoint: compression worked and the total time hardly moved. The next question is what absorbed the gain (§3.7).

The left columns come from the card. Once a plan exists they use the plan's frozen rule.

### 4.4 Writing rules

1. Open with a concrete task, the plain answer and the most important limit.
2. Lead each idea with what would be done, before any claim.
3. Origin is a section of its own, taken from the card's origin record. It says whether the idea came before or after the results it cites.
4. State importance as a decision or a quantity, not with adjectives.
5. Bound novelty by the search: nearest works, the axis of difference, what was searched. Never "nobody has done this".
6. Keep planned and done apart. An experiment that was not run is labelled as not run.
7. Put each number beside its comparator. Name the disposition exactly: supported, refuted at the tested scale, inconclusive, untested, not selected, not disclosed.
8. Unknown stays unknown. Give the competing explanations and the check that would separate them.
9. Show defeats in the main text. The report is a progress report for a decision. This is the opposite of ARIS's rule for papers: "The paper is a launch, not a progress report."
10. Every claim in the text has a row in the appendix matrix: claim, evidence pointer, basis, status.

### 4.5 Checks before delivery

1. **Numbers.** Every number in the report occurs in the record or result file it cites. Decisive arithmetic is recomputed.
2. **Fresh reader.** In Campaign mode, a context that has only the report and the raw records looks for inflation, choice of the best seed, and claims wider than the scope tested.
3. **View.** Every number and identifier in `report.html` occurs in `report.md`.

The first and third are mechanical and belong in a small script, so that they run the same way every time.

### 4.6 Text and view

`report.md` is the report. `report.html` is a view, made again whenever the text changes and never edited by hand.

| Candidate | What it offers | Use here |
|---|---|---|
| Paper-writing skills of the reference projects | Structure and evidence discipline. Also LaTeX, venue formats and review loops. | The discipline, restated in our own words. Not the pipelines. |
| A visual explanation skill on the host | An illustrated single-file page: diagrams, charts, navigation. | The view, when the host has one. It may add figures, never facts. |
| The private project's report skill | Six questions per route and a plain offline renderer. | Its questions become questions 6 to 10. Its renderer is the plain view in that project. |

Taken from the paper skills:

- the claim and evidence matrix (ARIS);
- the experiment block: what was tested and why, a table, an interpretation (ARIS);
- the number check against result files and the fresh-reader audit (ARIS);
- origin as the centre of an idea's description, and a prediction table with a kill condition (IdeaScientist);
- planned against executed, and a negative-results field that is always present (academic-research-skills);
- the wording rule that planned and real results are never mixed (Supervisor-Skills);
- Markdown as the canonical text and HTML as a generated view (ARIS).

Not taken:

- **Rules of persuasion.** ARIS tells the writer to "Pick the contest the paper wins." An owner deciding what to fund next needs the contests that were lost.
- **Automatic selection by default.**
- **Numeric idea scores.** The ideation design gives the reasons.
- **Submission machinery**: LaTeX, page limits, simulated review rounds.
- **Text.** Three of the four projects carry non-commercial Creative Commons licences; this repository is Apache-2.0. Only ARIS (MIT) could be quoted into a skill, with its notice.

When a line has results worth publishing, its reports and their matrix are the input a paper skill needs. Writing that paper is outside this flow.

### 4.7 Language and place

The report is written for one reader, in that reader's language. The records it is built from stay in English. This is an exception to this repository's language rule for stored research content, and it needs the owner's decision (§8).

Reports live in the research project, where its rules put reports. They contain project results. The ledger does not store them.

## 5. ANRL and MREA: who keeps what

**One fact, one home. The others point to it.**

| Fact | Home | Others hold |
|---|---|---|
| Originals, index, notes on papers, survey and problem inventory | ANRL | ids and locators |
| Idea cards, their states, the evidence for and against, novelty records, critique records | ANRL, the ledger | the card id |
| Plans, launch grants, assignments | MREA, and the plan package in the project | the card cites the plan's `ID@REV` |
| What was run, failures, costs | MREA `observation` | — |
| Stage conclusions, releases, the owner's choice | MREA `judgment` or `plan` | the card's evidence record cites `ID@REV` |
| Leads noticed during execution | MREA `question`, then a card after Return | each cites the other |
| Code, run outputs, result tables | the project repository and its run storage | pointers: commit and path |
| The report | the project | MREA attaches the copy a choice was made from |

How they point:

- **A card in MREA text** is written `anrl:<library project>/<card id>@<revision>`. `find` matches literal text, so one search finds every note about a card.
- **An MREA note on a card** is written `mrea:<ID>@<REV>` in the source of an evidence record or in the card's origin, beside the commit and path of the result.
- **One small copy is deliberate.** An evidence record repeats the finding in one or two sentences with its numbers. Without it a later run in another project could not judge the earlier result.

Rules:

- **Nothing sealed enters the ledger.** Results are written by Return, after release.
- **MREA identity follows the project's instructions**: the store path and the assigned actor are passed on every call. The public skill never guesses either and signs for no one else.
- **MREA is optional.** Without it, pointers are a commit and a path, and the choice is recorded as a dated block at the end of the report.

What this saves over the present practice: a lead is written once, by the executor, and reaches the next board without being typed again. A result is written once, at closeout, and reaches every card that depends on it. Before a round there are two queries, one in the ledger across projects and one in MREA inside the project.

## 6. What changes where

**In this repository**, on top of the ideation design, none of which is built yet:

1. `skills/research-ideation/report.md`: the report template, the ten questions, the writing rules and the checks.
2. `skills/research-ideation/SKILL.md`: the report as the end of Round and Campaign; `SELECT`; Return; the next-station line at the end of each stage; the three limits of §3.5.
3. `skills/research-ideation/card.md`: parent cards in the origin; the two pointer forms of §5.
4. A check script for §4.5, items 1 and 3.
5. The idea-evidence source of the ideation design (§4.1 there) also accepts an MREA reference. No other library change.

**In a research project**, by its owner. The private skills stay private; these are the contract at the seams:

1. Plan skill: accept handoff packets as the question; cite the card ids in the package index and in the MREA plan note; take "results already seen" from the packet; return the map from hypotheses to cards.
2. Launch skill: nothing.
3. Closeout skill: its handoff already gives the final decisions with their ids and limits, the MREA id and revision, and the evidence references, and the coordinator records the state of each id in MREA. Add the next station: Return.
4. Report skill: see decision 1 in §8.

**In MREA**: nothing.

## 7. Acceptance

Three runs, in order. Each is useful without the next.

1. **Replay of one finished route** of the private project. Write the before-half of a report from the plan as it stood before results, then the after-half from the closeout records. Compare with the project's existing report: the same dispositions, and the number check passes. Then run Return on that route in a test library.
2. **One live cycle at level 0**: round, report, choice, plan, launch by the owner, closeout, Return.
3. **A second cycle on the same line**, so that one report contains tested ideas and new ones.

Measures:

- minutes the owner needs to read a report, and the corrections the owner makes to it;
- whether each of the ten questions is answered, as judged by the owner;
- the share of numbers that pass the check, which must be all;
- tokens and time to write a report and its view;
- leads written in MREA against leads that reached the board;
- cards that received evidence through propagation, and how many of those the owner found relevant;
- how often the owner's choice differs from `all`;
- forecasts against outcomes, accumulated over cycles.

## 8. Decisions for the owner

1. The after-half of the report: move the six questions of the private report skill into the public report guide (recommended, so that one document grows and every project has it), or keep the private skill as the writer of that half.
2. The language of the report: the reader's (recommended), as an exception to the language rule of this repository, or English.
3. The view: a visual explanation skill when the host has one (recommended), and whether a plain renderer ships with the public skill or stays in the project.
4. `SELECT`: default `owner` (recommended). `all` only when the owner sets it for a run.
5. Where the formal novelty check sits under `all`: before the first test that needs new compute (recommended), so that a premise test on existing data may come first.
6. Whether a launch may ever cover more than one cycle (recommended: not now).
7. Where reports are kept in a project, and whether the copy attached to MREA is enough as the durable one.

## 9. Sources and scope of reading

**Read in full by me on 2027-01-01**: the second private project's standing rules and its plan, launch, closeout and report skills with the plan skill's reference file and the report skill's example; MREA `b088768`: the `mrea`, `research-plan`, `research-launch` and `research-closeout` skills, and the README lines on note kinds and relations; the ideation design in this directory.

**Read by two sub-agents; every sentence quoted above checked by me in its file.** For ARIS and IdeaScientist I also read the passages behind their rows in §2.3 myself, which corrected two of the sub-agents' summaries:

- ARIS `676f77f`: the skills `research-pipeline`, `idea-discovery`, `idea-creator`, `experiment-bridge`, `result-to-claim`, `analyze-results`, `paper-plan`, `paper-claim-audit`, `render-html`, `research-wiki`; in part `paper-write`, `paper-writing`, `auto-review-loop`; the narrative-report and research-contract templates; `tools/research_wiki.py`.
- IdeaScientist `82a98a0`: `README.md`, `ideascientist/harness/roles.py`, `ideascientist/evaluation/render.py`.
- Supervisor-Skills `364d962`: the skills `vibe-research-workflow`, `paper-writer`, `intro-drafter`, `idea-evaluator`, `tech-paper-template` and the files they point to.
- academic-research-skills `90e4ea0`: `academic-pipeline`, `academic-paper`, their reference files on modes and integrity, the research-question agent of `deep-research`, `shared/handoff_schemas.md`, `README.md`.

The licences were read from each project's licence file. Research-Starter-Kit `36ba390` holds a README and assets only, and has no licence file.

**Not done**: no run of any part of this design; no change to any private skill; no new literature search; no cross-model review of this document; the visual explanation skill was used to make the walkthrough but its cost for a report was not measured.
