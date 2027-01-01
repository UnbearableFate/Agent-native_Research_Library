# Production review — `f6f76c2`

**Hold the cutover.** I reproduced both a successful resume that omitted a committed ledger event and a cancellation that left **OLD and NEW writable**. Neither required editing SQLite rows or bypassing a writer lock.

## High

### 1. Identify the particular copy before cancelling, publishing or deleting it · prior #2, #4

**Bug — `src/agent_native_research_library/maintenance.py:594–604,616–636,677–685,697–716,735–741`**

`placing` is durable, but the evidence for cancellation is only that *something* exists at `.NEW.relocating`. After a real rename and process exit, creating an empty directory at that name sufficed: `--cancel` succeeded, current clients committed to **both** homes, and the `e7d7a60` writer committed to OLD too.

I also simulated a mount change by swapping temporary parent directories. I stopped a first copy on A after ledger closure but still in `moving`, cancelled with B visible, committed an event, then stopped the next move to B in `placing`. With A visible again:

- Before B's rename, retry published A's stale scratch and returned `resumed=True`: **2 source events, 1 destination event**. Library ID and `relocated_from` matched.
- After B's rename, cancellation accepted A's scratch. Restoring B exposed two writable homes.

The unconditional `rmtree` also deletes unrelated data on a fresh run. With OLD at `.library.relocating/old` and NEW at sibling `library`, the command raised `FileNotFoundError` after deleting OLD, including its committed ledger. NEW did not exist.

**Smallest fix:** record a fresh copy ID on each build in the source mark, use it for an exclusively created scratch name and stamp the copied registry. Only remove, rename or accept that attempt's copy. Before cancelling `placing`, require the matching unpublished copy and no populated final target. Sync the scratch name's parent before committing `placing`, not only after rename. Fail closed on ambiguity.

### 2. Verify the ledger belongs to this cutover, not just this library

**Bug — `src/agent_native_research_library/acquisition/maintenance.py:140–150,210–224`; `src/agent_native_research_library/maintenance.py:684–685,710–724`**

Even with the right destination registry, `quick_check` and the installation tuple accept an older, intact ledger. In a separate recovery probe I substituted a pre-event copy of **only** `ledger.sqlite` after rename. Retry retired OLD with **1 event in OLD, 0 in NEW**. The check also decides whether a ledger is required by looking at OLD *again*, not by what was copied.

**Smallest fix:** persist whether a ledger was copied and stamp that destination ledger with the same fresh copy ID before flushing it. Require the stamp on finalization, including retry. This permits legitimate appended events without accepting an older weekly copy.

### 3. Recheck the archive and accepted inbox on resume · prior #3

**Bug — `src/agent_native_research_library/maintenance.py:655–656,704–720,743–759`; `src/agent_native_research_library/acquisition/maintenance.py:195–224`**

After a real intake acceptance and an exit after rename, I removed only the destination `archive/survey-inbox/<digest>`. Retry succeeded with archive damage `null`, staged damage `[]` and deletion advice. The worker then permanently failed the accepted job with `artifact_missing`. The original was still in acquisition staging, but the worker reads the inbox or archive, not that file. An intact control succeeded. Retry also forgets damage known before the move.

**Smallest fix:** on resume, rerun `_check_files` for the frozen registry's originals, including outstanding receipts. Compare with the source damage set, refuse new loss and return the pre-existing damage list. Keep OLD fenced while repairing NEW.

## Medium

### 4. Distinguish a missing required download from a completed handoff · prior #3

**Bug — `src/agent_native_research_library/acquisition/maintenance.py:195–224`; `src/agent_native_research_library/acquisition/transfer.py:811–861,976–1000`**

`verified/pending` can outlive the registry's durable receipt. With intact accepted bytes and just the redundant staged file missing, retry returned `unfinished_move`. Receipt-only reconciliation changed the row to `accepted`; the identical bytes then passed and the worker succeeded. A normal cancellation followed by successful `reconcile` also left an intentionally deleted file listed as damage.

**Smallest fix:** exclude reconciled cancelled work and check for the matching owner's receipt, item and digest before requiring a pending final. Use the handoff identity rules and verify the receipt's bytes as in #3.

### 5. Let another member reuse a staged edition after relocation

**Bug — `src/agent_native_research_library/acquisition/maintenance.py:174–188`; `src/agent_native_research_library/acquisition/transfer.py:451–481,503–538`**

Copied finals belong to the mover and are 0440 on a team home. A member's second run sharing an edition with their paused first run tries to hard-link that file, then chmod the link. Linux protected hardlinks refuse the link; even if linking succeeds, the member cannot chmod the mover's inode. Injecting `EPERM` at this link produced `retry_wait/storage` on both passes while the first run stayed paused.

**Smallest fix:** copy a foreign-owned joined final to a member-owned `.part` instead of linking it. Keep the existing hash check and chmod only the private copy.

### 6. Check the configured credentials file before taking services down

**Bug — `scripts/ragflow_backup.py:212–214,233–246,375–377,394–425`**

An absolute but missing or operator-unreadable `RESEARCH_LIBRARY_SECRETS` passes preflight. With service and command calls faked, the job stopped the worker and stack, pruned live previews and issued all five rsync calls before the first failed credentials read. Recovery ran, but no point could be published. A typo repeats this outage weekly without any relocation.

**Smallest fix:** before `mark`, check as the operator that the path is a readable regular file, or read it once then and use those bytes for the copy. Keep credentials out of logs and out of `--recover`.

### 7. Remove the blanket deletion instruction · prior #5

**Documentation — `README.md:120–124`; `src/agent_native_research_library/maintenance.py:779–796,822–825`**

With a populated `OLD/native/inbox` configured, the CLI now correctly excludes `native` from cleanup. The README still tells the operator to delete it and all of `acquisition-v2` once the new home works. That deletes the only copy of an uncopied import tree.

**Smallest fix:** follow the command's per-move cleanup list only after separately transferring or retaining uncopied imports. Keep the registry and tombstone instruction.

---

**Verification and scope:** open-code-review-delegate, `e7d7a60..f6f76c2`, focused second comparison `87cc3a1..f6f76c2`. All seven prior findings checked. The installed ledger now moves instead of blocking relocation; ordinary post-rename fencing rejected both writer generations. An admitted write committed after marking and was copied. Scan errors propagated, parent sync retried, and the weekly reader copied a `#` path. The revised runbook drains recovery before stopping writers. No additional release findings from ordinary worker and host probes.

`total_files: 6` · `reviewed_files: 6` · `skipped_files: 0` · `coverage_rate: 100%` in both ranges (same modified Python files: backup script, acquisition ledger and maintenance, CLI, library maintenance and registry). Operator docs and system units checked separately. Temporary libraries, child-process exits, simulated mount visibility, injected faults and stubbed services only; no live job, mount, second login or power-loss test. No worktree edits.
