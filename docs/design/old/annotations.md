# Paper notes and first public dates

Design: [ADR 0009](adr/0009-paper-annotations.md). Novelty workflow built on it: ADR 0010.

## What a note is (and is not)

A note is a short, **model-written** summary of one paper, stored in the registry next to the
paper. It is *not evidence*: it is a model's reading, labelled `generated: true` everywhere it is
shown, and it never enters the RAGFlow evidence datasets. Every note carries

- `basis`: what it was written from: `fulltext` (the archived PDF), `abstract` or `metadata_only`.
  The library requires an archived PDF for `fulltext` and refuses the save otherwise
  (`basis_unsupported`); beyond that the value is **declared by the author, not verified**.
- `model` (and optional `agent`, `skill`, `project`, `task_id`): declared by the author.
- `revision` and `supersedes`: notes are append-only; saving a changed note for the same
  (paper, version, kind, agent, model) creates the next revision. Notes of different models coexist.

The library never writes a note and never calls an LLM. A subagent of your agent host does.

## The flow

```
fetch_paper / get_ingestion_status        receipt has note_request {needed: true, paper_id, version_id,
        │                                  pdf_path, subagent: {agent, model, effort}}
        ▼
main agent delegates to the `paper-note` subagent   (reminded by the optional hook)
        ▼
subagent reads the archived PDF (Read tool) ──► save_annotation(kind="summary", basis="fulltext", ...)
        ▼
get_paper → annotations · search_annotations
```

The PDF is archived within seconds of the fetch; the slow part (MinerU parsing and indexing) is not
needed, so a note exists long before the paper is searchable by passage. `note_request` is
`needed: false` when a summary note for that version already exists, when the paper has no archived
PDF, or when it was imported from a local file (private papers are never offered for summarising by a
hosted model).

Nothing forces the agent to follow the hint. `research-library capture-report` lists the archived
papers that still have no note (`papers_without_summary_note`).

## Setup

1. **Choose the model** in `config.yaml` (default `haiku`, effort `medium`):

   ```yaml
   agents:
     search_model: haiku      # alias (haiku | sonnet | opus | fable) or a full model id
     search_effort: medium
     notes_enabled: true
   ```

   The same setting drives the search subagents of the novelty-check skill (ADR 0010).
2. **Render the subagent definition** with that model: `research-library install-agents`
   (default target `~/.claude/agents`; never overwrites a file it did not write; `--dry-run`,
   `--force`). Re-run it after changing the config. `note_request.subagent` repeats the configured
   model so the main agent can also pass it per invocation; the Claude Code `Agent` tool accepts only
   aliases there, so a full model id works through the rendered definition only.
3. **Optional reminder hook** (Claude Code): merge the second `PostToolUse` block of
   [`integrations/claude/hooks.example.json`](../integrations/claude/hooks.example.json) into
   `settings.json`. It runs `research-library note-hint`, which prints one reminder when a note is
   still needed. It must stay synchronous: an `async` hook can only add context on the *next* turn.
   The hook is fail-open (any problem prints nothing and exits 0).
4. **Policy text**: merge the bullets in
   [`integrations/claude/CLAUDE.example.md`](../integrations/claude/CLAUDE.example.md).

## Tools and commands

| MCP tool | CLI |
| --- | --- |
| `save_annotation(paper_id, kind, content, basis, model, version_id?, basis_detail?, agent?, skill?, project?, task_id?, idempotency_key?)` | `research-library annotation save PAPER --model M --content-file f.json` |
| `search_annotations(query, kind?, basis?, project?, limit)` | `research-library annotation search QUERY` |
| `get_paper` (now returns `annotations`, `first_public_date`, `dates`, per-version `version_date`) | `research-library get PAPER` |

Search is keyword search (SQLite FTS5, `trigram` tokenizer, so Japanese and Chinese work); a term of
fewer than three characters, or a SQLite without FTS5, falls back to `LIKE`. Hits show `method`.
Semantic search over notes is not implemented.

### `summary` content (schema version 1)

`one_line` (≤200 chars), `problem` (≤600), `main_method` (≤1000) are required; optional
`key_claims[]` (≤12; each `text` ≤300, `kind` = result | method | assumption | limitation, optional
verbatim `quote` ≤300 and `locator`), `datasets_metrics[]` (≤8 strings of ≤120), `limitations`
(≤600), `language`. Unknown fields are rejected, control characters are removed, the whole note is
capped at 16 KiB. Quotes are **not verified** in this version.

## First public date and version dates

`get_paper` and `search_online` results carry `first_public_date`, `first_public_precision`
(`day` | `month` | `year`) and, in `get_paper`, `first_public_source` and every known date
(`dates`). Rules:

- Kinds that count as "public": `preprint_v1` (arXiv version 1) and `publication` (a provider's
  publication date). An OpenReview `cdate` (`submitted`) is shown but never counts: a double-blind
  submission is private until the decision.
- The result is the **earliest reported public date**: each public date says "public no later than
  the end of its period", and the earliest end wins (day precision beats month beats year on ties).
  A year-only 2017 date beats a day-precision 2018 date. It is only as good as the providers: an
  arXiv `published` is the v1 *submission* time (announcement follows 0–3 working days later) and
  Crossref/OpenAlex dates can be issue or cover dates, so the value can precede the day the paper
  could be read. Treat a date within days of a cut-off as uncertain; the novelty report lists every
  reported public date when they differ, and `save_assessment` warns when the date is unknown,
  after the cut-off, or imprecise enough to straddle it.
- Dates a provider reports are normalised (ISO, RFC 2822, epoch ms); placeholders such as `0001-01-01`
  are dropped. The latest report of one (source, kind) replaces its earlier one.
- Version dates: arXiv `published` (v1) and `updated` come with the paper; the date of **every**
  arXiv version comes from OAI-PMH (`arXivRaw`, one extra request per fetch,
  `library.arxiv_version_dates`). A failure leaves the dates unknown, never fails the fetch. Each
  archived version in `get_paper` has `version_date` (or `null`).
- Papers archived before this feature have no dates. `research-library refresh-dates [--limit N]
  [--dry-run] [--all]` asks the providers (arXiv ids; DOIs via OpenAlex then Crossref; Semantic
  Scholar ids) and fills them. It writes the registry and uses the network; run it with `--dry-run`
  first. OpenReview, URL and local papers are skipped.

## Limits

- Notes exist only when an agent follows the hint; the library only makes omissions visible.
- `basis`, `model` and quotes are self-declared; a cheap model's note can be wrong. The strong
  session must verify any paper it relies on.
- Claude Code only: Codex has no equivalent pinned subagent here; a Codex agent can still call
  `save_annotation` itself.
- `Read` cannot be limited to one directory by a subagent's `tools` list; add a permission rule
  `Read(<archive dir>/**)` if you want the note-writing subagent confined to the archive.
- Provider dates have different meanings (a venue date is not always a first public date); that is
  why each is stored with its source and kind.
