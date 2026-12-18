# Protocol 4 agent discovery contract — implementation review

**What this change does:** It moves public discovery to the main agent, keeps optional operator searches, derives managed delivery from the owner's settings, and replaces the agent's audit feed with readiness and paged facts. It separates wire protocol 4 from enrollment format 3.

**Verdict: request changes before rollout.** The response split is sound. The main blockers are at the boundaries between two discovery writers, between delivery and settings refresh, and between operator and embedded runs. I reproduced failures on all three boundaries. The required test of actual agent behavior is also missing.

- Root: `/home/yu/workspace/Agent-native_Research_Library`. Locations below are relative to this root; `acquisition/` in code locations means `src/agent_native_research_library/acquisition/`.
- Base: `ef21eaa738dcae4ad2a96774aad099cb60c0c1ba`. Reviewed the requested 28-file `git diff HEAD` (+433/−180), checked it against the scratch snapshot, and inspected relevant callers outside the diff. Ignored the unrelated design moves. The untracked scenario is discussed separately, not counted in the diff.
- Authority: `docs/design/doing/agent-discovery-contract.md`, especially lines 43–55 and 59–85, with the final owner decisions in `reports/DOING/code_review/claude-opus-5-5_e32e43f_261217-1451-agent-discovery-contract.md`. I did not require the earlier draft's discovery flags, filtered event stream or schema change.
- Load assumed: a trusted Unix owner with one pump/listener, concurrent foreground operator and agent activity, and hundreds to thousands of screened editions. The correctness failures need only one run and one or two works. No adversarial owner is required.

## Must fix

### 1. High — agent screening can permanently block operator pagination

**Location:** `acquisition/supervisor.py:184–230, 282–296`; `acquisition/service.py:96–114`; `skills/ordinary-research-survey/acquisition.md:20`.

**Problem and evidence.** Protocol 4 now expects both writers to discover and screen into the same operator run. An edition key is computed from the parsed identifier, but replay requires equality of *every* `Work` field. The guide's valid example supplies a year but no `published`; the operator supplies the publication day. The Scout flags are committed before `service.screen`, and `screened_batch` is committed only after the entire loop. A `metadata_conflict` aborts `discover` before it schedules the next cursor. `continue` reuses the stored page and the same flags, encountering the same conflict. Neither an actual retry nor changing a relevance decision repairs that metadata.

I screened a versioned arXiv identifier via `api.apply`, then used a mock provider with two positive hits, total three, and the same title and year for the first hit, differing only by the additional day. Both `discover` and its `retry_failed=True` continuation raised `metadata_conflict`. Only offset 0 was requested and only the first edition existed. The reverse order also rejects the agent's partial description. `tests/unit/test_supervisor.py:55–91` exercises replay by **one** writer, not overlap. This equality check predates the diff; the new two-writer contract makes it a normal execution path.

**Impact:** A common duplicate loses unrelated discoveries from the same batch and later pages. The owner cannot complete the pass by continuing the run.

**Fix:** Make compatible observations of the same canonical edition idempotent, with cutoff validation and preserved source metadata. Distinguish missing fields from contradictory facts. Record genuine conflicts for adjudication without poisoning the remainder of the batch or cursor chain. Test both writer orders, replay, differing precision and a real contradiction. Do not simply ignore every metadata conflict.

### 2. High — refresh can lose an eligible download permanently, and retries unrelated denials

**Location:** `acquisition/ledger.py:351–375`; `acquisition/transfer.py:41–48, 142–167, 202–226, 526–539`; `acquisition/bridge.py:82–110`.

**Problem and evidence.** `acquire` reads the old scope, releases the ledger transaction, then checks the archive and the cached grant. The edition lock does not serialize `refresh`. The following interleaving is possible between the listener and the pump:

1. The pump looks up a pending, versioned arXiv edition with `providers=[]`.
2. The owner adds arXiv and a matching bind refreshes the run. There is no `unavailable` row yet to requeue.
3. The pump concludes `provider_denied` from the old scope. `update` checks that transfer is allowed on the now-current run, but does not revalidate the denial, and commits `unavailable`.
4. Every subsequent refresh sees equal source sets and returns. The PDF pump excludes unavailable items. A metadata handoff does not retry the PDF.

I forced the rebind at the archive lookup, then rebound again and ran startup migration. `details` still showed `delivery=['arxiv']`, `error='provider_denied'`; `pump` reported `eligible=0`. Conversely, changing `[]` to `['doi']` alone put a denied arXiv edition back in `pending`: the SQL resets **all** denials on **any** set change, including removals. The existing sequential test (`tests/unit/test_skill_binding.py:59–95`) cannot see either case.

**Impact:** Readiness may report completion while an authorized missing original will never be attempted, or report waiting when the added source cannot deliver that edition.

**Fix:** Check the edition's current source eligibility in the transaction that persists a denial; leave it retryable if eligibility changed. Reconcile only eligible `provider_denied` rows, including stale ones on equal-set refresh. Keep cancellation, withdrawal, other errors, receipts and backoff for unrelated work intact. Add a deterministic barrier test and a source-add/remove matrix.

### 3. High — refresh runs before host validation on `continue`, but not at all on owner resume

**Location:** `acquisition/supervisor.py:61–79, 384–389`; `acquisition/ledger.py:203–248, 351–392`; `src/agent_native_research_library/cli.py:1232–1240, 1282–1301`.

**Problem and evidence.** `refresh` checks UID and cancellation, not enrollment or the host account identity. `continue` commits it before `attach` verifies either. I created an embedded run through `open_run` with an explicit empty delivery grant and an owner who allowed arXiv. The real supervisor `main()` for `continue` exited with `not_hosted`, **but the run now allowed arXiv**. Replaying the original authenticated open failed `request_conflict` because the stored spec had changed. `tests/unit/test_supervisor.py:31–43` checks `attach` and the pump in isolation; neither exercises this failing command. This is a same-owner task isolation failure, not a cross-UID exploit. The failed command did not itself download anything.

In contrast, `acquisition control … resume` calls `control` directly and checks the stale source subset before restoring `running`. With an enrolled paused run, adding arXiv resumed into `delivery=[]` with the denied item untouched; removing arXiv made resume fail `revoked`. I also reproduced a successful explicit budget `extend` leaving the old empty grant and denial after the owner increased the budget and added arXiv. No daemon cycle refreshes these runs; startup migration is not a continuous watcher.

**Impact:** A rejected operation can widen an unrelated embedded task's grant and break recovery, while the documented resume path cannot restore delivery on the intended task. This violates the rollout rule at design line 71.

**Fix:** Centralize the transaction-level refresh for authenticated enrolled runs. Validate UID, enrollment/host identity, cancellation and the requested transition before committing a scope change; do not require the obsolete provider subset to pass before replacing it. Use that operation from bind, startup, `continue` and enrolled resume/explicit budget resumption. Keep embedded grants unchanged. Roll back on failed validation. Test failed `continue` for no mutation, and both directions of source changes on resume, preserving the account, stop and budget.

### 4. High — the agent instructions can send an operator reconnect to a different budget

**Location:** `skills/ordinary-research-survey/acquisition.md:5, 11–17`; `src/agent_native_research_library/mcp_server.py:796–805, 808–822`; `acquisition/binding.py:83–109`; `acquisition/ledger.py:47–55`; `acquisition/supervisor.py:371–383`.

**Problem and evidence.** The guide initially says to reuse a supplied handle, but later unconditionally says to repeat the identical binding on reconnect. The MCP description says to bind first. An operator task has no such original binding. `start` uses cohort `main`, whereas auto-bind always uses `skills-v1`. Scope comparison removes providers and optionally cutoff, **not cohort**. I enrolled a budget-stopped operator run and auto-bound every field from its visible contract, including the exact cutoff. The two returned scopes compared equal, but the handles differed and `stop` changed from `budget_reached` to null. Keeping cohorts isolated is correct; treating auto-bind as recovery for both is not.

**Impact:** Following the reconnect instructions can abandon operator receipts and accounting and start exploration on a fresh account. This is a demonstrated consequence of the instructions, not a claim that every model takes that branch.

**Fix:** Put one explicit decision order in the tool and shared guide: no sharing → no binding or managed intake; supplied operator handle → use it directly, including after reconnect, check `details`/`progress`, and report loss or refusal without auto-binding; only an originally auto-bound task may replay its bind. Do not weaken the cohort fence. Also qualify the default/full MCP instruction at line 821: `submit_survey` is for independent intake, not a second submission path for a managed task. In managed mode the agent screens and the host downloads. Exercise this with a stopped operator handle and a reconnect.

## Should fix

### 5. Medium — metadata-only job receipts disappeared with the audit feed

**Location:** `acquisition/service.py:292–328`; `acquisition/bridge.py:82–110`; `acquisition/transfer.py:307–327, 369–372`.

**Problem and evidence.** PDF handoff writes `works.job` and `works.intake`, but metadata fallback stores the acknowledgment only in the private `metadata_accepted` event. `details` exposes the former fields only. In a scratch run with a missing, unversioned arXiv work, `Bridge.tick()` obtained a real local metadata job ID. The same work in `details` said `state=unavailable`, `error=edition_required`, `intake=pending`, `job=null`. The host suppresses further metadata handoff precisely because that receipt already exists. The former agent event stream carried it; `page` is a provider-search interface, not an intake receipt lookup.

**Impact:** Agents cannot distinguish accepted metadata from no submission and cannot report or reconcile the job as required by the Prefill and details contract. Marking the original itself as accepted would also be wrong.

**Fix:** Project a separate typed, allowlisted metadata acknowledgment for the page's keys, including historical accepted rows, without returning raw events. Keep PDF readiness and PDF intake independent. Test missing original → metadata accepted → reconnect, as well as the normal PDF job/archive/index lifecycle through **agent** `details`, not just `owner_view`.

### 6. Medium — paging bounds the wire response, not the work

**Location:** `acquisition/service.py:235–262, 300–322`; `src/agent_native_research_library/registry.py:165–173, 262–267`; `acquisition/ledger.py:94–117`.

**Problem and evidence.** Each page fetches and copies every `w.*` under `BEGIN IMMEDIATE`, then resolves every work using a fresh registry read and recomputes breadth before slicing by `after`. Only the final expansion is page-local. In an instrumented scratch run with 1,000 synthetic screened editions, no versions and default 100-item pages, one traversal entered `Registry.read` **10,010 times** and took **5.81 s** locally. This is a count of registry reads, not a production latency estimate. `progress` does not have this problem. The 500-item test checks output and order, not read amplification.

**Impact:** A traversal performs roughly `N × ceil(N / limit)` registry lookups and repeatedly takes the ledger writer slot for full snapshots. Small pages make the economics worse; this matters for uncapped collection and concurrent pumping.

**Fix:** Fetch complete rows with SQL keyset pagination and `LIMIT limit+1`. Compute exact global breadth from a narrow projection with batched identifier resolution in one registry snapshot, not a connection per work. Preserve alias/withdrawal semantics; avoid an epoch-only cache that misses registry changes. Add a query/connection-count regression test rather than a timing threshold.

### 7. Medium — the central behavioral acceptance case is not exercised

**Location:** `docs/design/doing/agent-discovery-contract.md:59–67, 75–85`; `skills/ordinary-research-survey/search-strategy.md:15–23`; `tests/unit/test_skill_binding.py:59–95, 98–149`; adjacent untracked `tests/scenarios/discovery_turn.py:1–9, 25–33`.

**Problem and evidence.** The tracked diff tests backend contracts but contains no controlled agent search scenario. The adjacent prompt generator explicitly says **no tools**, supplies completed holdings and asks the model to stop at the first needed result. Its first case is already resumed. Even a perfect answer cannot demonstrate an actual lookup, native search result, then `screen`. It supplies a denial but does not exercise unavailable, failed and successful-zero searches. The shared search-strategy guide is unchanged: its zero-vs-failure accounting is framed for Deep/Novelty, not the complete outcome distinction for all workflows.

**Impact:** The exact failure motivating protocol 4 can recur while all automated checks and a next-action text exercise pass. This is a coverage gap, not evidence that any particular model failed.

**Fix:** Keep the inexpensive decision prompt if useful, but add the specified opt-in controlled runtime with a trace of calls and results. Start a new explicit Prefill with no delivery, local target already met and a real coverage gap. Return one novel relevant edition and verify lookup → native search → screen, no download/body read. Exercise no sharing, stop, denial, unavailable, failed and zero-hit outcomes; state those distinctions once in the shared strategy. Record model IDs and observations per family before acceptance. Do not make live paid calls part of routine CI.

## Architecture, deletions and verification

**What works.** The shared `api.apply` reducer keeps MCP and delegated CLI aligned. `service.contract` reads authenticated stored scope; `progress` aggregates a single ledger snapshot and excludes withdrawals. `details` uses stable screening order for ordinary state updates, filters item fields and summarizes operator routes; `page` only reads an authorized stored result. `Bridge.status` owns the raw administrative view. Identity, usage and stop remain ledger-owned. The versioned socket, listener check, explicit truncation failure and enrollment constant address the earlier design-review blockers without rewriting historical enrollments.

**Obsolete surface.** I found no active `public_arxiv`, `explicit_prefill`, `--public-arxiv`, `progress.cursor`, acquisition `assess`, parallel agent audit feed or operational protocol-3 requirement in the target. Literal historical mentions remain in the design and `tests/unit/test_skill_binding.py:61` (the latter can simply say “historical empty delivery grant”). The unrelated assessment helpers, holdings/provider pagination, owner audit cursor, internal `Scope.providers`, installation format 3 and `ENROLLMENT = 3` are not obsolete wire paths. The separate owner CLI schema was explicitly deferred in the design review. Existing copied user policy blocks still require the documented manual merge; changing the template does not update them.

**Lean.** Keep the contract and owner view separate. Remove the blanket retry and unconditional reconnect instruction, not the identity or policy checks. Centralize refresh eligibility rather than adding more independent pre-attach writes. Do not restore raw events to recover a single receipt.

**Validation.** Used CodeGraph impact/caller inspection, direct caller and SQL tracing, scoped legacy searches and `git diff --check`. In an isolated scratch copy with temporary HOME/config/library, `uv run --offline --no-sync ruff check src tests` passed, and `uv run --offline --no-sync pytest -q tests/unit/test_{acquisition*,skill_binding,retirement,supervisor,mcp*}.py` passed **82 tests in 18.27 s**. Ten additional scratch-only probes reproduced the behaviors and measurement above; these are diagnostic reproductions, not ten product acceptance passes. Provider and Scout overlap used a mock transport and stub scores. No product edits.

**Not checked:** full unrelated suite, live model families, live providers, installed clients or rollout on a real historical ledger/registry copy. No production library or personal library configuration was opened. The synthetic historical-row tests are not a substitute for the design's pre-deployment paired-copy migration drill.
