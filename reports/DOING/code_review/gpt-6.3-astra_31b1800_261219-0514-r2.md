What this change does: It reports original, intake and index progress separately and shows the current index job alongside an import receipt. It lets agents requeue failed indexes by task or version, without exposing the CLI's force option.

# Independent code review — round 2

Branch `feature/progress-hints-agent-retry`, `94c9691..31b1800fa9d855a93bb580f1431821efe27090f3`. Reviewed the full diff, round 1 and the response, then traced the API, MCP and CLI through the ledger, registry, worker and maintenance paths. Assumed several clients, a worker and occasional operator maintenance on one library, including tasks of several hundred editions. Locations below are relative to the repository root; source paths without a prefix are under `src/agent_native_research_library/`.

## Round 1 disposition

| Round 1 | Result at HEAD |
|---|---|
| 1. Cancellation and audit | **Cancellation fixed; audit incomplete.** The ledger writer lock spans admission and each chunk, so a committed cancellation fences subsequent chunks. The pre-write cancellation test passes and cancelled progress suppresses retries. Independent registry commits can still lose their audit record (finding 3). |
| 2. Concurrent retries | **Fixed between the two agent paths and CLI retry.** `retry_job` now checks state and strikes, resets and queues under one registry write lock. Both stale-snapshot tests pass. The other writer, operator `reindex`, can still undo this guarantee (finding 1). |
| 3. Lost PDF index | **Fixed in progress and retry.** The primary document check works, and status gives the operator hint. The per-item answer still contradicts progress (finding 5). Dataset loss also affects failed jobs (finding 4). |
| 4. Aliases | **Closed.** `_failed` keys by version after checking the digest. The two-item test reports two failing originals but one retryable job and one requeue. Both the default and known-failure counts use this set. |

## Must fix

1. **High — Operator reindex can still reset a leased parse or authorize a third parse** (`maintenance.py:575–616`, `service.py:347–404`).
   - **What this is:** The operator and agent write the same jobs and documents. The operator saves the eligibility decision in `window`, then later resets the document, requeues the job and writes the version in separate transactions.
   - **Problem:** I paused `reindex` immediately before its document update, ran acquisition retry, started the parse and leased the next poll with `lease_job`. Resuming `reindex` returned `requeued: 0` but changed the leased document from `parsing` with a clock to `uploaded` with no clock. In a second run I paused after `_known_failure`, let the agent and worker reach two strikes, then resumed: ordinary `reindex` queued a third parse without `retry_failed`.
   - **Fix:** Share the guarded registry transition for existing failed jobs with maintenance. Decide again under the write lock, use `retry_failed` as the override and make no document or version write on refusal. Keep creation and successful-but-lost rebuilds separate.
   - **If we skip it:** A normal operator batch overlapping the new agent operation can undo a worker's progress or defeat the failure limit. The stale maintenance sequence predates this branch; the new agent route is a competing writer, not the source of the stale update.

2. **High — A retry can upload different bytes under the pinned version** (`acquisition/service.py:246–259`, `service.py:81–108,417–430`, `ingest.py:144–153`, `ragflow.py:331–338`).
   - **What this is:** The managed digest check compares two stored values, not the file the worker will open. The worker trusts the digest-shaped filename when it needs a fresh upload.
   - **Problem:** I exhausted an outage before upload, replaced the archived file with a different valid PDF in the temporary fixture, and ran ordinary maintenance. It reported `skipped_missing_or_corrupt: 1` (`maintenance.py:567–574`), but progress still offered one retry. Acquisition retry queued it; the fake upload hook measured a digest different from the pinned one, and the worker subsequently reported `indexed`.
   - **Fix:** Verify the actual bytes at the shared upload boundary before sending them, using the same open file or a pinned copy. Fail with an explicit archive error on missing or mismatched content; do not hash a batch while holding the ledger lock.
   - **If we skip it:** The new agent path can turn archive damage into apparent evidence for the wrong edition. The unchecked upload is an existing worker assumption, now reachable through automatic agent retries without the operator rebuild's verification.

3. **Medium — A committed retry can disappear from the task audit** (`acquisition/service.py:345–350`, `service.py:347–404,421–435`, `registry.py:188–205`, `acquisition/ledger.py:110–119`).
   - **What this is:** The ledger lock orders cancellation but does not make the two SQLite databases commit together. Each job commits before the chunk event is written.
   - **Problem:** I exited a child process at entry to `log` after one successful registry requeue. Reopening showed `queued`, no `index_retried` event, and repeating the operation returned `requeued: 0, skipped: {}`. An exception on a later job in the same chunk has the same rollback boundary.
   - **Fix:** Record a durable operation ID and per-job outcome in the registry transaction that requeues the job, then project it idempotently into the ledger, or persist a recoverable attempt before mutation and explicitly reconcile uncertain outcomes. Keep the cancellation fence.
   - **If we skip it:** A worker may consume the job with no recoverable task record, including whether the requester opted into known failures. A retry of the command cannot reconstruct the receipt.

4. **Medium — Losing the dataset erases the two-failure safeguard** (`maintenance.py:533–538`, `registry.py:774–778`, `service.py:65–67,84–86,382–383`).
   - **What this is:** The only strike count is on a disposable index document. The permanent job survives dataset loss; both the hint and the write treat a missing count as zero.
   - **Problem:** After two real fake-parser failures, retry skipped `known_failure: 1`. I cleared the fake dataset and documents and ran `reindex(limit=0)`. The same job still said `parse_failed`, but status changed from two strikes to zero, progress offered one retry and a default retry started parse number three. No override or concurrent client was involved.
   - **Fix:** Keep failure history with the durable job or version/dataset pair. At minimum, treat a permanent parser verdict with missing strike history as unknown and require explicit opt-in rather than inferring a first failure. Apply the same rule in maintenance, hints and the write guard.
   - **If we skip it:** A staged recovery silently turns every twice-failed PDF in the lost dataset back into an automatic retry candidate.

5. **Medium — Item details still report a lost index as usable** (`acquisition/service.py:294–298,407–412`, `service.py:317–329`; `docs/design/doing/agent-discovery-contract.md:94–96`).
   - **What this is:** Progress uses the primary index stage, but `details.index_state` copies the version's stored state even when the same facts show there is no indexed document.
   - **Problem:** After successful indexing, dataset loss and `reindex(limit=0)`, the same managed item showed `index.not_queued: 1` in progress and `index_state: indexed, index_error: null` in details. Status showed the old successful job with a rebuild hint. There was no concurrent write between calls.
   - **Fix:** Use the derived stage for a stale `indexed` value in details, or expose the authoritative `index_stage` alongside the raw version state there and in status. Test the actual managed item, not just `index_facts`.
   - **If we skip it:** In a partially rebuilt task, an agent knows how many indexes are missing but cannot identify them from the paged items. This is the acknowledged residual of round 1, not a new loss of index data.

## Should fix

6. **Medium — A terminal intake failure gives no action** (`acquisition/service.py:287–323`, `acquisition/transfer.py:341–344,389–400`).
   - **What this is:** The new action list handles only index failures and missing index jobs. A failed import is terminal for the handoff and has no version to retry.
   - **Problem:** I removed an accepted fixture's inbox file before the import, ran the worker and reconciled. Progress returned `ready: true`, `intake: {failed: 1}`, `errors.intake: {artifact_missing: 1}`, `next_action: null`; task retry returned zero. The host will not retry this handoff itself.
   - **Fix:** When intake has terminal failures, direct the agent to `details` for the import receipt and to report the error for operator repair. State that index retry cannot recover an import. Do not add an agent import retry.
   - **If we skip it:** The requested guidance stops at an error code precisely when the agent must distinguish a permanent intake gap from background work.

## Architecture, scope and simplification

The batched lookup, separate original readiness and distinct-job retry counts fit the workload. The API and MCP wrappers correctly leave force out. The most useful deletion is the second failed-job reset sequence in maintenance. Keep one transactional eligibility check for writes and one stage definition for reporting. Do not merge original readiness with index completion.

The writer's withdrawal caveat is real: withdrawing the only item immediately after selection produced `adjudicated` then `index_retried`, while subsequent progress counted zero items. I did not classify this as cancellation: `adjudicate` corrects relevance, the archived job is shared, and the current contract does not explicitly revoke already selected retries on a relevance change. Document selection-time membership or reapply `LIVE` per chunk if withdrawal must act as a fence. Likewise a real `retry_wait` outage was counted as `in_progress` without its error in progress; the written contract limits index errors to permanent failures. Neither retry path forced it.

## Validation and missing tests

- Ruff passed on every changed Python file; `git diff --check` passed. CodeGraph's caller index was stale for two files; verified references against the checkout and exact diff rather than rebuilding it.
- **73 passed, 2 deselected** across `tests/unit/test_{acquisition_transfer,ingest,mcp_server,mcp_profiles,skill_binding,parse_queue,maintenance}.py`. Used checkout sources, temporary homes and configs, fake RAGFlow and mock transports. Additional in-process FastMCP checks confirmed budget-stop retry, second-failure refusal, explicit opt-in, import receipt status and refusal of a leased job. Separate probes above used temporary databases, real registry and worker transitions, controlled interleavings and a child-process exit; no source or test edits.
- Add deterministic coverage for the mixed operator/agent interleavings, wrong bytes at upload, crash before chunk logging, two failures followed by dataset loss, per-item lost-index reporting and an intake failure with no index. For chunking, exercise cancellation after the first committed chunk as well as before the first write.

Verdict: fix 1–5 first. Include 6 to complete the requested intake guidance.

Not checked: installed library, running services, live parser or model scenarios, wheel deployment, full suite, host subprocess binding or discovery-policy installer test.
