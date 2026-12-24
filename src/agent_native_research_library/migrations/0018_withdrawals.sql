-- Papers a source reports as withdrawn or retracted, listed by identifier
-- (docs/design/doing/acquisition-resolver.md). A paper that holds a listed identifier is
-- withdrawn, also one imported after the listing. Nothing is removed from the library.
CREATE TABLE withdrawals (
    namespace   TEXT NOT NULL,
    value       TEXT NOT NULL,
    reason      TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    PRIMARY KEY (namespace, value)
);
