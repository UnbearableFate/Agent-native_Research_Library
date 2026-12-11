# ADR 0009: paper annotations (agent-authored notes next to the evidence)

Status: **M1 implemented and merged to main 2026-12-10** (live check `reports/m1_live.json`; the
text below records the decisions, and "As built" in item 8 lists where the code differs from the
original draft). Revised 2026-12-10 after
the owner decided that `/novelty-check` becomes a library-owned skill: the idea-side records moved
to [ADR 0010](0010-library-owned-novelty-check.md); this ADR keeps the generated notes, the paper
dates and the model setting (milestone M1).

## Context

The owner wants a cheap model to write a short summary note of a paper *when it is fetched*, so the
paper is useful (searchable, comparable) before the slow part of ingestion has finished. Later the
same store should hold what `/novelty-check`-style skills extract: the claims and main method of
each paper found, and a verdict per claim of the user's idea against each paper.

Facts that shape the design:

- Full parsing is the bottleneck: MinerU does one document at a time (~45–50 s per paper) and
  papers queue behind each other, so the parsed text may be minutes to hours behind the fetch.
  The **archived PDF**, however, exists within seconds of the fetch (`read_paper` already says
  "read the archived PDF directly" while the index is pending).
- The library calls no paid LLM and sends no paper text anywhere (plan constraint). The cheap model
  therefore has to run in the **agent host** (a subagent), not inside the library or its worker.
- A hook can capture, remind and verify, but cannot author a note; and nothing can force an agent to
  follow a policy. The library can only make the right thing easy and the omissions visible.
- Notes are LLM output derived from untrusted PDFs. They are not evidence, and must never be
  presented as source text (ADR 0004 spirit: fetched ≠ read ≠ cited; generated ≠ source).

## Decision

1. **The library stores, validates, labels and finds notes; it never writes them.** No LLM client is
   added to the library, the worker or the MCP server.
2. **Notes are an append-only registry table** (`annotations`, migration 0006), kept out of the
   RAGFlow evidence datasets. Every row is `generated`. Revisions and notes by different agents
   coexist; nothing is overwritten. Saves are idempotent.
3. **`basis` says what the note was written from**: `fulltext` | `abstract` | `metadata_only`.
   It is self-declared by the author and shown wherever a note is shown. The library checks what it
   can: `fulltext` needs an archived version of the paper (otherwise the save is refused with
   `basis_unsupported`); `metadata_only` is accepted for papers without a PDF. It does **not**
   claim to know the author really read the PDF; results say `basis_declared`, not `basis_verified`.
4. **Fetch-time trigger = a hint in the `fetch_paper` receipt, plus an optional hook reminder.**
   The receipt gains `note_request` when no note of the current schema exists for that version:
   `{needed: true, paper_id, version_id, pdf_path, abstract_available, kind: "summary", how: "..."}`.
   Repeated fetches of a paper that already has a note get `needed: false`, so the cheap model is
   not run twice. `research-library capture-report` gains a line "fetched papers without a note",
   which makes missed notes visible instead of silent.
5. **The author is a cheap subagent whose model is configured, not fixed.** `config.yaml` gets
   `agents.search_model` (default `haiku`; an alias or any model id the host accepts) and
   `agents.search_effort` (default `medium`). The same setting drives the search subagents of the
   novelty-check skill (ADR 0010), so notes and searches use one model. The setting reaches the
   host in two ways: `note_request` carries `subagent: {model, effort}` for the main agent to pass
   per invocation, and `research-library install-agents` renders
   `~/.claude/agents/paper-note.md` (and `literature-search.md`, ADR 0010) with the same `model:`
   and `effort:` as the fallback when the caller forgets to pass them. Per invocation, the Claude
   Code `Agent` tool accepts only the aliases; a full model id works only through the rendered
   definition. The subagent's `tools` are limited to `mcp__research-library__get_paper`,
   `mcp__research-library__read_paper`, `mcp__research-library__save_annotation` and `Read`. The
   main agent delegates with only the paper id; the subagent reads the archived PDF directly from
   `pdf_path` (title block, abstract, introduction, method overview, results summary), writes the
   note and calls `save_annotation`. It has no Bash, web or write tools, so a prompt injected
   through a PDF can at worst produce a bad, labelled note. `Read` cannot be limited to one
   directory by the `tools` list alone; the residual risk is a note that quotes some other local
   file, which stays in the local registry and is labelled generated. An owner who wants it closed
   adds a `Read(<archive dir>/**)` permission rule.
6. **Notes are searchable by structure and keywords first** (SQLite FTS5 with the `trigram`
   tokenizer, so Japanese/Chinese text works; checked on this host's SQLite 3.53). Semantic search
   over notes is a later, separate dataset and is not part of v1.
7. **The owner's current `/novelty-check` skill is not edited.** ADR 0010 replaces it with a skill
   shipped by this repository; until the owner switches, the hook example and the snippets are the
   way to wire notes into the old one.
8. **Papers get a first public date and version dates** (needed by novelty-check, which judges
   priority by the first public version). arXiv gives `published` (version 1) and `updated` (latest
   version) in the API the library already calls; the dates of intermediate versions come from the
   arXiv OAI-PMH `arXivRaw` record (host `oaipmh.arxiv.org/oai`; checked live). OpenReview, Semantic
   Scholar, OpenAlex and Crossref supply their own dates. `get_paper` returns them. Papers already
   in the library have no date: `research-library refresh-dates` fills them from the providers
   (network, writes the registry); running it on the production library needs the owner's go-ahead,
   like the migration itself.

   **As built** (differs from the first draft, which said "the earliest date any provider reports"
   and a `versions.version_date` column):
   - Every reported date is stored in `paper_dates(paper_id, source, kind, detail, date,
     precision, observed_at)`; `papers.first_public_date/_source/_precision` is derived from it and
     the per-version date is computed on read (arXiv `arxiv_version` rows, label `vN`).
   - Only dates of *public* kinds count (`preprint_v1`, `publication`). OpenReview's `cdate`
     (submission, often private for months) and arXiv later-version dates do **not** make a paper
     "first public".
   - The pick is the date with the **earliest latest-possible day** (a partial date `2021` means "by
     2021-12-31"); on a tie the more precise date wins. So `2021-03-05` beats `2021`, and `2020`
     beats `2021-03-05`. Placeholder dates (`0001-01-01`) are rejected.
   - Dates are partial-date aware (`year`, `month`, `day` precision) and the precision is returned.

## Schema draft (migration 0006, forward-only)

```sql
CREATE TABLE annotations (
    annotation_id   TEXT PRIMARY KEY,            -- BLAKE2b of idempotency_key
    idempotency_key TEXT NOT NULL UNIQUE,        -- (paper, version, kind, author, content digest) by default
    paper_id        TEXT NOT NULL REFERENCES papers(paper_id),
    version_id      TEXT REFERENCES versions(version_id),   -- NULL only for metadata_only notes
    kind            TEXT NOT NULL,               -- 'summary' now; 'claims', 'idea_assessment' later
    schema_version  INTEGER NOT NULL,
    revision        INTEGER NOT NULL,            -- per (paper, version, kind, agent, model)
    supersedes      TEXT REFERENCES annotations(annotation_id),
    basis           TEXT NOT NULL CHECK (basis IN ('fulltext','abstract','metadata_only')),
    basis_detail    TEXT,                        -- e.g. 'pages 1-6'
    content_json    TEXT NOT NULL,               -- validated per (kind, schema_version); <= 16 KiB
    generated       INTEGER NOT NULL DEFAULT 1 CHECK (generated = 1),
    agent TEXT, model TEXT, skill TEXT, project TEXT, task_id TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX annotations_paper ON annotations(paper_id, kind, created_at);
ALTER TABLE papers ADD COLUMN first_public_date TEXT;       -- derived from paper_dates
ALTER TABLE papers ADD COLUMN first_public_source TEXT;
ALTER TABLE papers ADD COLUMN first_public_precision TEXT;
CREATE TABLE paper_dates (                                  -- every reported date, with its meaning
    paper_id TEXT NOT NULL REFERENCES papers(paper_id), source TEXT NOT NULL, kind TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '', date TEXT NOT NULL, precision TEXT NOT NULL,
    observed_at TEXT NOT NULL, PRIMARY KEY (paper_id, source, kind, detail)
);
CREATE INDEX annotations_project ON annotations(project);
-- Keyword search (kind + flattened text); rebuilt from annotations, so it is derived data.
CREATE VIRTUAL TABLE annotations_fts USING fts5(
    text, annotation_id UNINDEXED, kind UNINDEXED, tokenize = 'trigram'
);
```

A note is never updated or deleted: a correction is a new row with `supersedes` set, and readers
see the newest revision per (agent, model) by default (`include_history=true` shows the rest).

### `summary` content (schema_version 1)

```json
{
  "one_line": "<= 200 chars",
  "problem": "<= 600 chars",
  "main_method": "<= 1000 chars",
  "key_claims": [
    {"text": "<= 300 chars", "kind": "result|method|assumption|limitation",
     "quote": "optional, <= 300 chars, copied from the paper", "locator": "optional, e.g. 'p. 4' or 'Table 2'"}
  ],
  "datasets_metrics": ["<= 8 short strings"],
  "limitations": "<= 600 chars",
  "language": "en|ja|zh|..."
}
```

At most 12 claims; unknown fields are rejected; all strings are plain text. Quotes are **not
verified in v1** (`quote_verified: null`, "not checked"). A later step can check them against the
parsed text once the index exists; until then they are labelled as unverified.

## Tools (MCP and CLI; same service functions)

| Tool | Purpose |
| --- | --- |
| `save_annotation(paper_id, kind, content, basis, version_id?, basis_detail?, model, agent?, skill?, task_id?, project?, idempotency_key?)` | validate, size-cap, check `basis` as above, store; returns the row id and whether it was a duplicate |
| `search_annotations(query, kind?, basis?, project?, limit)` | FTS5 keyword search; every hit shows `generated: true`, `basis`, `model`, `paper_id`, `created_at` |
| `get_paper` (extended) | adds `annotations`: newest revision per author, each marked generated, with `basis` |
| `fetch_paper` (extended) | adds `note_request` to the receipt (see Decision 4) |
| claims, evidence, assessments, reviews | moved to ADR 0010 (milestone M2) |

Retrieved notes are returned inside a structure that carries `generated: true` and the note that
they are data; the skill text says the same.

## Claude Code mechanics (checked against the Claude Code documentation on 2026-12-10)

- Subagent files accept `name`, `description`, `tools`, `model` (`haiku`, `sonnet`, `opus`, `fable`,
  a full model id or `inherit`), `effort`, `maxTurns` and others; unknown fields are ignored. `tools`
  may name MCP tools as `mcp__<server>__<tool>`. Subagents inherit the session's MCP servers.
- A `PostToolUse` hook can match one MCP tool (`mcp__research-library__fetch_paper`) and inject text
  for the model with `{"hookSpecificOutput": {"hookEventName": "PostToolUse", "additionalContext":
  "..."}}`. The existing capture hook is `async` and would deliver such text only on the *next*
  turn, so the reminder hook is a separate, **synchronous** entry. It runs
  `research-library note-hint`, which reads the event on stdin, prints the reminder only when the
  receipt says `note_request.needed`, never blocks and exits 0 on any error (fail-open).
- Skills can fork a subagent (`context: fork`, `agent:`), but a skill's `model:` applies only when
  the user types the skill, so the model is pinned in the **subagent definition**, not in the skill.
- These are documentation facts, not yet exercised on this host; the live run in M1 does that.

## Milestones

1. **M1 (this request)**: migration 0006 (`annotations`, FTS, first public date, version dates);
   provider dates persisted on fetch and search; `get_paper` returns dates and annotations;
   `save_annotation`, `search_annotations`; `fetch_paper.note_request`; the `agents.*` setting;
   `research-library install-agents`, `note-hint`, `refresh-dates`; the `paper-note` subagent, hook
   and CLAUDE.md snippets; a `capture-report` line; docs; tests (validation limits, idempotency,
   revisions, basis rules, FTS incl. Japanese, receipt hint on/off, date precedence per provider,
   migration on a populated registry copy); mutation checks of the new guards; one live run (fetch a
   paper, a subagent with the configured model writes the note, a second MCP process sees it);
   review round(s) per `AGENTS.md`.
2. **M2**: the novelty workspace and the library-owned skill ([ADR 0010](0010-library-owned-novelty-check.md)).

## Consequences and limits (to be stated in the report)

- Notes exist only if the agent follows the hint; there is no enforcement, only visibility.
- `basis` and `model` are self-declared. A note says `fulltext` because its author said so.
- Claude Code only in v1: Codex has no equivalent pinned cheap subagent here; a Codex agent can
  still call `save_annotation` itself.
- Cheap-model cost and quality are the host's, not the library's; the note quality is not measured
  by the library gates (a small hand-checked sample goes in the report).
- The PDF the subagent reads is the archived, public-or-owner's own copy; nothing is sent by the
  library. Whether the host sends PDF text to its model provider is the host's behaviour, as it
  already is for any `Read` of a PDF. Private imported PDFs should not be summarised by a hosted
  model unless the owner says so; the `note_request` therefore carries `needed: false,
  reason: "imported_private"` for papers added through `research-library import`.

## Open questions for the owner

1. Fetch-time source: **archived PDF read directly (recommended)**, abstract only, or wait for the
   parsed text. Reading the PDF gives a real `fulltext` note within about a minute of the fetch.
2. Note fields above: add or drop anything? (Section summaries and figures are left out on purpose.)
   Which default for `agents.search_model` / `search_effort`? (proposed: `haiku` / `medium`)
3. Hook: add a `PostToolUse` reminder on `fetch_paper` (recommended), or rely on the skill text?
4. Private PDFs: skip notes for `import`ed papers (recommended), or allow them?
