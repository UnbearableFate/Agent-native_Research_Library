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

## Quickstart (blank host → search → fetch → index → search → read)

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

Everything prints JSON with `--json`. Nothing is exposed beyond `127.0.0.1`; from another
machine use `ssh -N -L 19380:127.0.0.1:19380 host`.

### Agents

```bash
integrations/install.sh                  # registers the MCP server + skill for Claude Code and Codex
```

It never edits `CLAUDE.md`, `AGENTS.md`, `settings.json` or hook files; merge the snippets in
[`integrations/`](integrations/) yourself. MCP tools: `search_local`, `search_online`,
`fetch_paper`, `get_paper`, `read_paper`, `get_ingestion_status`, `get_related_papers`,
`record_access`. Capture details and limits: [`docs/capture.md`](docs/capture.md).

ARS (academic-research-suite) hand-off: `research-library export passport` writes a validated, read-only
Material Passport snapshot + rejection log (+ BibTeX); see [`docs/ars.md`](docs/ars.md).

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
- **No paid LLM APIs** are used by the library. Optional provider keys (`S2_API_KEY`,
  `OPENALEX_API_KEY`) only raise rate limits.

## Layout

| Path | What |
| --- | --- |
| `src/agent_native_research_library/` | registry, archive, ingest worker, RAGFlow client, retrieval, providers, MCP/CLI, embedding adapter |
| `compose/` | overlay on the official RAGFlow compose (embedding + MinerU as services, loopback ports only) |
| `scripts/` | `stack.sh`, `bootstrap_ragflow.py`, `download_models.sh`, P0 model gate |
| `services/mineru/` | pinned MinerU environment |
| `integrations/`, `skills/` | agent policy snippets, hook examples, installer, shared skill |
| `tests/` | offline suite (`uv run pytest`), live gate (`-m live`), GPU gate (`-m gpu`) |
| `reports/` | phase gate evidence |

## Development

```bash
uv run pytest -q                 # offline: unit + contract (no network; guarded)
uv run ruff check . && uv run mypy src
uv run pytest -m live tests/e2e  # real stack, separate home + dataset (RESEARCH_LIBRARY_GATE_HOME)
```

Config: [`config.example.yaml`](config.example.yaml); secrets: [`secrets.env.example`](secrets.env.example)
→ `~/.config/research-library/secrets.env` (mode 0600). Operations: [`docs/runbook.md`](docs/runbook.md).
