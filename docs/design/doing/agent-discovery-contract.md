# Agent discovery and managed acquisition: protocol 4

Status: implemented on `feature/trusted-unix-collaboration` (6febec6) and deployed on fern01 on 2026-12-18 UTC: release `/opt/anrl/6febec6`, ledger indexes added by `acquisition install` with data unchanged, host health protocol 4 with a live listener, and the three finished runs widened to the owner's sources `arxiv` and `doi` at the first cycle, as rehearsed on a copy. The registry and ledger backup taken before the switch is in `/mnt/sdb/shared/yu/research-library/p4-6febec6/before/`. Long-lived clients started before the switch keep the protocol 3 MCP until restarted, and each member's own policy block must name protocol 4. Applies to research skills across Pi, Codex and Claude Code, both in automatically bound tasks and in operator-started tasks handed to an agent.

## Decision

The main agent discovers literature. Research Library registers the task, reports readiness and handles authorized original acquisition. The operator may separately request provider searches through the host; these add to the agent's discovery in operator-started tasks and never replace it. No operator query is required for agent-native discovery. **Research Library never restricts public discovery; only the runtime determines which native tools are available.** An explicit no-sharing instruction from the user still means no external queries.

Keep operator discovery and the internal enrollment ledger. Replace raw management events in agent responses with a task contract at binding and a readiness summary in progress. Do not generate queries from the task topic, grant delivery or Scout permissions beyond the owner's settings, or turn binding into a search operation.

## Failure and current call chain

An explicit MoE pretraining Prefill screened 6,100 local records. It counted 103 distinct relevant works against a target of 100, but attempted no external discovery. The agent mistook an empty operator query list for a runtime denial. Neither a denied search nor a missing runtime tool had been established. Meeting the target did not resolve the coverage gap.

1. `mcp_server.acquisition(run="auto", command=Bind(...))` calls `binding.request()`. The local Unix socket listener authenticates the peer and calls `binding.bind()`.
2. Binding resumes a matching scope via `attach()` or calls `supervisor.enroll(lib, scope, [])`. `ledger.open_run()` records `owner_enrolled` with the internal task identity, protocol and operator queries. `attach()` uses that record to recover the owner and validate the account. Binding returns a private run handle, **not** the query list. It invokes neither `discover()` nor Scout dispatch.
3. A separate `acquisition(op="progress")` call goes through `acquisition.api.apply()` to `service.progress()`. Protocol 3 returns raw event rows, including a JSON-encoded enrollment payload. This is where `queries: []` became visible. It means no preconfigured operator queries, not that the agent cannot search.
4. Operator-driven `supervisor.discover()` is a separate path. Host approval applies to its provider queries and cursors. An agent can retrieve an authorized result with `page`; that operation does not issue a query.

## Agent-facing contract

New and resumed binding return the same task contract: state, scope and delivery sources. Derive it from the authenticated stored scope, not the event list or caller-supplied fields. The following is a binding example, not a grant:

```json
{
  "protocol": 4,
  "run": "<private>",
  "resumed": false,
  "state": "running",
  "stop": null,
  "scope": {
    "project": "default",
    "workflow": "research-prefill",
    "topic": "Mixture-of-Experts model pretraining",
    "cutoff": "2026-12-17",
    "exclusions": []
  },
  "delivery": ["arxiv"],
  "local_checked": false
}
```

- `scope.topic` represents the stored public question. Use one wire representation: `scope.cutoff`, `scope.topic` and `delivery`. Remove the ambiguous `providers` fields and the top-level `cutoff` from agent responses. Keep the private handle out of public queries and reports. Who discovers and who downloads is a fixed rule stated in the skills and tool descriptions, not a response field.
- Public discovery is always allowed. Delivery settings, operator queries and Scout settings never restrict it. Only the runtime decides which native tools exist, and an explicit no-sharing instruction from the user still means no external queries. Queries must not carry confidential proposal text, private claims or secrets. Do not return `agent_search_allowed` or assert that a client has web tools.
- Binding takes no delivery flag. A new task stores the delivery sources configured in the owner's settings (`research.providers` in `user.yaml`), and bound and operator-started tasks alike download eligible editions from them. A task under a no-sharing instruction must not bind, because a bound task downloads from the configured sources. `delivery` lists the stored sources; it is not a search allowlist. With none configured it is `[]` and nothing is downloaded. Match resumable scopes without the stored sources, as already done for an omitted cutoff, so a settings change never splits a task or mints a fresh budget. Retain source, edition, access and licensing checks. `get_research_policy` reports the configured sources as `delivery` and `implemented_delivery`, not `providers`.
- Scout dispatch is outside this contract. A connected host, available Scout capacity or configured delivery sources do not authorize it. Stops, cancellation, revocation, budget rules and a no-sharing instruction take precedence over all hints.

## Progress and details

Keep the full audit log private to the host; agents receive no event stream. Do not change `enroll()` to fill in queries or remove the enrollment data used by `attach()`. Build agent responses at the shared command boundary for MCP and delegated CLI consumers; keep the owner-only administrative view separately.

- `progress` only says whether the originals are ready and how many are. It returns `state`, `stop`, `ready` (true when no screened edition still waits for its original) and counts of originals that are ready (verified or reused), waiting and unavailable. Compute the counts on the host from one snapshot and exclude withdrawn items. The response does not grow with the number of items: no item list, events, scope, breadth or usage. It takes no cursor, and the unused `assess` alias is removed.
- A separate `details` request pages through items in screening order with `after` (default 0) and `next_after` (null at the end), at most 250 per page. Use it only when item-level facts are needed: keys, exact edition identifiers, errors, job receipts, archive and index states, or operator result pages for `page` (`results`: key, state, receipt status and count). Every page carries the contract; only the first carries the fields below and `results`, because they need every row, so later pages cost one page of lookups. Items include `metadata_job`, the job of a metadata-only intake when the original is missing. It also returns the task contract (`state`, `scope` and `delivery`, as at binding), so an agent handed an operator-started task sees the same contract. Its other fields are `epoch` (which `publish` needs), distinct relevant works against the target with the shortfall (counted separately from editions), usage and metering gaps, concurrency limits and live Scouts. Allowlist its fields: omit `owner_enrolled`, internal identities, credentials, raw run IDs and operator query lists.
- Both requests are read-only. They never start discovery, retries or intake. A pause, cancellation or budget stop shows in `state` and `stop`.
- Stage counts and the index retry below extend `progress` and `details` and add one command.
- Retain full recovery data internally. Do not redact or rewrite stored bibliographic metadata, actual search queries or audit records. Preserve authorized search provenance and receipts through their dedicated interfaces.

## Stage counts and index retry

Added on 2026-12-19 on `feature/progress-hints-agent-retry`; not deployed. A Prefill of 452 editions reported `ready: true` with 450 originals while 268 of its index jobs had failed for good, all `parse_failed` with one strike, from one point of the batch on. The cause was not established. Finding this took every `details` page and one status call per stage, because the import job's receipt still said `index_state: queued`, and no agent-facing retry existed.

- `progress` keeps `state`, `stop`, `ready` and `originals`, which describe the originals alone, and adds counts for the later stages from the same ledger snapshot and one registry read: `intake` (the ready originals by intake state) and `index` (the archived originals by stage: `indexed`, `in_progress`, `failed`, `not_queued`, or `conflict` when the archive holds other bytes). `errors` gives the error codes behind the originals that are not ready, the intake and the failed index jobs. `retryable` counts the failed index jobs a retry takes now and `next_action` names the command. Stage counts are per item, but editions that share one archived version share one index job, so `retryable` counts versions; it is zero once the task is cancelled. `indexed` means an indexed document of the primary dataset exists: the version's own state outlives a lost index, which then counts as `not_queued`. The response is still bounded by the number of states and error codes, not items.
- `details` items carry `index_error`, the error code of a failed index job, next to `index_state`. A job that failed for a transient cause leaves the version `uploaded` or `archived`, so `index_state` alone does not show the failure.
- `{"op":"retry"}` requeues the failed index jobs of the task's archived originals and returns counts only: `requeued` and `skipped` by reason, for failed jobs alone. It takes a failure with a transient cause or a first parse failure. A known failure (two failed parses, or a cause a retry does not fix) is taken only with `known_failures`, on the user's or operator's word that the cause is fixed. This is the rule `reindex` already applies. It never forces a waiting or held job, downloads nothing, is allowed after a budget stop and is refused after cancellation or revocation. Each job is checked and requeued in one registry transaction, so the job as it is at that moment decides and a refusal changes nothing; two callers cannot reset a running parse or start a third one. The ledger lock is held across the registry writes of a chunk of 100 jobs, in the lock order of the intake handoff, so a cancellation waits for the chunk and stops the next one. Each chunk commits its own record in the owner's audit log.
- Outside a managed task `retry_index(version_ids)` in the `intake` group does the same per version, and `get_ingestion_status` shows `index_job` with the `next_action`. A job's status also carries its version as it is now, and `next_run` only while the job waits.
- Imports, native extraction and downloads are not retried by agents. The host retries downloads itself; an unavailable original stays a reported gap.

## Skill behavior

Update the shared acquisition and search-strategy guides, workflow entry points, MCP tool descriptions and MCP server instructions together. The server instructions currently say "Use host tools for discovery and downloads"; under the rule below that would read as acquisition-host discovery. Remove `public_arxiv` and `explicit_prefill` from every example and instruction, and replace unqualified statements about host approval with this rule:

> Only the host may approve and dispatch queries through Research Library's managed provider API. The main agent is responsible for discovery in every task, including operator-started ones. Check local holdings first. When public discovery is warranted, use permitted runtime tools directly. An empty delivery list, an empty operator query list, an absent provider page, zero dispatches or disabled Scouts do not restrict native search. Never bypass a runtime denial, a stop or the user's no-sharing instruction.

`docs/acquisition-host.md` now limits the agent to reading, depth, synthesis and review in operator-started tasks; update it with the skills.

After local lookup, use the user request and coverage gaps to decide whether external discovery is warranted. Do not stop at `min_papers` or search merely to pad counts. Check runtime capabilities and make a permitted attempt when required. Distinguish a no-sharing instruction, a runtime denial, unavailable tools, failed attempts, successful zero hits and searches not attempted. Do not claim an authorization failure without evidence. Preserve actual queries, channels and outcomes without inventing host receipts.

Screen every relevant edition through `screen`; it is the only submission step. The host then reuses intact local originals and acquires eligible missing editions in the background. Check `progress` for readiness and request `details` only when item-level facts are needed. Without a job receipt report pending, not queued. Prefill remains explicit and metadata/abstract-only; parsing is not reading. No change to evidence requirements for other workflows.

## Rollout and acceptance

Coordinate the protocol 4 update across host, socket client, MCP, delegated CLI, response consumers, installed skills, per-user policy blocks, documentation, deployment checks and tests. The policy block (`integrations/research-library.md`) is copied into each client's instructions and names protocol 3, and `install-policy.sh` refuses to update an existing block, so each installation needs a manual merge. Separate the public contract version from the persisted enrollment format. Remove `public_arxiv` and `explicit_prefill` from binding. `workflow="research-prefill"` already names Prefill, and the skills keep the rule that Prefill starts only on an explicit user request. Rename the operator's `--public-arxiv` to `--arxiv-query`: it only lists preset queries, and operator-started tasks take delivery sources from the owner's settings like bound ones. During migration, set the stored delivery sources of every run that is not cancelled to the owner's settings. `supervisor.sync` does this for every enrolled run of the user that its host still owns, on every `serve` cycle and before binding and `continue`; embedded runs keep their grants. It retries only editions refused for a source that is now configured. A denial is persisted in the same transaction that rechecks the stored sources, so a source added during an attempt leaves the edition retryable. Until the next sync a run whose sources were removed is revoked. Because the agent and operator discovery now screen into one task, `screen` accepts a compatible repeat of an edition and keeps the first record unchanged, since intake receipts derive from it. Title (up to case and spacing), year, date and first author (sharing a name word) must agree where both state them; otherwise it returns `metadata_conflict`, and operator discovery logs the conflict and continues its batch. Operator routes use the managed arXiv provider, so `start` refuses them unless arXiv is among the owner's sources. Rerunning `acquisition install` adds the ledger indexes for run-scoped paging and event lookups. Preserve existing task identity, scope matching, receipts, provider cursors, budget and stopped states, and every other grant. Validate migration on a copy of an existing acquisition ledger and its registry before deployment. The protocol 3 socket client read a single 4096-byte packet, so a reply that echoed a long topic or exclusions was truncated and failed as `binding_unavailable` after the host had already enrolled or resumed the run. The client now reads up to 64 KiB, the host sends UTF-8 unescaped, and truncation fails as `binding_reply_truncated`. Never reopen a stopped run or mint a fresh budget to resolve a version mismatch. Keep the protocol in the socket name, so a host and client on different versions never bind, and make the mismatch diagnosable: `research-library-host health` reports `listener`, whether the socket of its own protocol accepts connections, next to the version-free pump lock. The persisted `owner_enrolled` format stays 3 (`supervisor.ENROLLMENT`). Do not keep a parallel raw-event API for agents.

| Regression case | Required result |
| --- | --- |
| New Prefill for an owner with no delivery source configured and no operator queries, runtime search available, local target already met but requested discovery incomplete | Binding makes zero searches. An agent integration scenario records local lookup followed by a native search attempt and screening of a relevant edition. No external download and no full-text read. |
| Runtime unavailable, denied, failed or successful with zero hits | Report the actual distinct outcome. No operator fallback or invented receipt. |
| No-sharing instruction | No binding, external query or download. |
| Cancellation or budget stop | No new external exploration. Respect the applicable delivery restrictions. |
| Owner changes delivery settings between two binds of one scope | The second bind resumes the same run and budget. |
| Operator has preconfigured queries | Owner discovery and pagination still work. The agent also runs its own native discovery and receives only authorized result references, never the enrollment payload. |
| Historical run, resume and reconnect | Same run, contract and budget. Stored delivery sources match the owner's settings, and background delivery of pending items continues. No new dispatch, duplicate intake or raw event exposure. |
| Hundreds of items; items change state between detail pages | The `progress` response does not grow with the item count. Detail paging neither skips nor repeats an item. No internal fields leak through either interface. |
| Missing edition, accepted job, archived and indexed original | `progress` counts agree with item details and receipts. No implication of a body read. |
| Archived original whose index job failed | `progress` counts it under `index.failed` with its error code. `retry` requeues a first failure; a second one needs `known_failures`. A repeat of `retry` finds nothing failed. |
| Cancellation while a retry runs; two callers retry one version; two editions share one archived version; RAGFlow lost an indexed document | Nothing is queued after the cancellation and no retry is offered. The slower caller is refused and the running parse keeps its clock. `retryable` equals what `retry` requeues. The lost index counts as `not_queued`, never `indexed`. |

Cover the response schemas, readiness counts, detail paging and field filtering with deterministic tests in the normal suite. Check agent behavior with one opt-in live scenario per model family, using a controlled runtime search tool, and record the model and result: `tests/scenarios/discovery_live.py` runs headless Claude Code and Codex against a stub MCP server that records every call; results of 2026-12-17 are in `reports/protocol4_discovery_live/`. Skills state the handle order (no sharing, then an operator handle used directly even after reconnect, then auto-bind) and the distinct search outcomes. A backend-only assertion that `queries` disappeared cannot establish that discovery occurred.
