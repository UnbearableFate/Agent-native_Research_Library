-- ADR 0011 D10 (review cycle 5): a job's dependency outages are counted apart from its attempts.
-- `attempts` counts the tries that failed for the job's own reasons and bounds them with
-- `library.max_attempts`; `outages` counts the tries that ended because a dependency (a paused
-- metadata provider, the embedding service or RAGFlow restarting) was unavailable, bounded by
-- `library.outage_max_attempts`. An outage refunds its attempt, so a long pause never spends
-- the retry budget of the failures that follow it.
ALTER TABLE jobs ADD COLUMN outages INTEGER NOT NULL DEFAULT 0;
