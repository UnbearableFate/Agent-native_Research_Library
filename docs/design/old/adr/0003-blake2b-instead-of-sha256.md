# ADR 0003: BLAKE2b instead of SHA-256

**Status:** accepted (project rule: do not use SHA-256 in generated code). Content addressing
(`archive/blake2b/<aa>/<digest>.pdf`), index fingerprints (BLAKE2b-128), hook event ids and
reconciliation ids all use BLAKE2b. Deviation from the plan text, which says "SHA-256".
