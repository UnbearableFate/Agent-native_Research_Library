# Protocol 4 agent discovery — round 2

**What this change does:** The main agent discovers and screens literature. The host can add approved searches, owns delivery and accounting, and exposes readiness and paged facts instead of its audit stream. The revision merges overlapping observations, synchronizes enrolled grants and adds live agent traces.

**Verdict: request changes before rollout.** The original pagination deadlock and stale-denial write are fixed. The most consequential regressions are a recoverable intake commit becoming a permanent failure after enrichment, and the loss of almost all transfer audit events. Also, the recorded Codex Prefill would fail the real MCP validator at both binding and screening. The green live summary is not protocol acceptance.

**Scope.** Root `/home/yu/workspace/Agent-native_Research_Library`, HEAD `ef21eaa738dcae4ad2a96774aad099cb60c0c1ba`. Reviewed the specified 29 tracked files (+617/−209), `tests/scenarios/discovery_live.py` and `reports/protocol4_discovery_live/`, excluding the unrelated design moves. Locations are relative to this root; `acquisition/` below denotes `src/agent_native_research_library/acquisition/`. Authority: `docs/design/doing/agent-discovery-contract.md`, including its revised migration rules at line 71. Compared with `reports/DOING/code_review/gpt-6.3-astra_ef21eaa_261217-1539.md`.

## Round 1 disposition

| R1 | Result | What changed / what remains |
|---|---|---|
| 1. Two discovery writers | **Core fix works; recovery regression** | `screen` serializes the merge, checks cutoff and cross-field dates, increments epoch on enrichment, and tolerates partial replay. `classify` catches only `metadata_conflict`, logs the route/key and continues. `tests/unit/test_supervisor.py:93–130` exercises the next pages and replay. See 1 and 8 below. |
| 2. Denial vs source addition | **Fixed for the reported race** | `transfer.py:223–236` rechecks current scope and writes under one `BEGIN IMMEDIATE`. An earlier grant addition produces `retry_wait`; a later one is handled by sync, even on equal source sets. The arXiv check matches the only automatic download branch. Unrelated namespaces are no longer reset. See 2 and 5 for separate regressions. |
| 3. Enrollment / resume | **Ownership fixed under the revised design** | `supervisor.py:61–117,143–154,419–423` and `binding.py:81–109` check enrollment, UID and host account, exclude cancellation, and preserve embedded grants and stop/budget state. Sync runs on cycles, bind and `continue`. `ledger.control` and `extend` still do not sync themselves: removal can mean `revoked` until the next sync. This is explicitly allowed now, not a missing fourth hook. |
| 4. Handle selection | **Partial** | Shared guide and managed-vs-independent intake instructions fixed. Four entry points still instruct auto-binding; the tool doesn't exclude use of an existing handle under no sharing. See 4. |
| 5. Metadata receipt | **Normal path fixed** | Page keys project `metadata_job` separately from the PDF job, including historical events, without exposing event payloads. `tests/unit/test_retirement.py:185–186` confirms this. A lost acknowledgment still matters; see 1. |
| 6. Paging | **Registry amplification fixed; SQL not bounded** | First-page-only accounting/results and page-local resolution work. The 500-item test checks resolution counts and stable order across insertion. The ledger still scans repeatedly; see 7. |
| 7. Behavioral test | **Useful observations, not a passing acceptance test** | Both families attempted searches. Neither was shown a met breadth target, and the stub accepted commands that production rejects. See 6. |

## Must fix

### 1. High — enriching an edition can permanently break recovery of an accepted metadata job

**Location:** `acquisition/service.py:112–126,136–156`; `acquisition/transfer.py:317–337`; `acquisition/bridge.py:82–110`; `src/agent_native_research_library/survey_intake.py:244–274,297–321`.

**Failure and evidence.** The new merge makes `published` mutable. Metadata submission uses a stable ID derived from run/key, but its fingerprint includes `published_at` when present. The registry commits the job before the separate ledger transaction records `metadata_accepted`. A repeat of identical content is safe; a repeat after compatible enrichment is not.

I screened a year-only arXiv edition, returned a mock 404, let the real `_accept` commit, and interrupted immediately before the acknowledgment was logged. `get_survey_status` showed the durable job. I then screened the same work with the matching day and reattached twice. **Both ticks raised `idempotency_conflict`; both details responses showed `metadata_job=null`.** The bridge catches `ValueError`, not this `LibraryError`. `pending` continues to select the row and `cycle` catches the exception at run granularity. Later metadata items in that loop can starve. No second job is created, but the real receipt becomes inaccessible through the managed task.

**Fix:** Recover the existing metadata receipt by stable submission and item identity before rebuilding a request from mutable facts, analogous to the PDF recovery path at `transfer.py:340–359`. Validate owner/project, item and source identity; don't suppress arbitrary fingerprint conflicts or mint a new submission. Record the recovered job idempotently. Test the exact commit → lost acknowledgment → day added → restart sequence, with another unavailable item behind it. The existing fault injection in `tests/unit/test_acquisition_transfer.py:42–55` covers PDF handoff only.

### 2. High — the atomic denial refactor silently drops normal transfer history

**Location:** `acquisition/transfer.py:42–53,156–166,203–236,367–432`; `acquisition/service.py:382–410`; design lines 49–55.

**Failure and evidence.** In HEAD, `log(..., "changed", ...)` ran after every update; only the epoch bump was conditional. In `_set` both are now inside `if fields.get("state") == "conflict"`. Both the ordinary `update` path and the new transactional failure path use `_set`. A scratch mock PDF transfer reached `verified` / `accepted` with a job, but the entire fresh run's events were `opened, owner_enrolled, local, included, dispatch`. There was no `changed` event. The owner view's 100-event display limit cannot explain five rows.

**Impact:** Retry reasons, denials, verification, reuse, handoff and archive transitions are overwritten in the current row without a durable audit trail. Dispatch and metadata events do not reconstruct them. Hiding events from agents was intended; ceasing to record them was not.

**Fix:** Dedent the log call, leaving only the conflict epoch bump conditional. Assert the private event sequence and epoch across a failure/retry and successful handoff, and assert that neither agent response exposes it.

### 3. High — a separately approved operator search still requires enabling PDF delivery

**Location:** `acquisition/supervisor.py:283–297,404–423`; `acquisition/provider.py:72–75,165–171,207–214`; `docs/acquisition-host.md:22–24,36`; design lines 7–9, 43–45, 80.

**Failure and evidence.** `start` now enrolls with only the settings' delivery sources and persists the explicit `--arxiv-query` list separately. `discover` performs local lookup, but `enqueue` requires arXiv in the delivery list **before even looking up an existing route**. Physical `request` independently makes the same check for both modes. With an enrolled query and delivery synchronized to `[]`, two discovery attempts after `attach` failed `local_or_provider_missing` before `execute`; `details.results` was empty. A new start prints a handle before this failure. Removing delivery also blocks `continue` from reusing a previously fetched page through this path.

**Impact:** The documented exact-route approval is insufficient. An operator must enable downloads across the owner's enrolled tasks just to use the approved search. This is about the managed operator path, not a claim that native runtime search is blocked. HEAD also checked provider authority; the revised contract assigns that setting a delivery-only meaning.

**Fix:** Authorize managed exploration from the trusted route approval, including allowed cursors/retries, separately from the PDF source check at dispatch. Keep local-first, stop, pacing, owner and embedded-host authorization checks. Do not simply delete both guards or append arXiv to the delivery list. Test an exact approved query with two pages and `delivery=[]`, no PDF traffic, no extra route, and continuation after source removal.

### 4. High — workflow entry points can still direct an operator task onto a fresh account

**Location:** `skills/deep-research/SKILL.md:8`, `skills/ordinary-research-survey/SKILL.md:8`, `skills/novelty-check/SKILL.md:8`, `skills/research-prefill/SKILL.md:6`; compare `skills/ordinary-research-survey/acquisition.md:5–17`, `src/agent_native_research_library/mcp_server.py:797–802,821–826`, `acquisition/binding.py:83–109`.

**Failure and evidence.** The shared guide now gives the correct precedence. The four top-level instructions still say to automatically bind, most directly Deep's “First automatically obtain or resume ... via ... auto”. They reference the guide but do not make that action conditional on the absence of a handle. The tool says use the supplied handle directly and prohibits only *binding* under no sharing. The integration block does forbid intake, so the problem is inconsistent instructions, not absence of any safeguard.

I stopped an operator run by reporting usage above budget and followed the entry-point bind with every visible scope field. The returned scopes were equal, handles different, and `budget_reached` became null. This is expected backend isolation (`main` vs `skills-v1`), not a faulty scope comparison. No live case supplies an operator handle. A model following the shared guide avoids the failure; a model following the unconditional first action abandons the operator's receipts and stop.

**Fix:** Delete the four unconditional auto-bind commands in favor of the shared decision rule. State no sharing → no managed task use/intake first in MCP too, then supplied handle only, then auto-bind if applicable. Test stopped operator reconnect and refused handle with no fallback bind. Keep the cohort fence.

## Should fix

### 5. Medium — an older sync can undo a completed bind's delivery update

**Location:** `acquisition/supervisor.py:86–109,143–154,178–189`; `acquisition/binding.py:81–109`; `acquisition/ledger.py:94–117,203–226`.

**Failure and evidence.** The listener serializes binds, not the pump or foreground `continue`. Sync reads policy *before* acquiring the ledger writer slot. I paused an empty-source sync at transaction entry, added arXiv and completed a second bind returning `delivery=['arxiv']`, then released the older sync. `details.delivery` reverted to `[]` until another sync. In the reverse direction the live policy subset check fails closed; this is not evidence of an unauthorized download. The denial recheck in `acquire` cannot order two policy snapshots.

**Impact:** A completed rebind can immediately appear stale, refuse an eligible edition or temporarily revoke access. The next successful cycle repairs it, so this is not R1's permanent lost retry.

**Fix:** Sample the settings inside the writer transaction, before selecting/updating runs, so serialized sync writers cannot apply their observations in reverse order. Test both directions at the transaction boundary, not just a bind during archive lookup.

### 6. Medium — the controlled harness reports a successful Prefill that the real tool rejects

**Location:** `tests/scenarios/discovery_live.py:59–68,92–127,159–188,235–278`; `reports/protocol4_discovery_live/README.md:9–19`, `codex-prefill.jsonl:1,6–7,134`, `claude-prefill.jsonl:1–5,13–16` in that directory; `acquisition/binding.py:19–25`, `acquisition/api.py:25–29,59–77`, `src/agent_native_research_library/settings.py:9–10`.

**Failure and evidence.** All 14 recorded exits are zero with empty `problems`. The stub takes an untyped dict, logs before success, and returns a key for any `screen`. The checker looks for an identifier substring anywhere in a command. Offline validation against `Bind` and `api.commands` rejected the Codex bind (retired `explicit_prefill` and `public_arxiv`), **all 104 screens** (local `paper_id`; novel `url` and `snippet`) and the publish command. I also replayed lines 1 and 7 against the real in-process FastMCP research tool with scratch dependencies: both returned validation errors. Claude's Prefill commands passed schema validation. These are observations about the supplied traces, not a prediction of how either model would respond to real validation feedback.

The stub reports 103 originals ready before screening, returns 103 holdings even for a default 100-item page, and always returns empty `details` without breadth or target. Neither model saw `103 relevant / 100 target` before searching. Claude explicitly says it did not screen the local records and that the novel item never appeared (`claude-prefill.md:5–7,24`). The traces show search intent, not successful execution of the motivating case.

The outcome checks also accept empty traces for failed/zero/unavailable, and adjacent denial calls do not establish concurrency or whether the first denial had arrived. Codex retained a network-capable shell and used it in the unavailable case, as the README acknowledges. The MCP log cannot certify absence of shell calls in other cases. The no-sharing and stopped traces show no stub search; that narrower observation is useful.

**Impact / fix:** Mark the existing evidence as partial. Reuse the strict command types and a stateful scratch reducer, provide valid local identifiers, expose the met target and verify it was observed before discovery. Check successful bind, local lookup, actual search outcome, accepted novel screen and subsequent item state, not merely attempted arguments. Capture success/error and dispatch timing, isolate or record non-stub tool use, and fail incomplete traces/nonzero exits. Keep paid runs opt-in; use the saved invalid commands as cheap offline negative fixtures. No live run was launched for this review.

### 7. Medium — later pages and idle sync still do history-sized work under the writer lock

**Location:** `acquisition/service.py:270,338–358`; `acquisition/supervisor.py:61–66,92–117,186–189`; `acquisition/ledger.py:24–44,94–117`; `tests/unit/test_acquisition_transfer.py:128–158`.

**Failure and evidence.** The new test counts `resolve` calls correctly, but not ledger work. On the installed schema with 5,000 works and 5,000 metadata receipts, a one-item later page after row 4,010 used `SCAN events` for acknowledgments (~75,000 SQLite VM instructions). The item query searched the `(run,id)` index by run and used `USE TEMP B-TREE FOR ORDER BY` (~43,900 more). `LIMIT` bounds the result, not that scan. The same unindexed events table is probed for enrollment by both `EXISTS` and `_hosted` for each run on every sync. With 200 events per finished enrolled run, no works and unchanged settings, one sync took approximately **1.56M / 6.13M / 24.25M** VM instructions for **50 / 100 / 200** runs. These are progress-handler counts, not production timings.

**Impact:** Traversal still repeatedly scans history, and even idle four-second cycles scale roughly quadratically in this fixture. These queries hold `BEGIN IMMEDIATE`, contending with screening, acknowledgment, binding and cancellation. Restoring the missing audit events makes unindexed scans more expensive.

**Fix:** Provide an index supporting run + rowid order (SQLite's ordinary `works(run)` index includes rowid), indexed enrollment lookup and keyed metadata receipt lookup, e.g. a partial expression index on run and extracted key for metadata acknowledgments. Ensure existing ledgers receive the indexes through the supported upgrade path. Recheck plans and relative VM scaling, including unrelated historical runs. Avoid adding a second mutable receipt store or a cache keyed only by epoch.

### 8. Medium — contradictory authors are silently accepted as spelling variants

**Location:** `acquisition/service.py:136–156,208–210`; `acquisition/supervisor.py:237–254`; `skills/ordinary-research-survey/acquisition.md:23`; design line 71.

**Failure and evidence.** `combine` checks title, year and publication day, but never compares two present authors. I screened the same edition/title/year first with `Alice Adams` then `Bob Brown` plus a day. It returned the same key, kept Alice, and merged the day without a conflict. This is deliberate first-writer preference in the docstring, not the documented “fill missing facts, reject contradictions” rule. The operator exception handler cannot log what `combine` accepts.

**Impact / fix:** Material discrepancies are invisible and the first author influences cross-identifier duplicate credit. Normalize supported spelling/order variants; when two populated names cannot be reconciled, surface a conflict for adjudication rather than silently treating every difference as equivalent. Test absent, equivalent and clearly incompatible names in both writer orders while preserving batch progress.

## Architecture, simplification and verification

**Keep:** One MCP/CLI reducer, stored-scope contract, snapshot readiness excluding withdrawals, allowlisted detail pages, and a separate owner view. Keeping wire protocol 4 independent of enrollment and installation format 3 is correct. Versioned sockets, the listener check and truncation detection address actual rollout issues. No parallel agent audit feed or active retired binding flags were found in the product code. Historical traces are evidence and should not be rewritten to hide bad arguments.

**Simplify:** Keep owner authentication and the cohort boundary. Remove duplicated bind recipes and the stub's parallel definition of success. Reuse stable intake receipt reconciliation instead of re-deriving accepted content. Keep the one transactional `_set` helper, with unconditional audit logging. Do not restore old wire aliases or expose raw events to solve any of these issues.

**Remaining coverage:** In addition to the reproductions above, exercise the PDF job → archive → index transition through agent `details`, not solely `owner_view`; change readiness/withdrawal between pages; and run the required pre-deployment migration drill on an authorized paired ledger/registry copy. The synthetic historical grant test is not that drill.

**Validation:** CodeGraph caller inspection, direct execution-path and SQL tracing, scoped legacy searches and `git diff --check`. Verified the scratch snapshot against the target. In isolated scratch HOME/config, temporary libraries and offline uv: Ruff passed on `src tests`; the focused acquisition, supervisor, skill-binding, retirement and MCP unit set passed **84 tests in 18.03 s**. Ten additional scratch-only diagnostics exercised the failures, schema replay and query costs above; their success means the observations reproduced, not that the product passed those cases. No product changes.

**Not checked:** unrelated full suite, production data/configuration, deployed clients, paid models, real external providers or a real historical migration. The live harness was inspected statically only; its saved traces were analyzed offline. **Overall: request changes.**
