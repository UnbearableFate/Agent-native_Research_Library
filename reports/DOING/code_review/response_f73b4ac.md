# Response to the reviews of stage counts and index retry

Reviews: `gpt-6.3-astra_f73b4ac_261219-0501.md` (round 1, on f73b4ac) and `gpt-6.3-astra_31b1800_261219-0514-r2.md` (round 2, on 31b1800), both on `feature/progress-hints-agent-retry`. This cycle is exhausted after round 2, so the round 2 fixes are self-verified only.

## Round 1

| ID | Fix | Test |
| --- | --- | --- |
| 1 High | `retry` holds the ledger lock across the registry writes of each chunk of 100 jobs, in the lock order of `transfer.admission`. A cancellation waits for the chunk and stops the next one. `progress` offers no retry on a cancelled run. Round 2 added the request record (see R2-3) | `test_a_cancellation_before_the_retry_writes_stops_it` |
| 2 High | `retry_job` checks the job, applies the known-failure rule, resets the failed document and requeues in one registry transaction. A refusal rolls back. `retry_index` uses its snapshot only to report stages; the transaction decides | `test_retry_index_decides_on_the_job_as_it_is_when_it_writes` |
| 3 Medium | `index_facts` calls a PDF `indexed` only when an indexed document of the primary dataset exists. A lost index is `not_queued` with the operator hint | `test_a_lost_index_is_not_reported_as_indexed` |
| 4 Medium | `retryable` and the known-failure hint count failed jobs per archived version. `retry` takes the same set, so its receipt matches the hint. Stage counts stay per item | `test_editions_sharing_one_archived_version_count_one_retry` |

## Round 2

| ID | Fix | Test |
| --- | --- | --- |
| 1 High | `reindex` requeues an existing failed job through `retry_job`, with `retry_failed` as the override, so it decides again in the transaction that writes. A job that succeeded before its index was lost is requeued only while it is still `succeeded`, and the version state is written only when the job was queued | `test_reindex_does_not_start_a_third_parse_on_a_stale_judgement`, `test_reindex_leaves_a_parse_a_worker_started_meanwhile` (they replace the reset-before-requeue order test) |
| 2 High | The worker opens the archived PDF, hashes that open file and uploads it. A missing or changed file fails for good as `artifact_missing` or `artifact_corrupt`, both known failures. `RagflowClient.upload_document` takes the open file | `test_a_retry_never_uploads_other_bytes_under_the_version` |
| 3 Medium | `retry` commits an `index_retry` event with `known_failures` and the number of failed jobs before any job changes. Each chunk still logs its outcome. A request without its outcomes was interrupted | `test_a_retry_is_on_record_before_any_job_changes` |
| 4 Medium | `known_failure` takes a parse verdict with no strike for a lost history, not a first failure. It applies to the hints, the write guard and `reindex` | `test_a_lost_index_does_not_turn_two_failures_into_a_first` |
| 5 Medium | `details.index_state` is the stage `progress` counts the item under. `get_ingestion_status` shows `index_job.stage` | `test_stages_and_retry` |
| 6 Medium | `next_action` names ready originals whose intake failed for good and says a retry does not recover an import | `test_a_failed_import_is_named_as_beyond_a_retry` |

Not done:

- The request record is not a per-job receipt. After an interruption the owner sees the request and the jobs' own states, not which jobs that call requeued.
- Withdrawal is not a fence: the failed jobs are those of the task's items when the call starts. The design record says so.
- A failure in `retry_wait` counts as `in_progress` without its error code. The contract limits index errors to permanent failures.
- `reindex` still resets a failed document and enqueues a job in separate steps when no job exists for it. No agent path reaches that case.
- A document that RAGFlow already holds is parsed again without a new upload, so its bytes are not hashed again.
