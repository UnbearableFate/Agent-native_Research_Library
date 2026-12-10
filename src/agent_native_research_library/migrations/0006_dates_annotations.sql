-- ADR 0009: first public date / version dates, and agent-authored annotations (generated notes).
ALTER TABLE papers ADD COLUMN first_public_date TEXT;
ALTER TABLE papers ADD COLUMN first_public_source TEXT;
ALTER TABLE papers ADD COLUMN first_public_precision TEXT;

-- Every date any source reported. The latest report of one (source, kind, detail) wins.
CREATE TABLE paper_dates (
    paper_id    TEXT NOT NULL REFERENCES papers(paper_id),
    source      TEXT NOT NULL,
    kind        TEXT NOT NULL,
    detail      TEXT NOT NULL DEFAULT '',
    date        TEXT NOT NULL,
    precision   TEXT NOT NULL CHECK (precision IN ('day','month','year')),
    observed_at TEXT NOT NULL,
    PRIMARY KEY (paper_id, source, kind, detail)
);

-- Append-only, always model-generated, never evidence. A correction is a new row (supersedes).
CREATE TABLE annotations (
    annotation_id   TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    paper_id        TEXT NOT NULL REFERENCES papers(paper_id),
    version_id      TEXT REFERENCES versions(version_id),
    kind            TEXT NOT NULL,
    schema_version  INTEGER NOT NULL,
    revision        INTEGER NOT NULL,
    supersedes      TEXT REFERENCES annotations(annotation_id),
    basis           TEXT NOT NULL CHECK (basis IN ('fulltext','abstract','metadata_only')),
    basis_detail    TEXT,
    content_json    TEXT NOT NULL,
    generated       INTEGER NOT NULL DEFAULT 1 CHECK (generated = 1),
    agent           TEXT,
    model           TEXT,
    skill           TEXT,
    project         TEXT,
    task_id         TEXT,
    created_at      TEXT NOT NULL
);
CREATE INDEX annotations_paper ON annotations(paper_id, kind, created_at);
CREATE INDEX annotations_project ON annotations(project);
