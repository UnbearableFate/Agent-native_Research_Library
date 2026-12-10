-- ADR 0011: library support for the cross-domain-ideation skill.

-- D1: the hypotheses of one run are proposals inside one project. Proposals are keyed by
-- (project, proposal_id, revision); every claim and review records its proposal. Existing rows
-- belong to the default proposal ''.
CREATE TABLE novelty_proposals_0008 (
    project     TEXT NOT NULL,
    proposal_id TEXT NOT NULL DEFAULT '',
    revision    INTEGER NOT NULL,
    text        TEXT NOT NULL,
    agent       TEXT,
    model       TEXT,
    created_at  TEXT NOT NULL,
    PRIMARY KEY (project, proposal_id, revision)
);
INSERT INTO novelty_proposals_0008 (project, proposal_id, revision, text, agent, model, created_at)
    SELECT project, '', revision, text, agent, model, created_at FROM novelty_proposals;
DROP TABLE novelty_proposals;
ALTER TABLE novelty_proposals_0008 RENAME TO novelty_proposals;
ALTER TABLE novelty_claims ADD COLUMN proposal_id TEXT NOT NULL DEFAULT '';
ALTER TABLE novelty_reviews ADD COLUMN proposal_id TEXT NOT NULL DEFAULT '';
CREATE INDEX novelty_claims_proposal ON novelty_claims(project, proposal_id);
CREATE INDEX novelty_reviews_proposal ON novelty_reviews(project, proposal_id);

-- D2: searches attributed to a task (survey perspective, F1 screen) rather than a claim.
ALTER TABLE search_runs ADD COLUMN task_id TEXT;
CREATE INDEX search_runs_task ON search_runs(project, task_id);

-- Every paper a search with a project returned (all hits, not only the top ten in the run row). A
-- label's staleness facts (D8) read these, so they do not depend on which search, under which
-- project, first discovered a paper; the discovery itself stays an observation without a project.
CREATE TABLE search_run_papers (
    run_id   TEXT NOT NULL REFERENCES search_runs(run_id),
    paper_id TEXT NOT NULL REFERENCES papers(paper_id),
    rank     INTEGER NOT NULL,
    PRIMARY KEY (run_id, paper_id)
);
CREATE INDEX search_run_papers_paper ON search_run_papers(paper_id);

-- D8: domain dossiers (layer 3): agent-written syntheses whose citations and quotes the library
-- checks. Append-only; one row per revision of (label, kind).
CREATE TABLE dossiers (
    dossier_id  TEXT PRIMARY KEY,
    label       TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('problem_inventory','survey')),
    revision    INTEGER NOT NULL,
    text        TEXT NOT NULL,
    digest      TEXT NOT NULL,             -- BLAKE2b of the UTF-8 text
    cutoff_date TEXT NOT NULL,
    confirmed   INTEGER NOT NULL DEFAULT 0 CHECK (confirmed IN (0,1)),  -- declared by the caller
    note        TEXT,
    agent       TEXT,
    model       TEXT,
    project     TEXT,
    task_id     TEXT,
    audit_json  TEXT NOT NULL,             -- the audit summary at save time
    created_at  TEXT NOT NULL,
    UNIQUE (label, kind, revision)
);
-- Per revision: each cited identifier, the paper it resolved to (if any), the latest archived
-- version at save time, and the quote states attributed to it at save time.
CREATE TABLE dossier_citations (
    dossier_id  TEXT NOT NULL REFERENCES dossiers(dossier_id),
    ref         TEXT NOT NULL,
    paper_id    TEXT REFERENCES papers(paper_id),
    version_id  TEXT REFERENCES versions(version_id),
    detail_json TEXT NOT NULL,
    PRIMARY KEY (dossier_id, ref)
);
CREATE INDEX dossier_citations_paper ON dossier_citations(paper_id);

-- D9: the identity of this library (written into its RAGFlow dataset's description) and the
-- relocation marks (moving_to / moved_to) that stop every write to a registry that was moved.
CREATE TABLE library_meta (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL,
    updated_at TEXT NOT NULL
)
