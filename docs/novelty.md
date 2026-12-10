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
| Start: what exists for this project? | main session | `get_novelty_state(project)` |
| Decompose the idea into numbered claims with necessary conditions | main session | `save_claims(project, claims, proposal)` |
| One search per claim, in parallel (≤ `agents.max_parallel_search`) | `literature-search` subagents on `agents.search_model` | `search_local`, `search_annotations`, `search_online(…, project, claim_id, purpose, cutoff_date)`, `get_related_papers`, `fetch_paper` |
| Summary notes for fetched papers | the same subagent | `save_annotation` (generated, never evidence) |
| Read the original of a key candidate | main session | `read_paper` / the archived PDF; `get_paper` for first public date and version dates |
| Record what the paper says and where | main session | `save_evidence(project, claim_id, paper_id, excerpt, locator, basis, form)` |
| Independent cross-family review | main session + the other family's CLI | `export_review_packet(project)` → `review.txt` → `codex exec` / `claude -p` → `save_review(…)` |
| Conclusion per claim | main session | `save_assessment(…)`; `export_novelty_report(project)` for the table and coverage block |

`project` is the name the user gives, else the repository directory name. The CLI default is the
same rule (`research-library novelty state` in a repository uses the repository's directory name).

## What the library records

- **Claims** (`novelty_claims`): kind (`mechanism` | `setup` | `finding`), hypothesis flag, text,
  necessary conditions. A changed claim becomes a new revision; evidence and assessments of an older
  revision are flagged stale. Nothing is deleted. The proposal text is stored the same way.
- **Queries** (`search_runs` with `project`, `claim_id`, `purpose`, window, cut-off date, per-source
  status, top hits). Written by `search_online`; the agent keeps no query log. In the state each
  query shows `last_run`, **`last_full_run`** (the latest run in which no source failed; resume from
  there) and `sources_failed` (the sources that failed on the *latest* run: that window was not
  searched there, whatever an older run achieved).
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

For `form = verbatim` the library looks for the excerpt in the text it holds, ignoring case,
whitespace, hyphenation, ligatures and typographic quotes, across chunk boundaries:

| `quote_state` | Meaning |
| --- | --- |
| `verified` | found in the stored abstract (basis `abstract`) or in the parsed text of the archived version; `quote_detail` lists the pages and whether the stated page matches |
| `not_found` | the text is there and the excerpt is not: a quote error, or a formula/OCR difference (the parsed text is MinerU output); look at the PDF |
| `pending` | the version has no parsed text yet, or RAGFlow was unreachable; re-checked automatically when the version's index job finishes (`research-library novelty verify` does it by hand) |
| `unverifiable` | too short to tell from a coincidence (< 15 characters), no stored abstract, the parse failed, or RAGFlow returned fewer chunks than were indexed (absence proves nothing) |
| `not_applicable` | `paraphrase`: the author's statement, never machine-checked |

`verified` means *the text occurs in the parsed text*, not that the paper supports the claim.
`basis = fulltext` is self-declared beyond the check that an archived PDF exists.

### Warnings on assessments

The library does not decide a verdict. `save_assessment` returns `warnings` when the stored records
do not support it: the closest paper has no evidence on that claim, its evidence is abstract-only,
some of its excerpts were not found, `no_equivalent_found` without any recorded online search or
without an `unbounded` (any start year) mechanism search, or a revised claim with no evidence.
`export_novelty_report` repeats them.

## Importing the old `.novelty/` directories

```bash
research-library novelty import /path/to/repo/.novelty            # describe only (dry run)
research-library novelty import /path/to/repo/.novelty --apply    # write; --project NAME to rename
research-library novelty adopt "C1 / C4-related" C1 --project P    # attach imported rows to a claim
```

Read-only on the source; idempotent (a row's key is its file, position and text). What becomes of
the old files:

- `papers/*.md` → a paper row (identifier from the `Link:` line; `First public:` becomes a dated
  fact of kind `preprint_v1`/`publication` from source `novelty-import`) and one **paraphrase**
  evidence row per bullet. Basis is `abstract` when the file says it saw only the abstract or search
  snippets (`仅摘要`, "snippets only", …), `fulltext` when it says full text/verbatim, and the
  conservative `abstract` when it says neither. A section locator such as `(Sec. 3.2, Eq. 1)` is
  kept as a free-text `note`. Rows keep their old claim label (`C1 / C4-related`, `H05-C2`, …)
  verbatim: labels collide across topics, so they are **not** turned into claim ids and the rows
  belong to no claim until `adopt` or a fresh `save_evidence`.
- `queries.md` → ledger rows (`mode = imported`, the window text kept, topic and cut-off from the
  headings). They count as runs with no failed source.
- Records without a usable `Link:` are skipped and listed. The cross-family review text is not
  imported.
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
  machine that names the project reads it. Backups contain it. Passport, BibTeX and PDF exports
  never read these tables (guarded by a test).
- `search_online` sends the query text to the external indexes. The skill tells the agent to put
  public terms there, not the unpublished idea; nothing enforces it.
- Claude Code only. A Codex flavour of the skill and the subagents is not provided.
- Search quality and the cheap model's judgement are not measured by the library; the main session
  verifies every candidate it judges.
- Verification waits for indexing (about 45–50 s of GPU parse per paper, one at a time).
