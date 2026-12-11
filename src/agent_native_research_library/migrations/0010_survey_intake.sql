-- A receipt and its durable worker job are inserted in the same transaction.
CREATE TABLE survey_items (
    submission_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    job_id TEXT NOT NULL UNIQUE REFERENCES jobs(job_id),
    fingerprint TEXT NOT NULL,
    digest TEXT,
    size_bytes INTEGER NOT NULL,
    PRIMARY KEY (submission_id, item_id)
);
CREATE INDEX survey_items_digest ON survey_items(digest);
