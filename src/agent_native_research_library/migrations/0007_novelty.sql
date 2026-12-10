-- ADR 0010: the records of a novelty check live in the registry (they replaced .novelty/*).
-- Project-scoped, append-only. Evidence, judgements and reviews are separate tables so that
-- evidence can be handed to a reviewer without judgements and without generated notes.

-- Every online query is attributed to a project/claim and keeps its window and cut-off date.
ALTER TABLE search_runs ADD COLUMN project TEXT;
ALTER TABLE search_runs ADD COLUMN claim_id TEXT;
ALTER TABLE search_runs ADD COLUMN purpose TEXT;
ALTER TABLE search_runs ADD COLUMN window_from INTEGER;
ALTER TABLE search_runs ADD COLUMN window_to INTEGER;
ALTER TABLE search_runs ADD COLUMN cutoff_date TEXT;
ALTER TABLE search_runs ADD COLUMN top_hits_json TEXT;
CREATE INDEX search_runs_project ON search_runs(project, claim_id);

CREATE TABLE novelty_proposals (
    project    TEXT NOT NULL,
    revision   INTEGER NOT NULL,
    text       TEXT NOT NULL,
    agent      TEXT,
    model      TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (project, revision)
);

CREATE TABLE novelty_claims (
    project         TEXT NOT NULL,
    claim_id        TEXT NOT NULL,
    revision        INTEGER NOT NULL,
    kind            TEXT NOT NULL CHECK (kind IN ('mechanism','setup','finding')),
    hypothesis      INTEGER NOT NULL DEFAULT 0,
    text            TEXT NOT NULL,
    conditions_json TEXT NOT NULL,
    agent           TEXT,
    model           TEXT,
    created_at      TEXT NOT NULL,
    PRIMARY KEY (project, claim_id, revision)
);

-- What a paper says about a claim, with where it says it. No judgement lives here.
CREATE TABLE novelty_evidence (
    evidence_id      TEXT PRIMARY KEY,
    project          TEXT NOT NULL,
    claim_id         TEXT,                 -- NULL only for imported legacy rows (see claim_label)
    claim_revision   INTEGER,
    claim_label      TEXT,                 -- raw heading of an imported legacy record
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
    verified_on      TEXT,                 -- date the author says the original was checked; NULL = unknown (imported)
    legacy_key       TEXT UNIQUE,          -- idempotency of imports (includes the project)
    legacy_title     TEXT,                 -- title in the imported file; never copied to the paper
    agent            TEXT,
    model            TEXT,
    created_at       TEXT NOT NULL
);
CREATE INDEX novelty_evidence_project ON novelty_evidence(project, claim_id);
CREATE INDEX novelty_evidence_paper ON novelty_evidence(paper_id);
CREATE INDEX novelty_evidence_pending ON novelty_evidence(version_id) WHERE quote_state = 'pending';

CREATE TABLE novelty_assessments (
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
CREATE INDEX novelty_assessments_project ON novelty_assessments(project, claim_id);

CREATE TABLE novelty_reviews (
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
);
CREATE INDEX novelty_reviews_project ON novelty_reviews(project);
