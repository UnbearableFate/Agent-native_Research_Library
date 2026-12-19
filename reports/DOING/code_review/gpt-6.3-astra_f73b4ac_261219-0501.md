What this change does: It separates original readiness from intake and indexing progress, and adds the current index job to ingestion status. It lets agents retry failed indexes by task or version without asking the worker to force a waiting job.

# Independent review — `94c9691..f73b4ac`

Branch `feature/progress-hints-agent-retry`, HEAD `f73b4acc190c0481b475e773f1c680a928ab9da0`. Reviewed the 20 changed files, including the MCP and CLI paths, docs, skills and tests. Assumed the documented multi-client setup: agents can share a task or a version, a worker leases jobs concurrently, and one retry may cover hundreds of PDFs (`docs/design/doing/agent-discovery-contract.md:58–65`).

## Must fix

1. **High — A cancelled retry can still enqueue work without an audit record** (`src/agent_native_research_library/acquisition/service.py:264–265,290–296,314–328`).
   - **What this is:** The acquisition ledger owns cancellation, task membership and audit events. The separate registry owns index jobs.
   - **Problem:** `retry` releases the ledger lock after selecting versions, mutates the registry, then checks access again before logging. Cancelling between the first check and the mutation returned `cancelled` to the caller but left the job `queued`; the last event was `cancel`, not `index_retried`.
   - **Fix:** Serialize admission and the registry write against cancellation, following the lock order in `acquisition/transfer.py:243–254`; check policy and live membership at admission, and record the outcome without a second permission check that can discard it. For large batches use short transactions and a durable attempt record so partial completion is visible; suppress retry hints on cancelled runs, not budget stops.
   - **If we skip it:** The worker can start new work after a confirmed stop. Even after cancellation, `progress` advertised `retryable: 1` and instructed the agent to retry, although `ledger.py:205–228` rejects that call.

2. **High — Concurrent retries can reset a worker's parse or bypass the two-failure rule** (`src/agent_native_research_library/service.py:386–403,338–372`; `src/agent_native_research_library/registry.py:708–732,942–965`).
   - **What this is:** Both new agent paths check eligibility from a batch snapshot and then use the existing CLI retry helper. Only the final job update checks the state at write time.
   - **Problem:** I paused request A after it read a failed document, let B retry, ran the worker to start parsing and leased the next poll, then resumed A: it returned `not_retryable` but changed the leased document from `parsing` to `uploaded` and cleared its clock. In a second run, B completed a second failed parse after A's snapshot; A requeued it without opt-in even though fresh facts showed `strikes: 2, retryable: false`.
   - **Fix:** In one registry write transaction per job, check the current state, owner, dataset, error and strikes, apply the agent policy, reset the matching document and version, and requeue. Roll back all changes on refusal; keep CLI force separate from agent eligibility.
   - **If we skip it:** A losing request can erase active parse timing or start a third parse that requires operator approval. Sequential checks for queued or leased jobs do not protect this interval.

3. **Medium — Progress reports a lost PDF index as indexed** (`src/agent_native_research_library/service.py:81–105,314–326`; `src/agent_native_research_library/maintenance.py:535–559,578–616`).
   - **What this is:** `index_facts` trusts `versions.state == 'indexed'` before checking the current primary index. Maintenance removes lost document rows before applying its rebuild limit.
   - **Problem:** I indexed a PDF, cleared the fake dataset and documents, then ran `reindex(limit=0)` as in `tests/unit/test_maintenance.py:221–233`. Maintenance confirmed `dataset_lost: true`, status had `index: []`, but progress counted one `indexed`, gave no action and retry skipped it as `indexed`.
   - **Fix:** For PDFs use the primary dataset's indexed document row in the existing facts query. Without that row, classify by current failed or active job, otherwise `not_queued` with the operator reindex hint; keep local text indexing separate.
   - **If we skip it:** Every lost PDF outside a staged rebuild window can look usable even though there is no document to read and no job scheduled to rebuild it.

4. **Medium — Retry counts double-count aliases of one archived version** (`src/agent_native_research_library/acquisition/service.py:281–296,318–323`; `src/agent_native_research_library/service.py:386–388`).
   - **What this is:** Progress counts screened items; retry deduplicates version IDs. An unversioned identifier and its pinned edition can both reuse the same PDF (`acquisition/transfer.py:56–74,154–166`).
   - **Problem:** I screened `arxiv:2101.12345` and `arxiv:2101.12345v2` against one archived v2 with a first parse failure. Both details rows had the same version ID; progress promised two retries, but the immediate retry returned `requeued: 1, skipped: {}` without any intervening worker activity.
   - **Fix:** Preserve per-original stage totals, but compute both retryable and known-failure hints from distinct matching failed jobs. Do not subtract a unique-job count from a per-item failure count.
   - **If we skip it:** Agents report more actionable jobs than exist and cannot reconcile the retry receipt with the instructions they followed.

## Architecture and simplification

The shared error policy, one batched registry lookup and thin API wrappers are good choices. Separating an immutable import receipt from current version status fixes the common misleading `queued` result. Keep the batch query for reporting, not authorization. Put the guarded reset and requeue in one registry operation shared by agent and manual retry; reuse it for the overlapping failed-document reset in maintenance rather than maintaining two sequences of independent writes. The ledger should still decide which task can request that operation.

## Validation and missing tests

- Ruff passed on all changed Python files. The targeted unit run passed **69 tests, 2 deselected** across acquisition transfer, ingestion, MCP tools/profiles, skill binding, parse queue and maintenance. Used checkout sources, isolated temporary homes/configs, fake RAGFlow and mock transports. No installed library data or running services were accessed.
- Reproduced all four findings in temporary fixtures. For 1 and 2, in-process hooks paused callers at the stated boundaries; actual ledger cancellation, registry writes, worker processing and leasing performed the transitions. For 3 and 4, no concurrent operations were needed.
- Add regression tests for cancellation between selection and enqueue, a concurrent lease and a second failure between snapshot and write, status after a limited rebuild, and aliases sharing a failed job. Assert both returned counts and persisted state, including clocks and audit events. Existing tests cover sequential retry, pre-cancelled calls and pre-existing leases, not these interleavings.

Verdict: fix 1–4 before shipping. The first two violate the explicit stop and retry safeguards.

Not checked: live services, installed or packaged deployments, the full suite, the host subprocess binding test or the discovery-policy subprocess test.
