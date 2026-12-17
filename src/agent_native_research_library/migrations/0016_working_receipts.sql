-- Existing installations may already contain receipts from the optional extension.
CREATE TABLE IF NOT EXISTS autonomy_v1 (
    library TEXT, project TEXT, kind TEXT, op TEXT, fingerprint TEXT, payload TEXT,
    PRIMARY KEY (library, project, kind, op)
);
