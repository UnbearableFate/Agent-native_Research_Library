-- Keep upstream experiment citations with the exact reading note revision.
ALTER TABLE annotations ADD COLUMN evidence_origins_json TEXT NOT NULL DEFAULT '[]';
