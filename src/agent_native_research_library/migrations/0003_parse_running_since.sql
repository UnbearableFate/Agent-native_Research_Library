-- The parse clock has to run while a document is actually being parsed, not while it waits behind
-- other documents: the parser takes one document at a time, so in a long batch the tail waits
-- longer than any sensible per-document limit although the queue is healthy (found in the 83-paper
-- benchmark ingest: 6 documents "timed out" in state SCHEDULED).
ALTER TABLE index_documents ADD COLUMN running_since TEXT;
