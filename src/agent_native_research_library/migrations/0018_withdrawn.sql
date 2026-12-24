-- Withdrawn or retracted papers (docs/design/doing/acquisition-resolver.md): the reason a
-- source gave, NULL while the paper stands. Marked papers are kept and left out of search.
ALTER TABLE papers ADD COLUMN withdrawn TEXT;
