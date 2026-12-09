-- Citation keys are assigned once and never reassigned, so papers keep the same key across
-- exports even when an older paper's metadata is filled in later.
CREATE TABLE citation_keys (
    paper_id     TEXT PRIMARY KEY REFERENCES papers(paper_id),
    citation_key TEXT NOT NULL UNIQUE,
    created_at   TEXT NOT NULL
);
