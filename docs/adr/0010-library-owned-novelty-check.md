# ADR 0010: novelty-check as a library-owned skill; its records live in the registry

Status: **implemented and merged to main 2026-12-10; the production registry was migrated to version 7 the same day (backup taken first) and the worker restarted on the new code**; see "As built" at the end for what differs from the text below. Builds on ADR 0009.

## Context

The owner's current `/novelty-check` skill keeps its working records in files under the project
root (`.novelty/papers/*.md`, `.novelty/queries.md`) and reaches the literature through whatever
web tools the session has. The owner wants the skill to be **provided by this repository and MCP**,
with those records stored in the library's database, so that they are queryable, shared, verifiable
against the archived PDFs, and tied to the same paper identities as everything else.

What the current skill requires, and therefore what the records must keep (taken from its text):

- numbered, independently judgeable claims (C1, C2…), each with the necessary conditions for an
  equivalent prior work; mechanism, setup and finding claims are told apart; untested findings are
  hypotheses;
- every executed query with source, window, execution date and main hits, so later runs can resume
  from the last execution date and must add at least one unseen phrasing per claim;
- for each verified paper: title, authors, stable link, **first public date**, the version checked
  and its date, "abstract only" when only the abstract was seen, the verification date, and short
  excerpts per claim with their location (section, page, equation or table);
- records hold **evidence only**, no judgement, so that they can be handed to a reviewer as is;
- a cross-family review (different model family from the session; the models, effort and unresolved
  disagreements are recorded; if it cannot be done, say "not completed" and why);
- a per-claim conclusion with one of four verdicts: *prior art*, *partial overlap*, *no equivalent
  found in this search*, *insufficient evidence*, plus cut-off date, sources, windows, coverage gaps.

## Decision

1. **The skill moves into this repository** as `skills/novelty-check-lib/SKILL.md` (owner's choice
   of name), rewritten around the MCP tools below. The owner's current skill
   (`~/agents/skill/novelty-check`) is not edited and nothing in this repository replaces or links
   over it; linking the library skill is an owner step (`ln -s … ~/.claude/skills/novelty-check-lib`).
2. **The `.novelty/` files become registry tables** (migration 0007). Evidence, claims, queries,
   assessments and review records are separate tables so that the evidence can be exported to a
   reviewer without the judgements and without generated notes (ADR 0009: generated ≠ evidence).
3. **Excerpts are verified by the library.** `save_evidence` stores the excerpt, the locator and the
   basis (`fulltext` | `abstract`). The library normalises whitespace/hyphenation and looks for the
   excerpt in the parsed text of the archived version: `quote_state` is `verified`, `not_found`
   (may be a formula or an OCR difference; labelled, never rejected), `unverifiable` (no parsed text
   exists) or `pending`; a worker step re-checks `pending` rows when the version's index finishes.
   This is the one place where the library adds integrity beyond what the files had.
4. **Paper-level fields come from the registry, not from the agent**: title, authors, stable
   identifiers, **first public date** (ADR 0009, M1), version label and date, access state
   (full PDF vs metadata only), archive digest. "Abstract only" is `basis = abstract` on the
   evidence row.
5. **Query records are written by the library.** `search_online` gains `project`, `claim_id` and
   `purpose` (`window` | `unbounded` | `citation` | `rephrase`) and records the window and
   the cut-off date next to the existing per-source status. `get_novelty_state` returns, per claim,
   the queries already run with their last execution date and says whether an unseen phrasing has
   been tried, so the "resume from the last date" and "at least one new phrasing" rules need no
   hand-kept file.
6. **Retrieval is delegated to subagents whose model is configurable** (`agents.search_model`,
   `agents.search_effort` in `config.yaml`; default `haiku` / `medium`; any alias or full model id the
   host accepts). One search subagent per claim may run in parallel; each does local-first search,
   online search, citation tracing, fetches the candidates worth verifying and writes their
   summary notes **with the same configured model**. The strong main session decomposes the claims,
   verifies the originals, writes evidence and the conclusion. The cross-family reviewer is set up
   exactly as the skill says today and is not covered by this setting.
7. **Review packet and review record.** `export_review_packet(project)` returns the proposal, the
   numbered claims with conditions, the candidate links and the evidence excerpts (with their
   `quote_state`), and nothing generated or judged; the skill writes it to `review.txt` for
   `codex exec` / `claude -p` as today. `save_review` records family, model, effort, status
   (`completed` | `not_completed`) and the unresolved disagreements.
8. **Scoping and privacy.** Claims and proposal text are unpublished ideas. Every novelty table
   carries `project`; tools return rows of the project asked for only; exports (`passport`, `pdfs`,
   BibTeX) never include them. `project` is an organisational label, **not an access control**: any
   agent on this machine that names the project can read it. The backup of the registry contains
   them, so a backup is as private as the registry.

## Tools (new; MCP and CLI share the service functions)

| Tool | When the skill calls it |
| --- | --- |
| `get_novelty_state(project)` | first step: existing claims, evidence (with staleness flags: newer version, abstract-only, claim revised), queries with last run date, configured subagent model/effort |
| `save_claims(project, claims[], proposal?)` | after decomposing the proposal; append-only revisions |
| `search_online(..., project, claim_id, purpose, year_from, year_to)` (extended) | every online query; the library records it |
| `fetch_paper(...)` (extended, ADR 0009) | for the candidates worth verifying; returns `note_request` incl. model/effort |
| `save_annotation(...)` (ADR 0009) | search subagent writes the summary note (generated) |
| `read_paper(...)` / the archived PDF | main session verifies the original |
| `save_evidence(project, claim_id, paper_id, version_id, excerpt, locator, basis)` | replaces writing `.novelty/papers/` |
| `export_review_packet(project, claim_ids?)` / `save_review(...)` | cross-family review step |
| `save_assessment(project, claim_id, verdict, closest_paper_id, locator, covered, remaining, unknown, cutoff_date, coverage_gaps)` | the conclusion table |
| `export_novelty_report(project)` | draft of the conclusion table and the coverage block (queries, windows, sources, review status) from the records; the narrative is still written by the session |

## Schema draft (migration 0007, forward-only)

```sql
CREATE TABLE novelty_claims (
    project TEXT NOT NULL, claim_id TEXT NOT NULL, revision INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('mechanism','setup','finding')),
    hypothesis INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL, conditions_json TEXT NOT NULL,
    agent TEXT, model TEXT, created_at TEXT NOT NULL,
    PRIMARY KEY (project, claim_id, revision)
);
ALTER TABLE search_runs ADD COLUMN project TEXT;
ALTER TABLE search_runs ADD COLUMN claim_id TEXT;
ALTER TABLE search_runs ADD COLUMN purpose TEXT;
ALTER TABLE search_runs ADD COLUMN window_from TEXT;
ALTER TABLE search_runs ADD COLUMN window_to TEXT;
ALTER TABLE search_runs ADD COLUMN cutoff_date TEXT;
CREATE TABLE novelty_evidence (
    evidence_id TEXT PRIMARY KEY, project TEXT NOT NULL, claim_id TEXT NOT NULL,
    claim_revision INTEGER NOT NULL,
    paper_id TEXT NOT NULL REFERENCES papers(paper_id),
    version_id TEXT REFERENCES versions(version_id),
    basis TEXT NOT NULL CHECK (basis IN ('fulltext','abstract')),
    excerpt TEXT NOT NULL, locator_json TEXT NOT NULL,       -- section / page / equation / table
    quote_state TEXT NOT NULL CHECK (quote_state IN ('pending','verified','not_found','unverifiable')),
    quote_checked_at TEXT, agent TEXT, model TEXT, created_at TEXT NOT NULL
);
CREATE TABLE novelty_assessments (
    assessment_id TEXT PRIMARY KEY, project TEXT NOT NULL, claim_id TEXT NOT NULL,
    claim_revision INTEGER NOT NULL,
    verdict TEXT NOT NULL CHECK (verdict IN
        ('prior_art','partial_overlap','no_equivalent_found','insufficient_evidence')),
    closest_paper_id TEXT REFERENCES papers(paper_id), locator_json TEXT,
    covered_json TEXT, remaining_json TEXT, unknown_json TEXT,
    cutoff_date TEXT, coverage_gaps TEXT, agent TEXT, model TEXT, created_at TEXT NOT NULL
);
CREATE TABLE novelty_reviews (
    review_id TEXT PRIMARY KEY, project TEXT NOT NULL,
    reviewer_family TEXT, reviewer_model TEXT, effort TEXT,
    status TEXT NOT NULL CHECK (status IN ('completed','not_completed')),
    reason TEXT, unresolved_json TEXT, created_at TEXT NOT NULL
);
```

All rows are append-only; a changed claim gets a new revision, and evidence or assessments that
refer to an older revision are flagged stale by `get_novelty_state`.

## Milestones

1. **M1 (the first request)**: ADR 0009 (generated summary notes) + **first public date and version
   dates** + the model setting + `note_request` + the subagent snippets rendered from config.
2. **M2**: this ADR: claims, query attribution, evidence with verification, review packet/record,
   assessments, state and report tools, the library-owned skill, an importer for existing
   `.novelty/` directories (optional), then one real `/novelty-check` run on a real proposal as the
   live gate, with review rounds per `AGENTS.md`.

## Consequences and limits

- The library does not judge novelty and does not call an LLM; verdicts are the session's, stored
  with their evidence and coverage so they can be audited.
- `quote_state = verified` means the text was found in the **parsed** text, which is MinerU output
  (formulas and tables may differ from the PDF); `not_found` is a flag, not proof of a wrong quote.
- Evidence needs the paper to be fetched; a paper without a PDF can only carry `basis = abstract`.
- Verification of many candidates is bounded by the parse queue (about 45–50 s per paper, one at a
  time); evidence can be saved immediately and is verified later (`pending`).
- Parallel search subagents increase provider load (arXiv, OpenAlex, Semantic Scholar throttle);
  the existing per-source status reports throttling, but N-way parallelism is not yet measured.
- Quality of a cheap model's notes and searches is not measured by the gates; a hand-checked
  sample goes into the report, and the strong session still verifies every judged candidate.
- The Claude Code `Agent` tool takes only the aliases (`haiku`, `sonnet`, `opus`, `fable`) per
  invocation; a full model id works only through the rendered subagent definition.
- Claude Code only in v1; a Codex flavour of the skill is a later step.

## Decisions of the owner (were open questions)

1. Name: **`novelty-check-lib`**; the owner's `novelty-check` stays as is.
2. Existing `.novelty/` directories: **import** (`research-library novelty import`), starting with
   `neuroscience-nested-learning/.novelty`.
3. The project defaults to **the repository directory name**.

## As built (2026-12-10)

Differences from, and additions to, the text above:

- **Ledger.** The state has one entry per (claim, query text, window), with the latest attempt and
  the latest answered run per source. `last_full_run` is the date from which every source ever
  asked in that window has an answered search; a failure in one window is never hidden by a success
  in another, and a run that asked fewer sources is not "full". Imported rows keep their legacy
  window text. `purpose=unbounded` may not carry `year_from`; `local` was dropped from the purposes.
- **Warnings** on `save_assessment` are computed from recorded facts (window columns, per-source
  status, claim revision, quote checks, first public date against the cut-off), not from labels.
  Round 2: they are recomputed from the current records whenever the state or report is read
  (`warnings_at_save` keeps the original), `save_assessment` re-checks pending quotes first, and
  `purpose=unbounded` must also reach the cut-off year (`year_to`).
- **Quote verification.** Token-boundary matching with both hyphen readings, two chunk reading
  orders, ordered elided parts (at most 60 tokens apart, flagged `quote_elided`, not enough alone for
  the verified-excerpt warning), signs and comparison symbols as tokens; one version choice shared with `read_paper` (the latest indexed
  version); conditional (compare-and-set) writes; retryable causes stay `pending` with a reason and
  are re-checked on index completion, on `save_assessment` and on state/export calls (with a 30 s
  back-off for causes that need RAGFlow); `save_evidence` is idempotent
  and never raises from the check. The worker hook lists each version once and stops at the first
  RAGFlow failure.
- **Importer.** Idempotent per project, claim labels from inline `[Cx]`, unknown check dates stay
  empty, markdown links and Chinese metadata, three query-log layouts, warnings for every unread
  line. Imported title and claimed first public date never become shared paper metadata (the paper
  row is created without them; the date is kind `claimed_first_public`).
- **Review packet.** `export_review_packet(include_proposal=false)`; the skill, tool descriptions
  and `docs/novelty.md` say plainly that the cross-family review sends the packet to the other
  provider. Decided by the owner on 2026-12-10: the default stays as it is (the packet includes the
  proposal text); `include_proposal=false` / `--no-proposal` remains available per project.
- **Not done / known limits.** Two of the owner's six `.novelty` directories are free-form prose
  and import queries but no evidence; a claim cannot be retired; the review step can be skipped by an
  agent (only text forbids it); notes, evidence, verdicts and review identity are self-declared.
  Live results: `reports/m2_live*.json` and the review reports under `reports/DOING/code_review/`.
- **Live gate and reviews.** Two review rounds (`be587ec`, `9de8b2e`); the round-2 fixes (`e5162fc`)
  are covered by tests (942 offline) and a mutation script, but were not re-reviewed (two rounds per
  cycle). Live gate, frozen worktree at `e5162fc`: run 1 on the earlier skill text
  (`reports/m2_live_run1.json`) failed three checks because the agent skipped the review and report
  steps; run 2 (`reports/m2_live.json`, 36/36 checks) is one real Claude Code session (main
  `claude-sonnet-5-5`, subagents `claude-haiku-5-5`) on a public example idea: 7 attributed
  searches, 5 verified verbatim quotes and 1 paraphrase (none pending or not found), a completed
  cross-family review by `codex` / `gpt-6.2-sol` (high), assessments with no warnings, and a report
  draft. Semantic Scholar answered none of the 7 searches (HTTP 429, no API key); the ledger and the
  report show it ("NOT searched there", 7 warnings). One run on one idea is a functional check, not
  a measure of how reliably an agent follows the skill.
