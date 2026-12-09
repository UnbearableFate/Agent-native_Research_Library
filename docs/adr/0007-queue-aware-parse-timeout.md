# ADR 0007: parse timeouts count active parsing, not queue time

**Status:** accepted; implemented in `ingest.py` (`_poll`, `_parser_idle`), `RagflowClient.latest_parser_activity`,
migrations `0003_parse_running_since.sql`, `0004_parser_events_and_ident_keys.sql` and
`0005_parse_failures.sql`. Revised twice after code review (round 1 of the cycle: the first version
inferred progress from the library's own bookkeeping; round 2: the RAGFlow side was a point-in-time
snapshot, and queue verdicts shared a code with "this PDF cannot be parsed").

**Context.** RAGFlow's MinerU parser handles one document at a time (about 45–50 s per paper). In an
83-paper ingest the tail of the batch waited in `SCHEDULED` longer than `max_parse_seconds` (3,600 s)
measured from upload, so six healthy documents were marked `parse_failed` (`parse_timeout`), one of
them already `RUNNING`.

**Decision.**
1. The active-parse clock starts when the document is first observed `RUNNING`
   (`index_documents.running_since`, cleared if RAGFlow puts it back in line) and `max_parse_seconds`
   bounds *active* parsing only. Exceeding it is a verdict about the document (`parse_timeout`).
2. A document still waiting is failed for a stalled queue only when the parser is demonstrably idle:
   it has waited longer than `ragflow.max_queue_stall_seconds` (5,400 s) **and** nothing the parser
   did in that time is visible anywhere. Two durable sources, neither a snapshot:
   - this library's own parser events: `running_since` (first seen RUNNING) and `parse_finished_at`
     (written only when RAGFlow says COMPLETED or FAILED) across all datasets. The library's own
     timeout verdicts are not parser events, so a dead parser cannot keep itself alive by failing
     documents;
   - RAGFlow's record of its parser, for other datasets and other library homes:
     `RagflowClient.latest_parser_activity()` is *now* if a document is RUNNING, otherwise the newest
     `update_time` of a COMPLETED or FAILED document in any dataset the key can see (`run=` filters,
     live-checked on v1.1.0). RAGFlow runs one task at a time, so a snapshot of "is anything RUNNING"
     is empty between two tasks of a busy parser; the timestamp is not. The answer is memoised for 30 s
     because every waiting document asks on every poll.
   A RUNNING document the library itself already timed out (`timed_out_remote_ids`) is a hung task,
   judged by its `update_time` like any other, so a task executor that died mid-task does not hold
   the signal true for 24 h.
3. A hard per-document bound `ragflow.max_queue_wait_seconds` (24 h): a task RAGFlow lost never
   starts, however busy the rest of the queue is. 24 h is about 1,700 papers at the measured rate;
   larger archives are staged (`reindex --limit`).
4. Queue verdicts are not verdicts on the document. They use their own codes, `parse_queue_stalled`
   and `parse_never_started` (both in `TRANSIENT_INDEX_ERRORS`), and put the row back to `uploaded`
   with no strike, so `fetch_paper` after the cool-down, `reindex` and `retry` poll it again from a
   fresh clock. A parse verdict (`parse_failed`, `empty_parse`, `parse_timeout`) adds a strike
   (`index_documents.parse_failures`): `reindex` retries a document once, because the first failure
   may have been MinerU or the GPU being down, and sidelines it after the second
   (`--retry-failed` overrides).
5. `research-library retry JOB --force` restarts a waiting index job from the upload step with a
   fresh clock, within the job's own dataset. For a document RAGFlow shows as UNSTART, FAILED or
   STOPPED that restarts the parse. It **cannot** restart a task RAGFlow itself holds as SCHEDULED,
   CREATED or STOPPING (v1.1.0 refuses a parse request for those, and its start-up recovery
   re-publishes only CREATED tasks); the way out is to remove that document in RAGFlow, after which
   the retry re-uploads it (`remote_document_missing` path). The library does not delete remote
   documents on its own.

**Consequences.** A batch of any size drains without false failures, also when the parser is shared
with another home; a dead parser fails every waiting document at about the stall limit rather than one
per limit; a parser outage costs the documents in flight one retry and no more.

**Known limits.**
- Observations are polling-granular (`poll_interval_s`). Rows written before migration 0004 have no
  `parse_finished_at` and count for nothing: conservative.
- `GET /datasets` is paged (up to 1,000 datasets) and sees only what the configured API key can see.
  A tenant behind another key is invisible, which makes the check answer "idle" for work only that
  tenant does. Give every home that shares a parser the same key, or raise
  `ragflow.max_queue_stall_seconds`.
- `update_time` also moves when an operator edits a document, which can only make the check say
  "busy" (the safe direction; the 24 h bound still applies).
- Clearing `running_since` when a document goes back in line forgets that it was running; the
  RAGFlow timestamp covers the same event.
- Not verified live: a *lost* SCHEDULED task (no safe way to provoke one on the shared stack).
