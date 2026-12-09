# ADR 0007: parse timeouts count active parsing, not queue time

**Status:** accepted; implemented in `ingest.py` (`_poll`), migration `0003_parse_running_since.sql`.

**Context.** RAGFlow's MinerU parser handles one document at a time (about 45–50 s per paper). In an
83-paper ingest the tail of the batch waited in `SCHEDULED` longer than `max_parse_seconds` (3,600 s)
measured from upload, so six healthy documents were marked `parse_failed` (`parse_timeout`), one of
them already `RUNNING`.

**Decision.** The parse clock starts when the document is first observed `RUNNING`
(`index_documents.running_since`) and `max_parse_seconds` bounds *active* parsing. A document still
waiting its turn fails only if the dataset's parse queue shows no progress at all for
`ragflow.max_queue_stall_seconds` (5,400 s): progress is any document of the dataset starting or
finishing a parse (`registry.parse_activity_since`).

**Consequences.** A batch of any size drains without false failures; a dead parser (nothing
starting or finishing) is still detected, later than before. The first-RUNNING observation is
polling-granular (`poll_interval_s`). Retry and `reindex` clear `running_since`.
