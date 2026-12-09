-- Authoritative registry. All timestamps are UTC ISO-8601 (YYYY-MM-DDTHH:MM:SSZ).

CREATE TABLE papers (
    paper_id    TEXT PRIMARY KEY,
    title       TEXT,
    authors_json TEXT NOT NULL DEFAULT '[]',
    abstract    TEXT,
    year        INTEGER,
    venue       TEXT,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

-- One row per (namespace, normalised value). Only unambiguous identifiers live here; a bare
-- URL is stored too (namespace 'url') so repeated requests for the same landing page dedupe.
CREATE TABLE identifiers (
    id          INTEGER PRIMARY KEY,
    paper_id    TEXT NOT NULL REFERENCES papers(paper_id),
    namespace   TEXT NOT NULL,
    value       TEXT NOT NULL,
    provenance  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (namespace, value)
);
CREATE INDEX identifiers_paper ON identifiers(paper_id);

-- Identity claims that disagreed with an existing mapping. Never auto-merged.
CREATE TABLE identity_conflicts (
    id                INTEGER PRIMARY KEY,
    namespace         TEXT NOT NULL,
    value             TEXT NOT NULL,
    existing_paper_id TEXT NOT NULL REFERENCES papers(paper_id),
    claimed_paper_id  TEXT REFERENCES papers(paper_id),
    claimed_by        TEXT NOT NULL,
    detail            TEXT,
    created_at        TEXT NOT NULL
);

CREATE TABLE versions (
    version_id    TEXT PRIMARY KEY,
    paper_id      TEXT NOT NULL REFERENCES papers(paper_id),
    source        TEXT NOT NULL,            -- arxiv | openreview | url | local | ...
    version_label TEXT NOT NULL,            -- v1, v2, 'unversioned', ...
    state         TEXT NOT NULL,            -- VersionState
    access_state  TEXT NOT NULL DEFAULT 'metadata_only',
    digest        TEXT,                     -- BLAKE2b-256 hex of the PDF bytes
    path          TEXT,
    size_bytes    INTEGER,
    source_url    TEXT,
    final_url     TEXT,
    license       TEXT,
    retrieved_at  TEXT,
    integrity     TEXT NOT NULL DEFAULT 'ok',  -- ok | byte_conflict
    warnings_json TEXT NOT NULL DEFAULT '[]',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    UNIQUE (paper_id, source, version_label, digest)
);
-- At most one digest-less (metadata only / pending) row per source version.
CREATE UNIQUE INDEX versions_pending ON versions(paper_id, source, version_label) WHERE digest IS NULL;
CREATE INDEX versions_paper ON versions(paper_id);
CREATE INDEX versions_digest ON versions(digest);

CREATE TABLE datasets (
    name            TEXT PRIMARY KEY,
    ragflow_id      TEXT NOT NULL,
    fingerprint_id  TEXT NOT NULL,
    fingerprint_json TEXT NOT NULL,
    state           TEXT NOT NULL DEFAULT 'active',
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE index_documents (
    id              INTEGER PRIMARY KEY,
    version_id      TEXT NOT NULL REFERENCES versions(version_id),
    dataset_name    TEXT NOT NULL REFERENCES datasets(name),
    fingerprint_id  TEXT NOT NULL,
    doc_filename    TEXT NOT NULL,          -- deterministic remote name, used for crash reconciliation
    ragflow_doc_id  TEXT,
    state           TEXT NOT NULL,          -- uploading|uploaded|parsing|indexed|parse_failed
    attempt         INTEGER NOT NULL DEFAULT 0,
    chunk_count     INTEGER,
    error           TEXT,
    parse_started_at TEXT,
    updated_at      TEXT NOT NULL,
    UNIQUE (version_id, dataset_name, fingerprint_id)
);
CREATE UNIQUE INDEX index_documents_remote ON index_documents(dataset_name, ragflow_doc_id)
    WHERE ragflow_doc_id IS NOT NULL;

CREATE TABLE observations (
    event_id    TEXT PRIMARY KEY,           -- caller-supplied or derived; dedup key
    paper_id    TEXT REFERENCES papers(paper_id),
    version_id  TEXT REFERENCES versions(version_id),
    identifier  TEXT,                       -- as given, when unresolved
    project     TEXT,
    agent       TEXT,
    task_id     TEXT,
    source_url  TEXT,
    action      TEXT NOT NULL,              -- discovered|fetched|read|cited
    read_scope  TEXT NOT NULL DEFAULT 'unknown',
    locator     TEXT,
    observed_at TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX observations_paper ON observations(paper_id);
CREATE INDEX observations_project ON observations(project);

CREATE TABLE jobs (
    job_id          TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL UNIQUE,
    type            TEXT NOT NULL,
    payload_json    TEXT NOT NULL,
    state           TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_run        TEXT NOT NULL,
    lease_owner     TEXT,
    lease_expires   TEXT,
    error_code      TEXT,
    error           TEXT,
    result_json     TEXT,
    project         TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);
CREATE INDEX jobs_due ON jobs(state, next_run);

CREATE TABLE search_runs (
    run_id      TEXT PRIMARY KEY,
    query       TEXT NOT NULL,
    mode        TEXT NOT NULL,
    sources_json TEXT NOT NULL,             -- per-source params/status/count
    created_at  TEXT NOT NULL
);
