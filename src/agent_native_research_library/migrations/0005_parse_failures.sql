-- How many times RAGFlow's parser failed on this document: a PDF it could not read, a parse that
-- produced no chunks, or one that ran longer than max_parse_seconds. A first failure may be the
-- parser being down, so `reindex` retries it once and sidelines a document only after a second.
ALTER TABLE index_documents ADD COLUMN parse_failures INTEGER NOT NULL DEFAULT 0;
UPDATE index_documents SET parse_failures = 1 WHERE state = 'parse_failed';
