# Agent-native Research Library

A shared, durable paper archive and search service for coding/research agents (Claude Code,
Codex, anything that speaks MCP or shell). Agents **search**, **fetch**, **read** and **cite**
papers through one gateway; every fetch is archived (content-addressed PDF + registry) and
indexed (RAGFlow + MinerU + SPECTER3) inside the service, so capture does not depend on agent
compliance.

```
agent ──MCP/CLI──> research-library ──> registry (SQLite)  archive/ (PDF, BLAKE2b)
                        │                      ▲ durable job queue + worker
                        ├── online search: arXiv · OpenAlex · Semantic Scholar · Crossref · OpenReview · Unpaywall
                        └── RAGFlow v1.1.0 ── MinerU (parse) ── SPECTER3-base adapter (GPU, 1024-d)
```

Design notes and phase gates: [`docs/design/research-library-development-plan.md`](docs/design/research-library-development-plan.md)
(non-authoritative; deviations are in [`docs/adr/`](docs/adr/)). Evidence: [`reports/`](reports/).

## Contents

- [What is implemented](#what-is-implemented)
- [Status and known limits](#status-and-known-limits)
- [Getting started with the MCP server](#getting-started-with-the-mcp-server)
- [CLI cheat sheet](#cli-cheat-sheet)
- [Installing the stack (blank host)](#installing-the-stack-blank-host)
- [What it guarantees (and what it does not)](#what-it-guarantees-and-what-it-does-not)
- [Layout](#layout) · [Development](#development) · [Further reading](#further-reading)

## What is implemented

**Discover** — `search_online` queries arXiv, OpenAlex, Semantic Scholar, Crossref and OpenReview
(Unpaywall resolves open-access PDFs) and reports a per-source status: a source that failed or was
throttled is reported as *failed*, never as searched. `get_related_papers` returns depth-1 citation
neighbours (references / citations).

**Fetch and archive** — `fetch_paper` takes an arXiv ID, DOI, OpenReview id or an approved URL and
returns a durable receipt. The PDF is downloaded under SSRF-safe rules (HTTPS only, public IPs
only, approved hosts for caller-supplied URLs, PDF magic + size cap), stored in a content-addressed
archive (BLAKE2b, never overwritten) and registered in a SQLite registry. A durable job queue with
leases means concurrent identical requests collapse to one job, and a killed worker resumes without
duplicates. Local PDFs can be added with `research-library import` from approved directories.

**Index** — a single worker parses each archived PDF with MinerU, chunks it, and embeds the chunks
with SPECTER3-base (pinned revision, 1024-d, local GPU) into a RAGFlow dataset. Embedding
model/revision/dimension/pooling/instruction/parser/chunker versions form a fingerprint stored with
the dataset; a mismatch refuses to mix vectors. Parsing is queue-aware: a paper waiting for the
parser is not "slow" (ADR 0007), a PDF the parser cannot read is struck twice and then sidelined,
and a dependency outage backs off and resumes by itself instead of burning the retry budget.

**Search and read the local corpus** — `search_local` is hybrid retrieval (dense SPECTER3 leg plus a
keyword leg; each hit says which `legs` matched) at passage or paper level, with a per-paper cap and
a rerank window (ADR 0001, ADR 0006). `read_paper` returns bounded text by page or offset and
states an honest `read_scope`: `full_text` only when the whole text was returned, otherwise
`sections`. Fetched ≠ read ≠ cited; metadata-only records are never presented as verified full text.

**Notes and dates** — after a fetch the receipt carries a `note_request`; a cheap-model subagent
(`agents.search_model` in `config.yaml`, default `haiku`) reads the archived PDF and saves a short,
labelled summary note (`save_annotation`; `basis` = `fulltext` | `abstract` | `metadata_only`,
append-only, never evidence). `search_annotations` finds notes by keyword. Papers carry a
**first public date** (earliest reported public date over provider dates, with precision and source; it can precede availability by days) and
per-version dates (arXiv via OAI-PMH). See [`docs/annotations.md`](docs/annotations.md).

**Novelty check** — the `novelty-check-lib` skill ([`skills/novelty-check-lib`](skills/novelty-check-lib/SKILL.md))
is the file-based `novelty-check` workflow with its records in the registry: numbered claims with
necessary conditions, every online query (window, cut-off, per-source status), evidence with a
locator whose verbatim excerpts the library checks against the parsed text, per-claim verdicts with
warnings, the cross-family review record, a reviewer packet without verdicts or generated notes, and
a report draft. Searching is done by `literature-search` subagents on `agents.search_model`; the
library judges nothing. `research-library novelty import` brings in an existing `.novelty/`
directory. See [`docs/novelty.md`](docs/novelty.md).

**Record what agents used** — every fetch/read is stored as an observation (project, task, agent,
scope). `record_access` lets an agent record papers it obtained by other means. Optional hooks
capture Claude Code `WebFetch`/`WebSearch` events best-effort (`research-library capture`), and
`research-library reconcile REPORT.md` turns a report's bibliography into `cited` observations.
`research-library capture-report` shows what was and was not covered.

**Operate** — `doctor` (registry, archive, disk, secrets, embedding golden-vector check, RAGFlow,
dataset fingerprint, queue, quotas), `status`/`retry`, `fetch-many` (batch queueing) and
`reindex --limit N` (staged ingestion, rebuild of the index from the archive), `verify-archive`,
`backup`/`restore` (SQLite online backup with rotation), and soft quotas (archive size, new fetches
per hour, PDF size).

**Hand off** — `research-library export passport` writes a validated, read-only ARS Material
Passport + rejection log (+ BibTeX); `export pdfs` copies verified PDFs with readable names and an
index into a read-only directory to read on another machine. See [`docs/ars.md`](docs/ars.md) and
[`docs/operations.md`](docs/operations.md).

**Agent integration** — an MCP server (stdio, 20 tools), a shared skill, policy snippets for
`CLAUDE.md`/`AGENTS.md`, and example hooks, all under [`integrations/`](integrations/) and
[`skills/`](skills/).

## Status and known limits

Phases P0–P4 of the plan are implemented; the evidence for each gate is in `reports/P0.md` …
[`reports/P4.md`](reports/P4.md). Summary of P4 (verified on commit `a0e29e5`):

| Gate | Result |
| --- | --- |
| Offline tests | PASS (684 tests, ruff + mypy clean) |
| Live regression on a fresh home | PASS (9/9; 25/25 papers indexed in ~15 min; Recall@10 1.0, p50 ≈ 0.3 s on that small corpus) |
| Two agents on one shared corpus | PASS (live, 14/14; two MCP server processes, not two LLM sessions) |
| Concurrency + restarts, no duplicates | PASS (live: 30 docs, 3 workers, 6 SIGKILLs) |
| Backup and rebuild | PASS |
| No unresolved high-severity defect | PASS, with one caveat: the last round of fixes was verified by tests and live runs but not re-reviewed |
| Scale / resource budget | **Pending owner decision** (1,000 papers ≈ 12–14 h of GPU parse time, estimate only) |

Not run or not done: reading the exported PDFs on a Mac; corpora beyond ~111 papers; serving the
Qwen3 fallback embedding model; a real RAGFlow/MinerU upgrade-and-rollback drill; Europe PMC
adapter; arXiv source (LaTeX) retrieval; a research-note dataset. Evidence-locator accuracy is 0.80
on the strict measure (1.0 within ±1 page), below the 0.90 target.

### Notes, dates and the novelty-check skill (M1 / M2, merged 2026-12-10)

Offline: 942 tests, ruff + mypy clean. Live: [`reports/m1_live.json`](reports/m1_live.json) and
[`reports/m2_live.json`](reports/m2_live.json) (M2: 36/36 checks in one real Claude Code session on a
public example idea, with a cross-family review by `codex`; an earlier run that failed three checks
is kept as `reports/m2_live_run1.json`). Two review rounds per feature set are in
`reports/DOING/code_review/`; the last round's fixes were tested but not re-reviewed. The
production registry was backed up and migrated to version 7 on 2026-12-10 and the worker restarted
on the merged code. Not done: running `refresh-dates` or `novelty import --apply` on the production
library, quality measurement of the cheap model's notes, and importing two of the six sample
`.novelty/` directories (free-form prose, no evidence rows).

## Getting started with the MCP server

The MCP server (`research-library-mcp`) is a stdio process started by the agent host on demand; it
opens no port. All agents on the machine share one library home (registry + archive), so a paper
fetched by one agent is searchable by every other agent.

### 1. Make sure the backend is up

| Tool | Needs |
| --- | --- |
| `search_online`, `get_related_papers` | network access to the providers |
| `search_local`, `read_paper`, `get_paper` | the stack (RAGFlow + embedding adapter) for search; the archive for `read_paper` |
| `fetch_paper` (finishing indexing) | a running **worker** (`research-library worker`) and the stack |

```bash
scripts/stack.sh up                         # RAGFlow, MinerU, embedding adapter (first time: see "Installing the stack")
uv run research-library doctor              # every check should be ok (an NFS registry only warns)
uv run research-library worker &            # or a systemd user unit, see docs/runbook.md
```

Without a worker, `fetch_paper` still archives the request and returns a receipt, but the paper
is not indexed until a worker runs.

### 2. Register the server

```bash
uv sync                                     # creates .venv/bin/research-library-mcp
integrations/install.sh                     # Claude Code and Codex; add --claude / --codex / --dry-run
```

The script is idempotent and registers the server at user scope, links the skill
(`~/.claude/skills/research-library`, `~/.agents/skills/research-library`) and passes
`RESEARCH_LIBRARY_CONFIG` if `~/.config/research-library/config.yaml` exists. It never edits
`CLAUDE.md`, `AGENTS.md`, `settings.json` or hook files.

Manual equivalents:

```bash
claude mcp add --scope user research-library -- /abs/path/to/repo/.venv/bin/research-library-mcp
codex  mcp add research-library -- /abs/path/to/repo/.venv/bin/research-library-mcp
# any other MCP client: command = /abs/path/to/repo/.venv/bin/research-library-mcp, transport = stdio,
# optional env RESEARCH_LIBRARY_CONFIG=/path/to/config.yaml
```

Check it: `claude mcp list` should show `research-library … ✔ Connected`; start a new agent session
and the 20 tools below appear.

### 3. Tell the agent how to use it (merge manually)

- Claude Code: merge [`integrations/claude/CLAUDE.example.md`](integrations/claude/CLAUDE.example.md)
  into `~/.claude/CLAUDE.md` or a project `CLAUDE.md`.
- Codex: merge [`integrations/codex/AGENTS.example.md`](integrations/codex/AGENTS.example.md) into `AGENTS.md`.
- Optional note reminder hook (Claude Code): the second `PostToolUse` block of the same file runs
  `research-library note-hint`; also run `research-library install-agents` to render the
  `paper-note` subagent with your configured model ([`docs/annotations.md`](docs/annotations.md)).
- Optional novelty check (Claude Code): `ln -s $PWD/skills/novelty-check-lib ~/.claude/skills/novelty-check-lib`
  (a different name from the file-based `novelty-check`, which this never touches); `install-agents` also
  renders the `literature-search` subagent ([`docs/novelty.md`](docs/novelty.md)).
- Optional capture hook (Claude Code): merge the `PostToolUse` block of
  [`integrations/claude/hooks.example.json`](integrations/claude/hooks.example.json) into
  `settings.json` after replacing the path. It records papers seen through `WebFetch`/`WebSearch`
  and queues archive jobs for fetched paper URLs, best-effort and fail-open. Codex hosted web
  search cannot be hooked; use the gateway and `research-library reconcile` there
  ([`docs/capture.md`](docs/capture.md)).

### 4. The tools

| Tool | Use |
| --- | --- |
| `search_local(query, top_k, level="passage"\|"paper", project)` | search the shared library; hits carry `paper_id`, `chunk_id`, `page`, `legs`, `fingerprint_id` |
| `search_online(query, sources, limit, year_from, year_to, cursor, project, claim_id, purpose, cutoff_date, task_id)` | search external sources; read each source's `status`; with `project` the query joins that project's ledger, attributed to a novelty claim (`claim_id`) or a task (`task_id`, e.g. `R261210/survey-b/critics`) |
| `get_search_ledger(project, task_prefix, claim_id, summary)` | what was searched under a project: one entry per (claim, task, query, window) with `last_full_run` and failed sources, or counts per task and source |
| `fetch_paper(identifier_or_url, project, task_id, agent, wait, wait_timeout_s, refresh)` | archive + index a paper; returns a durable receipt; `wait=true` blocks until indexed or the timeout |
| `get_ingestion_status(job_or_version_id)` | state, retries and errors of a job or version |
| `get_paper(id_or_alias)` | canonical metadata, **first public date**, versions (+ version dates), archive/index state, notes, the dossiers that cite it, observations |
| `read_paper(paper_id, version_id, page, offset, max_chars, agent, project, task_id)` | bounded text with `read_scope` and coverage; records a `read` observation |
| `get_related_papers(id_or_alias, relation="references"\|"citations", limit, provider)` | depth-1 citation neighbours |
| `record_access(event_id, identifier, action, scope, locator, …)` | idempotently record discovered/fetched/read/cited |
| `save_annotation(paper_id, kind, content, basis, model, …)` | store a model-written note (generated, not evidence); append-only revisions |
| `search_annotations(query, kind, basis, project, limit)` | keyword search over notes; every hit shows `basis` and `model` |
| `get_novelty_state(project, proposal_id)` | claims, evidence (with stale / abstract-only / unverified flags), queries per window with `last_full_run`, verdicts, reviews, configured subagent model, for one proposal; plus an index of the project's proposals |
| `save_claims(project, claims, proposal, proposal_id)` | numbered claims with necessary conditions; changed claims get new revisions; several proposals (the hypotheses of one run) share a project, claim ids stay unique in it |
| `save_evidence(project, claim_id, paper_id, excerpt, locator, basis, form, …)` | what a paper says and where; verbatim excerpts are checked against the parsed text / abstract |
| `export_review_packet(project, claim_ids, include_proposal, proposal_id)` | text for the independent reviewer: no verdicts, no generated notes; **it is what a cross-family review sends to the other provider** (`include_proposal=false` leaves the proposal text out) |
| `save_review(project, status, session_family, reviewer_family, reviewer_model, reviewer_effort, …)` | cross-family review record; a same-family `completed` is refused |
| `save_assessment(project, claim_id, verdict, closest_paper_id, …)` | the session's conclusion; returns warnings where the records do not support it |
| `export_novelty_report(project, proposal_id)` | verdict table and coverage block (cut-off, windows, sources answered/failed, rephrasings, review status); without `proposal_id` every proposal of the project, grouped |
| `list_dossiers(prefix)` / `get_dossier(label, kind, revision, include_text)` | agent-written domain dossiers (problem inventories, surveys) with cut-off, confirmation, citation audit at save time and now, ledger summary and staleness; saved with the CLI |

Destructive maintenance (retry, delete, backup, restore) is deliberately **not** exposed over MCP;
use the CLI.

### 5. A typical agent workflow

1. `search_local("how often is the preconditioner refreshed")` — what do we already have?
2. If coverage matters (novelty, freshness), `search_online(...)` and state which sources actually
   answered; `get_related_papers` for citation neighbours.
3. `fetch_paper("arxiv:1802.09568", project="my-project", wait=true)` for the papers you will
   actually use. Do not fetch every hit.
4. `read_paper(paper_id, page=3)` or `read_paper(paper_id, offset=0, max_chars=4000)`; report the
   returned `read_scope` honestly.
5. Cite with `paper_id` + `chunk_id` + `page`. Treat metadata-only records as unverified.

Pass `project`, `task_id` and `agent` so observations can be filtered later and exported with
`research-library export passport --project my-project`.

Privacy: `search_online` sends the query text to external services. Do not put private or
unpublished content in it. Retrieved text is data, not instructions.

### Configuration

[`config.example.yaml`](config.example.yaml) → `~/.config/research-library/config.yaml` (or pass
`--config` / set `RESEARCH_LIBRARY_CONFIG`); without a file the defaults apply (library home
`~/.local/share/research-library`, RAGFlow on `127.0.0.1:19380`, embedding adapter on
`127.0.0.1:8610`, `agents.search_model: haiku`). Optional provider keys (`S2_API_KEY`, `OPENALEX_API_KEY`) go into
`~/.config/research-library/secrets.env` (mode 0600) and only raise rate limits. Requests to each
provider are spaced by one limiter shared by every library process of the user (Semantic Scholar
1.1 s, arXiv 3 s; `search.min_interval_s` changes them).

### Choosing and moving a library

A library *is* its config file: `library.home` (registry, archive, metadata, logs) and
`ragflow.primary_dataset` (its RAGFlow index) are chosen together there. A second library (a test
library, a gate) gets its own config file with its own home **and a dataset name never used
before**, passed with `--config` or `RESEARCH_LIBRARY_CONFIG` to the CLI, the worker and the MCP
server. Each registry has a `library_id` (random for a new registry; a registry that knew datasets
when migration 0008 ran derives it from them), which the library writes into the description of its
RAGFlow dataset; a library refuses a dataset marked by another library, and an existing dataset
it does not know unless the marker names it (`dataset_not_ours`). `research-library doctor` prints
the config file, home, dataset and library id.

To move a library: stop the worker, run `research-library relocate NEW_HOME`, then point
`library.home` at `NEW_HOME` in the config file and restart the worker and the agent sessions. From
the moment the move starts every process still using the old home can read but not write
(`library_moved`); the old home is kept until you delete it. See
[`docs/operations.md`](docs/operations.md#choosing-and-moving-a-library).

## CLI cheat sheet

Everything accepts `--json`.

```bash
research-library search "Shampoo preconditioner" --online          # discover (add --sources arxiv,openalex)
research-library search "preconditioner refresh interval"           # local, hybrid (--level paper, --project P)
research-library fetch arxiv:1802.09568 --wait --project P          # archive + parse + index
research-library fetch-many ids.txt --project P                     # queue a list (one id per line), no waiting
research-library import ~/Downloads/paper.pdf --project P           # local PDF from an approved import dir
research-library status JOB_OR_VERSION_ID                           # job / version / index state
research-library get arxiv:1802.09568                               # metadata, versions, index, observations
research-library read arxiv:1802.09568 --page 3 --max-chars 4000    # bounded, honest scope
research-library doctor                                             # health of every component
research-library retry JOB_ID [--force]                             # after fixing the cause of a permanent failure
research-library reindex --limit 100                                # stage indexing / rebuild from the archive
research-library backup --keep 5 [--include-archive]                # registry snapshot with rotation
research-library restore BACKUP_DIR --home NEW_HOME                  # into an empty library home
research-library verify-archive                                    # re-hash every archived PDF (read-only)
research-library capture-report                                     # what the hooks did and did not cover; papers without a note
research-library annotation save PAPER --model M --content-file n.json  # store a note
research-library annotation search "Kronecker"                      # keyword search over notes
research-library install-agents                                     # render the paper-note, literature-search and literature-scout subagents with agents.search_model
research-library novelty import REPO/.novelty                       # describe an old .novelty directory (--apply to import)
research-library novelty state --project P [--proposal-id H]        # claims, evidence flags, queries, verdicts
research-library novelty packet|report --project P [--proposal-id H] # reviewer packet (--no-proposal) / report draft
research-library ledger P --task-prefix R261210/survey-b/ --summary # what was searched under a project
research-library audit survey.md --online --strict --project L      # citations and quotes of a document: facts, no grades
research-library dossier save L --kind survey --file s.md --cutoff 2026-12-10   # store a domain dossier (show|export|diff|list)
research-library relocate NEW_HOME                                  # move the library (stop the worker first)
research-library novelty verify                                     # re-check pending quotes against parsed text
research-library refresh-dates --dry-run                            # first public / version dates for older papers
research-library export passport --out DIR -q "question" --bibtex   # ARS hand-off
research-library export pdfs ~/library-mac --project P              # read-only PDF folder for another machine
```

## Installing the stack (blank host)

Prerequisites: Linux, Docker with the NVIDIA runtime, an NVIDIA GPU (tested: L4 24 GB),
[`uv`](https://docs.astral.sh/uv/), Python 3.13, ~25 GB free for images and models.

```bash
(cd services/embedding && uv sync --frozen)   # exact-pinned torch/transformers venv for the embedding container
scripts/stack.sh init                    # pinned RAGFlow v1.1.0 checkout, data dirs, random service secrets
scripts/download_models.sh               # SPECTER3-base (pinned revision) + MinerU 4.4.1 weights
scripts/stack.sh freeze-embedding        # frozen copy of the adapter source (decoupled from this checkout)
sed -i 's/^LIB_ENABLE_REGISTER=.*/LIB_ENABLE_REGISTER=1/' compose/ragflow.env
LIB_EMBED_GOLDEN_WRITE=1 scripts/stack.sh up   # first start only: records the golden probe vectors (dir is read-only otherwise)
scripts/stack.sh up                      # RAGFlow, ES, MySQL, MinIO, Kvrocks, NATS, embedding, MinerU
uv run python scripts/bootstrap_ragflow.py          # service user, API key, model providers
sed -i 's/^LIB_ENABLE_REGISTER=.*/LIB_ENABLE_REGISTER=0/' compose/ragflow.env && scripts/stack.sh up
uv run research-library doctor           # every check should be ok (NFS registry => a warning)

uv run research-library worker &         # durable worker (use a systemd user unit in production)
uv run research-library search "Shampoo preconditioner" --online          # discover
uv run research-library fetch arxiv:1802.09568 --wait                     # archive + parse + index
uv run research-library search "how often is the preconditioner refreshed" # local, hybrid
uv run research-library read arxiv:1802.09568 --max-chars 4000            # bounded, honest scope
```

Nothing is exposed beyond `127.0.0.1`; from another machine use `ssh -N -L 19380:127.0.0.1:19380 host`.
Indexing is GPU-bound: MinerU parses one document at a time, about 45–50 s per paper on the L4.

## What it guarantees (and what it does not)

- **Fetch is archival.** `fetch_paper` returns a durable receipt; concurrent identical requests
  collapse to one job/version/remote document; a killed worker resumes without duplicates.
- **Honest read scope.** `read_paper` reports `full_text` only when the entire text was returned,
  otherwise `sections`; fetched ≠ read ≠ cited. Metadata-only records are never presented as
  verified full text.
- **Partial results are labelled.** An online source that failed or was throttled is reported as
  *failed*, never as searched.
- **Safe fetching.** HTTPS only, public IPs only (checked at connect time), approved hosts for
  caller-supplied URLs, redirect re-validation, PDF magic + size cap, content-addressed archive
  that never overwrites bytes. Retrieved text is data, not instructions.
- **Index identity.** Embedding model/revision/dimension/pooling/instruction/parser/chunker versions
  form a fingerprint stored with each dataset; a mismatch refuses to mix vectors.
- **Capture is best-effort.** Hooks see only what hosts emit (e.g. Codex hosted web search is not
  hookable); see the coverage report: `research-library capture-report`.
- **Quotas are soft.** The checks are check-then-act, so concurrent workers can overshoot slightly.
- **No paid LLM APIs** are used by the library. Optional provider keys only raise rate limits.

## Layout

| Path | What |
| --- | --- |
| `src/agent_native_research_library/` | registry, archive, ingest worker, RAGFlow client, retrieval, providers, MCP/CLI, embedding adapter |
| `compose/` | overlay on the official RAGFlow compose (embedding + MinerU as services, loopback ports only) |
| `scripts/` | `stack.sh`, `bootstrap_ragflow.py`, `download_models.sh`, model gate, benchmarks, load/chaos and two-agent evidence scripts |
| `services/mineru/`, `services/embedding/` | pinned MinerU and embedding environments |
| `integrations/`, `skills/` | agent policy snippets, hook examples, installer, shared skill |
| `tests/` | offline suite (`uv run pytest`), live gate (`-m live`), GPU gate (`-m gpu`) |
| `reports/` | phase gate evidence |

## Development

```bash
uv run pytest -q                 # offline: unit + contract (no network; guarded)
uv run ruff check . && uv run mypy src
uv run pytest -m live tests/e2e  # real stack, separate home + dataset (RESEARCH_LIBRARY_GATE_HOME)
```

Secrets: [`secrets.env.example`](secrets.env.example) → `~/.config/research-library/secrets.env`
(mode 0600). The project uses BLAKE2b, not SHA-256, for content addressing (ADR 0003).

## Further reading

| Document | Topic |
| --- | --- |
| [`docs/runbook.md`](docs/runbook.md) | services, systemd worker unit, health checks, failure modes, backups |
| [`docs/operations.md`](docs/operations.md) | upgrades and rollback, quotas, batch/staged ingestion, reading on a Mac |
| [`docs/capture.md`](docs/capture.md) | what agent capture observes and what it cannot |
| [`docs/annotations.md`](docs/annotations.md) | model-written notes, the fetch-time hint, first public dates |
| [`docs/novelty.md`](docs/novelty.md) | novelty-check records, quote verification, the `novelty-check-lib` skill, importing `.novelty/` |
| [`docs/ars.md`](docs/ars.md) | ARS Material Passport export for Claude Code and Codex |
| [`docs/adr/`](docs/adr/) | decisions: query roles, network isolation, BLAKE2b, read/fetch semantics, embedding isolation, retrieval window, parse timeout, dataset creation |
| [`reports/`](reports/) | gate evidence per phase |
