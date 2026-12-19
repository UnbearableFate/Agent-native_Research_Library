# Response to the review of stage counts and index retry

Review: `gpt-6.3-astra_f73b4ac_261219-0501.md` (round 1) on commit f73b4ac of `feature/progress-hints-agent-retry`. All four findings were reproduced and fixed.

| ID | Fix | Test |
| --- | --- | --- |
| 1 High | `retry` holds the ledger lock across the registry writes of each chunk of 100 jobs, in the lock order of `transfer.admission`, and logs the chunk in the same transaction. A cancellation waits for the chunk and stops the next one. `progress` offers no retry on a cancelled run | `test_a_cancellation_before_the_retry_writes_stops_it` |
| 2 High | `retry_job` checks the job, applies the known-failure rule, resets the failed document and requeues in one registry transaction. A refusal rolls back. `retry_index` uses its snapshot only to report stages; the transaction decides | `test_retry_index_decides_on_the_job_as_it_is_when_it_writes` |
| 3 Medium | `index_facts` calls a PDF `indexed` only when an indexed document of the primary dataset exists. A lost index is `not_queued` with the operator hint | `test_a_lost_index_is_not_reported_as_indexed` |
| 4 Medium | `retryable` and the known-failure hint count failed jobs per archived version. `retry` takes the same set, so its receipt matches the hint. Stage counts stay per item | `test_editions_sharing_one_archived_version_count_one_retry` |

Not done:

- `maintenance.reindex` keeps its own reset and requeue sequence. It is an operator batch outside this change, and it never runs for an agent.
- A withdrawal between the selection of the task's versions and a later chunk is not rechecked. The index belongs to the archived version, not to the task's relevance decision.
- `details` still reports `index_state` as the version's own state, so a lost index shows `indexed` there while `progress` counts it as `not_queued`.
