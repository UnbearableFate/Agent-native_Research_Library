# ADR 0007: parse timeouts count active parsing, not queue time

**Status:** accepted; implemented in `ingest.py` (`_poll`, `_parser_idle`), migrations
`0003_parse_running_since.sql` and `0004_parser_events_and_ident_keys.sql`. Revised after code
review round 3 (the first version inferred progress from the library's own bookkeeping).

**Context.** RAGFlow's MinerU parser handles one document at a time (about 45–50 s per paper). In an
83-paper ingest the tail of the batch waited in `SCHEDULED` longer than `max_parse_seconds` (3,600 s)
measured from upload, so six healthy documents were marked `parse_failed` (`parse_timeout`), one of
them already `RUNNING`.

**Decision.**
1. The active-parse clock starts when the document is first observed `RUNNING`
   (`index_documents.running_since`, cleared if RAGFlow puts it back in line) and `max_parse_seconds`
   bounds *active* parsing only.
2. A document still waiting is failed for a stalled queue only when the parser is demonstrably idle:
   it has waited longer than `ragflow.max_queue_stall_seconds` (5,400 s), no document of this library
   started parsing (`running_since`) or was reported finished (`parse_finished_at`, written only when
   RAGFlow says `COMPLETED`/`FAILED`) in that time, **and** RAGFlow itself lists no document `RUNNING`
   in any dataset (`RagflowClient.any_document_running`, `run=RUNNING` filter, live-checked).
   Activity is measured across all datasets (the parser is shared), and the library's own timeout
   verdicts are not parser events, so a dead parser cannot keep itself alive by failing documents.
3. A hard per-document bound `ragflow.max_queue_wait_seconds` (24 h): a task RAGFlow lost never
   starts, however busy the rest of the queue is. 24 h is about 1,700 papers at the measured rate;
   larger archives are staged (`reindex --limit`).
4. An operator can always unstick a waiting job: `research-library retry JOB --force` restarts an
   index job that is `retry_wait` from the upload step.

**Consequences.** A batch of any size drains without false failures; a dead parser fails every
waiting document at about the stall limit rather than one per limit; a hung `RUNNING` document keeps
the "RAGFlow has something RUNNING" signal true until RAGFlow clears it, so waiting documents then
fall back to the 24 h bound. Observations are polling-granular (`poll_interval_s`). Rows written
before migration 0004 have no `parse_finished_at` and so count for nothing: conservative.
