# Implementing workflow-aware Scout limits and cross-search

**Implementation plan, not a release record.** Baseline: `critical-path` at `9c2d034`, 2026-12-15. Read the [design and worked assignment matrix](research-skills-cross-search-design.md) first. At this commit all workflows still default to five. The first release needs a small policy change and host instructions, not a new search backend, task database, model launcher or migration of stored research.

## 1. Resolve the ceiling in one place

Today `ScoutConfig.max_parallel` defaults to `5`, `research_policy()` dumps the same Scout settings for every skill, and the MCP tool knows only `main_model`. Simply changing `5` to `16` would increase Ordinary and would not change installations that copied the old example. Do not infer the workflow from a project name or model ID.

### Proposed interface

In `src/agent_native_research_library/research_policy.py` define one `Workflow` literal with the three exact skill names and a table of defaults. Add a trailing `workflow: Workflow = "ordinary-research-survey"` to both `research_policy(agents, main_model, ...)` and `mcp_server.get_research_policy(main_model, ...)`. Forward it by name. Reject unknown values at the tool boundary and in direct calls. Keep the returned `scout.max_parallel` a positive integer; do not make callers merge configuration themselves. Add `workflow` and `scout_limit_source` (`workflow_default` or `explicit_config`) at the top level for diagnostics. Preserve model selection, effort, review candidates, capability warnings and the absence of side effects.

| Request | No explicit limit | Explicit `agents.scout.max_parallel: 3` | Copied old setting `max_parallel: 5` |
|---|---:|---:|---:|
| No workflow (old client) | 5 | 3 | 5 |
| `ordinary-research-survey` | 5 | 3 | 5 |
| `deep-research` | 16 | 3 | 5 |
| `novelty-check` | 16 | 3 | 5 |

**Compatibility rule:** an explicitly configured positive integer remains a global override, including an explicit 5. Never guess whether a value came from an example or a deliberate budget. This release changes defaults, not the meaning of an explicit setting. No new YAML keys are required.

- Keep the existing strict field in `config.py`. Distinguish omission via `"max_parallel" in agents.scout.model_fields_set` on the validated object **before** dumping. For an omitted limit use `agents.scout.max_parallel` for Ordinary/legacy and the policy table's 16 for Deep and Novelty. Replace the value only in a fresh output dictionary. Do not mutate a cached `AgentsConfig` or round-trip it through a full dump that materializes implicit defaults. Exercise the real YAML loader as well as direct model construction.
- In `config.example.yaml` and `docs/design/doing/agents.example.yaml` comment out the global limit, explain the three defaults and show how to pin all workflows to five. Keep the model and review settings. Update `README.md` with the same migration instruction: remove **only** the explicit `max_parallel` key to opt into workflow defaults, reload the server and check all three responses. Never rewrite a user's configuration automatically.
- New skills on an old server: only on a confirmed unsupported `workflow` argument retry the legacy call and honor its returned cap. Do not assume 16 on failure. If no valid policy is available, avoid delegation, search directly if permitted and disclose the gap. An old client on a new server keeps the previous behavior.

## 2. Ship one shared search guide

Add `skills/ordinary-research-survey/search-strategy.md`. Link it from the shared `evidence.md` Dispatch section and require all three active `SKILL.md` files to use it. Each skill supplies its own literal workflow name, even when reading the guide from the Ordinary directory. Check `integrations/install.sh` installs the sibling file for every supported host. Do not edit the retired `DISABLED.md` or resurrect the old search agent.

Keep the shared guide short: one worked cross-assignment, the dispatch and recovery rules below, and the difference between internal planning and externally shareable prompts. Leave reading, attribution, duplicate handling, review and confirmation rules in their existing guides.

| Skill file under `skills/` | Integration point |
|---|---|
| `ordinary-research-survey/SKILL.md` | After local lookup, split complementary gaps; cross a decisive term where useful. No mandatory run directory, formal ledger or reviewer. |
| `deep-research/SKILL.md` | After scope and mode selection, plan across RQs and lenses, then update the RQ × lens table from attempts. For Refresh, assign the exact plan items, not regenerated templates. Preserve Patch scope. |
| `novelty-check/SKILL.md` | After saving and rereading claims, assign public search routes per current revision and cutoff. Reconcile receipts before the condition matrix and again before review. Never count a prior survey or another proposal's search as a fresh attempt. |

### Host procedure, not library scheduling code

1. Check authorization, allowed use of each provider, tool availability, deadlines, cost and host limits. Use the selected model and effort from the existing policy. Calculate a caller's live ceiling as the minimum of the resolved policy, any stricter owner limit and host capacity. Set it to zero without permission or a usable Scout. Account for live children across **all** tasks before adding any. Respect provider rate limits separately; on throttling reduce pressure, honor retry timing or switch to another permitted channel.
2. Allocate one owner per planned cell, then group cells into complementary assignments using the design's priorities. Give each Scout a public question, family boundaries or independent-discovery brief, channels, window, exclusions, safe prior hits where appropriate, a private staging path, a budget and a stop time. Do not send private planning metadata to search providers. Use opaque assignment handles for sensitive work. No recursive delegation or shared writable output file.
3. Ask for the actual model/agent identity where known, exact public queries and routes, dates, failures, counts, hit IDs, versioned originals, locators, excerpts, newly discovered terms and unresolved questions. Keep evidence separate from judgement. Process completed assignments immediately. Refill only released slots. A timed-out or disconnected child still consumes a slot until the host confirms termination; if state is unknown, do not launch replacements that could exceed the cap.
4. Reconcile attempts, inspect conflicts and send a targeted second wave, preferably to different searchers. Do not issue identical retries merely to raise the coverage count. After a restart, reconcile live children and durable attempts first. If a search never ran, do not invent a query. Keep an unissued cell as a gap; use `not_run` only for a concrete query and source that could not be executed.
5. Close the main pool before review. Pass the resolved workflow policy to the authorized independent reviewer, not the main agent's decisions or unapproved private content. A reviewer without Scout capability searches directly or reports the limitation. The existing review `scouts_used` count is **not** a peak-concurrency measurement. Preserve `not_completed` when an independent review cannot be established.

## 3. Preserve attribution without changing receipt schemas

Deep and Novelty keep a compact, trusted run-local plan (for example `search-plan.md`) and separate per-assignment attempt files. Only the main agent edits the plan. Keep the initial rows and append follow-ups; never replace failures with later successes. Ordinary can keep the same information in context. Use English for authored material and preserve the actual queries verbatim.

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

## 4. Acceptance and rollout

### Offline checks before release

1. Extend `tests/unit/test_deep_research.py` and `tests/unit/test_mcp_server.py`: exercise every row of the policy table through the function and MCP. Include omitted scout block, models-only YAML, copied example, explicit 1, rejected zero/negative/boolean/string, invalid workflow, legacy request and alternating calls on one config. Keep `tests/unit/test_fetch_retirement.py`'s legacy default and review ordering/permission checks intact.
2. Check all installed guides resolve, call policy with the correct name and preserve the direct fallback. Exercise the nine-cell example with a scripted host trace: three initial owners, partial success, one unavailable channel, a successful zero, a lost acknowledgement and reassignment. Verify the denominator, distinct routes and surviving gaps manually against the receipts. Do not present prompt-string checks as dispatch tests.
3. Replay a Deep receipt set through Refresh with different Scout owners. Require unchanged lineage and no extra replay caused by worker IDs. Test a mid-run Novelty revision change, wrong cutoff, no-start-year mechanism search, withheld private query and independent review without delegation. Verify that no forbidden content entered prompts, public notes or receipts.
4. Run `uv run --frozen ruff check`, `uv run --frozen mypy src` and `uv run --frozen pytest -q`. Record deviations and skipped live tests. Do not alter personal agent profiles to create capacity.

### Host acceptance, separate from offline success

- Capture timestamped launch, completion and confirmed cancellation events by caller and assignment. Test host capacities 0, 1, 3, 5, 16 and above 16 with enough ready work. With default settings, Ordinary never exceeds 5 and Deep/Novelty never exceed 16. Demonstrate that a seventeenth ready assignment waits for a release, not merely an elapsed timeout. Exercise reduced budgets and a provider throttle. An unavailable 16-slot host means the full-capacity case is **untested**.
- Retain Gate C's three-Scout stall trial (one stalled at least five minutes). Verify a decisive original before it returns. Check duplicate downloads independently of stored versions, surface conflicting bytes and reject silent edits after freeze. Review the reviewer pool separately only on an authorized capable host.
- Compare direct search, five Scouts and up to sixteen on matched public inputs, cutoff, model, query budget and fresh or identically seeded holdings. Include an Ordinary paper/implementation question, a Deep counterexample and Novelty cases with an exact precedent, partial overlap and insufficient evidence. Record actual peak, routes, relevant verified originals, missed known targets, cost, latency and adverse outcomes. Report budget exhaustion and capability differences. Do not claim recall gains from parallelism alone.
- Roll out the policy and prompts together after compatibility checks. If cost or throttling regresses, explicitly pin `agents.scout.max_parallel: 5` and reload while investigating. This restores the old default ceiling, not the old prompt behavior. Revert the guide changes separately if needed. No archive or registry rollback is required.
