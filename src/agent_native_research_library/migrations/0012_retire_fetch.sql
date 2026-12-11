-- A restarted worker cannot finish remote fetch jobs after the switch to material intake.
-- Keep receipts, archive rows, signatures and the independent downstream index jobs.
UPDATE jobs
SET state='permanent_failure', lease_owner=NULL, lease_expires=NULL,
    error_code='fetch_retired', error='Remote fetching was retired; submit the source file.',
    updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')
WHERE type='fetch' AND state IN ('queued','retry_wait','leased');

-- A stale pre-upgrade MCP client could otherwise enqueue work no current worker can handle.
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
