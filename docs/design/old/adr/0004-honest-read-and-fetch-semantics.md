# ADR 0004: fetched ≠ read ≠ cited

`fetch_paper` records `fetched` only. `read_paper` records `read` with scope `full_text` only if the
entire text was returned, else `sections`; section selection is unsupported (the parser gives no
section map) and says so. `record_access` and hook captures never upgrade scope (`unknown`).
Metadata-only records return no text. Identity conflicts are quarantined, never auto-merged on
title; same source-version with different bytes creates a new row flagged `byte_conflict`.
