-- Parser events (not library verdicts) are the evidence that the parse queue is moving: the
-- moment RAGFlow reported a document COMPLETED or FAILED. Our own timeout verdicts do not count.
ALTER TABLE index_documents ADD COLUMN parse_finished_at TEXT;
-- Observations recorded before their paper existed are linked by a normalised identifier key
-- ("arxiv:2402.12345"), not by scanning a bounded window of orphans.
ALTER TABLE observations ADD COLUMN ident_key TEXT;
CREATE INDEX observations_orphans ON observations(ident_key) WHERE paper_id IS NULL AND ident_key IS NOT NULL;
