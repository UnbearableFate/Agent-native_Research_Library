ALTER TABLE papers ADD COLUMN source_kind TEXT NOT NULL DEFAULT 'paper'
    CHECK(source_kind IN ('paper','blog','repo_doc','web_doc'));
ALTER TABLE versions ADD COLUMN media_type TEXT NOT NULL DEFAULT 'application/pdf'
    CHECK(media_type IN ('application/pdf','text/markdown','text/plain'));

CREATE TABLE text_passages (
    id INTEGER PRIMARY KEY,
    version_id TEXT NOT NULL REFERENCES versions(version_id),
    line_number INTEGER NOT NULL,
    char_offset INTEGER NOT NULL,
    body TEXT NOT NULL
);
CREATE INDEX text_passage_version ON text_passages(version_id);
