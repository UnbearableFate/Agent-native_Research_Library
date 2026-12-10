# Novelty check records and the `novelty-check-lib` skill

Design and decisions: [ADR 0010](adr/0010-library-owned-novelty-check.md). Notes and dates it builds
on: [annotations.md](annotations.md).

The skill [`skills/novelty-check-lib`](../skills/novelty-check-lib/SKILL.md) is the owner's
`novelty-check` workflow rewritten around this library: the records that skill kept in
`.novelty/papers/*.md` and `.novelty/queries.md` are stored in the registry and reached through MCP
tools. It has its own name on purpose; `~/.claude/skills/novelty-check` (the file-based skill) is not
touched by anything in this repository.

The library stores, validates, verifies and exports. It does **not** judge novelty and does **not**
call an LLM: the claims, the evidence choice, the verdicts and the review are the agent's.

## Where each step triggers which tool

| Step of the skill | Who | Library call |
| --- | --- | --- |
| Start: what exists for this project? | main session | `get_novelty_state(project[, proposal_id])` |
| Decompose the idea into numbered claims with necessary conditions | main session | `save_claims(project, claims, proposal[, proposal_id])` |
| One search per claim, in parallel (≤ `agents.max_parallel_search`) | `literature-search` subagents on `agents.search_model` | `search_local`, `search_annotations`, `search_online(…, project, claim_id, purpose, cutoff_date)`, `get_related_papers`, `fetch_paper` |
| Summary notes for fetched papers | the same subagent | `save_annotation` (generated, never evidence) |
| Read the original of a key candidate | main session | `read_paper` / the archived PDF; `get_paper` for first public date and version dates |
| Record what the paper says and where | main session | `save_evidence(project, claim_id, paper_id, excerpt, locator, basis, form, version_id)` |
| Independent cross-family review | main session + the other family's CLI | `export_review_packet(project[, include_proposal=false])` → `review.txt` → `codex exec` / `claude -p` → `save_review(…)` (**this packet is sent to the other provider**) |
| Conclusion per claim | main session | `save_assessment(…)`; `export_novelty_report(project)` for the table and coverage block |

`project` is the name the user gives, else the repository directory name with every run of
characters outside `A-Za-z0-9._-` replaced by `-` (leading/trailing `-._` dropped). The CLI default
is the same rule (`research-library novelty state` in a repository uses it), so CLI and MCP name the
same project. Annotations and observations allow a wider label (spaces, `:`, `/`); novelty projects
do not.

**Several proposals in one project** (ADR 0011 D1). A calling skill that checks several hypotheses of
one run (cross-domain-ideation) passes a `proposal_id` of at most 20 characters (`R261210-H03`) to
every novelty call and numbers the claims `<proposal_id>.C<n>`. Proposals are keyed by (project,
proposal_id, revision); claim ids stay unique in the project, and a claim id that belongs to
another proposal is refused (`claim_in_other_proposal`) instead of being silently revised.
`get_novelty_state` returns the records of one proposal (default `""`, which is the standalone
behaviour) and a `proposals` index of all of them (revision, claims, latest verdicts, review
status); `export_review_packet` and `save_review` take the proposal the same way;
`export_novelty_report(project)` without a proposal is the run-level overview (one table with a
Proposal column, then the coverage of each proposal). Evidence, assessments and the ledger stay
keyed by (project, claim_id). CLI: `--proposal-id`.

## What the library records

- **Claims** (`novelty_claims`): kind (`mechanism` | `setup` | `finding`), hypothesis flag, text,
  necessary conditions. A changed claim becomes a new revision; evidence and assessments of an older
  revision are flagged stale. Nothing is deleted. The proposal text is stored the same way.
- **Queries** (`search_runs` with `project`, `claim_id` or `task_id`, `purpose`, window, cut-off date,
  per-source status, top hits). Searches attributed to a task (a survey perspective, a screen; ADR
  0011 D2) rather than a claim are not part of a proposal's state; read them with
  `get_search_ledger(project, task_prefix, claim_id, summary)` or `research-library ledger`. Written by `search_online` (also by `research-library search --online
  --project P`); the agent keeps no query log. The state has one entry per **(claim, query text,
  window)**: the same text searched with another window is another entry, so a success in one window
  never hides a failure in another. Per source an entry keeps the latest attempt and the latest
  answered run (`sources`); `sources_failed` are the sources whose latest attempt in that window
  failed (not searched there); `last_full_run` is the date from which every source ever asked in that
  window has an answered search (`null` while one never answered; a later run that asked fewer
  sources does not count as full). To continue an entry, search again with the same window; a search
  with other year filters is another entry and never advances this one. `purpose=unbounded` must not
  carry `year_from` nor a `year_to` before the cut-off year; assessment warnings read the recorded
  `window_from` / `window_to`, not the label.
- **Evidence** (`novelty_evidence`): excerpt, locator (section, page, equation, table, figure,
  algorithm, note), `basis` (`fulltext` needs an archived PDF and a locator; `abstract` is
  "abstract only"), `form` (`verbatim` or `paraphrase`), the claim revision, the date the author says
  the original was checked, and the `quote_state` below. No judgement lives here.
- **Assessments** (`novelty_assessments`): verdict (`prior_art` | `partial_overlap` |
  `no_equivalent_found` | `insufficient_evidence`), closest paper and place, covered conditions,
  what remains, what is unknown, cut-off date, coverage gaps, and `warnings`.
- **Reviews** (`novelty_reviews`): session and reviewer family, reviewer model and effort, status
  (`completed` | `not_completed`, with the reason) and the unresolved disagreements.

### Quote verification (the one thing the library adds beyond the old files)

For `form = verbatim` the library looks for the excerpt in the text it holds as a sequence of word
tokens (a decimal number is one token): it ignores case, whitespace, ligatures, punctuation and line
breaks, but must start and end on token borders, so "by 3" is not found in "by 37%". Signs and
comparison symbols (`< > = ≤ ≥ ≠ ± × %`, a `+` or `-` in front of a number; U+2212 counts as `-`) are
tokens, so "p > 0.05" is not found in "p < 0.05" and "+0.3" is not found in "−0.3". A hyphen at
the end of a line is tried both ways (joined: "optimi-⏎zation"; kept: "state-of-the-⏎art"), also across
chunk boundaries. Two reading orders of the chunks are tried (page/top, and page/column/top for
two-column papers). An ellipsis (`...`, `…`, `[...]`) splits the excerpt into parts that must each be
found, in order, each starting within 60 tokens of the end of the previous one (an ellipsis hides a
clause, not pages). Such a match is `verified` but marked: `quote_detail.elided_parts`, the evidence
flag `quote_elided`, "verified (elided …)" in the review packet. An ellipsis can hide a word such as
a negation, so elided quotes alone do not satisfy the "verified excerpt" warning. The row is stored on the version `read_paper` reads (the latest indexed version)
unless `version_id` is given; saving the same excerpt again returns the stored row. The result is
written only if the row did not change meanwhile, and a `pending` result never replaces `verified`
or `not_found`.

| `quote_state` | Meaning |
| --- | --- |
| `verified` | found in the stored abstract (basis `abstract`) or in the parsed text of the archived version; `quote_detail` lists the pages and whether the stated page matches |
| `not_found` | the text is there and the excerpt is not: a quote error, or a formula/OCR difference (the parsed text is MinerU output); look at the PDF |
| `pending` | not checked yet; `quote_detail.reason` is `not_indexed_yet`, `parse_failed`, `ragflow_unavailable`, `chunk_list_incomplete` (RAGFlow returned fewer chunks than were indexed: absence proves nothing), `index_unavailable` (this version's index cannot be read), `no_stored_abstract` (an abstract-basis quote and no abstract stored yet) or `verification_error`. Every one of these can pass, so it is re-checked when the version's index job finishes, when `save_assessment` runs, whenever `get_novelty_state` / an export is called, and by `research-library novelty verify`. The read-path re-check leaves a row whose last check needed RAGFlow and failed alone for 30 seconds (a hung RAGFlow costs one timeout per 30 s, not one per call); an unchanged result is not written again |
| `unverifiable` | final: too short to tell from a coincidence (< 15 normalised characters, or < 10 for a part of an elided quote) |
| `not_applicable` | `paraphrase`: the author's statement, never machine-checked |

`verified` means *the text occurs in the parsed text*, not that the paper supports the claim.
`basis = fulltext` is self-declared beyond the check that an archived PDF exists.

### Warnings on assessments

The library does not decide a verdict. `save_assessment` returns `warnings` when the stored records
do not support it. They are computed from the recorded facts, not from labels:

- `prior_art` / `partial_overlap`: no evidence for the closest paper on the *current claim revision*
  (imported rows and rows of an older revision do not count), abstract-only evidence, no `verified`
  verbatim excerpt (only elided ones do not count), excerpts that were not found, a first public
  date that is unknown, after the cut-off, or whose precision leaves it possibly after the cut-off;
- `no_equivalent_found`: no online search in which at least one source answered, or none with
  `window_from` empty (no start year) that reaches the cut-off year (`window_to` empty or later);
- a revised claim with no evidence for its current text.

Facts change after an assessment is saved (a quote gets verified or turns out not to be in the text,
an index finishes, a date arrives), so `get_novelty_state` and `export_novelty_report` recompute the
warnings of each latest assessment from the current records (`warnings`); the ones given when it was
saved stay as `warnings_at_save`. `save_assessment` re-checks pending quotes first. The report adds
one line per search window and source that failed.

## Importing the old `.novelty/` directories

```bash
research-library novelty import /path/to/repo/.novelty            # describe only (dry run)
research-library novelty import /path/to/repo/.novelty --apply    # write; --project NAME to rename
research-library novelty adopt "C1 / C4-related" C1 --project P    # attach imported rows to a claim
```

Read-only on the source; idempotent **per project** (a row's key is project, file, claim label and
bullet text, not its position, so importing into a second project adds that project's rows and
inserting a bullet adds one row). The report says what was added and what was already there. What
becomes of the old files:

- `papers/*.md` → a paper row and one **paraphrase** evidence row per bullet. The identifier is the
  first URL in the metadata block that names a paper (arXiv, DOI, OpenReview before any other),
  wherever it stands (`- Link:`, a markdown link, the authors line). What the old, model-written
  file claims never becomes shared paper metadata: the paper row is created **without title and
  authors** (the first fetch or search fills them; the old title stays on the evidence rows), and
  `First public:` is stored as kind `claimed_first_public`, which is shown but never used to pick
  the first public date. Basis is `abstract` when the metadata says it saw only the abstract or search
  snippets (`仅摘要`, "snippets only", `全文…：否`), `fulltext` when it says full text/verbatim (words
  inside URLs do not count), and the conservative `abstract` when it says neither. The check date is
  `Verified:` / `Verified on:` / `核实日期`; **a file that states none keeps it empty** (shown as "date
  unknown"). A claim label comes from a leading `[C3.1]` / `**C4b` of the bullet, else from its `##`
  heading, and is kept verbatim: labels collide across topics, so they are **not** turned into
  claim ids and the rows belong to no claim until `adopt` or a fresh `save_evidence`. Bullets before
  the first heading count as evidence only when they start with a claim label or a section
  reference; other lines there are metadata.
- `queries.md` → ledger rows (`mode = imported`, the window text kept, topic and cut-off from the
  headings). Supported layouts: tables whose header names the query column (date, source and
  window, claim and hits columns in any order; the date may come from the execution date above),
  `date | source | window | query | hits` lines, and `- query -> hits` bullets under a queries
  heading. Every row that could not be read is listed in `warnings`; free-text bullets are counted.
  Imported entries show their own window text and no source status.
- Records without a usable link are skipped and listed; usable files with no recognised evidence
  bullet are listed as `papers_without_evidence`. The cross-family review text is not imported.
  Of the owner's six `.novelty` directories at the time of writing, two (`latent-branch-recovery`,
  `latent-branch-recovery-smr`, free-form Chinese prose) yield queries but no evidence rows.
- No PDFs are fetched. Imported evidence is flagged `imported_unverified`; `get_novelty_state`
  summarises it per paper (`imported_unattached`) instead of listing every row.

## Setup

1. The registry migrates itself to version 7 the first time a process of this version opens it.
   **Back it up first for a production home** (`research-library backup`); migrations are forward-only.
2. `research-library install-agents` renders `paper-note` and `literature-search` into
   `~/.claude/agents` with `agents.search_model` / `agents.search_effort` (files it did not write are
   never overwritten). `agents.max_parallel_search` (default 3) is told to the skill.
3. Link the skill: `ln -s /path/to/repo/skills/novelty-check-lib ~/.claude/skills/novelty-check-lib`.
4. The cross-family reviewer needs the other family's CLI (`codex` for a Claude session, `claude` for
   a GPT session). Without it the skill records `not_completed` and says why.

## Limits

- Verdicts, evidence choice, models and review identity are self-declared by the calling agent; the
  library checks structure, archive presence, quotes and the same-family rule, not truth.
  `save_review` refuses `completed` when both families are the same; it cannot tell which model
  actually ran.
- Records are scoped by `project`, which is a label, **not** access control: any agent on this
  machine that names the project reads it. Backups contain it. No export module reads these tables;
  a test scans the passport and BibTeX files for novelty and note text (the PDF export copies
  archived papers and is not covered by that test).
- `search_online` sends the query text to the external indexes. The skill tells the agent to put
  public terms there, not the unpublished idea; nothing enforces it.
- **The cross-family review sends the review packet to the other model provider**: it contains the
  full proposal text, the claims and the excerpts (not the verdicts or notes). That is how the
  owner's workflow always worked; it is stated here and in the skill because it is the one place
  where unpublished claim text leaves the machine. `include_proposal=false` / `--no-proposal` drops
  the proposal text; recording `not_completed` is the way to decline.
- The first public date is the earliest reported public date, which may precede availability by
  days: arXiv `published` is the submission time and Crossref/OpenAlex dates can be issue dates. The
  report shows every reported public date when they differ. A claim cannot be retired once saved.
- A review can be skipped by an agent; only the skill's text forbids it. A `completed` review needs
  both families and refuses equal ones, but cannot prove which model answered.
- Claude Code only. A Codex flavour of the skill and the subagents is not provided.
- Search quality and the cheap model's judgement are not measured by the library; the main session
  verifies every candidate it judges.
- Verification waits for indexing (about 45–50 s of GPU parse per paper, one at a time).
