-- Historical searches have no revision binding. Host receipts are not provider telemetry.
ALTER TABLE search_runs ADD COLUMN receipt_id TEXT;
ALTER TABLE search_runs ADD COLUMN claim_revision INTEGER;
CREATE UNIQUE INDEX search_receipt ON search_runs(project, receipt_id) WHERE receipt_id IS NOT NULL;
ALTER TABLE novelty_reviews ADD COLUMN scope_json TEXT;
