# Agent-native Research Library

A shared local research library for agents. Answer concepts and supplied-text questions directly when no outside evidence is needed. Resolve known identifiers directly and check holdings before public discovery. Queue permitted originals incrementally; answer from actual reads without waiting for indexing. Report consequential gaps, including failed intake. A worker handles archival and indexing in the background.

[Host-managed acquisition](docs/acquisition.md) uses protocol 5. After binding, a scoped `local` search covers local-first, `screen` registers groups of up to 100 editions in total per call, and `progress` reports live breadth, delivery and exceptions without publishing an answer. The authenticated task shares a soft token signal and hard Scout slots. `min_papers` measures breadth, not reading. Prefer local originals and pursue every relevant lawful edition, including unread ones. No automatic Prefill or unattended activation.

## Privacy

The library is a multi-user service: the Linux users of the server that hosts it can use the same library ([team setup](docs/unix-upgrade.md#provision-and-verify)). It does not provide strict privacy. Protection of private data and separation of private from shared data are not designed or implemented at present. The user recorded with a record prevents mistakes; it does not keep other users of the library from reading or changing that record. If you need privacy, deploy the library on a private server or develop these features yourself.

## License and acknowledgments

Unless otherwise noted, Agent-native Research Library is licensed under the [Apache License, Version 2.0](LICENSE).

**This project uses [MinerU](https://github.com/opendatalab/MinerU) to parse PDFs.** [RAGFlow](https://github.com/infiniflow/ragflow) manages the passage index and retrieval, and [Ai2’s SPECTER3-base](https://huggingface.co/allenai/specter3-base) embeds papers, passages and queries for semantic search.

These components have separate licenses. In particular, MinerU requires prominent attribution for third-party online services and sets thresholds for commercial licensing. See [third-party notices](THIRD_PARTY_NOTICES) for the pinned versions, upstream terms and the scope of the [novelty-check MIT notice](skills/novelty-check/LICENSE).

## Deploy on Windows or Linux

From a trusted checkout with uv, Docker Compose and a systemd user session, run

```sh
uv run research-library deploy --dry-run
uv run research-library deploy
```

The installer selects an NVIDIA, AMD or CPU profile and configures RAGFlow, SPECTER3, MinerU, the worker and detected clients. See [deployment settings and prerequisites](docs/deployment.md) and [Windows Codex on WSL2](docs/wsl.md). Put site overrides in the Git-ignored `config/deployment.local.yaml`. Remote access is opt-in.

## Choose the research workflow

- `ordinary-research-survey`: answer a focused question and queue relevant permitted originals.
- `deep-research`: investigate a domain; for reusable knowledge build, refresh or patch a survey and a version-linked problem inventory. See the [Muon live acceptance scenario](tests/scenarios/deep-research-muon.md).
- `novelty-check`: screen for nearby work without changing verdicts, compare claims formally or add rigorous independent challenge. A domain search is not a novelty search.
- `research-prefill`: explicitly start a supervised metadata and abstract screening run. [Host procedure](skills/research-prefill/SKILL.md). No scheduling, full-text review or synthesis.

Infer the workflow and depth. Ask only if a consequential choice has no safe default. Work directly without a policy lookup when no dispatch is needed. Honor stronger host rules; updating this checkout does not replace installed instructions.

Install all four together: with `integrations/install.sh` for a library run from this checkout, or with `anrl install-skills`, which [copies them from the library host](docs/deployment.md#install-the-skills). Put optional private [personal settings](docs/design/old/agents.example.yaml) in `~/.config/research-library/user.yaml` (0600), never in the library configuration. `get_research_policy` returns ordered host dispatch hints, not a process launcher. Review targets use `model@CLI`; prefer a verified different model family. The main agent synthesizes. Pass the exact skill name as `workflow`. Main and reviewer share `agents.scout.max_parallel` per authenticated task. No explicit pool or no verified admission means zero Scouts. See the [shared search guide](skills/ordinary-research-survey/search-strategy.md). `record_search_receipts` and `get_search_receipts` preserve host-reported attempts, not independently verified coverage. Save a draft pair using one [trusted transport](skills/deep-research/save-pair.md): stateful opt-in MCP or the same-library CLI. Drafts are not confirmed knowledge.

## Run an ordinary survey

For a manual installation without the deploy command, follow steps 1–3. For a running deployment, verify the client and continue with step 4.

1. Run `uv sync`. The default system service config is `/etc/anrl/config.yaml`; a release installs it from [config.example.yaml](config.example.yaml) when absent (see [guarded installation](docs/deployment.md#guarded-unix-site)). Keep it a regular file without group or other write access under trusted parents. To use another library, pass `--config` or set `RESEARCH_LIBRARY_CONFIG` to its absolute path for every command, worker and MCP registration; no per-user `config.yaml` is read. Set `library.home` to one absolute shared path for team use (single-user default `~/.local/share/research-library`) before running any command. See [cutover requirements](docs/acquisition.md) before upgrading. Set `library.import_dirs` to existing directories shared by the MCP server and your agent. The default list is empty. Service credentials belong in `~/.config/research-library/secrets.env` (mode 0600).
2. Start `uv run research-library worker` with that same config. Start the PDF stack below for PDF indexing and semantic retrieval. Text ingestion, local text search and line reads work with the parser offline.
3. Register the stdio MCP server and link the skill with `integrations/install.sh --codex` or `--claude`. Use `--dry-run` to preview. When upgrading a registration pointing at another checkout, update the host's MCP command to this checkout's absolute `.venv/bin/research-library-mcp` and restart the session. Remove previously installed capture hooks and old agent templates from your host configuration.
4. Ask for a topical survey, for example “Which optimizer states does 8-bit Adam compress, and what remains in full precision?” The [ordinary-research-survey skill](skills/ordinary-research-survey/SKILL.md) links to guidance on deduplication, version-pinned citations and intake.

For a trusted Unix team, follow the [offline upgrade](docs/unix-upgrade.md) and [agent setup guide](docs/anrl-setup.md). `deploy --publish` builds the standalone `SETUP.pyz` beside `SETUP.md`. On the client, run `/usr/bin/python3 -I SETUP.pyz --agent pi` to preview, then add `--apply` to install or `--check` to verify (`pi`, `codex` or `claude`; optional `--policy`). Local and SSH stdio use the same host files and each login's UID. `~/.config/research-library/client.toml` [selects the library host](docs/deployment.md#choose-the-library-host-on-a-client). No new application server. Use the [guarded launcher](docs/deployment.md#guarded-unix-site) for shared Unix releases.

## Agent discovery and tool profiles

Quick lookups do not require a skill. After registering `research-library`, preview
`integrations/install-policy.sh --pi --dry-run` and drop `--dry-run` to append the
[short discovery policy](integrations/research-library.md) to global instructions.
`--claude` and `--codex` are also supported. This opt-in step does not register servers,
replace existing policies or install skills. For legacy or edited policies, review and merge the
linked text manually, preserving local restrictions. Update only the marked block; delete it to uninstall.
For Pi, register a single server with `pi mcp add research-library -- "$PWD/.venv/bin/research-library-mcp"`
from the checkout if not already configured. For a config other than `/etc/anrl/config.yaml`, pass
`--env "RESEARCH_LIBRARY_CONFIG=$RESEARCH_LIBRARY_CONFIG"` before `--` with the variable
set to an absolute path, or set `env.RESEARCH_LIBRARY_CONFIG` on every split entry.
Reload or restart the host after changes.

The default `research-library-mcp` exposes 32 standard tools, including `acquisition` but not `dossier-write`. Restart all clients and verify protocol 5 after the [offline ledger upgrade](docs/acquisition.md#operator-setup). Prefer a single lazy
or deferred registration if the host already defers individual schemas (including
Pi built-in MCP with codemode, which starts all enabled servers). For hosts
that load every schema on connection, use the [split example](integrations/pi/mcp.split.example.json):
for `pi-mcp-extension` with lazy lifecycle, merge the entries into the host MCP configuration, replacing all command paths with
the same absolute executable and using the same library config. Replace rather than
duplicate the original full registration. Keep the three add-ons lazy or deferred;
if the host exposes all four directly, splitting saves no context.

| `--profile` | Tools | Purpose |
|---|---:|---|
| `core` | 8 | Search papers and notes, find similar papers, inspect metadata, read originals, list/get dossiers, record access |
| `intake` | 5 | Submit materials, inspect submission receipts, progress and ingestion, requeue failed index jobs |
| `research` | 12 | Managed acquisition, dispatch policy, search receipts, save notes, research reviews, local audit, selection and plans |
| `dossier-write` | 5 | Explicit opt-in only: stage, save drafts, check receipts, freeze and validate |
| `novelty` | 7 | Proposal state, claims, evidence, assessment, review and report |

Groups are disjoint, not standalone workflows. Repeat `--profile` to combine groups
in one process, e.g. `--profile core --profile intake --profile research` for surveys.
`full` excludes `dossier-write`. See [autonomy controls](docs/autonomy.md) for draft handling and recovery. Profiles limit tool registration, not data permissions;
`core` is not read-only. `audit_dossier` is local, not a full checkpoint. Confirmation and owner maintenance stay on the CLI.

## MCP workflow

| Operation | Result |
| --- | --- |
| `acquisition(run, command)` | [Shared procedure](skills/ordinary-research-survey/acquisition.md) for scoped exact or ranked search, grouped registration, progress, targeted details and verified early access. Prefill uses metadata only and never reads or publishes. |
| `search_local`, `search_annotations` | Outside Prefill, `level="paper"` finds holdings by title, abstract and text, with or without full text; `level="passage"` finds PDF passages and searchable UTF-8 snapshots; `search_annotations` finds prior model-written notes. Filter original material by project or source category. |
| `find_similar_papers` | Papers in the library closest to one paper by title and abstract. |
| `get_paper`, `read_paper` | Resolve an identifier and inspect archived versions. Read the relevant PDF passage or text line range. |
| `submit_survey(submission_id, project, items)` | Accept individual files, metadata or new notes on an existing version. Each accepted item has a durable job ID. Check all items for rejection before discarding your drafts. |
| `get_survey_status`, `get_ingestion_status` | Recover a receipt or inspect import and indexing outcomes later. A worker can resume a queued import after restart. A job's status carries its version as it is now; `index_job` names the failed index job, its error code and the `next_action`. |
| `retry_index(version_ids)` | Requeue the failed index job of each version: at once after a dependency outage or a first parse failure, and with `known_failures=true` once the cause of a repeated failure is fixed. It never forces a waiting job. In managed work `acquisition` `{"op":"retry"}` requeues eligible failed versions only. |
| `record_access`, `save_annotation` | Record a citation or read observation and store an attributed note with its evidence basis. Dossier and novelty records remain accessible. |

Classify sources as `paper`, `blog`, `repo_doc` or `web_doc`. Archive a PDF as `application/pdf` or readable text as `text/markdown` or `text/plain`. PDF jobs use RAGFlow, MinerU and SPECTER3. Text snapshots retain the archived wording and use a local searchable index. A full-text note identifies the exact archived version. Distinguish material read directly from results it quotes. See the [shared evidence protocol](skills/ordinary-research-survey/evidence.md).

The previous `research-library` and `novelty-check-lib` skills are retired. A release that changes the schema refuses an existing library until its owner has [upgraded it](docs/deployment.md#upgrade-an-existing-library): stop its worker and clients, run the upgrade, which keeps a copy of the registry, and start them on the same version. Unfinished fetch jobs of a library older than schema 12 are marked as retired. To archive these sources, obtain their originals and submit them through the ordinary survey workflow.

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

To move a library: stop the worker, every member's delivery host and other writers, run
`research-library relocate NEW_HOME` (includes native publications and the acquisition ledger with
its staged originals; the search index is rebuilt by the worker), then make the config changes it
prints (`library.home`, and import directories inside the old home) and restart the worker, the
host and the agent sessions. It refuses while it finds the delivery host of an enrolled member or an
agent of a managed task that is not accounted for. Once the move has started, processes still
using the old home can read papers but begin no write (`library_moved`), and managed tasks are
closed there; a write already under way is finished and copied. Interrupted, run it again with the
same target. Once the new home works, delete from the
old one only the folders that the command names for that, after you have moved any import folder
inside them. Keep `registry.sqlite3` and `MOVED_TO`: they turn away programs that still use the old
home. See [storage migration precautions](docs/fern01-storage-migration.md) and, for
a guarded host, [moving the library](docs/fern01-reliability.md#moving-the-library).

## Retrieval

Managed exact search matches a contiguous phrase in the title or abstract; Prefill never searches bodies. General `search_local` queries use rank fusion: SPECTER3 vectors (parsed PDF chunks in RAGFlow and, for papers, a title-and-abstract vector of every paper) and BM25 over a local index of titles, abstracts, chunks and the native text of PDFs RAGFlow does not hold. That index (`<home>/search/index.sqlite3`) is derived data: the worker keeps it current while idle, `research-library search-index sync` builds it in one go and `search-index status` or `doctor` show how far it is. [Design](docs/design/old/retrieval.md), [measurements](reports/R1.md).

## Local operations

```bash
uv run research-library search "optimizer states"
uv run research-library get arxiv:2110.02861
uv run research-library import /allowed/inbox/paper.pdf --project optimizers
uv run research-library status JOB_OR_VERSION_ID
uv run research-library verify-archive
uv run research-library backup /absolute/backup/root --include-archive
# Offline only: stop workers and writers first to preserve native publications too.
uv run research-library backup /absolute/offline/root --include-archive --include-native
uv run research-library --help
```

For a historical example see the [backup schedule, worker guards and recovery procedure](docs/fern01-reliability.md). Hourly registry snapshots alone do not contain archived files.

## Installing the stack (blank host)

Use [deploy](docs/deployment.md) for a new host. The following low-level manual procedure uses the NVIDIA runtime and its own environment overrides. Keep its secrets and stack separate from an automated deployment.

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
uv run research-library search "how often is the preconditioner refreshed" # local, hybrid
uv run research-library read arxiv:1802.09568 --max-chars 4000            # bounded, honest scope
```

Nothing is exposed beyond `127.0.0.1`; from another machine use `ssh -N -L 19380:127.0.0.1:19380 host`.
Indexing is GPU-bound: MinerU parses one document at a time, about 45–50 s per paper on the L4.

## Development and evidence

Run `uv run pytest -q` for the offline suite, `uv run ruff check .` for lint and `uv run mypy src` for type checks. The full PDF gate uses caller-supplied originals in `P1_GATE_PDF_DIR`, a fresh `RESEARCH_LIBRARY_GATE_HOME` and a unique `P1_GATE_DATASET`. See [the live gate](tests/e2e/test_p1_live.py), [historical design records](docs/design/old/) and [measurement reports](reports/).
