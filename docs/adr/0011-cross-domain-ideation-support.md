# ADR 0011: library support for the `cross-domain-ideation` skill

Status: **proposed** (2026-12-10). Nothing below is implemented. On the same day the owner
accepted the library's content model and the place of domain material (see "Decisions of the
owner"); the rest is still a proposal. The design spans two repositories, and the owner allows
both to change for it: this library (tools, subagents, `novelty-check-lib`) and the owner's skill
repository `~/agents/skill` (`cross-domain-ideation`). Builds on
[ADR 0009](0009-paper-annotations.md) (notes, dates) and
[ADR 0010](0010-library-owned-novelty-check.md) (novelty records).

## Context

`cross-domain-ideation` turns "can domain A's theory improve domain B" into a few screened,
novelty-checked hypotheses with preregistered stage gates. It orchestrates other skills
(`deep-research`, two Orchestra ideation skills, `idea-evaluator`, `novelty-check`) and writes every
step to files in a run directory (`docs/ideation/<date>-<a>-x-<b>/`). Most of its cost is
literature work:

| Step | Literature work | Volume at the defaults |
| --- | --- | --- |
| 2. B problem inventory | a `deep-research` survey (3–5 search perspectives, at least two rounds each, every reference verified); each problem needs at least two independent sources from different teams, with link, location, quantified symptom and read level | 10–20 problems, 20–40 located quotes |
| 3. A frontier and A→B bridges | a second `deep-research` survey; per item the transferable equations, invariants, constraints and parameter ranges, with theory, synthetic and real-system evidence kept apart | similar |
| 5a. Fatal-flaw screen (F1) | 2–3 keyword groups and the 3–5 closest works per idea | `N_IDEAS` = 20, so 40–60 searches |
| 6. Novelty | one full novelty check per selected hypothesis, plus a query set phrased in B's canonical form | 6–8 hypotheses × 3–5 claims |
| Delivery | deep-research's rule: a reference that cannot be confirmed is not used | every file |

What was found on 2026-12-10 (both repositories read; production registry read-only):

**Wiring**

1. The skill calls `novelty-check` through the Skill tool. Neither `novelty-check` nor
   `novelty-check-lib` is linked under `~/.claude/skills/` on this host, and `~/.claude/agents/`
   does not exist, so `literature-search` and `paper-note` are not installed. Step 6 cannot run as
   written.
2. Step 0 reads, and the delivery section points to, `.novelty/`. Since ADR 0010 those records
   live in the registry.
3. The dependency table says deep-research searches go through the `research-library` MCP, but
   nothing tells deep-research's perspective subagents how to attribute their searches or which
   model to use; by default they run on the session's model.
4. The vendored `deep-research` formats references with "No URLs, no DOIs"
   (`references/output-structure.md`, section 11). That removes the handle any mechanical check
   needs.

**Record model**

5. Novelty records are scoped by `project` alone: proposals are keyed by (project, revision),
   claims by (project, claim_id), reviews by project, and `export_review_packet` uses the
   project's latest proposal. The skill runs one novelty check per hypothesis inside one
   repository, which means one default project. The second hypothesis's proposal therefore becomes
   the project's latest proposal (the one the review packet sends), and reusing `C1` silently
   revises the first hypothesis's claim, which marks its evidence and assessments stale. The
   legacy files had the same collision ("labels collide across topics", `docs/novelty.md`).
6. `get_novelty_state(project)` returns every claim, evidence excerpt, query and review of the
   project. With one project per run, the check of each later hypothesis reads all earlier ones.
7. Only novelty searches (project and claim) enter the query ledger. Survey searches keep no
   attribution beyond their date, so the skill's reuse rule for surveys (reuse when the research
   questions match, then search only the new window) has nothing to resume from.
8. Quote checking exists only inside `save_evidence`. Nothing checks the quotes and numbers in
   surveys, the problem inventory or plans; `reconcile` only records `cited` observations for the
   identifiers it finds.

**Production state** (read-only, 2026-12-10)

9. 86 papers, 4 of them with an archived and indexed PDF; no notes; no novelty records. A first
   run will mostly ingest; `search_local` starts to pay off from the second run on the same domain.
10. Semantic Scholar answered 0 of 8 online searches (HTTP 429; `secrets.env` has no
    `S2_API_KEY`); arXiv and OpenAlex answered 8 of 8. No `config.yaml` exists, so the defaults
    apply (`search_model: haiku`, `max_parallel_search: 3`).
11. Parsing takes about 45–50 s per paper, one at a time, first in first out; at most 200 new
    fetches per hour.

**Cost reference**

12. One novelty check in the M2 live gate (a public example idea with 2 claims; Sonnet 5.5 main
    session, Haiku 5.5 subagents) took 288 s, US$0.48, 54 tool calls and 7 searches
    (`reports/m2_live.json`). The novelty phase of one ideation run is roughly 10–15 times that,
    before the two surveys. This is an extrapolation: the skill's README says its cost has not been
    measured, and it has never run on a real topic.

**Domain material**

13. The domain-B profile (`references/domain-b/llm-optimizers.md`) mixes the skill's rules
    (fairness rules, endpoints, thresholds, budgets, experiment ladder) with literature evidence
    (seed problems with arXiv ids, checked against abstracts only). The problem inventory a run
    builds lives only in that run's directory inside one research repository, where the next run
    on the same B does not look.

## Decision

### The library's content model

What the library holds, in five layers. The owner accepted this model on 2026-12-10; the decisions
below follow it.

| Layer | What it holds | Produced by | What it is | Today |
| --- | --- | --- | --- | --- |
| 1. Papers | archived PDFs (content-addressed, never overwritten); parsed text and the search index (MinerU output, rebuildable from the PDF); metadata (title, authors, abstract, identifiers, first public date, version dates) | publishers, metadata providers, the parser | the only layer that is evidence; the PDF is authoritative, and the parsed text can differ from it in formulas and OCR | implemented; citation neighbours are fetched from the provider on demand and not stored |
| 2. Notes on one paper | summary, the paper's own claims, method, datasets and metrics, limitations | agents (the configured cheap model) | generated, never evidence; basis and model declared; append-only | implemented (kind `summary`) |
| 3. Syntheses across papers | domain surveys and problem inventories: evidence-type material only | agents, confirmed by the owner | generated; the library checks their citations and quotes; cut-off date and revision | proposed here (D8) |
| 4. Records of our own ideas | novelty proposals, claims, evidence excerpts, verdicts, cross-family reviews | agents | unpublished and private; verdicts are the session's | implemented (ADR 0010) |
| 5. Process records | search ledger (queries, sources, failures, windows), observations (discovered, fetched, read, cited, with read scope), ingestion jobs | the library itself | facts; they back coverage statements, resumable searches and "fetched ≠ read ≠ cited" | implemented; `task_id` proposed (D2) |

Outside the library:

- rule-type material, such as a domain profile's fairness rules, endpoints, thresholds and budgets:
  the skill repository, versioned with the skill whose judgement it defines;
- run documents (brief, idea pool, critique log, plans, `gates.yaml`): the research repository, in
  git, because preregistration needs commits;
- experiment data and results (training logs, checkpoints, P0 and P1 results): the research
  repository or cluster storage;
- web pages that are not papers (issues, blogs, documentation): links only for now, reported as
  not verifiable.

Principles for every layer:

1. Every record says what it is: source, machine-derived (parsed text, quote checks) or
   agent-written. Only layer 1 is evidence; the other layers stand only through what they cite
   from it.
2. Papers are linked by `paper_id`, and by version where it matters, never by free-text titles.
3. Records are append-only and dated (cut-off date, first public date). Judgements belong to their
   author; the library checks and reports facts.
4. Layers 1–3 are about published work. Layer 4 holds unpublished ideas, which leave the machine
   only in a cross-family review packet.
5. A paper's own claims (layer 2) and the claims of our ideas (layer 4) are different records and
   are not merged.

### Interfaces at a glance

| Change | Kind | Used by |
| --- | --- | --- |
| `proposal_id` on `save_claims`, `get_novelty_state`, `export_review_packet`, `save_review`, `export_novelty_report` | parameter (D1) | `novelty-check-lib`, once per hypothesis |
| `task_id` on `search_online` | parameter (D2) | `literature-scout`, the skill |
| `get_search_ledger` | new MCP tool and CLI `ledger` (D2) | the skill (survey reuse, Methodology section) |
| `research-library audit` | new CLI command (D3) | the skill (surveys, inventory, plans, delivery); `dossier save` |
| `literature-scout` | subagent template for `install-agents` (D4) | the skill, steps 2, 3 and 5a |
| `get_dossier`, `list_dossiers` | new MCP tools (D8) | the skill (reuse of domain material) |
| `research-library dossier save\|show\|diff\|export\|list` | new CLI command (D8) | the skill, the owner |
| `dossiers` in the output of `get_paper` | new field (D8) | anyone reading a paper |
| migration 0008 | schema (D1, D2, D8) | |

### D0. Who owns what

- The skill stays in `~/agents/skill` and is changed in place. It has never run on a real topic,
  so there is nothing to stay compatible with, and a `-lib` copy would leave two orchestrations to
  keep in step. It declares the `research-library` MCP a requirement of steps 2, 3, 5a and 6.
- The library adds tools, subagent definitions, mechanical checks and the evidence-type domain
  material of layer 3 (D8). It does not store the run's documents: brief, idea pool, plans and
  `gates.yaml` stay files in git, because the skill's preregistration rule needs commits. It still
  judges nothing and calls no LLM.
- `novelty-check-lib` is the skill's only novelty path. The owner's file-based `novelty-check`
  stays untouched for standalone use. When the MCP is unavailable, the literature steps stop and
  say so; they do not fall back to `.novelty/` files, which would split one run's evidence across
  two stores (this is also `novelty-check-lib`'s own rule).

### D1. Hypotheses as proposals inside one project (library)

- `save_claims(project, claims, proposal, proposal_id=None)`. Proposals are keyed by (project,
  proposal_id, revision), and every claim records its `proposal_id`. Claim ids stay unique within
  the project, and a claim id that belongs to another proposal is refused
  (`claim C1 belongs to proposal R261210-H01`), so the collision of fact 5 becomes an error
  instead of a silent revision. Omitting `proposal_id` means the default proposal `""`, which is
  exactly today's behaviour.
- `get_novelty_state(project, proposal_id=None)` always returns a short index of the proposals (id,
  revision, claims, latest verdicts, review status) and the records of the requested proposal only
  (default `""`). Its query ledger lists that proposal's claim entries; task-attributed entries
  (D2) are read with `get_search_ledger`. `export_review_packet` and `save_review` take
  `proposal_id` the same way. `export_novelty_report(project, proposal_id=None)` covers all
  proposals, grouped, with one summary table, unless a proposal is named: it is the run-level
  overview.
- Evidence, assessments and the query ledger keep referring to (project, claim_id) and do not
  change.
- Migration 0008 rebuilds `novelty_proposals` with the new key and adds `proposal_id` to
  `novelty_claims` and `novelty_reviews`; existing rows get `""`. CLI: `--proposal`.

Rejected: one project per hypothesis. It works today without code, but project labels are at most
64 characters and the immunology repository's name alone has 47; a run gets no overview; and an
agent that forgets the convention corrupts records silently, whereas D1 turns the same mistake into
an error. It is the interim rule until D1 is merged (see "Phases").

### D2. Attributed searches outside novelty checks (library)

- `search_runs` gains `task_id`, the same free label observations already have.
  `search_online(…, project, task_id, purpose, year_from, year_to, cutoff_date)` records the
  window, the cut-off and the per-source status for a task without a claim. `task_id` needs a
  `project`, as `claim_id` does. The purposes stay `window | unbounded | citation | rephrase`.
  Without a project, `search_online` behaves as today.
- New read-only tool `get_search_ledger(project, task_prefix=None, claim_id=None, summary=False)`,
  built on the existing ledger code: one entry per (claim, task, query text, window) with
  `last_full_run` and `sources_failed`; `summary=true` gives counts per task and source instead of
  the entries.
- Naming used by the skill: one domain label per domain, `domain-b.<slug>` (the slug of the
  profile file, for example `domain-b.llm-optimizers`) and `domain-a.<slug>`, used as the project
  of the survey searches, of the survey fetches and of the dossiers (D8), so that a later run in
  another repository finds all three; the repository project for F1 checks and novelty; task ids
  `<RUN_TAG>/<step>[/<item>]`, for example `R261210/survey-b/critics`.

### D3. `research-library audit FILE…`: a deterministic citation and quote check (library, CLI)

It reports facts per file and assigns no grades.

- **References.** Identifiers are found with the existing `reconcile` patterns (arXiv and
  OpenReview URLs, `arXiv:` ids, DOIs) plus an `openreview:` prefix. They are resolved from the
  registry or, with `--online`, through the providers' `resolve` (metadata only, no PDF fetch).
  For a reference line the quoted title, the first author's surname and the year are compared with
  the resolved record (`exact | close | different`, year difference). The audit also reports the
  archive and index state and, with `--project`, the widest read scope recorded through
  `read_paper` for that project (direct PDF reads are not observed and do not count). A reference
  line without an identifier is reported as such.
- **Quotes** written as `"…" [arxiv:2509.02046, p. 7]` (or with `“…”`) are checked with the
  novelty matcher, which moves into a shared module rather than being copied: same tokenisation,
  signs and numbers as tokens, the same elision rules and states. Without an archived full text a
  quote is checked against the stored abstract; a quote that is not in the abstract of a paper
  without full text is `not_in_abstract`, which means "fetch it", not "the quote is wrong". The
  stated page is compared with the page where the quote was found.
- **Web links** (issues, blogs, documentation) are listed as not verifiable by the library.
- Output: a summary and the problems (`--all` lists everything). `--strict` exits 1 on an
  unresolved reference, a reference line without an identifier, a `different` title or a
  `not_found` quote. Pending quotes are reported with their reason and do not fail.
- It writes nothing except the discovery-metadata cache that `search_online` already fills;
  `reconcile` remains the command that records `cited` observations.

CLI only: an MCP tool would need the whole document passed through the model's context (surveys
run to tens of kilobytes), while the CLI reads the file. Claude Code and Codex both have a shell.

### D4. A `literature-scout` subagent (library, rendered by `install-agents`)

Model and effort come from `agents.search_model` and `agents.search_effort`, and at most
`agents.max_parallel_search` run at once, as for `literature-search`. A scout takes one search
question (a deep-research perspective with its keyword patterns, or one idea's F1 keyword groups),
a project, a task id, a cut-off, the windows and the queries already recorded. It searches the
library first, attributes every online search, follows the citations of the core papers, fetches
only what is worth reading (with project and task), writes a note when the receipt asks for one,
and returns identifiers, first public dates, one metadata-level line per candidate, the failed
sources, the queries and the gaps. It verifies nothing and judges nothing; that stays with the main
session.

### D5. Operations (owner steps)

`S2_API_KEY` in `secrets.env`, or `semantic_scholar` removed from `search.default_sources` with the
coverage block saying so; `research-library install-agents`; link `novelty-check-lib`; the worker
running and `doctor` clean. These touch `~/.claude` and the production configuration, so they are
the owner's.

### D6. `novelty-check-lib` (this repository)

1. It takes `proposal_id` from a calling skill and passes it to every novelty call; standalone use
   omits it. With a proposal id, claim ids are `<proposal_id>.C<n>`; claim ids are limited to 24
   characters, so proposal ids are limited to 20.
2. It takes extra phrasings per claim from the caller (the skill's B-canonical-form set), runs them
   as `purpose=rephrase` and lists them in the coverage block.

### D7. `cross-domain-ideation` (skill repository)

1. **Dependencies and installation.** Novelty goes through `novelty-check-lib`; the
   `research-library` MCP is required; the README's install section links `novelty-check-lib` and
   runs `install-agents`; the 5d critique refers to `novelty-check-lib`'s cross-family section (same
   commands). Step 0 reads `get_novelty_state(project)` instead of `.novelty/`; old `.novelty/`
   directories go through `research-library novelty import` (into production only with the owner's
   approval).
2. **Run identity.** `RUN_TAG` is `R` plus the date as YYMMDD, with a letter added when the tag
   already appears in the ledger or the proposal index. The domain-B profile gains a row with its
   domain label; the brief names the A slug.
3. **Surveys (steps 2 and 3)**, written as adaptation rules next to the existing ones for
   `idea-evaluator`:
   - scouting by `literature-scout` subagents, one per perspective; searches and fetches attributed
     to the domain label and `RUN_TAG/survey-<a|b>/<perspective>`; papers found by other tools are
     submitted to `fetch_paper`;
   - reading through `read_paper`, so that the read level is recorded;
   - every reference carries an identifier (this overrides deep-research's "No URLs, no DOIs"; the
     numbered format stays), and quotes that carry numbers use `"…" [id, p. N]`;
   - the Methodology section is written from `get_search_ledger(summary=true)`;
   - a survey is finished only when `research-library audit --online --strict` passes, after
     unconfirmable references were removed under the citation protocol's grey-zone rule (pending
     quotes are allowed with their reason). The skill states how the audit facts map onto
     deep-research's five grades (VERIFIED, MINOR, MAJOR, UNVERIFIABLE, PAYWALL).
4. **Reuse of B.** The problem inventory is a dossier in the library (D8): label `domain-b.<b>`,
   kind `problem_inventory`. A run reads the latest confirmed revision with `get_dossier`, which
   also gives the label's ledger summary. When the research questions match, the run re-runs the
   recorded queries from `last_full_run` to the new cut-off and adds at least one new phrasing per
   perspective (the novelty-check rule), instead of a new survey. At the checkpoint it shows the
   owner the diff to the previous revision, then saves the new revision with
   `research-library dossier save … --confirmed`; a run under `AUTONOMY` saves it unconfirmed, and
   later runs reuse only confirmed revisions. The run directory keeps a snapshot of the revision it
   used and records its label, revision and digest, committed with the plans. On the A side, the
   frontier part of the survey (RQ1) may be saved as kind `survey` under `domain-a.<slug>`; the A→B
   bridges (RQ2) depend on the pair and stay in the run directory.
5. **Domain profiles keep the rules only.** The seed problems in `llm-optimizers.md` (so far
   checked against abstracts only) move into the first revision of the `problem_inventory` dossier
   after their papers are fetched and audited; the profile keeps the rules and names its domain
   label. `BASE_SOTA` stays in the profile as a candidate list that each run verifies (screening
   rule F3).
6. **F1 (5a).** One `literature-scout` per idea with `RUN_TAG/f1/<idea>`, library first; the main
   session decides; the queries become hints for step 6.
7. **Novelty (step 6).** `novelty-check-lib` once per hypothesis with the repository project,
   `proposal_id = RUN_TAG-Hxx` and the canonical phrasings from 5b. Narrowing a hypothesis revises
   its claims within the same proposal; a replacement hypothesis gets a new proposal id.
   `claims_and_prior_work.md` is written from `export_novelty_report(project)`. The cross-family
   reviews of different hypotheses may run concurrently in background shells.
8. **Delivery.** `research-library audit --strict` over every deliverable, then `reconcile` with
   project and task; the audit summary and the sources that failed are reported with the other
   degradations.
9. **Privacy.** The rules stay as they are. The 5d critique packet is a second transmission to the
   other provider, next to the novelty review packet; the owner's decision of 2026-12-10 covers the
   latter, and the critique sends idea cards by design.

### D8. Domain dossiers (library, layer 3)

- **Records.** `dossiers`: domain label, kind (`problem_inventory` or `survey`; nothing else is
  accepted), revision, Markdown text, BLAKE2b digest, cut-off date, `confirmed` (declared by the
  caller, like the reviewer identity in ADR 0010), note, agent, model, and the project and task of
  the run that wrote it. `dossier_citations`: for each revision, the papers it cites and the states
  of the quotes attributed to each, filled by the audit (D3) at save time. Append-only; saving the
  same text again returns the stored revision.
- **Saving** is a CLI command, for the reason given in D3:
  `research-library dossier save LABEL --kind K --file F --cutoff YYYY-MM-DD [--confirmed]
  [--note …] [--project P --task-id T]`. It runs the audit and stores its facts with the revision;
  `--strict` refuses to save when the strict audit fails.
- **Reading.** `get_dossier(label, kind, revision="latest" | "confirmed" | <number>)` returns the
  text and its metadata, the audit facts recomputed from the current records (a quote that was
  pending at save time may have been verified since), the label's ledger summary (D2), and
  staleness facts: days since the cut-off, papers observed under the label after the cut-off, and
  cited papers with a newer archived version. `list_dossiers(prefix=None)` lists labels and kinds
  with their latest and latest confirmed revisions and cut-off dates. CLI:
  `dossier list|show|diff|export`.
- **Links to papers.** `get_paper` lists the dossier revisions that cite the paper, as references,
  never as evidence.
- **Boundaries.** Dossiers are agent-written: the library checks their citations and quotes, not
  their conclusions. Exports (passport, BibTeX, PDFs) do not include them, and the label is not
  access control, as for novelty records.

## Phases and gates

| Phase | Content | Gate |
| --- | --- | --- |
| A. Wiring | D5; D7.1 and D7.2 in the skill. Until D1 is merged, each hypothesis uses its own project `<short-repo>.<RUN_TAG>-Hxx` (at most 64 characters) | a session finds `novelty-check-lib`, `literature-search` and `paper-note`; `doctor` is clean; Semantic Scholar answers or is removed from the defaults |
| B. Library (M3) | D1–D4, D6 and D8; tests; docs; two review rounds per `AGENTS.md`; migration 0008 tried on a copy of the production registry | offline suite green; migration check on the copy; reviews closed |
| C. Skill | D7.3–D7.9 | reviewed the way the skill's earlier rounds were (cross-family, `codex exec`) |
| D. Pilot (live gate) | one reduced run on a real topic in a gate home: `N_IDEAS` 8, `N_HYPOTHESES` 2, `AUTONOMY` recorded; then a refresh run on the same B with a later cut-off | every proposal has its own claims, packet, review and report, with no collision; the audit is clean on every deliverable; the ledger shows each task's sources; the problem inventory is saved as a dossier revision with its audit facts; the refresh run reads it, re-runs only the recorded queries plus new phrasings, shows the diff and saves the next revision. Recorded: wall clock and cost per step, tool calls, searches per source status, papers fetched and parsed, audit counts |

The production migration (0008) needs the owner's approval and a backup first, as 0007 did. The
pilot's numbers decide the deferred items below.

## Deferred and rejected

- **Run documents in the registry**: rejected. Files in git are the record, and preregistration
  needs commits. Dossiers (D8) are domain material, not run documents.
- **Keyword search over dossiers**, as for notes: deferred until there are several domains.
- **Structured problem records** (one row per problem, linked to evidence rows): deferred. Markdown
  plus the audit comes first, and the skill keeps control of the format.
- **Storing citation neighbours** in layer 1: deferred; `get_related_papers` asks the provider each
  time.
- **A note kind `transfer`** for A-side structures (equations, invariants, constraints, parameter
  ranges, evidence tier): deferred. Add it only if the pilot shows that the main session spends a
  large share of its reading on extracting these for `survey_a.md`.
- **Archiving web pages** (issues, blogs, documentation): deferred; the audit lists them as not
  verifiable.
- **Priority lanes in the job queue**: deferred. The checkpoint after 5e gives the parser time
  between the surveys and the novelty checks.
- **A rate limiter shared across processes**: not needed while one session runs the skill, because
  its subagents call the session's MCP server and share its per-process limiters. It is needed
  before novelty checks run as parallel sessions.
- **Recording the 5d critique in `novelty_reviews`**: rejected; `critique_log.md` holds it.
- **A Codex flavour** of the skill and the subagents: later, as for `novelty-check-lib`.

## Consequences

- Correctness: the records of different hypotheses cannot collide; every reference and every quote
  that carries a number in a deliverable is checked mechanically; coverage statements come from
  recorded searches, not from the session's memory.
- Cost: search work moves to the configured cheap model; each novelty check reads only its own
  proposal; when B repeats, the B survey, the most expensive step, is refreshed from its dossier
  instead of redone (both cross-domain projects so far, `neuroscience-nested-learning` and
  `computational_immunology_llm_optimizer_research`, target LLM optimizers); every paper is parsed
  and verified once for all runs.
- The first run pays for ingestion (about 45–50 s of GPU parsing per fetched paper) and for
  Semantic Scholar's absence until the key is set.
- The library grows by one migration, three MCP tools (`get_search_ledger`, `get_dossier`,
  `list_dossiers`), three CLI commands (`audit`, `ledger`, `dossier`), one parameter on five
  novelty tools, one parameter on `search_online`, one output field on `get_paper` and one subagent
  template.
- The audit can say that a quote occurs in the parsed text and that a title matches; it cannot say
  that a paper supports a claim. That stays the session's judgement, as in ADR 0010.

## Decisions of the owner (2026-12-10)

1. The content model above: five layers, what stays outside the library, and the principles.
2. Evidence-type domain material (problem inventories, domain surveys) lives in the library as
   dossiers (D8), not in the skill repository; rule-type material stays in the skill's domain
   profiles.

## Open questions for the owner

1. D1 (proposals inside one project) or one project per hypothesis?
2. The domain labels: `domain-b.<slug>` with the slug of the profile file
   (`domain-b.llm-optimizers`), and `domain-a.<slug>` named in the brief.
3. Semantic Scholar: request an API key, or drop it from the default sources?
4. The pilot: topic, budget, and gate home (recommended) or production.
5. Confirm that the skill gets no `.novelty/` fallback.
