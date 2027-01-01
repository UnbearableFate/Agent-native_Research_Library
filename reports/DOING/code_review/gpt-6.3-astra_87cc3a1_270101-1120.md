# Final review — `fd0022e` → `87cc3a1`

**Hold the cutover.** A clean move now rejects both current and previous-release writers. After an interrupted publication, however, I committed an event with the previous release and then resumed successfully **without that event in the destination**. The remaining changes below assume one trusted lab host.

## High

### 1. Commit the old ledger’s retirement before exposing the copy · H3, M2

**Bug — `src/agent_native_research_library/acquisition/maintenance.py:137–147`; `src/agent_native_research_library/maintenance.py:615–627,648–666,818–821`; `src/agent_native_research_library/acquisition/ledger.py:115–124`**

The registry and ledger commit separately. The installation update runs **after** the context manager yields back from finalization. An interrupt just after the real rename skipped it. The current writer got `library_moved`, but the `e7d7a60` transaction committed; after retry, source/destination event counts were **1/0**. There is also a non-crash case: I held a SQLite reader during the copy and shortened the writer timeout. The installation commit failed busy **after** the registry committed `moved_to`. The command said `unfinished_move` and advised retry; retry returned `library_moved` with the original installation still valid. The published-copy retry also bypasses `hosts_stopped`: it succeeded while I held the mover’s owner-pump lock.

**Smallest fix:** after taking the valid ledger copy, commit a reversible source-only installation marker **before rename**. A lock alone disappears on process death. Recognize this prepared state on retry, restore it only on proven pre-publication rollback, and take the owner locks on resume too. Make same-target finalization idempotent; never prescribe a retry that the `moved` branch rejects.

### 2. Do not infer “never published” from a missing registry or mount · H2

**Bug — `src/agent_native_research_library/maintenance.py:587–605,625–637,654–670,712–735`**

`_finished_copy` still returns false for a missing registry, a non-directory component or mismatched metadata. That answer authorizes rollback. After a real rename I hid just the destination registry, leaving the ledger in place: `--cancel` succeeded and a current source writer committed. Hiding the entire destination while leaving its parent visible also allowed cancellation. Doing that inside the rename fault hook cleared the mark **automatically**. An existing directory is not proof that the expected disk is mounted.

**Smallest fix:** durably distinguish copying from attempting publication before `os.replace`. Once publication is possible, neither clear the mark nor start a fresh copy on negative inspection alone. Require positive evidence of an unpublished move on the intended filesystem, or stop for recovery. Remove the advice to delete a published target to enable cancellation.

### 3. Do not retire the source with missing destination staging · M1, M4

**Bug — `src/agent_native_research_library/acquisition/maintenance.py:177–194`; `src/agent_native_research_library/maintenance.py:625–627,785–816`**

On resume only the SQLite check and installation tuple are verified. I interrupted after rename and removed a previously sound `verified`/`pending` original from the copy. Retry returned `resumed=True`, `staged_damage_carried_over=None`, marked the source moved and recommended deleting its acquisition tree. Removing the entire staging directory also passed; the destination’s first ledger transaction then raised `FileNotFoundError`.

**Smallest fix:** check the destination staging directory and compare required finals with their recorded digests on resume. Refuse newly missing or corrupt bytes; preserve or recompute the pre-existing damage report before advising cleanup. Exempt work already covered by a durable receipt.

## Medium

### 4. Make the flush mandatory on both initial publication and retry · M1

**Bug — `src/agent_native_research_library/maintenance.py:625–627,650–656,675,705–709`**

Python 3.13 `rglob` suppresses directory scan errors. Injecting `EIO` while enumerating copied staging skipped the original’s file sync and still produced `moved`. Separately, with the destination-parent sync forced to fail, the first call returned `unfinished_move` and retry succeeded **without a second sync attempt**.

**Smallest fix:** walk with scan errors propagated, or flush each file as copied. Put the destination-parent sync in the common finalization path before retiring the source; include newly created ancestors as `_building` does.

### 5. Limit import rewrites and deletion advice to copied content · M6

**Bug — `src/agent_native_research_library/maintenance.py:265–280,739–756,807–810`; `src/agent_native_research_library/acquisition/maintenance.py:154–166`**

`MOVED` names top-level directories, not complete subtrees. I configured populated `OLD/native/inbox` and `OLD/acquisition-v2/inbox`. Both were rewritten to `NEW`, neither existed there, and both originals fell under the printed deletion instructions.

**Smallest fix:** use the copier’s actual coverage (`native/pdfium`, acquisition staging, etc.) rather than the first path component. Flag uncopied import roots for separate transfer and exclude them from cleanup advice.

### 6. Use the same path escaping in the weekly ledger reader · M2 follow-through

**Bug — `scripts/ragflow_backup.py:47–53,246–251`**

Relocation now succeeds to `new#home`, but the weekly helper still constructs a raw SQLite URI. Running only its ledger snippet against that temporary destination created an unintended sibling file `new` and failed with `no such table: installation`. The fragment swallowed even `?mode=ro`.

**Smallest fix:** import `Path` inside `LEDGER` and open `Path(sys.argv[1]).as_uri() + '?mode=ro'` with `uri=True`.

### 7. Establish quiescence after backup recovery, and state the actual admission boundary · M9, M10, M3

**Documentation — `docs/fern01-reliability.md:22–26`; `scripts/ragflow_backup.py:161–177,406–425`; `README.md:117–120`; `src/agent_native_research_library/maintenance.py:565–567`**

The runbook stops the worker **before** waiting for an active backup/recovery to finish. A job that recorded the worker as active can start it again during that wait. Also, the public wording still promises no writes from the start/mark. I let an admitted transaction commit after the mark and verified its event in both copies; that behavior is correct, not a lost write.

**Smallest fix:** pause timers, drain backup/recovery and resolve any outstanding stop note, **then** stop and verify writers before the paired snapshot. Say that the mark blocks new current-client admissions; previously admitted work finishes and is copied.

---

**Scope:** open-code-review-delegate, range `fd0022eb4bccab30eaa15ca45ab3de774a97d672` → `87cc3a14a0771883ca75b3c66abc28286acc31b0`. All 17 prior findings checked; only remaining release changes listed. `total_files: 4`, `reviewed_files: 4`, `skipped_files: 0`, `coverage_rate: 100%` of OCR’s reviewable set (all modified, all cited above). Also checked the two operator Markdown changes and the prior report; excluded tests are not counted. Independent temporary-library and SQLite probes, synthetic recovery settings with subprocesses blocked, no live job, service, mount or power-loss test. No worktree edits.
