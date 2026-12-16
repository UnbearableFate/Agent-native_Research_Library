# Quality-driven literature acquisition — design and implementation plan

**Status:** A1–A5 opt-in code and local acceptance implemented; not deployed. [Operating guide](../../acquisition.md) · [A5 results and release boundary](../../../reports/DOING/acquisition/a5.md). Runtime baseline `b8ae43d`; historical feasibility work through `8f8cc11`. This supersedes the acquisition target in the [autonomy plan](research-skills-autonomy-design-and-plan.md), especially D2/P2, not the terms of existing grants. [Operating instructions](../../autonomy.md) remain v1 until cutover. No permission, credential, configuration or service change follows from this plan.

**Decision after A0:** adopt a soft token budget (option B). Keep only `min_papers` as a numerical quality target. Remove full-text and examination floors, mandatory reading patterns and the zero-overshoot gate. The [first](../../../reports/DOING/code_review/claude-fable-5-2_e31c4ef_261216-1320.md) and [second](../../../reports/DOING/code_review/claude-fable-5-2_75aa3fb_261216-1332.md) Fable reviews and [A0 experiment](../../../reports/DOING/acquisition/a0.md) concern the earlier design. They inform the recovery, identity and evidence safeguards below, not approval of this revision.

## 1. Decision and boundary

**Collect broadly, ingest asynchronously, read autonomously, and investigate as needed.** The library makes originals available and reports what happened. The research agent decides which evidence matters, how closely to examine it, whether to search further and what conclusions it supports. A trusted host enforces permissions and Scout concurrency, observes usage and controls dispatch. None of these roles certifies the quality of another's reasoning.

```text
local holdings first ──► reuse matching originals ─────────────────► agent selects evidence
        │                                                                    ▲    │
        └─► external search if needed ─► screen, reconcile, fetch ─► verified bytes │
                      ▲                                                   │       │
                      └────────── questions, contradictions, gaps ────────┼───────┘
                                                                          ▼
                                                         durable intake → archive → index
```

* One acquisition service, four independent entry points. Ordinary, Deep and Novelty use it directly, never implicitly start Prefill or inherit its targets. Explicit Prefill prepares holdings through discovery, relevance screening and acquisition; no body-reading or synthesis assignment. None waits at a batch or indexing barrier.
* For open research, start with authorized local search and reuse, then supplement as needed for breadth, freshness, contradictions and missing evidence. If local search is down, disclose incomplete local coverage; do not infer an empty collection or permission for external disclosure. Keep private material local unless authorized. Honor explicit scope, exclusions, publication cutoff and provider terms.
* One-off lookups, user-provided items and Quick triage stay lightweight. Do not turn closed corpora into public searches or downgrade requested research to evade its target. Distinguish relevant holdings from new discoveries. Never require an external search merely to meet a quota when local evidence suffices for the requested scope.
* Three independent outcomes: **breadth** (distinct relevant works), **acquisition** (per-work original and intake status) and **research** (claims and evidence actually checked). A relevant but inaccessible paper contributes to breadth. A downloaded paper may never be opened. An agent may give a supported answer while unrelated imports are still pending.
* The only user resource controls are a **soft task token budget** and a **hard live-Scout ceiling**. No task limits on queries, candidates, included works, files, bytes, download concurrency, waves, retries or elapsed time. No hidden equivalents in adapters, pagination, caches or skills. Retain adaptive backpressure, safety limits, explicit stops, independent review where required and separate owner confirmation. No new scheduler or unattended search grant.

## 2. Reference implementations checked before design

Pinned source and license checks from the original design. These are analogies, not dependencies or performance claims. No upstream code was executed or imported.

| Project and pinned source | Mechanism and test implication |
|---|---|
| [SnowBallSLR, composition](https://github.com/s-matysik/SnowBallSLR/blob/065bac5514531a9a3bbce9785b4bc1d0778b458b/snowballslr/stopping/compose.py#L20-L45), [yield](https://github.com/s-matysik/SnowBallSLR/blob/065bac5514531a9a3bbce9785b4bc1d0778b458b/snowballslr/stopping/yield_rule.py#L11-L49), [frontier](https://github.com/s-matysik/SnowBallSLR/blob/065bac5514531a9a3bbce9785b4bc1d0778b458b/snowballslr/stopping/exhaustion.py#L14-L31) (MIT) | Report observed results and reasons separately. An empty citation frontier does not rule out missing terminology. No universal round or yield threshold. |
| [ASReview Datatools](https://github.com/asreview/asreview-datatools/blob/32c5e3b5e65042716bd70bad17f0ff4da84f908b/asreviewcontrib/datatools/snowball.py#L175-L260) (MIT) | Forward and backward edges with seed provenance. Unmapped seeds are gaps, not zero results. |
| [CoLRev](https://github.com/CoLRev-Environment/colrev/blob/cb6a356e41e078849e48dafab84d3d491528df6f/colrev/ops/pdf_get.py#L336-L385) (MIT) | Check downloads and try alternate endpoints. Keep unresolved retrieval visible without asking about each miss. |
| [PaperQA](https://github.com/Future-House/paper-qa/blob/c692d0dfeac4a0296599f7fe21a253a58b7ac12a/src/paperqa/agents/tools.py#L109-L347) (Apache-2.0) | Separate search, evidence gathering and synthesis. Test a conclusion reversed by an original; generated notes are not source verification. |
| [Open Deep Research](https://github.com/langchain-ai/open_deep_research/blob/1b7d2e80db9faa586165c60e09096dbbfd483a64/src/open_deep_research/deep_researcher.py#L282-L318), [configuration](https://github.com/langchain-ai/open_deep_research/blob/1b7d2e80db9faa586165c60e09096dbbfd483a64/src/open_deep_research/configuration.py#L64-L165) (Apache-2.0) | Configurable supervised dispatch. Queue excess assignments and stream results rather than using a gather barrier. |
| [Scrapy AutoThrottle](https://github.com/scrapy/scrapy/blob/d890731bd74d2da560df5d1e77e7004400fc1e82/scrapy/extensions/throttle.py#L100-L125) (BSD-3-Clause) | Latency-sensitive pacing. Fast failures never increase request rate; provider rules always win. |

## 3. Service ownership and asynchronous paths

Paths relative to `src/agent_native_research_library/` unless noted. This section describes **proposed** operations, not tools available today.

| Existing seam | Change |
|---|---|
| `research_policy.py`, `config.py`, shared guides under `skills/ordinary-research-survey/` | Policy hints are not launch grants. Retain model routing, add effective scope and usage visibility. Thin skill adapters; no per-skill downloader. |
| `prefill.py` Start/Budget/Reserve and manifests, `foreground.py` finite period slices, deadline and settlement | Isolate existing v1 runs. Do not translate finite grants into open-ended v2 work. Reuse pure identity and eligibility logic only where equivalent. |
| `session_cache.py` claims, generations, snapshots, `prefill_query`, promotion | Durable acquisition ledger owns v2 dispatch. Cache is optional acceleration only; eviction, TTL and capacity never lose work or grant another attempt. |
| `survey_intake.py:_accept`, registry and worker | Existing durable acceptance and job ownership are authoritative. Submit incrementally, reuse IDs and reconcile results. No second archive or worker-side web fetching. |
| `retrieval.py`, `search_receipts.py`, dossiers and novelty | Add a safe pre-archive read path and reconcile its provenance. Preserve revision-specific receipts, evidence and review semantics; no synthetic reads or search credit. |

### 3.1 Control and recovery

Proposed `acquisition/` package: pure policy and status reducers, explicit versioned extension initialization, one local SQLite writer protocol per library, private service-owned files and an outbox for external operations. Do not perform network/model calls, large copies, hashing or payload fsync inside a ledger transaction. Stage first, durably commit short conditional references, recover orphaned staging on restart.

1. `open_or_resume(request_id, workflow, project, scope, exclusions, cutoff, mode, parent?)` binds authenticated caller, library, host task, effective policy, permitted channels and isolation cohort. Same request key with different payload conflicts. Refresh may reuse leads and originals, never old spend as new allowance or stale evidence as fresh coverage.
2. `add_frontier` records gaps, sources, queries, citation edges and continuations. Deduplicate equivalent work by normalized parameters, source, cursor, scope and freshness. `screen` records relevance and reason. A positive screen atomically creates or links an acquisition obligation **even with no read request**, regardless of current counts. Recover the outbox after a crash between screening and submission. Keep failed routes and supersession reasons.
3. Host-only `claim → authorize → dispatch → observe → reconcile`: fenced attempt generations, compare-and-swap revisions, stable provider, usage, submission and item keys, BLAKE2b digests. One winner per work request. Distinguish physical attempts from logical consumers. Reconcile uncertain launches and lost acknowledgements before retry; deny stale owner writes. Never assert exactly-once remote delivery.
4. `progress(run, cursor)` streams item changes, count deltas, pending work, usage coverage, gaps and resume handles. Pages are continuations, not limits. `assess` reports facts and deficits, not a mandatory reading plan. `publish(expected_revision, evidence_refs, limitations)` checks the referenced evidence and material changes under lock; return changed relevant facts for reassessment, not conflicts on unrelated indexing or queue updates. Snapshot the answer separately from live intake status. Link later corrections to a new revision. CLI and opt-in MCP share caller checks, idempotency and reducer. Agent text cannot assert host proofs.
5. Preserve independence: share immutable public bytes only within compatible authorization boundaries. Separate reviewer namespaces; never leak private queries, trusted paths or the main conclusion into independent search. Include project, cohort, task/question, claim ID and revision, purpose and time window in the search key. Project one stable `receipt_id` per real attempt through an idempotent outbox to `search_runs`. Two independent claim checks need distinct attempts even for identical queries. Cache hits are not attempts. Stale or unprojected receipts do not support coverage claims; refresh, novelty and working-pair checks must agree. Preserve actual public queries; protect secrets and cursors.

### 3.2 Local reuse and broad collection

* Search local metadata, archived originals, eligible native text and indexed passages before external discovery. Recheck matching holdings and pending work before fetching any edition, including discoveries made concurrently. Reuse authorized intact copies; join compatible in-flight work. Do not substitute a near match for a required edition. An index miss is not an archive miss.
* For **every** relevant work without the needed original, attempt lawful sources, alternate identifiers and repositories while authorized. Continue for unread papers and discoveries beyond `min_papers`. Record source attempts, transient failures, access restrictions, missing originals and identity conflicts; distinguish retryable alternatives from permanent denial. No top-K truncation. A missing original is not a request for routine user intervention.
* A trusted host, not the worker, a model child or an unrestricted MCP URL tool, owns provider adapters. Keep `0012_retire_fetch.sql` intact. Start with fixtures, then a permitted metadata provider and matching original repository. Operator allowlists govern provider IDs, redirects at each hop, credentials, minimum spacing and connection rules across runs. Register private staging as an approved import root. Use ledger-backed page references, not v1 `Coordinator.claim` or `prefill_query`.
* Adapt request rate and simultaneous transfers to latency, throughput, Retry-After, free space, worker health and high/low watermarks. Reduce pressure on errors, recover gradually, interleave providers and minority facets. Use per-operation timeouts, jittered backoff, alternate routes and a circuit breaker with a durable next probe. Pause for recovery rather than spin. Resume at a validated cursor or conditional range; changed validators require new bytes. Neither repeated failures nor a stalled worker imply exhaustion.
* Keep independent installation safeguards (`library.max_pdf_bytes`, `max_archive_bytes`, parser isolation, worker retry guards, provider restrictions). Report effective restrictions, `too_large`, quota, denied, pressure and outage separately. Bypass cache **storage**, not safety or intake, for oversized items. Transport batches split automatically; `submit_survey`'s 250-item request bound is not a work limit.

### 3.3 One verified original, two independent consumers

Stream each download into private staging. Check type, integrity, completeness, source, identifier or title/author, expected extent and edition; reject previews, error pages, corrupt or mismatched copies. Pin immutable bytes and provenance. Commit both an intake intent and a scoped read reference at this point. **Neither consumer waits for the other.** A valid scan can enter intake even if no usable text exists yet.

| Consumer | Behavior and boundary |
|---|---|
| Library intake | Immediately submit each ready item or available microbatch through the normal intake path with stable submission/item keys and expected digest. Never wait to fill a batch. Only a durable receipt with job ID means `accepted`. Look up ambiguous acknowledgements before retrying. Worker imports, archives and schedules parsing/indexing asynchronously. Track failure and retry independently per item. Accepted jobs survive agent exit under library policy. |
| Research agent | Offer an opaque, authorized, read-only handle to the verified edition before import finishes. Serve native text, permitted page rendering or source snapshots with locators; offer indexed text once available. No arbitrary file access, mutable temporary paths or invented registry IDs. Report unavailable representations honestly. Reads never trigger duplicate ingestion. |

Bind pre-archive citations to source identifier, edition, digest and exact locator with actual role, scope and representation. Pin bytes until readers finish and custody or failure is reconciled; keep durable citation provenance. Rebind only to a matching registry version and digest. On mismatch quarantine the association, flag affected evidence and reassess; never silently redirect a citation. A provisional reference is not an archived pin: existing saved artifacts requiring registry IDs must wait for those **specific** bindings or stay draft, not hold up an interim answer or wait for the entire library. Enforce authorization and storage safeguards before exposing bytes; staging must not become a permanent shadow archive.

Report retrieval (`reused / pending / active / retry_wait / verified / unavailable / conflict`), intake (`not_needed / pending / accepted / archived / failed`) and indexing separately. Pending intent is not acceptance. A missing worker pauses affected processing, not unrelated research. On normal answer delivery, authorized deterministic downloads and handoffs may continue under an existing host grant; otherwise checkpoint unsubmitted work for resume and report it. No new model exploration after closure. Cancellation and revocation take precedence (§4).

## 4. Configuration, usage and dispatch

Illustrative only, **not defaults**. First YAML document uses existing `agents` syntax. Second is a proposed separate `~/.config/research-library/acquisition-v2.yaml`; never append v2 keys to strict v1 YAML. Library identity, projects and provider IDs scope authorization; they are not research quotas.

```yaml
agents:
  scout:
    models: [gpt-6-luna, haiku-5.5]
    effort: xhigh
    max_parallel: 16
  review:
    models: [opus-5.5@claude, gpt-6.3-astra@pi]
    effort: high
    allow_scout: true
---
acquisition:
  version: 2
  library_id: replace-with-library-identity
  projects: [example]
  providers: [example-metadata, example-originals]
  token_budget: 3000000
  workflows:
    ordinary-research-survey: {min_papers: 30}
    deep-research: {min_papers: 150}
    novelty-check.standard: {min_papers: 50}
    novelty-check.rigorous: {min_papers: 100}
    research-prefill: {min_papers: 500}
```

**Loading.** Safe YAML, strict types, reject duplicate keys, aliases, unknown keys, booleans as integers and retired `max_tokens`, `min_fulltext`, `min_deep_reads`. Require positive `token_budget` and explicit `agents.scout.max_parallel` for managed tasks, nonnegative `min_papers` per enabled profile (zero disables the numeric target). No implicit defaults from this proposal. Use `autonomy.load`-style owner/private-mode, size, no-follow, regular-file and library checks. `doctor` reports effective values, provenance, capability and gaps without secrets. Missing or invalid v2 policy does not break direct lookups. No silent managed-to-direct fallback or grant from v1.

**Routing.** Preserve `get_research_policy(main_model, workflow)`, ordered Scout candidates, role effort, reviewer `model@cli`, `allow_scout`, CLI restrictions, cross-family preference and actual-model reporting. Use authorized configured alternatives only. Report fallback or unavailable identity; unsupported review is `not_completed`. Ordinary full mode requires survey intent; map Novelty standard/rigorous to dotted keys without changing the workflow literal. Quick has no target. Keep direct v1 per-caller defaults (Ordinary 5, others 16 unless overridden); expose managed `limit_scope` in policy and help.

**Shared task.** One durable account per host-attested `(issuer, library_id, authenticated_task_id)` with opaque ID, grants, policy revision, roles, usage and dispatch state. A new request ID, follow-up skill, retry, model switch, restart, reviewer or descendant does not reset the budget or add slots. Only a new authenticated top-level task creates a new account. Reread active policy and authorization at dispatch, not just cached hints. Apply tightening immediately; increases require an authorized revision. Separate foreground answer closure from reconciliation of late usage, exits and transfers.

### Soft token budget (B)

1. Collect available usage from main, Scouts, reviewer and descendants, including planning, screening, retries, synthesis and tool follow-ups. Normalize each provider's `input_total + output_total + reasoning_not_in_output`. Include cache reads and writes on every call, add disjoint fields only once. Deduplicate by authenticated call/event identity, difference cumulative reports, replace estimates with later actuals, preserve corrections. Deterministic I/O is not a model charge.
2. Track measured usage, separately labelled estimates for uncovered calls, unknown calls/roles and observation window (including missing pre-skill usage). Use measured plus non-overlapping estimates as a planning signal. Prefer actuals; use documented local estimates where feasible. Unknown is not zero. If visibility is poor, disclose degraded control and use available estimates and agent judgment; no automatic block solely for missing exact usage and no guarantee of staying within budget. A0 content proxies are not vendor totals.
3. Leave adaptive headroom for decisive checks, review and synthesis **inside** the budget, not another user setting. Before each new exploratory dispatch atomically apply known updates and check task state. Wind down early if appropriate. Once the observed signal reaches the budget, durably close new exploration across roles, including retries, further searches and new Scout launches. No reopening on restart or late corrections without an authorized budget change. Communicate the stop to the main agent; do not claim to control unrelated CLI calls.
4. Let in-flight requests finish. Permit only necessary final synthesis/status from existing evidence, not another exploration loop disguised as synthesis. Persist a finalization key and reconcile ambiguous retries; Prefill needs only deterministic status. If checks or mandatory review are unfinished, report partial findings and outstanding requirements, never a false pass. Continue authorized deterministic transfer and intake for already identified works. Report budget, measured and estimated totals, missing coverage, observed overrun and cause; update late totals without rewriting the answer. Unknown final cost is not zero overrun.

**Hard Scout limit.** Reserve an account slot before each Scout launch, including reviewer Scouts, across all pools. Count disconnected and cancelling processes until verified exit. Queue excess assignments fairly. Close the main pool before independent review. Download workers use no Scout slots. Persist boot ID, process start identity and process group; probe wedged operations and reconcile uncertain exits before requeue. If the host cannot verify concurrency, do not dispatch unmanaged Scouts; direct main-agent work can continue within its authority. Missing precise token accounting is a different condition.

**Stop and recovery.** A normal soft-budget stop is not revocation. Explicit cancellation or revoked authority fences new dispatch, publication, reads under the revoked grant, promotion and unsubmitted handoff. Cancel affected children, quarantine late data, retain accounting and exit reconciliation only. Previously accepted items follow library policy. No expiry drain or automatic restart after cancellation. Detachment alone does not expand host authority. Check heartbeat and progress on resume; no time-based research cutoff.

## 5. Breadth, reading autonomy and reporting

### Breadth is the only numerical quality target

`min_papers` counts the union of distinct relevant **works** found locally and externally within scope and cutoff. Require a positive relevance reason based on adequate metadata, abstract or stronger evidence. Neither a URL nor a raw search hit qualifies automatically. Missing abstracts may remain unscreened leads. Full-text availability, indexing and reading are not prerequisites. Keep local/reused versus newly discovered counts mutually exclusive; separately show newly obtained originals, including those for previously known works.

Persist run-scoped equivalence classes, not automatic registry merges. Use shared strong identifiers and provider-attested version links. Hold suspected duplicates (e.g. similar title, first author and adjacent years) to at most one credit pending resolution backed by metadata. Distinct works may share titles. Record unresolved identities, recompute deltas after corrections, merges and withdrawals. Different editions can require separate retrieval but never inflate work counts. Report the deficit as `max(0, min_papers - relevant_distinct)`.

Pursue a shortfall through productive alternatives such as synonyms, historical terminology, citation directions, other eligible channels or missed facets. Do not pad a small field, ignore counterevidence or ask for a waiver. Reaching the target does not end research or cancel any acquisition. The agent decides which gaps justify further work; no mandatory number of routes, pages, tail samples or rounds. Record reasons and residual uncertainty. A timeout, provider truncation, unmapped seed, duplicate page or throttling is not evidence of scarcity.

For explicit exhaustive scopes and enumeration claims, follow the source contract to a verified end or state the missing range. For ranked open searches report actual depth, yield, remaining cursor or truncation and risks where known; a sampled tail cannot prove exhaustiveness. Interleave large citation lists with other questions. For formal Novelty count breadth across the portfolio but assess evidence and search coverage per claim revision. A negative result is not proof of absence. Deep retains question and inventory links. A material contradiction or reviewer challenge calls for reassessment or explicit qualification, not an automatic fixed workflow.

### Reading is an agent decision, not a completion counter

The agent may skip a paper, inspect title or abstract, browse an outline, read selected sections, examine a figure, read an entire document or revisit it repeatedly. Native PDF text, rendered pages, parsed text and original snapshots are options, not sequential steps. No per-paper method/result checklist, compulsory dual reading, minimum read count, minimum full-text count or required percentage. Do not require an examination form to finish research. Concise notes with locators can reduce repeated context; reopen originals as needed.

Preserve the difference between a lead, a returned passage and an agent's interpretation. Record actual actor, source revision, representation and scope, including distinct native page/offset, parser position, snapshot line or rendered-page coordinates. A search snippet, outline, raw access count, another agent's notes or a download cannot certify a full read or verification. Attribute abstract-only statements accordingly. Support substantive claims with the relevant pinned evidence actually checked; verify decisive data against the original when extraction is ambiguous. Narrow, defer or disclose unsupported claims. The library validates provenance, not comprehension. Do not weaken existing artifact-specific audit, independent review or owner-confirmation requirements.

### Report independent outcomes, not a single completion badge

| Dimension | Report |
|---|---|
| Breadth | Distinct relevant works versus target, local/new split, gaps, unresolved identities and reason for any shortfall (limited field, scope, access, budget or other interruption). |
| Collection | Matching originals reused, newly verified, missing, retrying and conflicting; intake accepted, archived, failed and still pending; index readiness separately. Show denominators, not an implicit success threshold. |
| Research | Answer or partial findings, evidence scope, unresolved decisive claims and review status. Prefill reports preparation only. No read quota or wait for unrelated jobs. |
| Resources and continuation | Usage and uncertainty, stop reason, outstanding work, recovery condition and resume/status handle. Distinguish `running`, `paused`, `blocked`, `budget_reached`, `cancelled` and `finished` for foreground work. A finished answer is not a claim of complete ingestion or exhaustive recall. |

Cancellation dominates. Preserve concurrent reasons: a budget stop can coexist with a provider outage and pending imports. A critical missing source limits the affected conclusion, not the whole queue. Avoid endless retries where no productive action remains. New material affecting a published conclusion is a reason to revisit it, not permission for a new autonomous run.

**Example:** target 150; 90 relevant local works and 90 external positives with 20 overlaps yield 160 distinct works. If 80 already have matching originals, pursue the other 80, not just the first 70 or those selected for reading. If 62 are verified, 10 retrying and 8 unavailable, report 142 available originals out of 160 (assuming all verified copies are usable). Report intake receipts separately. The agent may answer from a small supported subset without waiting for those 62 imports. A missing decisive counterexample still limits the relevant claim.

## 6. Implementation sequence and release gates

**A0 historical result (2026-12-16):** isolated CLI denial worked, real zero overshoot was not demonstrated. That remains a negative finding for a hard token ceiling, **not a blocker for A2 under B**. No mandatory metering gateway. The earlier full-text and examination counts are workload scenarios only. Keep A0 fixtures and reports reproducible; create revised expectations separately. The illustrative 3M is not a recommended default.

| Step | Deliverables and dependencies | Exit test |
|---|---|---|
| A0 — completed baseline | Keep v1 inventory, frozen manifests, known-answer graph, denial traces, read traps and context-cost comparisons. | Distinguish actual CLI transport, synthetic accounting and content estimates. No production certification or changes to personal configuration. |
| A1 — policy and independent statuses | Sidecar, model compatibility, `doctor`, identity and breadth reducer, independent answer/intake/usage states, versioned event schema, explicit migration and rollback. | Policy validation including foreign/writable files and retired fields. A relevant inaccessible work counts once. An unread work can be collected. Missing exact usage is degraded, not blocked. No automatic grant migration. |
| A2 — task coordination and soft accounting | After A1: host account, usage adapters, dispatch stop, Scout slots, independent namespaces, fenced attempts, outbox, progress, cancellation and resume. Probe actual CLI usage availability by role. | Race dispatch against a threshold update, allow in-flight overshoot, finish synthesis, reconcile delayed/duplicate/unknown usage and restart. No new exploration after a recorded stop, no excess Scouts or early slot release. Test changed grants and reused PID. |
| A3 — local reuse, download and async intake | After A2: local-first resolution, provider pagination, adaptive transfer, cache bypass, verified read handles, incremental intake, worker/status reconciliation, search receipts. | Read verified bytes before archive/index with worker stopped. Recover after agent exit, lost receipt and crash between screening and handoff. No duplicate archive, lost obligation, wrong-edition citation or hidden v1 count/time cap. |
| A4 — four skill adapters and evidence | Connect CLI, optional MCP, four skills and shared guides. Update README, examples, policy help, operating guide, installer parity and rollback. Separate answer publishing from collection progress. | Local-only sufficiency, direct and Quick remain lightweight, explicit Prefill only. Agent chooses different reading depths, skips papers and revisits originals. Novelty claim isolation, Deep pinned evidence, truthful review states. No batch wait or routine quota questions. |
| A5 — acceptance then opt-in | Compare baseline and candidate on identical corpora and host conditions. Script fault replays; live main-agent decisions with Claude Sonnet 5.5 medium via Herdr in fresh sessions; close test agents. Separately authorized real-host canary before activation. | Measure known recall, decisive misses, original availability, handoff failures, evidence accuracy, interruptions, time to first usable original, peak Scouts, observed spend, overrun and unknown usage. Require no false success, unsupported verification, missed eligible handoff without disposition, post-stop exploration or Scout breach. Overrun alone is not failure. Mocks alone cannot authorize release. |

**Adversarial fixtures:** late contradictory paper after reaching the target; tiny enumerated field below it; thousands of aliases hiding a minority facet; non-English alias and unmapped seed; ranked truncation versus enumerated lists; high relevance with few accessible originals; every paper downloaded but none opened; misleading abstract corrected by a figure; two claims with identical queries and distinct receipts; unrelated indexing racing publication versus a material evidence change. Include 500 queued downloads using no Scout slots, a 40 MiB cache bypass, genuine quota refusal, invalid redirects, Retry-After, incomplete transfers, unreadable scan, edition mismatch, a stopped worker, revoked authority mid-transfer and restart beyond the old deadline. Test repeated cached input, inclusive versus disjoint reasoning, unknown pre-skill cost, finalization replay and two clients racing for the last Scout. Report actual denominators; calibrate examples before recommending defaults.

### Compatibility and rollback

* For v2 this supersedes Gate C of `research-skills-critical-path.md`: broad collection and recovery justify the queue. Inventory active v1 foreground ledgers and custody before retiring unused paths. Retain recovery and snapshot readers. Show only the active protocol in skills.
* Never reinterpret a finite grant. Fence old dispatch, reconcile live attempts and export compatible leads and verified references only. Require independently authorized v2 operation; do not double-spend across versions or replay uncertain work. Keep optional tables out of legacy transfers unless explicitly supported.
* Roll back by stopping new managed starts, fencing outstanding activity and reconciling it. Keep the ledger, accepted jobs and read-only status; restore direct skills. No fabricated v1 deadline. Retire v1 new-start paths only after migration and rollback tests.
* Target values, token budget, live host permissions and provider access are deployment inputs, not granted by this plan.

## 7. Implementation record and discretionary choices (2026-12-16)

* A1–A2 (`932bbf4`, `318b0be`, `f5ed9dc`): private schema-2 SQLite ledger, no registry migration or v1 grant conversion. An opaque scoped run is a bearer capability for one principal agent. Host identity, gating, accounting, grants and cancellation stay outside MCP. Local kernel locks and persistent attempt keys replace expiring leases. Require local Linux session isolation and supervisor cleanup; hold uncertain slots. No built-in launcher, scheduling service, automatic transcript access or implicit child permission. Owner-only bookkeeping remains possible after revocation; revoked agents lose access. A budget increase requires explicit extension.
* A3 (`940193d`, `318b0be`): start with a single conservative arXiv adapter. One active provider request per installation, adaptive pacing and 512/256 job hysteresis, not lifetime quotas. Retry complete transfers rather than append uncertain ranges. Other authorized repositories use existing host intake, not arbitrary URLs. Stage outside the cache, expose native text first, use existing mechanisms for additional representations. Transport and PDF envelope integrity are separate from successful extraction; report unverified stamps. Submission preserves ledger-before-registry lock order. The ordinary worker never gains provider credentials. No process continues a pump unless the host schedules it.
* A4 (`3530cd8`, `967ff6d`): the same run reducer behind CLI and a separate opt-in profile. Preserve the standard installer and full tool surface. Use existing skill installation for the shared guide. Explicit version selection keeps v1 recovery usable; neither Quick nor direct work opens a managed task. Parent links record subsequent answers without rewriting earlier snapshots.
* A5 (`f5ed9dc` and accompanying report): real main-agent decision test on fixed observations, deterministic fault fixtures and local process tests, two Opus review rounds. 43 acquisition tests including historical A0; full default suite 1,091 passed, 9 deselected. Production release remains gated on a separately authorized host canary; no operator settings were changed. Provider diversity, live per-role telemetry and production recall are not validated by the local fixtures.
