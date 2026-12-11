# M3 handoff: implementing ADR 0011

Written on 2026-12-10 by the session that wrote ADR 0011, for the developer session (Opus 5.5,
xhigh) that implements it. The design is [ADR 0011](adr/0011-cross-domain-ideation-support.md):
read all of it first. Like every document under `docs/`, the ADR is a reference, not an authority
(`AGENTS.md` rule 4). When the code or a measurement shows that something in it is wrong, change
the design, update the ADR on your branch with the reason, and tell the owner.

## 1. The task

Implement ADR 0011, phases A–D, in both repositories.

| Phase | What | Where |
| --- | --- | --- |
| A (rest) | D7.1, D7.2 | skill worktree |
| B (library, "M3") | D1–D4, D6, D8, D9, D10, migration 0008, tests, docs, two review rounds | library worktree |
| C (skill) | D7.3–D7.11, and the domain-B profile for the pilot (section 3) | skill worktree |
| D (pilot, live gate) | the pilot run and the refresh run of section 3, in a test library | a script like `scripts/m2_live.py` |

The gates are the ADR's "Phases and gates" table. Record the pilot's measurements in
`reports/m3_pilot.json` and the milestone in `reports/M3.md` (format: `reports/P4.md`).

## 2. Decisions already made by the owner

All of them are in the ADR's "Decisions of the owner" (items 1–11; later ones 12–22). In short:

- the five-layer content model;
- domain dossiers live in the library, rules stay in the skill's profiles;
- proposals inside one project (D1);
- labels `domain-b.<slug>` and `domain-a.<slug>`;
- Semantic Scholar stays a default source, with the owner's key exported in `~/.bashrc`;
- the pilot runs in a test library;
- no `.novelty/` fallback;
- the library's location is configurable and movable: `RESEARCH_LIBRARY_HOME` is removed, and
  `relocate` prints the config change (D9);
- Semantic Scholar's 1 request/s per key is enforced across processes (D10).

Decided after the ADR's last commit (909964f):

- **Pilot topic.** `DOMAIN_A`: modern optimizer research (现代优化器研究). `DOMAIN_B`: video or
  diffusion world models (视频或扩散式世界模型). The object to improve is the optimizer used to
  train them.
- **Resources.** Local CPU and GPU only (no miyabi for this work). No budget limit: neither API
  cost nor wall-clock time is capped.
- **Pilot scope** (2026-12-10, later the same day). The pilot runs no experiment; it only
  generates hypotheses. It stops after step 6 (screening, cross-family critique, novelty) and
  does not run steps 7 and 8 (staged plans, `gates.yaml`, portfolio and budget). The skill's brief
  gets a stop-point field, `STOP_AFTER` (default: the whole workflow); the pilot sets it to step 6
  (ADR D7.10). Because nothing is run, the single L4 no longer constrains the domain-B profile;
  the screening's feasibility judgements still assume the brief's `RESOURCES` (this host's CPU and
  GPU), unless the owner says otherwise.
- **Profile confirmed** (2026-12-10). The domain-B profile is confirmed, with base families Muon
  and Shampoo/SOAP; AdamW is neither a base nor a comparison (ADR decision 17).
- **No team or horizon** (2026-12-10). The skill drops `TEAM` and `HORIZON`; people and deadlines
  limit neither the screening nor the plans (ADR D7.11). The pilot's models and cut-off are in
  section 3 (ADR decisions 14–16).
- **Caps** (2026-12-11). `P0_CAP` 30 and `P1_CAP` 200 H100-class GPU-hours; the profile's P1
  runs one scale (about 100M) to fit (ADR decision 18).
- **No OpenAlex key** (2026-12-11), for now; it may be added later (ADR decision 19).
- **Pilot material to production** (2026-12-11), after go-live, with `scripts/m3_transfer.py`
  (ADR decision 20).
- **Refresh run stopped** (2026-12-11) after step 5c: the gate needs only its step 2 (ADR
  decision 21).
- **Transfer paused** (2026-12-11) before parsing and `copy` (ADR decision 22).

## 3. The pilot

- **Profile.** Write a new domain-B profile, `references/domain-b/video-world-models.md`, in the
  skill worktree from `_template.md`. The domain labels are `domain-b.video-world-models` and
  `domain-a.modern-optimizers`.
  - The skill requires the owner to confirm the profile before a run: fairness rules, primary
    endpoint, minimum meaningful effect, P0/P1 experiments and caps. Ask in your tab. The
    profile describes B as it is, not what this host can run (see "Pilot scope" in section 2).
  - Check its `BASE_SOTA` and seed problems through a test library, not from memory.
- **Hardware** (measured on 2026-12-10): one NVIDIA L4 with 24 GB, of which about 6.6 GB is
  held by the parse stack's MinerU and embedding services; 32 CPU cores; 251 GB RAM. This is
  `RESOURCES` in the brief, and the screening's feasibility judgements assume it. It does not
  constrain the profile, and no plan is written (the pilot stops after step 6).
- **Brief.**
  - `RESOURCES` as above; `TOTAL_BUDGET` unlimited.
  - `N_IDEAS` 8 and `N_HYPOTHESES` 2 (ADR, phase D); `AUTONOMY` and `CUTOFF` recorded.
  - `STOP_AFTER` step 6: no staged plans, no `gates.yaml`, no portfolio or budget, no experiments.
  - No `TEAM` or `HORIZON`: the owner removed both from the skill (ADR D7.11), so people and
    deadlines limit neither the screening nor the plans.
  - `CUTOFF` 2026-11-30. With `AUTONOMY` the problem inventory is saved unconfirmed; after the
    owner has read it, the same text is saved with `--confirmed`.
- **Refresh run.** After the pilot run, run again on the same B with the refresh day as the
  cut-off (ADR, phase D).
- **Models** (owner, 2026-12-10). The pilot's main session runs `sonnet` at effort `xhigh`.
  Subagents follow `agents.search_model` and `agents.search_effort` in the test library's config:
  `haiku` at `xhigh`.

## 4. Rules that protect production

Read these before running anything.

1. **Production runs from the main checkout.** Every agent session's user-scope MCP server is
   `/home/yu/workspace/Agent-native_Research_Library/.venv/bin/research-library-mcp`, an editable
   install of that checkout's `src/`. The production worker runs from the same checkout.
   - Never switch branches or edit files in the main checkout. The next session or worker restart
     would run your code, and any process with new code migrates the registry it opens: 0008
     and 0009 would land on production without approval.
   - Work only in the worktrees of section 5, each with its own `.venv`.
2. **Production is read-only for this work.** The registry is
   `~/.local/share/research-library/registry.sqlite3` (NFS, at migration 7, 86 papers). Read it
   with `sqlite3 "file:<path>?mode=ro"`.
   - Your session's `research-library` MCP tools are production. Use only the read tools there:
     `search_local`, `get_paper`, `read_paper`, `search_annotations`, `get_novelty_state`.
   - Everything that writes goes to a test library: `search_online`, `fetch_paper`, `save_*`,
     `record_access`.
   - Migrations 0008 and 0009 on production, the merges into `main` and the restarts after them happen only
     with the owner's approval and after a backup, as for 0007.
3. **Test libraries.** Each test library has its own config file, with its own home and a dataset
   name never used before (for example `papers-m3-pilot-<YYMMDD>`).
   - Pass that file with `--config` or `RESEARCH_LIBRARY_CONFIG` to the CLI, the worker and the
     headless session (`--mcp-config` with `--strict-mcp-config`, as `scripts/m2_live.py` does).
   - Until D9's dataset guard is in, a test home that uses the default dataset name adopts the
     production dataset and writes into it (ADR fact 14).
4. **The RAGFlow stack is shared with production.** It runs as Docker containers named
   `research-library-ragflow-*` (all up), pinned by `scripts/stack.sh`.
   - Do not restart, upgrade or prune it.
   - Parsing runs one paper at a time, first in first out, across all libraries.
   - Delete the RAGFlow datasets your tests create once they are no longer needed.
5. **Disk.** Docker, and with it RAGFlow's Elasticsearch and MinIO volumes, lives on `/`, which
   has 25 GB free (94 % used). The library homes are on the NFS home (28 TB free).
   - Check `df -h /` during the pilot. Stop and tell the owner before it falls below 10 GB.
   - Pruning Docker images or build cache is the owner's call.
6. **The skill's main checkout is live.** `~/.claude/skills/cross-domain-ideation` links to
   `/home/yu/agents/skill/cross-domain-ideation`, and the owner works in that checkout.
   - Change the skill only in its worktree.
   - Pilot sessions load skills and subagents from a project-level `.claude/` in the pilot's work
     directory: links to the worktrees, and agents rendered with the worktree's code. This is how
     `scripts/m2_live.py` does it.
   - Do not change `~/.claude` (global skills, agents, settings, hooks) without asking.
   - `vendor/` holds unmodified third-party skills under their licences (`vendor/README.md`).
     Never edit them; adaptation rules go into the skill's own files.
7. **Semantic Scholar.** The key is exported in `~/.bashrc` only.
   - A process has the key only if it was started from a shell that read `~/.bashrc`. Your
     session was. Check `/proc/<pid>/environ` of every worker or headless session you start.
   - The limit is 1 request/s per key, across all endpoints. On 2026-12-10 most keyed requests
     were refused anyway (ADR fact 16).
   - Never send requests closer than 1.1 s apart. Until D10 is in, keep Semantic Scholar traffic
     to one process at a time.
8. **Repository rules (`AGENTS.md`).**
   - codegraph first; uv for dependencies; git for state. Commit on your branches; merges into
     `main` need the owner.
   - Never SHA-256; use BLAKE2b (ADR 0003).
   - Subagents may help: Sonnet 5.5 or gpt-6.2-sol, effort high.
   - Reviews: a reviewer Claude (Opus 5.5, xhigh) in a pane to the right of yours, started and
     driven with `herdr`, following `docs/review_prompt.md`. At most two review rounds per cycle;
     reuse the pane, with `/new` between rounds.

## 5. Environment and what is already wired

| Item | State |
| --- | --- |
| Library worktree | `/home/yu/workspace/Agent-native_Research_Library-m3`, branch `m3-dev`, made from `main` at this document's commit. Run `uv sync` and `codegraph init` there |
| Skill worktree | `/home/yu/agents/skill-m3`, branch `m3-library`, made from the skill repository's `main` (d4eb6c7) |
| `novelty-check-lib` | linked in `~/.claude/skills/` to the main checkout's copy. Ordinary sessions use it; the pilot uses the worktree's copy |
| Subagents | `literature-search` and `paper-note` rendered into `~/.claude/agents/` by `install-agents` (defaults: haiku, medium) |
| Production worker | restarted on 2026-12-10 at 11:45 from a shell with `S2_API_KEY`; log in `~/.local/share/research-library/logs/worker-20261210-114519.log` |
| Stack | RAGFlow (CPU), embedding, MinerU, Elasticsearch, MySQL and MinIO containers up |
| Tools | `codex` CLI 0.173.0 for cross-family reviews; FastMCP 4.2.7, which runs synchronous tools in a thread pool |

Phase A's gate is not checked yet ("the agent session's MCP server and the worker have the key, and
Semantic Scholar answers through each of them at least once"). Check it in a test library.

## 6. Where to start

1. **Read**, in this order:
   - ADR 0011, then ADR 0010 and ADR 0009;
   - `docs/novelty.md` and `docs/operations.md`;
   - `skills/novelty-check-lib/SKILL.md` and `skills/research-library/SKILL.md`;
   - the skill's `SKILL.md` and `references/`;
   - `scripts/m2_live.py`.

   The previous session's notes on review rounds and live gates are in
   `/home/yu/.claude/projects/-home-yu-workspace-Agent-native-Research-Library/memory/`. Your
   session runs in the worktree, so it has its own memory directory.
2. **Set up the library worktree.** Run `uv sync`, `codegraph init` and `uv run pytest -q`. The
   offline suite must be green before you change anything.
3. **Code the ADR touches:**
   - `novelty.py`: labels, `ledger_fields`, `save_claims`, `_query_ledger`;
   - `capture.py`: `reconcile`, `_TEXT_ID`;
   - `service.py`: `search_online`, `fetch_paper`;
   - `retrieval.py`: `read_paper`;
   - `search/base.py`: `MinIntervalLimiter` (now `SharedIntervalLimiter`), `get_with_retry`;
   - `search/semantic_scholar.py`;
   - `library.py`: `_create_dataset`;
   - `maintenance.py`: `backup`, `restore`;
   - `registry.py`: `backup_to`;
   - `config.py`: `RESEARCH_LIBRARY_HOME` (removed in M3);
   - `agents_install.py`, `mcp_server.py`, `migrations/`.
4. **Gotchas from earlier milestones:**
   - `cp -p` fails on the NFS home.
   - Registry timestamps have 1 s resolution, so lease tests need whole seconds.
   - Run `ruff format` on `src tests scripts` only; it rewrites code blocks in Markdown files.
   - `pgrep -f` in a wait loop matches its own shell.
   - While a live gate runs, do not edit the code it imports. Fix in another worktree and
     fast-forward afterwards.

## 7. Working with the owner

The owner watches your herdr tab. Ask there, and wait for the answer, before:

- confirming the profile;
- touching production or `~/.claude`;
- the production migration and the merges.

At the end of each phase, report what changed, the tests and gates with their evidence, and what
is still open. Do not present checks that did not run as passed.
