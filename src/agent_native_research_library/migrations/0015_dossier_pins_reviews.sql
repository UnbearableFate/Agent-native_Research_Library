-- Release B (research-skills critical path): the structured inventory -> survey pin, and review
-- records bound to the exact inputs a reviewer saw.
--
-- A problem inventory names the exact survey revision it was derived from. The pin is written in
-- the same transaction as the inventory revision, after checking label, revision, digest and
-- cut-off against the survey row; a confirmed inventory needs a confirmed survey row. Inventories
-- saved before this migration have no pin and read as legacy_unpaired (nothing is backfilled).
CREATE TABLE dossier_pins (
    dossier_id  TEXT PRIMARY KEY REFERENCES dossiers(dossier_id),  -- the inventory revision
    survey_id   TEXT NOT NULL REFERENCES dossiers(dossier_id),     -- the exact survey revision
    label       TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    digest      TEXT NOT NULL,
    cutoff_date TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX dossier_pins_survey ON dossier_pins(survey_id);

-- One independent review of research inputs (a draft survey, an inventory, a local file before it
-- has a revision): the digests of what was reviewed, the reviewer identity evidence and what the
-- host could and could not provide. The library derives the families from the model names and
-- refuses `completed` without an attributable, different-family reviewer.
CREATE TABLE research_reviews (
    review_id         TEXT PRIMARY KEY,
    project           TEXT NOT NULL,           -- the domain label or project
    inputs_json       TEXT NOT NULL,           -- [{name, digest, label?, kind?, revision?}]
    cutoff_date       TEXT,
    status            TEXT NOT NULL CHECK (status IN ('completed','not_completed')),
    identity          TEXT NOT NULL CHECK (identity IN ('verified','unverified')),
    reviewer_json     TEXT NOT NULL,           -- model, cli, effort, family, evidence, observed
    session_json      TEXT NOT NULL,           -- the author session's model and family
    capability_json   TEXT NOT NULL,           -- gaps, search channels, scout policy and use
    dispositions_json TEXT NOT NULL,
    unresolved_json   TEXT NOT NULL,
    reason            TEXT,
    agent             TEXT,
    task_id           TEXT,
    created_at        TEXT NOT NULL
);
CREATE INDEX research_reviews_project ON research_reviews(project, created_at);

-- A resulting dossier revision, linked separately: its bytes were the reviewed input, or they are
-- the author's resolution of the review (changed after review: not reviewed themselves).
CREATE TABLE research_review_links (
    review_id  TEXT NOT NULL REFERENCES research_reviews(review_id),
    dossier_id TEXT NOT NULL REFERENCES dossiers(dossier_id),
    relation   TEXT NOT NULL CHECK (relation IN ('reviewed_input','author_resolved')),
    created_at TEXT NOT NULL,
    PRIMARY KEY (review_id, dossier_id)
);
CREATE INDEX research_review_links_dossier ON research_review_links(dossier_id);
