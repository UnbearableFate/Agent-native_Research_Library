# Implementing cross-search, overnight Prefill and morning reuse

**Implementation and acceptance record · 2026-12-15.** Baseline: `critical-path` at `a44e1e5`. Read the [design and worked assignment matrix](research-skills-cross-search-design.md) first. No new search backend, task database, model launcher or migration of stored research.

## Delivered scope

1. Workflow policy, installer and [shared cross-search protocol](../../../skills/ordinary-research-survey/search-strategy.md) ship together. Cross-search is a host procedure, not an MCP process launcher.
2. [Supervised Prefill](../../../skills/research-prefill/SKILL.md) uses `research-library prefill schema|apply|list|inspect`. The CLI is the sole writer under a trusted private root. Use unique run IDs within a project, one coordinator per budget, one host controlling actual children and streams. No personal config is modified. The draft artifacts below are logical sections of **one atomically replaced run.json** (routes, grants with receipts, candidates with intake intents, events), not independently appended files. This makes recovery deterministic but costs a whole-manifest rewrite per command; use bounded runs, not an unbounded crawl. Snapshot directories contain the frozen manifest, a completion checksum and the handoff report. Use the schema and skill for actual fields.
3. Discovery and handoff are optional. Consumers pin numbered snapshots explicitly. Inspect pages report frozen worker observations, never live guarantees. No automatic reading or importing of untrusted run directories.
4. Offline acceptance and the [trace auditor](../../../scripts/check_scout_trace.py) are available. **Live host gates below remain untested**, including the 16-child trial, comparative quality/cost, stalled Scout, independent review pool and interrupted overnight vs cold Deep. No night-long spend or service access was authorized; the coordinator is not an unattended executor. Do not claim latency or recall improvement.

For each live trial keep one ordered JSONL file per run, one object per lifecycle transition with `at` (absolute ISO timestamp), `caller` (`main` or `reviewer`), unique assignment `id` and `action` (`wait`, `launch`, `timeout`, `completed`, `cancelled`). Only record cancellation after host confirmation. Run `uv run --frozen python scripts/check_scout_trace.py deep-research 16 events.jsonl` with the actual workflow and host capacity, adding `--override N` for explicit policy. Check the reported peak, waits and unresolved IDs against the host log; a timeout does not release capacity. This audits supplied events, not completeness, provider policy or actual search quality. Keep matched-input metrics separately as specified below.

Delivery order: **Phase 1** policy and shared cross-search (§§1–3); **Phase 2** a resumable, explicitly started Prefill (§4); **Phase 3** reuse by the other workflows (§5); **Phase 4** operational and overnight acceptance (§6). Do not advertise unattended support on the strength of a manual run.

**Offline results (2026-12-15):** `uv run --frozen pytest -q` — 1,000 passed, 3 skipped, 9 deselected; `uv run --frozen ruff check` passed. `uv run --frozen mypy src` still reports 19 baseline errors in eight files, reproduced at `9fdd21d`. Both sample YAMLs resolved to 5/16/16/16. The documented start/reserve/finish/stop/inspect sequence worked against an isolated library with a fixture result. See the [review response and remaining trade-offs](../../../reports/DOING/code_review/response_prefill_635b0d1.md).

## 1. Resolve the ceiling in one place

At baseline `ScoutConfig.max_parallel` defaults to `5`, `research_policy()` dumps the same Scout settings for every skill, and the MCP tool knows only `main_model`. Simply changing `5` to `16` would increase Ordinary and would not change installations that copied the old example. Do not infer the workflow from a project name or model ID.

### Proposed interface

In `src/agent_native_research_library/research_policy.py` define one `Workflow` literal with the four exact skill names and a table of defaults. Add a trailing `workflow: Workflow = "ordinary-research-survey"` to both `research_policy(agents, main_model, ...)` and `mcp_server.get_research_policy(main_model, ...)`. Forward it by name. Reject unknown values at the tool boundary and in direct calls. Keep the returned `scout.max_parallel` a positive integer; do not make callers merge configuration themselves. Add `workflow` and `scout_limit_source` (`workflow_default` or `explicit_config`) at the top level for diagnostics. Preserve model selection, effort, review candidates, capability warnings and the absence of side effects.

| Request | No explicit limit | Explicit `agents.scout.max_parallel: 3` | Copied old setting `max_parallel: 5` |
|---|---:|---:|---:|
| No workflow (old client) | 5 | 3 | 5 |
| `ordinary-research-survey` | 5 | 3 | 5 |
| `research-prefill` | 16 | 3 | 5 |
| `deep-research` | 16 | 3 | 5 |
| `novelty-check` | 16 | 3 | 5 |

**Compatibility rule:** an explicitly configured positive integer remains a global override, including an explicit 5. Never guess whether a value came from an example or a deliberate budget. This release changes defaults, not the meaning of an explicit setting. No new YAML keys are required.

- Keep the existing strict field in `config.py`. Distinguish omission via `"max_parallel" in agents.scout.model_fields_set` on the validated object **before** dumping. For an omitted limit use `agents.scout.max_parallel` for Ordinary/legacy and the policy table's 16 for Deep, Novelty and Prefill. Replace the value only in a fresh output dictionary. Do not mutate a cached `AgentsConfig` or round-trip it through a full dump that materializes implicit defaults. Exercise the real YAML loader as well as direct model construction.
- In `config.example.yaml` and `docs/design/doing/agents.example.yaml` comment out the global limit, explain the four workflow defaults and show how to pin all workflows to five. Keep the model and review settings. Update `README.md` with the same migration instruction: remove **only** the explicit `max_parallel` key to opt into workflow defaults, reload the server and check all four responses. Never rewrite a user's configuration automatically.
- New skills on an old server: only on a confirmed unsupported `workflow` argument retry the legacy call and honor its returned cap. Do not assume 16 on failure. If no valid policy is available, avoid delegation, search directly if permitted and disclose the gap. An old client on a new server keeps the previous behavior.

## 2. Ship one shared search guide

Add `skills/ordinary-research-survey/search-strategy.md`. Link it from the shared `evidence.md` Dispatch section and require the three current `SKILL.md` files and the new Prefill skill to use it. Each skill supplies its own literal workflow name, even when reading the guide from the Ordinary directory. Check `integrations/install.sh` installs the sibling file for every supported host. Do not edit the retired `DISABLED.md` or resurrect the old search agent.

Keep the shared guide short: one worked cross-assignment, the dispatch and recovery rules below, and the difference between internal planning and externally shareable prompts. Leave reading, attribution, duplicate handling, review and confirmation rules in their existing guides.

| Skill file under `skills/` | Integration point |
|---|---|
| `ordinary-research-survey/SKILL.md` | After local lookup, split complementary gaps; cross a decisive term where useful. No mandatory run directory, formal ledger or reviewer. |
| `research-prefill/SKILL.md` (new) | Use discovery, routing, receipt and acquisition rules only. Replace the standard Scout reading request with the screening contract in §4. Do not invoke evidence review, dossier or claim tools. |
| `deep-research/SKILL.md` | After scope and mode selection, plan across RQs and lenses, then update the RQ × lens table from attempts. For Refresh, assign the exact plan items, not regenerated templates. Preserve Patch scope. |
| `novelty-check/SKILL.md` | After saving and rereading claims, assign public search routes per current revision and cutoff. Reconcile receipts before the condition matrix and again before review. Never count a prior survey or another proposal's search as a fresh attempt. |

### Host procedure, not library scheduling code

1. Check authorization, allowed use of each provider, tool availability, deadlines, cost and host limits. Use the selected model and effort from the existing policy. Calculate a caller's live ceiling as the minimum of the resolved policy, any stricter owner limit and host capacity. Set it to zero without permission or a usable Scout. Account for live children across **all** tasks before adding any. Respect provider rate limits separately; on throttling reduce pressure, honor retry timing or switch to another permitted channel.
2. Allocate one owner per planned cell, then group cells into complementary assignments using the design's priorities. Give each Scout a public question, family boundaries or independent-discovery brief, channels, window, exclusions, safe prior hits where appropriate, a private staging path, a budget and a stop time. Do not send private planning metadata to search providers. Use opaque assignment handles for sensitive work. No recursive delegation or shared writable output file.
3. Ask for the actual model/agent identity where known, exact public queries and routes, dates, failures, counts, hit IDs, versioned originals, locators, excerpts, newly discovered terms and unresolved questions. For Prefill keep the identity and search log, but replace the reading request with bibliographic identifiers, actual abstracts, topical screening and acquisition links. Keep evidence separate from judgement. Process completed assignments immediately. Refill only released slots. A timed-out or disconnected child still consumes a slot until the host confirms termination; if state is unknown, do not launch replacements that could exceed the cap.
4. Reconcile attempts, inspect conflicts and send a targeted second wave, preferably to different searchers. Do not issue identical retries merely to raise the coverage count. After a restart, reconcile live children and durable attempts first. If a search never ran, do not invent a query. Keep an unissued cell as a gap; use `not_run` only for a concrete query and source that could not be executed.
5. Close the main pool before review. Pass the resolved workflow policy to the authorized independent reviewer, not the main agent's decisions or unapproved private content. A reviewer without Scout capability searches directly or reports the limitation. The existing review `scouts_used` count is **not** a peak-concurrency measurement. Preserve `not_completed` when an independent review cannot be established.

## 3. Preserve attribution without changing receipt schemas

Deep, Novelty and Prefill keep a compact, trusted run-local plan (for example `search-plan.md`) and separate per-assignment attempt files. Only the main agent edits the plan. Keep the initial rows and append follow-ups; never replace failures with later successes. Ordinary can keep the same information in context. Use English for authored material and preserve the actual queries verbatim.

Example plan rows (illustrative, not executed):

| Cell | Task | Round | Family | Channel | Window / purpose | Owner | Required | Attempt IDs / gap |
|---|---|---:|---|---|---|---|---|---|
| c01 | `D7/RQ1/mainstream` | 1 | A | arXiv | through cutoff / survey | s01 | yes | pending |
| c02 | `D7/RQ1/mainstream` | 1 | B | arXiv | through cutoff / survey | s01 | yes | pending |
| c03 | `D7/RQ1/mainstream` | 1 | A | OpenReview | through cutoff / survey | s02 | yes | pending |

- Keep Deep task IDs `<run>/<RQ>/<view>` stable. `refresh.py` groups by task lineage after the run prefix, exact query and source. **Do not append round or Scout IDs** to the lineage. Use the returned Refresh receipt IDs and payloads unchanged except for the requested outcome fields. Other searches can use compact project-unique receipt IDs such as `D7.s01.c01.001` (task and receipt labels at most 128 characters). Map each ID to its actual assignment privately.
- Keep Novelty task IDs `<run>/<proposal>/<claim>/r<revision>`. Include `claim_id`, `claim_revision`, `cutoff_date` and the correct purpose on every attempt. Preserve exact date bounds in the attempt file when the year fields cannot express them. A revision change retires outstanding assignments for that revision; do not relabel their results. Retain stale responses as history, not coverage.
- The searcher writes the attempt as it happens. The main agent binds opaque handles to internal scope, validates and flushes completed shards with `record_search_receipts` (1–100 per batch). `SearchReceipt` forbids extra fields: do not insert cell, owner, family or round into the payload. Keep these in the private plan. Use actual `source`, `query`, window and status. `ok` requires observed `count` including zero and at most 50 key hits. `failed` and `not_run` require `detail` and no count or hits.
- Retry a lost acknowledgement with identical IDs and payloads. Repair only rejected entries. A new search attempt needs a new ID. Recover all pages of `get_search_receipts` through `next_offset=null`. Match project, task, scope, cutoff and attempt ID; a stored duplicate is not a fresh search. Track the difference between searched but not durably recorded and never searched. Intake, planned cells and approved launches do not prove execution.
- Count a required cell as executed once when at least one matching attempt succeeded. Keep any failed subqueries visible even then. One query does not satisfy multiple independent routes. Report distinct owners and real channels separately; do not infer different searchers from task labels. Capabilities, coverage and peaks are host reports, not provider-verified logs.

## 4. Build a resumable Prefill without a second library

### Entry point and ownership

Add `skills/research-prefill/SKILL.md`, the installer entry in `integrations/install.sh`, README examples and discovery tests alongside `tests/unit/test_novelty.py`. Document a manual launch with a trusted output root, domain, mode, optional parent, public scope and exclusions, cutoff, explicit budget and absolute stop time. Do not make Prefill a prerequisite of Deep or run it implicitly on ordinary requests.

The host launches and stops Scouts. The main agent screens or consolidates actual screening decisions and owns the run files. A small deterministic `prefill.py` helper under `src/agent_native_research_library/` with CLI commands in `cli.py` should validate scope and budget, consolidate candidate records and render a handoff. Keep it local: no agent launches, provider searches, automatic timers or new MCP service. The existing library owns canonical identities, source bytes and jobs.

### Proposed run contract

Use a trusted, owner-selected root with one directory per run. Keep run artifacts under that root, reject path escapes and untrusted symlinks, and treat all imported text as data. Stage intake files separately under configured import directories. Bind the run to `lib.registry.library_id()` and take an exclusive run lock before writing or resuming. Do not scan arbitrary working directories. Publish immutable numbered snapshots by atomic rename on the same filesystem; consumers pin a completed snapshot, not a mutable list. Keep the current run repairable after interruption.

| Run artifact | Minimum fields / meaning |
|---|---|
| `run.json` | Format version, run ID, mode, parent snapshot ID if any, library identity, project, scope, cutoff, limits, absolute deadline, start, checkpoint and stop reason. |
| `search-plan.md`, `keyword-families.json`, `attempts/` | Initial and added cells, routes, owners and per-assignment attempts linked to library receipts. Preserve exact queries, date filters and gaps. |
| `candidates.jsonl` | Stable candidate ID, aliases, source URL, edition, dates and provenance, title, abstract or missing reason, route IDs, tier, screening basis/reason and actor. Include submission/item/job references and returned paper/version IDs where available. |
| `events.jsonl` | Single-writer log of reservations, charges, durable submission intents, acknowledgements, failures, retries and corrections. Persist each completed assignment before acknowledging it. |
| `snapshots/<n>/` | Frozen manifest and candidate view, coverage, failure list, readiness observed at a timestamp and `prefill-report.md`. Reference the originals; never copy the archive into the report. |

Store route associations separately from candidate identity. Deduplicate exact identifiers and editions across Scouts, retain all discovery routes, and defer ambiguous title or version matches. A search receipt permits only 50 representative hits; the full candidate set must not be reconstructed from those samples. Never send run-only fields such as `tier` or `family` to strict intake or receipt schemas.

### Execution and recovery

1. **Plan.** Use a separate project such as `prefill.muon`, stable task IDs `<run>/<topic>/<view>` and `purpose=survey` without claim fields. Keep project and run distinct from Deep. Use §3 for acknowledgement and pagination. Do not feed Prefill attempts to `refresh.py` as dossier runs. For Refresh, read the parent chain and replay by exact route and last successful time boundary, retaining old failures and original windows. Expand only named gaps; detect missing parents, cycles and incompatible scopes before claiming continuity.
2. **Screen.** Keep title-only or missing-abstract decisions distinct from actual abstract reads. Preserve the abstract as supplied with source and date. Use `core`, `related`, `uncertain`, `excluded` as defined in the [screening contract](research-skills-cross-search-design.md#screening-contract). Retain excluded IDs and reasons locally. For conflicting classifications preserve both and queue the candidate as uncertain. Never generate a note just to satisfy a template.
3. **Acquire.** Check `get_paper` for the exact source version and archived bytes before authorizing a download. One owner per edition, isolated approved staging path. Prefer an existing verified binding; report ambiguous identities, integrity conflicts and inaccessible files. For core/related files pass `path` and `media_type` together to `submit_survey`. For uncertain or unavailable originals submit public metadata with `source_url` and available identifiers but neither file field. Use `read_scope=abstract_only` only for a real abstract read, otherwise `unknown`; omit `note`. Do not log an additional read on retry or later attachment. Update MCP help to document the existing `abstract`, `abstract_only` and no-file contracts.
4. **Persist.** Before submitting, persist the exact payload and stable submission/item IDs. On lost acknowledgement inspect `get_survey_status` first, then replay the identical intent if needed. Keep staged bytes until durable acceptance. A later file for a metadata placeholder is a new intake item with the same public identifiers and version label, not a changed payload under the old key or a `paper_id` plus a path. Reconcile the returned binding; never assume promotion for a different edition. Do not resubmit accepted materials to repair an index failure.
5. **Observe.** Let `survey_import`, `native_extract` and `index` run independently of the host. Read paginated `get_progress` at checkpoints, handoff or resume, not in a model polling loop. Reconcile `get_paper` and submission results. Metadata-only imports can succeed with a `version_id`, `index.state=metadata_only` and no bytes. Count those separately, not as archived PDFs, extraction errors or missing downloads for deliberately deferred items. Separate accepted, rejected, unbound, reused, archived, native-searchable, indexed, queued and failed states. Report per-stage denominators; native and index states overlap.
6. **Resume or close.** Reconcile live Scouts, persisted costs, attempt files, receipts, intake and worker state before issuing new work. Do not reset the deadline or spend on restart. Validate completed snapshots and refuse to overwrite them. Save a partial checkpoint on interruption where possible. A completed discovery pass may still have pending jobs. Report remaining work and an explicit resume point; list full-text review, verification and synthesis as **not performed**.

### Budget and backpressure

Keep limits in the run brief, not unsupported global YAML keys. Require finite limits for unattended work: absolute deadline, query and candidate counts, new files, downloaded bytes, retries, active downloads, provider rates, minimum free space, backlog high/low marks and an enforceable cost or token cap. The user's eight-hour window is an example, not a default spend authorization.

Reserve bounded work before dispatch, not after 16 replies. The single owner subtracts live reservations and consumed amounts from each remaining allowance. Give children bounded allotments; restrict downloads to authorized sizes with a streaming byte stop. Count retries and partial transfers. Reclaim unused capacity only on confirmed completion or cancellation; conservatively charge unknown usage after interruption. Never issue a new grant after a deadline or cap. `library.max_archive_bytes` remains an independent storage guard, not a network or spend budget.

Pause new downloads at the high watermark, resume below the low watermark, and yield new requests to foreground work. If the worker backlog cannot be observed, bound outstanding submissions and stop admitting new files when the bound is reached. Let accepted jobs drain; do not cancel unrelated jobs or change global worker limits. The host must enforce process lifetime, child cancellation and spending limits. If those controls are missing, offer a supervised bounded run, **not** unattended execution. Automatic scheduling and global priority queues are outside this release.

## 5. Make the morning handoff explicit

Provide local `prefill list` and `prefill inspect` operations over an explicitly trusted root, returning a bounded run summary and paginated candidates by tier, family and readiness. Include parent links and pending failures. Prefer a named run; otherwise show matching scopes and dates before selecting. Reject a mismatched library identity for pinned references. A missing or incompatible snapshot must not block normal research.

- **Deep:** after freezing its brief, pin the chosen snapshot in `overview.md`. Compare inclusions, exclusions, cutoff, versions and RQ × lens requirements. Map matching successful routes to *prior* receipt references; report reused, fresh and missing routes separately. Do not copy or rename attempts into the Deep run. Fill gaps and date deltas, especially work after the Prefill cutoff. For an earlier requested cutoff check that the specific version existed by then; do not infer historical coverage from a later query. Re-execute any route needed for Deep's own replayable Refresh history, or flag it for explicit follow-up. Preserve independent review and confirmation.
- **Ordinary:** use available leads without requiring an explicit manifest or adding a ledger. Verify decisive originals.
- **Novelty:** reuse public identities and versions only as leads. No Prefill query can satisfy a claim's coverage. Verify this with real receipt filters, not a prompt-only assertion.

Example acceptance path: a night run imports a PDF, defers a paper without an abstract and loses an index connection. In the morning Deep reads the first PDF natively, reconsiders the deferred lead, supplements missing channels and reports the index gap. It neither redownloads the PDF nor treats the abstract screen as a research finding.

## 6. Acceptance and rollout

### Offline checks before release

1. Extend `tests/unit/test_deep_research.py` and `tests/unit/test_mcp_server.py`: exercise every row of the policy table through the function and MCP. Include omitted scout block, models-only YAML, copied example, explicit 1, rejected zero/negative/boolean/string, invalid workflow, legacy request and alternating calls on one config. Keep `tests/unit/test_fetch_retirement.py`'s legacy default and review ordering/permission checks intact.
2. Check all installed guides resolve, call policy with the correct name and preserve the direct fallback. Exercise the nine-cell example with a scripted host trace: three initial owners, partial success, one unavailable channel, a successful zero, a lost acknowledgement and reassignment. Verify the denominator, distinct routes and surviving gaps manually against the receipts. Do not present prompt-string checks as dispatch tests.
3. Replay a Deep receipt set through Refresh with different Scout owners. Require unchanged lineage and no extra replay caused by worker IDs. Test a mid-run Novelty revision change, wrong cutoff, no-start-year mechanism search, withheld private query and independent review without delegation. Verify that no forbidden content entered prompts, public notes or receipts.
4. Add `tests/unit/test_prefill.py` and intake/progress integration cases. Cover missing abstracts, false title matches, one edition found on multiple channels, two versions, metadata promotion, mixed readiness, byte conflicts, receipt samples over 50 hits, lost acknowledgements and a crash between submit and checkpoint. Assert no full-text read observations, generated summaries, review, dossier or novelty writes. Test parent compatibility, paginated handoff, stale readiness, earlier cutoffs, scope mismatch and a cold fallback.
5. Inject a clock, quotas and simultaneous requests. Prove bounded reservations, no budget reset on resume, throttle/backlog recovery, no admission after a stop, and no slot reuse for unknown children. Validate snapshots against truncated writes and unsafe paths. A simulated trace is not evidence of a live overnight run.
6. Run `uv run --frozen ruff check`, `uv run --frozen mypy src` and `uv run --frozen pytest -q`. Record deviations and skipped live tests. Do not alter personal agent profiles to create capacity.

### Host acceptance, separate from offline success

- Capture timestamped launch, completion and confirmed cancellation events by caller and assignment. Test host capacities 0, 1, 3, 5, 16 and above 16 with enough ready work. With default settings, Ordinary never exceeds 5 and Deep/Novelty/Prefill never exceed 16. Demonstrate that a seventeenth ready assignment waits for a release, not merely an elapsed timeout. Exercise reduced budgets and a provider throttle. An unavailable 16-slot host means the full-capacity case is **untested**.
- For Deep, retain Gate C's three-Scout stall trial (one stalled at least five minutes). Verify a decisive original before it returns. Check duplicate downloads independently of stored versions, surface conflicting bytes and reject silent edits after freeze. Review the reviewer pool separately only on an authorized capable host.
- Compare direct search, five Scouts and up to sixteen on matched public inputs, cutoff, model, query budget and fresh or identically seeded holdings. Include an Ordinary paper/implementation question, a Deep counterexample and Novelty cases with an exact precedent, partial overlap and insufficient evidence. Record actual peak, routes, relevant verified originals, missed known targets, cost, latency and adverse outcomes. Report budget exhaustion and capability differences. Do not claim recall gains from parallelism alone.
- Run a bounded overnight Prefill on an authorized host, interrupt and resume once, and start Deep with outstanding jobs. Compare against cold Deep using the same question, cutoff, source access, model and morning budget on isolated libraries. Measure morning latency to first verified original and draft, reused versions, additional calls, known-target retention, wrong exclusions, readiness and total night-plus-day cost. Require no invented coverage, no verification bypass and no repeated downloads of reusable versions. Report quality and cost alongside timing; absent a supported host, mark overnight acceptance untested.
- Roll out the policy and prompts together after compatibility checks. Disable Prefill independently by removing its entry point and optional discovery hooks; preserve snapshots and accepted materials. If cost or throttling regresses, explicitly pin `agents.scout.max_parallel: 5` and reload while investigating. This restores the old default ceiling, not the old prompt behavior. Revert the guide changes separately if needed. No archive or registry rollback is required.
