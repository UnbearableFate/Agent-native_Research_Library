# fern01: phase 1 storage migration — 2026-12-16 UTC

Scope: transfer the library and import staging to `/mnt/sda/yu/research-library` on fern01. Do not move code, shared credentials, Docker volumes, parser/model caches or the RAGFlow dataset. Do not prune the old home or backup. No remote node should open the XFS SQLite files via a network mount.

## Execution gates

1. Verify host, mount, space, private destination and an empty queue. Record identity, registry counts, indexed documents, chunks and archive integrity. Extend relocation to copy published native text and snapshot the separate search database via SQLite backup, not raw database files. Test with an uncheckpointed WAL and restore. Review before moving data.
2. Pause writers and workers. Disconnect the local MCP, check processes and leases, keep submissions paused until validation. Save original config and a timestamped full backup including native data on NFS under `/home/yu/backups/research-library`. Copy imports separately, retain the original, verify content. Restore to an isolated scratch location, check SQLite integrity, archive and native data before proceeding. Never start a worker on the rehearsal copy.
3. Run `research-library relocate /mnt/sda/yu/research-library/library` from the tested checkout, targeting an absent directory. Stop on damage. Confirm the old registry rejects writes. Configure the new home and prefer `/mnt/sda/yu/research-library/imports`, temporarily allowing the legacy import directory for existing clients. Use a host-local configuration target so a shared home cannot silently initialize a new library elsewhere.
4. Compare registry tables (except path and relocation metadata), identity, artifact digests, native publications and SQLite integrity. Verify WAL, `doctor`, local and hybrid retrieval, unchanged RAGFlow ownership, document and chunk counts, and MCP read/write. Smoke-test ingestion without adding synthetic research to production. Start a supervised worker on fern01 only after checks. Other clients must reconnect. Retain the old home for at least seven days and the independent backup beyond that.

## Recovery

If interrupted before publication, inspect both homes and rerun the same relocate command against the old config, or use `relocate --cancel` only for an incomplete copy. After publication do not clear the old moved marker or switch back to the old registry. Before accepting writes, restore the verified snapshot to a fresh empty home if needed. After writes, freeze the new home and relocate the latest state to a fresh path instead. Only one authoritative writable registry may use this dataset. Keep the original configuration for reference, not as a rollback by itself. Stop the worker if the disk or host guard fails.
