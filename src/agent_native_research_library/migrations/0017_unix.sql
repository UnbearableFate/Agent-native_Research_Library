CREATE TABLE new_observations (
    owner_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    event_id TEXT NOT NULL,
    paper_id    TEXT REFERENCES papers(paper_id),
    version_id  TEXT REFERENCES versions(version_id),
    identifier  TEXT,
    project     TEXT,
    agent       TEXT,
    task_id     TEXT,
    source_url  TEXT,
    action      TEXT NOT NULL,
    read_scope  TEXT NOT NULL DEFAULT 'unknown',
    locator     TEXT,
    observed_at TEXT NOT NULL,
    created_at  TEXT NOT NULL
, ident_key TEXT, PRIMARY KEY(owner_uid,event_id)
);
INSERT INTO new_observations SELECT previous_uid(), * FROM observations ORDER BY rowid;
DROP TABLE observations;
ALTER TABLE new_observations RENAME TO observations;
CREATE INDEX observations_paper ON observations(paper_id);
CREATE INDEX observations_project ON observations(project);
CREATE INDEX observations_orphans ON observations(ident_key) WHERE paper_id IS NULL AND ident_key IS NOT NULL;

CREATE TABLE new_annotations (
    owner_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    annotation_id   TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL,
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
, evidence_origins_json TEXT NOT NULL DEFAULT '[]', UNIQUE(owner_uid,idempotency_key)
);
INSERT INTO new_annotations SELECT previous_uid(), * FROM annotations ORDER BY rowid;
DROP TABLE annotations;
ALTER TABLE new_annotations RENAME TO annotations;
CREATE INDEX annotations_paper ON annotations(paper_id, kind, created_at);
CREATE INDEX annotations_project ON annotations(project);

CREATE TABLE new_jobs (
    owner_uid INTEGER,
    job_id          TEXT PRIMARY KEY,
    idempotency_key TEXT NOT NULL,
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
, outages INTEGER NOT NULL DEFAULT 0, UNIQUE(owner_uid,job_id)
);
INSERT INTO new_jobs SELECT CASE WHEN type='survey_import' THEN previous_uid() END, * FROM jobs ORDER BY rowid;
DROP TABLE jobs;
ALTER TABLE new_jobs RENAME TO jobs;
CREATE INDEX jobs_due ON jobs(state, next_run);
CREATE TRIGGER reject_retired_fetch_insert BEFORE INSERT ON jobs
WHEN NEW.type='fetch'
BEGIN
    SELECT RAISE(ABORT,'fetch_retired');
END;
CREATE TRIGGER reject_retired_fetch_requeue BEFORE UPDATE OF state ON jobs
WHEN NEW.type='fetch' AND NEW.state IN ('queued','retry_wait','leased')
BEGIN
    SELECT RAISE(ABORT,'fetch_retired');
END;

CREATE TABLE new_survey_items (
    owner_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    submission_id TEXT NOT NULL,
    item_id TEXT NOT NULL,
    job_id TEXT NOT NULL UNIQUE REFERENCES jobs(job_id),
    fingerprint TEXT NOT NULL,
    digest TEXT,
    size_bytes INTEGER NOT NULL,
    PRIMARY KEY (owner_uid, submission_id, item_id), FOREIGN KEY(owner_uid,job_id) REFERENCES jobs(owner_uid,job_id)
);
INSERT INTO new_survey_items SELECT previous_uid(), * FROM survey_items ORDER BY rowid;
DROP TABLE survey_items;
ALTER TABLE new_survey_items RENAME TO survey_items;
CREATE INDEX survey_items_digest ON survey_items(digest);

CREATE TABLE new_search_runs (
    owner_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    run_id      TEXT PRIMARY KEY,
    query       TEXT NOT NULL,
    mode        TEXT NOT NULL,
    sources_json TEXT NOT NULL,
    created_at  TEXT NOT NULL
, project TEXT, claim_id TEXT, purpose TEXT, window_from INTEGER, window_to INTEGER, cutoff_date TEXT, top_hits_json TEXT, task_id TEXT, receipt_id TEXT, claim_revision INTEGER
);
INSERT INTO new_search_runs SELECT previous_uid(), * FROM search_runs ORDER BY rowid;
DROP TABLE search_runs;
ALTER TABLE new_search_runs RENAME TO search_runs;
CREATE INDEX search_runs_project ON search_runs(project, claim_id);
CREATE INDEX search_runs_task ON search_runs(project, task_id);
CREATE UNIQUE INDEX search_receipt ON search_runs(owner_uid, project, receipt_id) WHERE receipt_id IS NOT NULL;

CREATE TABLE new_novelty_proposals (
    owner_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    project     TEXT NOT NULL,
    proposal_id TEXT NOT NULL DEFAULT '',
    revision    INTEGER NOT NULL,
    text        TEXT NOT NULL,
    agent       TEXT,
    model       TEXT,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (owner_uid, project, proposal_id, revision)
);
INSERT INTO new_novelty_proposals SELECT previous_uid(), * FROM novelty_proposals ORDER BY rowid;
DROP TABLE novelty_proposals;
ALTER TABLE new_novelty_proposals RENAME TO novelty_proposals;

CREATE TABLE new_novelty_claims (
    owner_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    project         TEXT NOT NULL,
    claim_id        TEXT NOT NULL,
    revision        INTEGER NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('mechanism','setup','finding')),
    hypothesis      INTEGER NOT NULL DEFAULT 0,
    text            TEXT NOT NULL,
    conditions_json TEXT NOT NULL,
    agent           TEXT,
    model           TEXT,
    created_at      TEXT NOT NULL, proposal_id TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (owner_uid, project, claim_id, revision)
);
INSERT INTO new_novelty_claims SELECT previous_uid(), * FROM novelty_claims ORDER BY rowid;
DROP TABLE novelty_claims;
ALTER TABLE new_novelty_claims RENAME TO novelty_claims;
CREATE INDEX novelty_claims_proposal ON novelty_claims(project, proposal_id);

CREATE TABLE new_novelty_evidence (
    owner_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    evidence_id      TEXT PRIMARY KEY,
    project          TEXT NOT NULL,
    claim_id         TEXT,
    claim_revision   INTEGER,
    claim_label      TEXT,
    paper_id         TEXT NOT NULL REFERENCES papers(paper_id),
    version_id       TEXT REFERENCES versions(version_id),
    basis            TEXT NOT NULL CHECK (basis IN ('fulltext','abstract')),
    form             TEXT NOT NULL CHECK (form IN ('verbatim','paraphrase')),
    excerpt          TEXT NOT NULL,
    locator_json     TEXT NOT NULL,
    quote_state      TEXT NOT NULL CHECK (quote_state IN
                         ('pending','verified','not_found','unverifiable','not_applicable')),
    quote_checked_at TEXT,
    quote_detail_json TEXT,
    verified_on      TEXT,
    legacy_key       TEXT,
    legacy_title     TEXT,
    agent            TEXT,
    model            TEXT,
    created_at       TEXT NOT NULL, UNIQUE(owner_uid,legacy_key)
);
INSERT INTO new_novelty_evidence SELECT previous_uid(), * FROM novelty_evidence ORDER BY rowid;
DROP TABLE novelty_evidence;
ALTER TABLE new_novelty_evidence RENAME TO novelty_evidence;
CREATE INDEX novelty_evidence_project ON novelty_evidence(project, claim_id);
CREATE INDEX novelty_evidence_paper ON novelty_evidence(paper_id);
CREATE INDEX novelty_evidence_pending ON novelty_evidence(version_id) WHERE quote_state = 'pending';

CREATE TABLE new_novelty_assessments (
    owner_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    assessment_id    TEXT PRIMARY KEY,
    project          TEXT NOT NULL,
    claim_id         TEXT NOT NULL,
    claim_revision   INTEGER NOT NULL,
    revision         INTEGER NOT NULL,
    verdict          TEXT NOT NULL CHECK (verdict IN
                         ('prior_art','partial_overlap','no_equivalent_found','insufficient_evidence')),
    closest_paper_id TEXT REFERENCES papers(paper_id),
    locator_json     TEXT,
    covered_json     TEXT NOT NULL,
    remaining_json   TEXT NOT NULL,
    unknown_json     TEXT NOT NULL,
    cutoff_date      TEXT NOT NULL,
    coverage_gaps    TEXT,
    warnings_json    TEXT NOT NULL,
    agent            TEXT,
    model            TEXT,
    created_at       TEXT NOT NULL
);
INSERT INTO new_novelty_assessments SELECT previous_uid(), * FROM novelty_assessments ORDER BY rowid;
DROP TABLE novelty_assessments;
ALTER TABLE new_novelty_assessments RENAME TO novelty_assessments;
CREATE INDEX novelty_assessments_project ON novelty_assessments(project, claim_id);

CREATE TABLE new_novelty_reviews (
    target_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    owner_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    review_id        TEXT PRIMARY KEY,
    project          TEXT NOT NULL,
    session_family   TEXT,
    reviewer_family  TEXT,
    reviewer_model   TEXT,
    reviewer_effort  TEXT,
    status           TEXT NOT NULL CHECK (status IN ('completed','not_completed')),
    reason           TEXT,
    unresolved_json  TEXT NOT NULL,
    created_at       TEXT NOT NULL
, proposal_id TEXT NOT NULL DEFAULT '', scope_json TEXT
);
INSERT INTO new_novelty_reviews SELECT previous_uid(), previous_uid(), * FROM novelty_reviews ORDER BY rowid;
DROP TABLE novelty_reviews;
ALTER TABLE new_novelty_reviews RENAME TO novelty_reviews;
CREATE INDEX novelty_reviews_project ON novelty_reviews(project);
CREATE INDEX novelty_reviews_proposal ON novelty_reviews(project, proposal_id);

CREATE TABLE new_autonomy_v1 (
    owner_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    library TEXT, project TEXT, kind TEXT, op TEXT, fingerprint TEXT, payload TEXT,
    PRIMARY KEY (owner_uid, library, project, kind, op)
);
INSERT INTO new_autonomy_v1 SELECT previous_uid(), * FROM autonomy_v1 ORDER BY rowid;
DROP TABLE autonomy_v1;
ALTER TABLE new_autonomy_v1 RENAME TO autonomy_v1;

CREATE TABLE new_dossiers (
    author_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    dossier_id  TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('problem_inventory','survey')),
    revision    INTEGER NOT NULL,
    text        TEXT NOT NULL,
    digest      TEXT NOT NULL,
    cutoff_date TEXT NOT NULL,
    confirmed   INTEGER NOT NULL DEFAULT 0 CHECK (confirmed IN (0,1)),
    note        TEXT,
    agent       TEXT,
    model       TEXT,
    project     TEXT,
    task_id     TEXT,
    audit_json  TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (label, kind, revision)
);
INSERT INTO new_dossiers SELECT previous_uid(), * FROM dossiers ORDER BY rowid;
DROP TABLE dossiers;
ALTER TABLE new_dossiers RENAME TO dossiers;

CREATE TABLE new_research_reviews (
    author_uid INTEGER NOT NULL DEFAULT (anrl_uid()),
    review_id         TEXT PRIMARY KEY,
    project           TEXT NOT NULL,
    inputs_json       TEXT NOT NULL,
    cutoff_date       TEXT,
    status            TEXT NOT NULL CHECK (status IN ('completed','not_completed')),
    identity          TEXT NOT NULL CHECK (identity IN ('verified','unverified')),
    reviewer_json     TEXT NOT NULL,
    session_json      TEXT NOT NULL,
    capability_json   TEXT NOT NULL,
    dispositions_json TEXT NOT NULL,
    unresolved_json   TEXT NOT NULL,
    reason            TEXT,
    agent             TEXT,
    task_id           TEXT,
    created_at        TEXT NOT NULL
);
INSERT INTO new_research_reviews SELECT previous_uid(), * FROM research_reviews ORDER BY rowid;
DROP TABLE research_reviews;
ALTER TABLE new_research_reviews RENAME TO research_reviews;
CREATE INDEX research_reviews_project ON research_reviews(project, created_at);

CREATE UNIQUE INDEX job_retry ON jobs(ifnull(owner_uid,-1),idempotency_key);
