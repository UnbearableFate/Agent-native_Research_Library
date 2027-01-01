# Production review — `f6f76c2..86dbe61` · second and final pass

**Release without relocating: no blockers found.** I found no medium-or-higher regression in ordinary worker, delivery-host or weekly backup use. The following changes matter only before a later move.

## Before the next move

### High · An already missing archive file can hide the loss of its accepted replacement — prior #3

**Bug · `src/agent_native_research_library/maintenance.py:751–759,778–779,799–805`**

I archived a PDF, removed the archive file, and resubmitted the same PDF for the same edition. OLD now had a missing archived version **and a good accepted replacement** in `archive/survey-inbox`. After a process exit following rename, I removed only NEW's inbox copy. Retry retired OLD, reported the digest as damage carried over and advised cleanup. The worker permanently failed the replacement job with `artifact_missing`. With the inbox copy intact the same job succeeded. OLD's inbox held the only good copy.

`_damaged_originals` collapses both obligations to one digest before comparison. The missing archive entry already accounts for that digest, so losing the pending original adds nothing to the set.

**Smallest fix:** compare archived and pending failures separately in both the initial copy and retry. Keep `(digest, media_type or None)` until after subtracting OLD's failures; collapse to digests only for display. Retain the worker's archive fallback for a pending file.

### Medium · Retry refuses unchanged inbox damage — prior #3

**Bug · `src/agent_native_research_library/maintenance.py:117–124,752–759`**

With an accepted but never archived PDF already missing in OLD, an uninterrupted move reported the damage and finished. After an exit following rename, retry instead stayed in `placing` and told me to copy the file from OLD, where it did not exist. No post-rename deletion was needed. `verify_archive(only=…)` filters out every pending entry because its media type is `None`.

**Smallest fix:** for the comparison above, filter OLD's `_originals` by digest alone and pass both kinds to `_check_files`. Leave the archive-only filter used by reindex alone.

### Medium · Interrupted `moving` still deletes a replacement at the scratch name — prior #1

**Bug · `src/agent_native_research_library/maintenance.py:628–633,641–657,700–701,722–725`**

The random name fixes the ordinary collision and stale-disk cases. This remaining case requires manual reuse of that **exact** name during recovery. I stopped the process before the `placing` commit, set the scratch directory aside and opened a different library at its former path. `--cancel` deleted the unrelated registry. Retry calls the same `_undo_move`. Unlike `placing`, `moving` never checks the directory's contents before `rmtree`.

**Smallest fix:** on recovery, delete only a scratch whose registry carries OLD's library and move IDs. Leave an unverifiable partial directory aside and report its path; the next build already gets a fresh ID. On a fresh attempt, never clean up a directory if its exclusive creation failed.

## Closure and verification

- **#1 and #3:** partial as above. Stale attempts, ordinary cancellation after rename, and loss of a previously sound inbox-only original were refused.
- **#2:** closed for the reported case. A genuine earlier ledger backup was rejected even with OLD's ledger hidden. Restoring the correct ledger preserved events appended after rename.
- **#4:** cancelled work is excluded. I found no likelier automatic path to the deferred missing staged file: handoff records the terminal state before unlinking, and reconciliation skips deletion of a live pending final. No further change requested.
- **#5–7:** closed for this host. Protected hard links are enabled; the denied-link copy path passed. Missing credentials stopped backup before shutdown, recovery remained independent, and both operator documents now limit deletion to the command's list.

**Open Code Review · delegation, range mode.** `total_files: 4` · `reviewed_files: 4` · `skipped_files: 0` · `coverage_rate: 100%` of OCR-reviewable files. All modified: `scripts/ragflow_backup.py`, `src/agent_native_research_library/acquisition/maintenance.py`, `src/agent_native_research_library/acquisition/transfer.py`, `src/agent_native_research_library/maintenance.py`. Operator docs checked separately.

553 targeted tests passed in an exported copy. Additional temporary-library probes used process exits, WAL and DELETE journals, real intake and worker jobs, and both revisions for the inbox comparisons. Backup services and mounts were simulated. No live job, second login, power-loss test or detached-tree edits.
