# ADR 0011: library support for the `cross-domain-ideation` skill

Status: **accepted** (2026-12-10). Phases A and B are implemented on branch `m3-dev` (see
"Implementation notes"); phases C and D are in progress. On the day it was proposed the owner
accepted the library's content model and the place of domain material, answered every open
question except the pilot's topic and budget, and added two requirements, D9 and D10 (see
"Decisions of the owner"). The design spans
two repositories, and the owner allows both to change for it: this library (tools, subagents,
`novelty-check-lib`) and the owner's skill repository `~/agents/skill` (`cross-domain-ideation`).
Builds on [ADR 0009](0009-paper-annotations.md) (notes, dates) and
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
10. Semantic Scholar answered 0 of 8 recorded online searches (HTTP 429, without a key; see fact
    16); arXiv and OpenAlex answered 8 of 8. No `config.yaml` exists, so the defaults apply
    (`search_model: haiku`, `max_parallel_search: 3`).
11. Parsing takes about 45–50 s per paper, one at a time, first in first out; at most 200 new
    fetches per hour. `fetch_paper` only queues a job and returns a receipt; the separate worker
    process downloads, archives and parses in the background. Until a paper is indexed,
    `search_local` does not find its passages and `read_paper` returns the archived PDF's path (or
    metadata only before the download). `wait=true` blocks only the calling tool call (120 s by
    default, at most 300 s) and runs that job in the MCP server; FastMCP runs synchronous tools in
    a thread pool, so the session's other calls go on.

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

**Configuration and limits**

14. The library home is already a setting: `library.home` in the config file (default
    `~/.local/share/research-library`, listed in `config.example.yaml`); an undocumented
    `RESEARCH_LIBRARY_HOME` environment variable overrides it, and neither the repository nor
    anything running on this host sets it. The index is configured separately
    (`ragflow.primary_dataset`, default `papers-passages-specter3-v1`), and a home that does not
    know a dataset adopts an existing RAGFlow dataset of the same name and embedding model
    (`Library._create_dataset`). A second home left on the default dataset name would therefore
    index into the production dataset. Moving a library works today with
    `backup --include-archive`, `restore BACKUP --home NEW_HOME` (which rewrites the stored
    absolute PDF paths) and a config change, the rollback procedure of `docs/operations.md`;
    nothing stops a process still configured for the old home from writing there. RAGFlow 1.x
    sets a dataset's description only through its update endpoint, not at creation.
15. Semantic Scholar allows one request per second per API key, cumulative across all endpoints
    (the provider's terms, as quoted by the owner). The library spaces Semantic Scholar requests
    1.1 s apart, retries included, but per process: the MCP server of each agent session, the
    worker (when it resolves a paper known only by a Semantic Scholar id), CLI commands and
    maintenance runs each keep their own limiter. The arXiv limiter (3 s) is per process too. The
    home directory, and with it the library home, `~/.config` and `~/.cache`, is an NFS 4 mount
    from the site's file server (`/tmp` is local), so any other machine that mounts it sees the
    same files. The library already depends on file locks over that mount: the SQLite registry
    (rollback journal) and the dataset-creation lock (`flock`).
16. The owner exported `S2_API_KEY` in `~/.bashrc` on 2026-12-10; `secrets.env` has no key. The
    running worker (started 08:09) and this session's MCP server (09:04) were started without it,
    and no other process of the owner on this host has it. A probe outside the library the same
    day (fewer than 30 requests, none closer than 1.1 s): a made-up key gets 403 `Forbidden` and
    the owner's key never does, so the key is valid. Still, 8 of 12 direct requests with the key
    got 429 (`x-amzn-errortype: TooManyRequestsException`); in an interleaved sample of one
    request every 1.6 s, 3 of 8 with the key and 1 of 8 without it were answered. The library's
    own provider, with its retries, answered one search and one lookup. Whether the refusals come
    from load on Semantic Scholar's side or from the key's plan is not known.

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
| `research-library relocate NEW_HOME` | new CLI command (D9) | the owner |
| `library_id`, the dataset's owner marker, new `doctor` fields | registry and dataset metadata (D9) | every library process |
| a provider limiter shared across processes, `search.min_interval_s` | runtime and configuration (D10) | every library process |
| migration 0008 | schema (D1, D2, D8, D9) | |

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
  `novelty_claims` and `novelty_reviews`; existing rows get `""`. CLI: `--proposal-id`
  (`--proposal/--no-proposal` already chooses whether `novelty packet` includes the proposal text).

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

- Semantic Scholar stays a default source; the owner's key is valid (fact 16) and stays exported
  in `~/.bashrc` (the owner's choice; `secrets.env` was the alternative). A process has the key
  only if it was started from a shell that read `~/.bashrc`. The running worker and this session's
  MCP server were not, so both must be started again from a new shell: a new agent session,
  because a `/mcp` reconnect starts the server from the old session's environment, and the worker
  restarted from a new shell. A library process started any other way (a systemd unit, cron) runs
  without the key.
- Even with the key, Semantic Scholar refused most direct requests in the probe. Coverage blocks
  keep reporting it as failed when it fails, and the pilot records its answer rate per search.
- `research-library install-agents`; link `novelty-check-lib`; the worker running and `doctor`
  clean.

These touch `~/.claude` and the production processes, so they are the owner's.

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
10. **Stop point.** The brief gains a field `STOP_AFTER`: the last step the run carries out
    (default: the whole workflow, step 8). The run ends after that step with the deliverables
    written so far and says in `overview.md` and the report which steps were not run. The pilot
    (phase D) sets it to step 6 (owner, 2026-12-10).
11. **No team or horizon.** The brief has no `TEAM` or `HORIZON` field. Neither the screening nor
    the plans limit or down-grade an idea for the people, skills or time it would take: the
    upstream fatal flaw F5, the feasibility score and the "can it be defended" judgement look only
    at whether the experiments run on `RESOURCES` and stay within `P0_CAP`, `P1_CAP` and
    `TOTAL_BUDGET`, not at how long they take (owner, 2026-12-10).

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
  staleness facts: days since the cut-off, papers the label's searches returned or that were
  observed under it after the cut-off, and cited papers with a newer archived version. `list_dossiers(prefix=None)` lists labels and kinds
  with their latest and latest confirmed revisions and cut-off dates. CLI:
  `dossier list|show|diff|export`.
- **Links to papers.** `get_paper` lists the dossier revisions that cite the paper, as references,
  never as evidence.
- **Boundaries.** Dossiers are agent-written: the library checks their citations and quotes, not
  their conclusions. Exports (passport, BibTeX, PDFs) do not include them, and the label is not
  access control, as for novelty records.

### D9. Choosing and moving the library (library)

The home can already be chosen (fact 14). What the owner asked for, and what is missing, is a
supported way to change it and a guard against a home and an index that do not belong together.

- **One selector.** A library is its config file: `library.home` (registry, archive, metadata,
  logs) and `ragflow.primary_dataset` (its index) together. Production uses
  `~/.config/research-library/config.yaml`; any other library, such as the pilot's test library or
  a gate, has its own file, passed with `--config` or `RESEARCH_LIBRARY_CONFIG`, as the M2 live
  gate did for its Claude Code session (`--mcp-config` with that variable) and its worker. The
  undocumented `RESEARCH_LIBRARY_HOME` override is removed, because it moves the home without the
  dataset. The README and `docs/operations.md` gain a section on choosing and moving a library,
  and `doctor` prints the config file in use, the home, the dataset and the library id.
- **A home and its dataset belong together.** The registry gets a `library_id`, a random id created
  with the registry; migration 0008 gives existing registries one (derived from their datasets, see
  the implementation notes). The library writes it into the
  description of the RAGFlow dataset it uses, through the update endpoint (fact 14):
  - a new dataset gets the marker right after it is created;
  - a dataset the registry already knows gets it the first time a process uses it after 0008, if it
    has none (this is how the production dataset gets its marker); if it carries another library's
    marker, the process refuses to use it;
  - a dataset the registry does not know is adopted only when its marker names this library (a
    creation that was interrupted before it was recorded); a dataset with another library's
    marker, or with none, is refused with a message that names it.

  A fresh test library configured with the production dataset name then fails at once instead of
  indexing into production. Limit: a restored copy keeps the library id, because `restore` serves
  rollbacks and moves, so the guard cannot tell a copy from its original. A copy run next to its
  original needs its own dataset name, and the docs say so.
- **Moving.** `research-library relocate NEW_HOME` turns the procedure of fact 14 into one command
  and adds the guard it lacks:
  - it marks the old registry as moving; every write checks the mark, so running processes (agent
    sessions and the worker included) stop writing from then on, with the error
    `library moved to NEW_HOME`;
  - it then refuses, and removes the mark, if a worker still holds a lease (the owner stops the
    worker first);
  - it copies into the empty new home with the existing code: the registry through SQLite's backup
    API, the archive with each file checked against its digest, the metadata; it rewrites the
    stored PDF paths as `restore` does;
  - it marks the old registry as moved to NEW_HOME and prints the config change and the restarts
    needed (worker, agent sessions). It neither edits the config file nor deletes the old home.

  The RAGFlow dataset stays where it is and keeps its marker, because the library id moves with the
  registry.

### D10. Provider rate limits across processes (library)

- One limiter per provider is shared by every library process: the MCP servers of all agent
  sessions, the worker, CLI commands, maintenance runs and the live gates. It replaces the
  per-process limiters.
- The limit belongs to the key, so the state is kept per user, not per library home: one small
  file per provider under `~/.cache/research-library/rate-limits/`, shared by the production
  library, test libraries and gates. A process locks the file only to reserve its slot (the stored
  next free time, wall clock, moved on by the interval) and waits outside the lock. A stored time
  implausibly far ahead (clock skew) is reset.
- On this host `~` is the NFS home (fact 15), so processes on other machines that mount it are
  coordinated too. The registry already relies on file locks over that mount, so this adds no new
  assumption.
- Semantic Scholar: one slot per 1.1 s, a margin over the documented one request per second per
  key, cumulative across endpoints. Every request takes a slot: search, paper lookup, references
  and citations, and every retry. A 429 moves the shared next slot by the delay the process is
  about to wait (`Retry-After` or its back-off), so the other processes wait too.
- arXiv uses the same mechanism with its 3 s interval (its API asks for at most one request every
  three seconds); the other providers keep their current intervals, now shared.
- The intervals are configurable per provider (`search.min_interval_s`).
- Limits: a machine with its own home directory that uses the same key is not coordinated, and no
  client-side spacing prevents throttling by Semantic Scholar itself (fact 16). In both cases the
  source is reported as failed, as now.

### Implementation notes (Phase B, 2026-12-10)

Where the code settled details the decisions above leave open, or differs from them:

- **D1.** The refusal code is `claim_in_other_proposal`. `save_review` with a proposal id that has
  neither claims nor a proposal text is `not_found`. The default proposal's state also lists the
  project's searches that name neither a claim nor a task, and the imported legacy records; a named
  proposal's state lists only its claims' entries. `export_novelty_report` lists each claim's
  `rephrase` queries in the coverage block (D6).
- **D2.** Task ids allow letters, digits and `. _ : - /`, at most 128 characters; the prefix filter
  is literal (no wildcards). Each ledger entry's per-source record also counts answered and failed
  runs, and the summary gives these per task and per source, which is the answer rate the pilot
  records. A search with a project stores the ids of all the papers it returned
  (`search_run_papers`, not only the top ten in the run row); the dossier staleness facts (D8) read
  them; hits that get no paper id (with `search.cache_discoveries: false`, unknown hits are not
  cached) are not stored. A discovery stays an observation without a project, so project
  membership (exports, the `search_local` filter) keeps its ADR 0010 meaning: fetched, read, cited,
  recorded by an agent. Every tool that takes a `task_id` (`search_online`, `fetch_paper`,
  `read_paper`, `record_access`, `dossier save`) checks it with the same rule.
- **D3.** A reference line without a paper identifier but with a web link is listed as `web` (not
  verifiable) and is not a strict failure; one with neither is `reference_without_identifier`.
  A quote found in the stored abstract is verified even when the full text is pending or does not
  contain it. A quote whose bracket has no identifier (`"…" [3]`) is not checked. Pending and
  unverifiable quotes, author mismatches, year differences and page differences are reported but
  never fail `--strict`. The quote matcher lives in `quotes.py`; the identifier patterns move to
  `identifiers.py` and `reconcile` gains the `openreview:` prefix, arXiv `/html/` links and DOIs
  anywhere in a URL path (`/doi/10.…`, Springer's `/article/10.…`) with them; Markdown emphasis
  around an identifier is ignored. References are the entries of a section whose whole heading
  (ATX, setext or a bold line) is "References", "参考文献" and the like (numbered or not), with
  wrapped lines joined, and an identifier that appears only in a joined entry is resolved like any
  other; outside such a section a `[n]` line counts only when it has a quoted title, an identifier
  or a link. A reference whose only link is a publisher page without a DOI in its path (ACL
  Anthology, NeurIPS proceedings) is `web`: the skill's rule that papers carry an identifier is
  not enforced here. A quote of an archived paper without parsed text is pending with the reason
  `parse_failed` when its latest version failed to parse, else `not_indexed_yet`. The read scope
  counts only reads recorded by `read_paper` (they name the version read); a `record_access` read
  does not count, whatever its event id.
- **D8.** The audit at save and read time takes the read scope from `read_paper` reads under the
  dossier's label. Saving the same text with the same cut-off returns the stored revision, unless
  it is now declared confirmed and the stored one was not; a new cut-off is a new revision.
  Staleness: days since the cut-off; papers first seen under the label (returned by its searches,
  or fetched, read or cited under it) after the cut-off, whichever search first discovered them;
  those first public after the cut-off and not cited (up to 50 listed); cited papers whose latest
  archived version is newer than the one recorded at save time. `dossier save --strict` refuses
  with `audit_failed`. A dossier label follows the project-label rule (at most 64 characters), so
  the label can also carry searches and reads. `project`, `agent` and `model` are checked like the
  novelty fields; `dossier export` returns the stored text without re-running the audit.
- **D9.** A foreign or unknown unmarked dataset is refused with `dataset_not_ours`; an index job
  that meets it fails for good instead of retrying as an outage. A new dataset whose marker cannot be
  written (or does not read back) is deleted again. `relocate` checks the lease and sets the moving
  mark in one transaction (`worker_busy`), refuses a target inside the home or not empty, carries
  over damage already in the source archive (reported), and has `--cancel` for an interrupted move;
  re-running it with the same target resumes, also after a stop between the rename into place and
  the final mark (it then only writes the mark), and `--cancel` is refused once the copy at the
  target is complete. A second `relocate` that started while the first was marking is refused. The
  old home also gets a `MOVED_TO` file naming the new home; a library opened on a home that has
  it and no registry fails with `library_moved` instead of starting an empty library there, and
  the final instruction is to keep `registry.sqlite3` and `MOVED_TO` when cleaning up. A moved library still reads; `read_paper` then returns the text with
  `read_not_recorded`. `doctor` adds the checks `library`, `relocation` and `dataset_owner`; it
  reports the marker and never writes one. A registry that knows datasets when 0008 runs derives
  its `library_id` from them (BLAKE2b over name, RAGFlow id and creation time), so a pre-upgrade
  backup restored after a rollback and upgraded again gets the same id and still owns the dataset;
  a registry without datasets gets a random id. Note for the production migration: whichever
  library first uses an unmarked dataset after 0008 marks it (there is no compare-and-set in
  RAGFlow), so no other home with a different id may know the production dataset at that moment
  (checked 2026-12-10: only the production registry does; copies of it derive the same id).
- **D10.** The shared state keeps the next free start and the start of the latest request; a
  process starts no earlier than its own interval after anyone's latest request, so libraries that
  configure different intervals for one key each keep their own spacing, and an interval of 0
  still waits out a 429 push. A `Retry-After` too long to wait in the request (over 120 s) is
  reported as a failed source and still pushes the shared slot (capped at 600 s), so the other
  processes pause too. A stored time more than 600 s ahead is treated as clock skew and
  reset; `search.min_interval_s` applies also to limiters created after the config is read.
- **D10, after the pilot (2026-12-11).** In the pilot, OpenAlex (no key) answered 68 searches and
  then refused with a long `Retry-After`; the push held its shared slot 600 s ahead, and every
  OpenAlex request of the next searches waited for it until the per-source cap
  (`search.per_source_timeout_s` + 60 s) cut it off: 273 failures with an empty error, each
  making its search take 80 s, one probe every ten minutes refused again. Now one source of a
  `search_online` call waits at most 60 s in all (its turn in the shared queue, a `Retry-After`,
  a back-off). A source that would wait longer fails at once with the reason (`rate_limited`,
  the queue length or the `Retry-After`) and takes no slot it would not reach in time, so it does
  not hold back other processes either; the push still applies. The cap stays as a backstop, and
  hitting it is reported as `timeout: no answer within N s`. The same bound covers
  `get_related_papers`, the other agent-facing provider call. `search.per_source_timeout_s` is
  now the request timeout of these calls' providers (it was only padding for the cap).
- **D10, review of that change (2026-12-11).** Every 429 is shared, also the one that ends a
  request (before, the refusal on the last attempt, long `Retry-After` included, was not). A
  stored time counts as clock skew only beyond 1,200 s: a queue behind a full 600 s pause had
  read as skew and erased the pause for everyone. When a call's 60 s are spent by its own earlier
  requests (OpenAlex's references take two), the next one is not sent and the reason is
  `timeout`, not a queue. The agent-facing calls build their providers in one place, with the
  owner's contact (`get_related_papers` had sent OpenAlex no `mailto`).
- **D10, the worker (2026-12-11, round 2 of that review).** A DOI fetch while OpenAlex is paused,
  by an earlier refusal or by its own, is an outage (`rate_limited`): the worker waits at most
  60 s, then puts the job back with the outage back-off (up to 600 s between attempts,
  `library.outage_max_attempts`), and does not fall over to Crossref. Falling over would archive
  the paper as metadata only, without OpenAlex's arXiv alias and open-access link, and the
  metadata-only fetch is retried only when someone asks again after
  `refetch_metadata_only_after_s`. Before, the worker waited out a stored pause (up to 600 s per
  job, holding every job behind it, then usually fell over anyway) and fell over at once on its
  own refusal. For a paused OpenAlex, `fetch_paper(wait=True)` now returns a pending receipt
  within its `wait_timeout_s`. A fetch that outlives the outage budget fails and is requeued when
  asked again after `refetch_failed_after_s`. The worker's arXiv calls (the resolve, direct or
  through a DOI's arXiv alias, and the version dates) and its Unpaywall lookup still wait out a
  stored pause, up to 600 s: arXiv has no other source to fall over to. So do the `audit` and
  `maintenance` lookups. `search.base.wait_deadline` states who waits how long.
- **D10, outages and attempts (2026-12-11, review cycle 5).** A job's outages are counted apart
  from its attempts (migration 0009, `jobs.outages`): an outage refunds its attempt and counts
  against `library.outage_max_attempts`, the job's own failures against `library.max_attempts`.
  Before, both budgets read one `attempts` counter, so a DOI fetch that had waited out five
  OpenAlex outages was parked as a permanent failure on its first transient error after the
  pause (an index job after an embedding outage likewise). An OpenAlex 402 ("budget exhausted")
  is an outage too, with a 600 s back-off, instead of falling over to Crossref.

## Phases and gates

| Phase | Content | Gate |
| --- | --- | --- |
| A. Wiring | D5; D7.1 and D7.2 in the skill. Until D1 is merged, each hypothesis uses its own project `<short-repo>.<RUN_TAG>-Hxx` (at most 64 characters) | a session finds `novelty-check-lib`, `literature-search` and `paper-note`; `doctor` is clean; the agent session's MCP server and the worker have the key, and Semantic Scholar answers through each of them at least once |
| B. Library (M3) | D1–D4, D6, D8–D10; tests, including several processes sharing one limiter (measured spacing at least the interval, a 429 back-off seen by all), a relocation (copy, path rewrite, a running process refusing writes to the old home) and refused datasets (another library's marker, no marker); docs; two review rounds per `AGENTS.md`; migrations 0008 and 0009 tried on a copy of the production registry | offline suite green; migration check on the copy; reviews closed |
| C. Skill | D7.3–D7.11 | reviewed the way the skill's earlier rounds were (cross-family, `codex exec`) |
| D. Pilot (live gate) | one reduced run on a real topic in a test library with its own config file (home and dataset), passed to the pilot session's MCP server and to its own worker as in the M2 gate; production is not touched. `N_IDEAS` 8, `N_HYPOTHESES` 2, `AUTONOMY` recorded, `STOP_AFTER` step 6 (D7.10), `CUTOFF` 2026-11-30, main session `sonnet` at effort `xhigh`, subagents `haiku` at `xhigh`: the pilot generates and screens hypotheses, runs the cross-family critique and the novelty checks, and writes no staged plans, no `gates.yaml` and no portfolio or budget (steps 7 and 8); no experiment is run. Because nothing is run, the local GPU does not constrain the domain-B profile; the screening's feasibility judgements assume the brief's `RESOURCES` (this host's CPU and GPU) unless the owner says otherwise; then a refresh run on the same B with a later cut-off | every proposal has its own claims, packet, review and report, with no collision; the audit is clean on every deliverable of steps 1–6; the ledger shows each task's sources; the problem inventory is saved as a dossier revision with its audit facts; the refresh run reads it, re-runs only the recorded queries plus new phrasings, shows the diff and saves the next revision. Recorded: wall clock and cost per step, tool calls, searches per source status (Semantic Scholar's answer rate among them), papers fetched and parsed, audit counts |

The production migrations (0008 and 0009, applied together on first open) need the owner's
approval and a backup first, as 0007 did. The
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
- **Recording the 5d critique in `novelty_reviews`**: rejected; `critique_log.md` holds it.
- **A Codex flavour** of the skill and the subagents: later, as for `novelty-check-lib`.

## Consequences

- Correctness: the records of different hypotheses cannot collide; every reference and every quote
  that carries a number in a deliverable is checked mechanically; coverage statements come from
  recorded searches, not from the session's memory; a second library can no longer index into
  another library's dataset.
- Cost: search work moves to the configured cheap model; each novelty check reads only its own
  proposal; when B repeats, the B survey, the most expensive step, is refreshed from its dossier
  instead of redone (both cross-domain projects so far, `neuroscience-nested-learning` and
  `computational_immunology_llm_optimizer_research`, target LLM optimizers); every paper is parsed
  and verified once for all runs.
- Provider limits hold across every library process that shares the home directory, at the
  price of requests waiting for each other: with Semantic Scholar at one request per 1.1 s,
  parallel scouts and sessions share at most about 54 requests a minute, and fewer are answered
  while Semantic Scholar throttles (fact 16).
- The first run pays for ingestion (about 45–50 s of GPU parsing per fetched paper).
- The library grows by one migration, three MCP tools (`get_search_ledger`, `get_dossier`,
  `list_dossiers`), four CLI commands (`audit`, `ledger`, `dossier`, `relocate`), one parameter on
  five novelty tools, one parameter on `search_online`, one output field on `get_paper`, one
  configuration key, a shared limiter and one subagent template; it loses the
  `RESEARCH_LIBRARY_HOME` override.
- The audit can say that a quote occurs in the parsed text and that a title matches; it cannot say
  that a paper supports a claim. That stays the session's judgement, as in ADR 0010.

## Decisions of the owner (2026-12-10)

1. The content model above: five layers, what stays outside the library, and the principles.
2. Evidence-type domain material (problem inventories, domain surveys) lives in the library as
   dossiers (D8), not in the skill repository; rule-type material stays in the skill's domain
   profiles.
3. D1: the hypotheses of a run are proposals inside the repository's project.
4. Domain labels `domain-b.<slug>` (the profile's slug) and `domain-a.<slug>` (named in the brief).
5. Semantic Scholar: the owner has an API key (exported in the shell); it stays a default source.
6. The pilot runs in a test library, not in production.
7. The skill gets no `.novelty/` fallback.
8. New requirements: the library's location is a setting the owner can choose and change (D9), and
   Semantic Scholar's limit of one request per second, cumulative across endpoints, is enforced
   (D10).
9. D9: the `RESEARCH_LIBRARY_HOME` override is removed; config files are the only selector.
10. D9: `relocate` prints the config change and leaves the config file to the owner.
11. D5: the Semantic Scholar key stays exported in `~/.bashrc`, not in `secrets.env`.

Added later (recorded in [the M3 handoff](../m3_handoff.md), section 2):

12. The pilot's topic: A = modern optimizer research, B = video or diffusion world models, the
    object to improve being the optimizer that trains them; local CPU and GPU only; no budget
    limit.
13. The pilot runs no experiment and stops after step 6 (screening, cross-family critique,
    novelty); steps 7 and 8 are not run. The skill's brief gets a stop-point field whose default
    is the whole workflow (D7.10). The single L4 no longer constrains the domain-B profile;
    feasibility in the screening assumes the brief's `RESOURCES` unless the owner says otherwise.
14. No `TEAM` or `HORIZON` in the skill: people and deadlines limit neither the screening nor the
    plans (D7.11).
15. The pilot's main session runs `sonnet` (Claude Sonnet 5.5) at effort `xhigh`; its subagents
    (`agents.search_model` and `agents.search_effort` in the test library's config) run `haiku`
    (Claude Haiku 5.5) at `xhigh`.
16. The pilot's `CUTOFF` is 2026-11-30 and it runs with `AUTONOMY`, so its problem inventory is
    saved as an unconfirmed dossier revision; after the owner has read it, the same text is saved
    with `--confirmed`; the refresh run then uses its own day as the cut-off.
17. The domain-B profile `video-world-models` is confirmed with one change: the base families are
    Muon and Shampoo/SOAP, and AdamW is neither a base nor a comparison. The minimum meaningful
    effect, endpoints, fairness rules and the way caps are derived (from the P1 run matrix) are
    confirmed as proposed; the caps are recomputed with the new bases.

Added on 2026-12-11, after the pilot run:

18. The domain-B profile's caps are `P0_CAP` 30 and `P1_CAP` 200 H100-class GPU-hours, set by the
    owner in place of the 35 and 850 derived from the run matrix. To fit 200, the profile's P1 runs
    one scale (about 100M) with five tuning runs and three confirmation seeds per branch; the trend
    across scales moves to P2. The typical design (one sham) then costs about 136–156 GPU-h for a
    Muon-family candidate and 166–196 for a Shampoo/SOAP one; a Shampoo/SOAP candidate's P0
    (about 25–31) straddles the new `P0_CAP` and is screened as "cost uncertain".
19. No `OPENALEX_API_KEY` for now; one may be added later. OpenAlex runs on the anonymous budget,
    and a run records what it does not answer as search gaps.
20. What the pilot and the refresh run collected moves into the production library after
    go-live (2026-12-11): paper metadata, the archived versions (fetched again by arXiv id and
    version label, so the archive and index are production's own), and the records that refer to
    them: observations, notes, the search ledger, novelty records, dossiers. Quotes are checked
    again against production's text. `scripts/m3_transfer.py` does it; `reports/m3_transfer.json`
    is its report. Jobs, index documents, the test dataset and the library id stay behind.
21. The refresh run is stopped (2026-12-11) after step 5c, at 2.5 hours. Its brief had
    `STOP_AFTER` 6, more than the gate needs: the refresh is judged on its step 2 (export the
    confirmed revision, re-run the recorded queries, save the next revision with the later
    cut-off). Steps 3–5 of the refresh repeated the pilot's work: survey A is not a dossier, so it
    could not be reused. What the refresh saved is kept and moves to production with the rest
    (decision 20); its files are copied with the pilot's.
22. The transfer is paused (2026-12-11) after its `papers` step and the re-download of the 116
    versions, before their parsing and before `copy`: the re-parse would hold every session's new
    fetches behind it for about 1.5 hours. The paused index jobs carry `error_code`
    `stopped_by_owner`; `reports/M3.md` says how to resume. The parse results of the test library
    cannot be moved into another library's dataset today; whether they should be is open.

## Open questions for the owner

1. ~~The pilot's topic and budget.~~ Answered on 2026-12-10 (decisions 12 and 13).
