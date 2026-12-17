# Legacy retirement: independent investigation and plan

Investigator: Claude Opus 5.5, working independently. Revision `fc985e5` (develop), 2026-12-17.

**Method.** I read the tracked source, CLI, MCP, config, skills, integrations, scripts, tests, packaging and git history at `fc985e5`. Design intent comes from `docs/acquisition.md`, `docs/autonomy.md`, `docs/design/doing/quality-driven-literature-acquisition.md` and the committed release-boundary reports `reports/DOING/acquisition/a5.md` and `reports/DOING/autonomy/README.md`. I read no other audit. I ran no tests and touched no services, network, personal configuration or library data. Operator state is therefore unknown (Prefill roots, private stores, installed host files); phase P0 inventories it. Evidence is cited as `path:line` at `fc985e5`.

## 1. Decisive findings

1. **Three acquisition generations coexist.**
   - Gen 0, library-owned search and fetch, was removed in `1900983` (2026-12-11) but left residues.
   - Gen 1, "direct" (host tools plus `submit_survey`), is the only operational path.
   - Gen 2, managed v2 (`acquisition/`), is implemented but not activated (`docs/acquisition.md:3`, `reports/DOING/acquisition/a5.md:3,37`).

   v1 therefore cannot be deleted wholesale.
2. **Gen 1 is four mechanisms, not one.** Shared intake must stay. The other three are coordination engines added on 2026-12-15/16, and they embody what the target forbids:
   - Prefill v1 (`prefill.py`): hard budgets and a deadline.
   - The foreground port (`foreground.py`): periods, slices and BLOB custody.
   - The session cache (`session_cache.py`): a second custody and promotion path.

   None of the three is an MCP tool. Prefill v1 is CLI-only (`cli.py:1251-1301`) and the other two are Python-only, so removing them changes no MCP contract.
3. **Two Scout-limit semantics collide in one key.**
   - Direct mode counts Scouts per caller and workflow, with defaults of 5 or 16, and gives the reviewer its own allotment (`research_policy.py:27-30`, `evidence.md:11,15`, `search-strategy.md:11`, `agents.example.yaml:18`). Operators are told to omit `max_parallel` (`README.md:16`, `config.example.yaml:7-8`).
   - v2 keeps one pool per host task, shared by main and reviewer Scouts (`acquisition/ledger.py:118-177,398-406`). It refuses to load unless `max_parallel` is explicit (`acquisition/policy.py:79`).

   Omitting the key disables v2. Setting it replaces the direct defaults for every workflow.
4. **v2 is not yet a complete common engine.**
   - It transfers from arXiv only, and other sources bypass its ledger.
   - It has no metadata-only intents.
   - Its local search covers text holdings only.
   - Transfers advance only when the host calls `pump`.
   - Only one v2-enabled library is possible per OS user.
   - Its stores are missing from backup and relocate, and nothing reports a version.
5. **Removal traps.**
   - Strict schemas turn a field deletion into a startup failure (`config.py:28-29`) or a loss of unrelated grants (`autonomy.py:19-20,56-75`).
   - The registry migrates whenever a `Library` is constructed (`library.py:63`, `registry.py:110,181-219`), so the retirement must add no migration.
   - v1 state lives outside the registry.
6. **Most Gen-0 residue is a real compatibility need.** The truly dead items are few (O1–O6).

## 2. Coexistence map

| | Gen 0 library fetch | Gen 1 direct | Gen 2 managed v2 |
|---|---|---|---|
| Commits | up to `1900983` (removed) | `1900983`; host ports `635b0d1`, `aeafc71`, `1aca334` | `932bbf4` to `fc985e5` |
| Entry points | none callable | MCP `full` (29 tools); CLI `prefill`; Python `foreground`, `session_cache`; default skill branches | MCP `--profile acquisition`, one tool (`mcp_server.py:767-772`), excluded from `full` (`:780`); CLI `acquisition` (`cli.py:1304-1406`) |
| State | registry rows (retired fetch jobs, non-host search-ledger rows) | registry; Prefill roots; `LIBRARY_HOME/foreground`; `LIBRARY_HOME/session-cache`; `autonomy.json` | `LIBRARY_HOME/acquisition-v2`; `acquisition-v2.yaml` |
| Status | retired | operational | not activated |

**Routing.** Each skill has a managed branch for a matching v2 task (`ordinary-research-survey/acquisition.md`) and otherwise runs direct. See Ordinary, Deep and Novelty `SKILL.md:8`, Prefill `SKILL.md:8-10` and `integrations/research-library.md:10`. The direct branches still depend on v1 mechanisms:

- the session-cache coordinator (`ordinary SKILL.md:10`, `evidence.md:19`, `search-strategy.md:15`);
- Prefill snapshot reuse (`search-strategy.md:25-29`, `deep-research SKILL.md:28`);
- the v1 Prefill protocol (from `research-prefill SKILL.md:10`).

**Backups.** Backup and relocate copy only the registry, archive, metadata and native text (`maintenance.py:172-193,321-328`). They never copy `acquisition-v2/`, `foreground/` or `session-cache/`. Prefill run roots live wherever the owner put them.

## 3. Classification

### Obsolete now (remove; no behavior change)

| ID | Evidence | Action |
|---|---|---|
| O1 | `skills/novelty-check/DISABLED.md` archives the old novelty-check-lib skill, in Chinese, and directs agents to the retired `search_online`, `fetch_paper` and `get_related_papers`. It is installed with the live skill because the installer links whole directories (`integrations/install.sh:16-32`). | Move it to `docs/design/old/` with a copy of `LICENSE`; update its two design-doc mentions. |
| O2 | `README.md:92` links `docs/design/old/operations.md`, which `569c32f` deleted. | Fix the link. |
| O3 | `README.md:39` says "25 standard tools"; the contract has 29 (`tests/unit/test_mcp_server.py:10-40`). | Fix the count. |
| O4 | `mcp_server.py:418-421` promises a "configured search-subagent model" that `get_novelty_state` no longer returns. | Fix the description. |
| O5 | `__init__.py:1-2` is the uv scaffold `main()`, which is not an entry point (`pyproject.toml:31-34`). | Delete. |
| O6 | `ingest.py:85` has a "fetch" header above index code. | Rename. |

Two owner cleanups lie outside git:

- `dist/` (git-ignored) holds a 2026-12-14 wheel numbered 0.1.0, the same as the current tree, but built without `acquisition` or `prefill`.
- This session advertised host agent types `literature-scout`, `literature-search` and `paper-note` whose tool lists name retired tools. The repository stopped shipping these templates in `1900983`. I did not open their files.

### v1 coordination layer: obsolete once conditions hold

| ID | Evidence | Conflict with the target | Removable when |
|---|---|---|---|
| L1 Foreground port | `foreground.py` (404 lines); `autonomy.py:23-32,35-41`; `prefill.py:763-767`; `docs/autonomy.md:19-24` | Period, slice, slot and download limits (`foreground.py:191-404`, for example `263-269`); BLOB custody up to 512 MiB (`:113-142`); no host installed (`:1-5`) | P0 finds no ledger, or every period is closed and reconciled and custody is exported |
| L2 Session cache | `session_cache.py` (473 lines); `autonomy.py:35-41,86-93`; `docs/autonomy.md:19-24` | A second custody and promotion path (`:440-473`) with its own caps (`:239-245`), duplicating v2 transfer and handoff | No store exists, or no sessions or intents are open |
| L3 Prefill v1 new starts | Budget and deadline (`prefill.py:49-75`), own Scout pool (`:431-433`), refusals (`:478,786-792`), hard token stop (`:533-537`); CLI `prefill apply` and `schema` | File, byte, candidate, download, retry and time quotas | v2 `research-prefill` is active on every host in use and no v1 run is live |
| L4 Per-caller Scout semantics | `research_policy.py:27-30`; `config.example.yaml:7-8`; `agents.example.yaml:8,18`; `README.md:16`; `evidence.md:11,15`; `search-strategy.md:9-11`; `scripts/check_scout_trace.py:35-44` | No single shared pool | Owner decision; can come before v2 activation |
| L5 Snapshot "morning reuse" | `search-strategy.md:25-29`; `deep-research SKILL.md:28` | A v1-only handoff | Earlier Prefill results are reachable as library holdings (P4) |
| L6 Gate C lease script | `scripts/gate_c_downloads.py` | Superseded by v2 transfer (`acquisition/transfer.py:139-225`) | Together with L3; keep the intake-dedup assertions of `tests/unit/test_gate_c_downloads.py` |
| L7 Default `workflow` | `get_research_policy` (`mcp_server.py:108-142`); "legacy calls" (`README.md:16`); retry without `workflow` (`search-strategy.md:9`) | A version-skew shim | One release after a version signal exists |

### Real compatibility necessities (keep)

| ID | Evidence | Exit condition |
|---|---|---|
| K1 | Fetch triggers (`migrations/0012_retire_fetch.sql:1-20`) and the retry refusal (`service.py:229-231`) | Permanent: applied migrations are history, and they fence stale clients |
| K2 | Config key shims (`config.py:254-273`) under a strict schema (`:28-29`) | Owner configs verified clean; then warn, then error |
| K3 | Readers for non-host ledger rows (`ledger.py:46-50,80-108`), used at `dossiers.py:917` and `novelty.py:812,1231` | While such rows exist |
| K4 | `survey_intake._accept`, used by the v2 handoff (`acquisition/transfer.py:267`) | Permanent; publish it as a public port |
| K5 | Receipts: v2 writes into the same table (`acquisition/provider.py:297-300` → `search_receipts.py:99-101`) | Permanent |
| K6 | `agents` models, effort and reviewer hints (`config.py:124-142`, `research_policy.py:31-108`); v2 reads the same section (`acquisition/policy.py:79`) | Permanent: these keep models configurable |
| K7 | The Prefill v1 snapshot reader (`prefill.py:186-196,845-895`; CLI `prefill list`/`inspect`) and its frozen-format test (`tests/unit/test_acquisition_a0.py:39-51`) | No v1 snapshot is still pinned as a lead |

### Unrelated historical interfaces (out of scope)

These look legacy but have nothing to do with acquisition, so they need separate decisions:

- the `.novelty` import (`novelty_import.py`, `cli.py:746-787`);
- dossier legacy selection, `legacy_unpaired` citations and legacy save-pair saves;
- `capture.reconcile_report` (`capture.py:15-52`), a working citation tool left over from the hooks;
- the RAGFlow v1.1.0 pin and embedding `/v1/` paths;
- the relocate `MOVED_TO` marker;
- historical gate and benchmark scripts, and `tests/scenarios/*`;
- the in-process `mcp_server.mcp` (`:798-803`), used by 12 test files.

### Unsafe removals

- **U1. The direct path.** It is the only operational one. v2 is arXiv-only (`acquisition/policy.py:85-112`) and ships no launcher (`docs/acquisition.md:59`).
- **U2. Prefill v1 before v2 Prefill is active.** Explicit Prefill would disappear.
- **U3. Deleting `cache`/`foreground` from `autonomy.Policy`.** Any file containing `"cache":false` would become invalid. The docs show that key (`docs/autonomy.md:12`) and `tests/unit/test_working.py:18-30` writes it. `load()` would then disable every grant, drafts and working included (`autonomy.py:56-75`). Accept and report these keys for one release.
- **U4. Deleting the K2 shims.** Every CLI, worker and MCP start would fail on an old config.
- **U5. Deleting L1/L2 code while their stores hold unsettled custody.** Those bytes exist only as SQLite BLOBs, and no reader would remain.
- **U6. Any registry migration.** It applies on the next process start (`library.py:63`).

### Blockers and gaps

| ID | Evidence |
|---|---|
| B1 | Activation needs a separately authorized real-host canary (`a5.md:37`). |
| B2 | Claude Code, Codex and Pi have no trusted launcher or usage metering. Without one, v2 dispatches no Scouts (`docs/acquisition.md:59`, `acquisition/host.py:34-77`). |
| B3 | Transfers are arXiv-only (`acquisition/provider.py:143-162`, `acquisition/transfer.py:162-174`). Other sources go through separate intake (`docs/acquisition.md:56-57`), which v2 progress cannot see. |
| B4 | v2 has no metadata-only intents, so Prefill screening output cannot be reused as holdings. |
| B5 | `local` searches text holdings only (`acquisition/service.py:28-36`, `retrieval.py:73-160`), so papers held only as metadata are invisible. |
| B6 | The Scout-limit conflict (Finding 3). |
| B7 | Policy paths are fixed (`acquisition/policy.py:54-82`, `autonomy.py:56-75`) and ignore `RESEARCH_LIBRARY_CONFIG` (`config.py:233-245`). Tests work around this by overriding `HOME` (`tests/unit/test_acquisition.py:14-35`). |
| B8 | The version stays 0.1.0 (`pyproject.toml:3`) and nothing reports it. Skills follow the checkout while running servers keep old code. |
| B9 | Backup and relocate skip the private stores, so relocation strands v2 runs (`acquisition/policy.py:50-51`). |
| B10 | Transfers advance only when the host calls `pump` (`acquisition/transfer.py:436-467`). |
| B11 | Code cannot discover v1 Prefill roots. |

## 4. Fit to the target

| Requirement | v2 | Direct v1 |
|---|---|---|
| Local first | Enforced before screening (`acquisition/service.py:28-69`), but limited by B5 | Guidance only |
| All lawful originals, collected asynchronously | Screens every work; transfers arXiv only, and only when pumped | The host downloads anything; Prefill caps files and downloads |
| No file or time quotas | Installation safeguards only (`acquisition/transfer.py:118-136`) | Quotas and deadlines in Prefill, foreground and session cache |
| Soft token budget | Per host task (`acquisition/ledger.py:228-321`) | None in direct mode; hard per Prefill grant |
| Shared hard Scout pool | In the ledger; needs a host launcher | Per caller and workflow |
| Configurable models | Same `agents` section | Same section, as hints |
| Explicit Prefill | `research-prefill` profile, with no body reads (`acquisition/transfer.py:340`) | CLI with owner-supplied quotas |

## 5. Plan

**Guardrails.**
- No phase adds a registry migration.
- No phase's code deletes or rewrites existing stores. The owner deletes after a verified backup or export.
- Production installs and restarts need owner approval.
- Each phase is its own commit series, with the offline suite green and cross-model review.

**P0. Inventory (read-only).**
- *Owner*, per library config:
  - Run `doctor` and `acquisition status`, and check which private stores exist.
  - Count open foreground periods, unsettled custody, and open session-cache sessions and intents. Open each store read-only (`sqlite3 'file:…?mode=ro'`).
  - Run `prefill list` on each known root to check for live or pending runs.
  - Find deprecated keys in `config.yaml` and `autonomy.json`, and stale host agent templates and skill links.
- *Code:* add a read-only `doctor` legacy check. It reports keys dropped by `load_config`, store presence and counts, deprecated grants and the version.
- *Tests:* one fixture per store; assert that nothing is written.

**P1. Residue cleanup.** Apply O1–O6 and add a relative-link test. The MCP contract is unchanged.

**P2. Retire the unactivated host ports (L1, L2).**
- *Entry:* P0 finds no state, or the owner approves an export.
- *Code:*
  - Delete `foreground.py`, `session_cache.py` and the Prefill bridge (`prefill.py:763-767`).
  - Keep `autonomy.Policy` tolerant of `cache`/`foreground` and report them as deprecated (U3).
  - Rewrite the affected skill and doc paragraphs.
- *Tests:*
  - Delete `test_foreground.py` and `test_session_cache.py`.
  - Keep the `cache=True` fixture in `test_working.py` as the deprecation test.
  - `test_autonomy_replay.py` is unaffected because its `ColdOverlap` stub is test-local.

**P3. One Scout semantics (L4, B6; owner decision).**
- *Semantics:* `agents.scout.max_parallel` becomes an explicit hard ceiling on live Scouts per host task, shared by main and reviewer Scouts across workflows.
- *Changes:*
  - Update the config templates, `README.md:16`, `evidence.md:11,15` and `search-strategy.md:9-11`.
  - Drop the implicit 16 in `research_policy` and report `limit_scope: host_task`.
  - Make `check_scout_trace.py` count one pool.
- *Tests:* update `test_prefill.py::test_trace_auditor`, `test_yaml_policy` and `test_policy_mcp`. Assert that the template passes `acquisition/policy.py:79`.
- *Rollback:* an explicit value stays valid under the old code.

**P4. Complete v2 (additive; still opt-in).**

| Step | Change | Closes |
|---|---|---|
| a | Public intake port replacing the private intake calls (`acquisition/transfer.py:267`, `prefill.py:312,507,621`) | — |
| b | Host-only `deliver`: an authorized original from any lawful source enters the same verify, quota and handoff path | B3 |
| c | Metadata intents, with stable submission IDs, for inaccessible works and Prefill output | B4 |
| d | Local metadata leg (title and abstract match; no migration) | B5 |
| e | Policy files resolved from the active library config | B7 |
| f | Backup and relocate cover `acquisition-v2`, or refuse to run | B9 |
| g | Version reported by `doctor` and `get_research_policy` | B8 |
| h | Owner decision: worker-scheduled `pump` | B10 |

Prefer no change to the v2 ledger format. If one proves unavoidable, add an owner-run upgrade that makes a backup first. *Tests:* extend `tests/unit/test_acquisition*.py` and the intake and maintenance suites.

**P5. Canary and activation (owner and host).** On each host in use, run the `a5.md:37` checklist and the rollback drill (`docs/acquisition.md:64`).

**P6. Retire v1 new starts (L3, L5, L6).**
- *Entry:* P5 is complete, and a repeat of P0 shows no live v1 runs.
- *Prefill:* remove `prefill apply` and `schema` but keep the reader. Make the Prefill skill managed-only.
- *Reuse:* replace snapshot reuse with library holdings and metadata intents.
- *Direct work:* shrink direct Ordinary, Deep and Novelty to quick lookups, known IDs and user-supplied items. Hosts without a v2 integration keep direct work, labelled unmetered.
- *Docs:* update `README.md:5,16`, `integrations/research-library.md:10`, `mcp_server.py:788` and `docs/acquisition.md:64`.
- *Tests:*
  - Reduce `test_prefill.py` to reader tests.
  - Update the routing test (`test_acquisition_a0.py:26-36`); keep the frozen-manifest test while the reader exists.
  - Move the Gate C dedup assertions into the intake suite.

**P7. After at least one release (owner sign-off).**
- Optionally export v1 snapshots to metadata intents, then delete the reader and `a0-v1-run.json`.
- Drop the tolerant autonomy keys.
- Turn K2 into an explicit error, or keep it.
- Make `workflow` required (L7).
- Keep K1 and K3–K6 permanently.

**Gates for every phase.**
- `uv run pytest -q`, `uv run ruff check .` and `uv run mypy src` pass.
- No MCP tool is removed or renamed in P1–P7, so `tests/unit/test_mcp_server.py` stays unchanged.
- After P2, nothing imports `foreground` or `session_cache`.
- After P6, the phrases "Legacy v1", "per caller" and "independent limit" appear nowhere in `skills/`, `integrations/`, `README.md` or `docs/*.md`.

## 6. Rollback

Every phase changes only code and documentation. To roll one back:

1. `git revert` the phase and reinstall.
2. Restart every MCP server and worker. Skills follow the checkout through their symlinks.

No phase deletes or rewrites existing stores, so reverted code can read them again. Roll back v2 itself as described in `docs/acquisition.md:64`. Keep the owner's backups and exports of v1 stores until P7.

## 7. Owner decisions

1. Adopt the shared-pool semantics for direct work now (P3), or only at cutover.
2. Set one explicit `max_parallel` per host.
3. Run background transfers through the worker, or by host `pump`.
4. Decide whether direct multi-source research survives on hosts without a v2 integration.
5. Keep or move `skills/novelty-check/LICENSE` (ARIS attribution).
6. Choose the deprecation window, and whether v1 snapshots are exported or kept.
