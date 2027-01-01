# Review: relocation and weekly stack backup — `fd0022e`

**Recommendation: hold the acquisition cutover.** I reproduced a successful move that omitted a committed event, two writable homes after an interrupt, and a successful resume with no destination ledger. The normal single-mover path with current clients does preserve an in-flight commit. The main problems are who can clear the fence, what counts as publication, and which clients honor the fence.

**Mode:** open-code-review-delegate, range `e7d7a60af6c0e06c1b44f7a6dd08449c8f5b0550` → `fd0022eb4bccab30eaa15ca45ab3de774a97d672`. Locations below are on the new side. Some failure paths already existed for registry-only moves; this commit first exposes installed acquisition stores to them. Ranking assumes one trusted lab host, not hostile users.

## High

### H1 · A second invocation can cancel a live copy and lose subsequent commits

**Bug — `src/agent_native_research_library/maintenance.py:574–585,597–617,641–647`**

A `moving_to` row cannot distinguish an interrupted command from one still copying a large archive. After `copy_store` releases the ledger, `--cancel` sees no final destination and clears the mark. Writers resume. The original command never rechecks ownership before publishing. A same-target retry can also delete the active command's shared `.relocating` directory. In a temporary library I called cancel at the start of `verify_archive`, committed an event through `ledger.transaction`, then let the original command finish: **old 1 event, new 0, old marked moved**.

**Smallest fix:** take a nonblocking, process-lifetime lock specific to the source before reading the mark, including for resume and cancel. Keep it through publication, cleanup and finalization. A competing command must return busy without touching the mark or scratch directory.

### H2 · An uncertain rename or an unreadable destination can reopen a published source

**Bug — `src/agent_native_research_library/maintenance.py:578–584,639–665`**

The exception handler clears `moving_to` unconditionally, even if `os.replace` completed before Python delivered an interrupt. Raising `KeyboardInterrupt` immediately after the real rename left **both ledgers writable**. Separately, after stopping between rename and finalization, I injected a SQLite I/O error reading the destination. `_finished_copy` returned false, `--cancel` succeeded and an old-only write committed. An unavailable target mount at reboot can likewise look like an absent copy.

**Smallest fix:** treat rename as the commit boundary. Clear the source fence only on a proven pre-publication failure. Distinguish absent, complete and indeterminate destinations; propagate inspection errors, verify the expected target filesystem before cancelling, and keep the source fenced on uncertainty. Never use an unreadable published copy as proof that cancellation is safe.

### H3 · An already-running previous release can still commit to the old ledger

**Bug — `src/agent_native_research_library/acquisition/ledger.py:90–120`; `src/agent_native_research_library/acquisition/maintenance.py:107–143`**

Only the new Python check consults the registry. The old database retains the same installation ID and format 4. I ran the `e7d7a60` transaction code against the source after successful relocation: it committed an event absent from the destination. The new code raised `LibraryMoved`. Stopping the delivery services does not terminate a forgotten older CLI, MCP session or embedded bridge. This matters particularly at the first upgrade; it is not a failure of the current-client check.

**Smallest fix for the stated all-process guarantee:** invalidate the source's installation tuple under the ledger writer lock after making the valid copy and before releasing that lock. Make resume recognize this source-only state and restore it on safe rollback/cancel. Otherwise explicitly limit the guarantee to upgraded processes and require a verified shutdown of **all** earlier writers before moving.

### H4 · A source I/O error can silently omit the whole acquisition store

**Bug — `src/agent_native_research_library/acquisition/maintenance.py:103–105`; `src/agent_native_research_library/maintenance.py:616,683–685,715–717`**

`os.path.lexists()` returns false on errors other than absence. `relocate` ignores the false return from `copy_store`, excludes `acquisition-v2` from leftovers and recommends deleting it. With a populated ledger and an injected `EIO` on the directory `lstat`, relocation succeeded without any destination acquisition directory or warning. This is especially dangerous when moving off a failing disk.

**Smallest fix:** use `lstat()` and catch only `FileNotFoundError`. Propagate all other errors before publication. Record whether a store was present and require it in the completed copy before recommending cleanup.

## Medium

### M1 · Restart trusts the registry alone; staged bytes and the rename are not durable

**Bug — `src/agent_native_research_library/acquisition/maintenance.py:121–143`; `src/agent_native_research_library/maintenance.py:597–598,603–609,641,650–677`**

A read-back hash can come from cache. No flush of staged files, their directories or the destination parent precedes retiring the old home. The source marks also use the registry's normal WAL synchronization, not its durable option. On different disks a crash can persist one side without the other. To test the recovery decision, I stopped after rename, set the copied acquisition subtree aside, then retried. The command reported `resumed=True` and marked the source moved. This simulates missing files, not a physical power-loss test.

**Smallest fix:** use durable registry writes for the fences, flush the copied tree before rename and its parent after it. On resume, check the expected ledger's identity, format and integrity and the required staged files before finalizing. Keep the source fenced and report incomplete publication on mismatch.

### M2 · A normal finalization error is reported as failure after the move has committed

**Bug — `src/agent_native_research_library/maintenance.py:587–588,647,654–658,674–690`**

`_finish_relocation` runs outside rollback, sets `moved_to` first, then writes `MOVED_TO`, reopens the destination and resolves import paths. Injecting `ENOSPC` on the tombstone left a live target, no tombstone and a retry rejected as `library_moved`. A target containing `#` also reproduced a post-commit SQLite error because raw paths are interpolated into file URIs.

**Smallest fix:** use `Path.as_uri()` for both read-only opens, compute fallible report data before publication, and let a same-target retry verify and finish a committed move, including repairing the tombstone. Explicitly report **published, finalization pending**, not a reversible failure. After publication the safe action is to finish, not to reopen the source.

### M3 · The mark stops new admissions, not an already admitted writer

**Bug — `src/agent_native_research_library/maintenance.py:603–616`; `src/agent_native_research_library/acquisition/ledger.py:115–120`**

In a two-thread probe a transaction passed `_check`, relocation committed `moving_to`, and the writer then inserted and committed an event. The copier waited and included it. **No event was lost in this case**, but the promised no-writes-after-mark boundary is later than advertised.

**Smallest fix:** for an installed ledger, drain and hold its writer lock before the short registry marking transaction, then copy under that same ledger lock. Keep the ledger → registry order used by acquisition admission; do not wait on a ledger while holding a registry write transaction. The current per-owner lock attempts are nonblocking, so I found no deadlock there.

### M4 · Verification can pass with a missing or corrupt pending original

**Bug — `src/agent_native_research_library/acquisition/maintenance.py:120–142`**

The loop compares only files that exist to their source bytes, never to `works.hash`. A `verified`/`pending` work with no final file passed relocation in a temporary store. The pump skips fetching verified work and handoff needs those bytes when there is no existing receipt (`acquisition/transfer.py:811–851,1039–1053`). Source damage can therefore become a permanently stalled transfer with a clean move report.

**Smallest fix:** check the ledger-derived stage name and recorded digest for work still requiring a staged original. Account for existing durable receipts and do not require files for archived/reused work or unfinished `.part` downloads. Refuse or explicitly report damage before cutover.

### M5 · A valid team home can be published below an operator-only parent

**Bug — `src/agent_native_research_library/maintenance.py:611–616`**

For a team move to a path with a missing parent, `mkdir(mode=0o700)` creates that parent privately. `_keep_team` fixes the temporary home only. With a real setgid/default-ACL fixture I observed a **0700 parent and 2770 destination**. The mover can open the copy while other members cannot traverse to it, regardless of the ledger's group modes.

**Smallest fix:** for team moves require a pre-provisioned, team-traversable destination parent before marking. Explain this prerequisite and verify access as another member rather than widening arbitrary ancestors.

### M6 · The printed import changes can send clients to directories never copied

**Bug — `src/agent_native_research_library/maintenance.py:619–627,688–690`; `README.md:113–120`**

With `OLD/inbox` configured and populated, the command recommended `NEW/inbox` but left the files only at `OLD/inbox`. Conversely, an approved ancestor of `OLD` can cover old staging but not new staging, and generates no instruction. In that case managed enrollment fails `staging_not_approved` (`acquisition/policy.py:64–67`).

**Smallest fix:** rewrite only roots actually moved; list other import trees as requiring separate transfer or continued use at their current path. Check whether the proposed configuration still approves `NEW/acquisition-v2/staging` and suggest that exact directory if needed.

### M7 · Changing the state path as documented can strand the restart marker

**Bug — `scripts/ragflow_backup.py:381–393,440–452`; `docs/fern01-reliability.md:40–43`**

“No `stopped` file” is not sufficient. The job reads settings and locks directory A before disk, size and service checks. An operator can see no marker and switch to B during those checks. The job then marks A and stops services. After a kill or reboot, recovery rereads settings, checks B and exits successfully. I reproduced exit **0** with the A marker still present using fake settings and no service calls. The two paths also have different locks.

**Smallest fix on this host:** document an offline state-path change: pause the weekly timer, wait for backup and recovery jobs to exit, check both directories for outstanding markers, then switch and re-enable. For live changes, use a stable lock and durable pointer to the in-progress state location independent of the mutable setting.

### M8 · Boot recovery depends on settings needed only to make a backup

**Bug — `scripts/ragflow_backup.py:118–131,247–250,450–452`; `ops/system/anrl-ragflow-recover.service:1–13`**

Removing the hard-coded condition is necessary for custom paths, but every boot now constructs the full `Site` before checking for a marker. Missing `storage.json` failed even with no marker. With a marker, a quoted absolute secrets path, valid in the snapshot unit's `EnvironmentFile` syntax, failed Python's literal path check before any restart attempt. Recovery needs neither credentials nor the backup destination. A missing secrets **file** alone is not the issue.

**Smallest fix:** under the state lock, return immediately for `--recover` without a marker. With one, load only the operator and Compose project needed to restart; defer backup-only validation. Define one accepted `backups.env` syntax for both consumers or explicitly document plain unquoted `KEY=/absolute/path` assignments.

### M9 · The separate-disk instructions can disable all future weekly stack backups

**Documentation — `docs/fern01-reliability.md:22–27`; `scripts/ragflow_backup.py:182–188`**

The guide tells the operator to change `storage.json.primary` when moving the library and says the stack moves separately. The guard checks the library against that UUID, but the weekly job checks `LIB_DATA_DIR` against the **same** UUID. Moving only the library to another disk can pass the worker guard and doctor while every weekly run fails `Wrong filesystem`.

**Smallest fix:** document the shared-UUID constraint and require a coordinated cutover or an explicit independent stack UUID. Include the system backup timer and any running backup/recovery job in the quiescence checklist, not just user snapshot timers.

### M10 · The move runbook does not secure a matching acquisition recovery point

**Documentation — `docs/fern01-reliability.md:22–25`; `README.md:118–120`**

Step 1 takes a full snapshot before stopping writers. Even a full library snapshot omits `acquisition-v2` (`maintenance.py:369–375,540–546`); the weekly ledger copy is independent and has no staging tree. The README's suggestion that the old home can be deleted also omits the CLI's warning to keep the source registry and `MOVED_TO`. Removing both lets a stale direct client initialize an empty library.

**Smallest fix:** require a quiesced, matching ledger and staging backup alongside the full snapshot, and retain the old registry and tombstone. Verify representative member receipts and pending originals before pruning any source data.

### M11 · Restarting another member's host cannot clear every private staged file

**Documentation — `src/agent_native_research_library/acquisition/maintenance.py:127–140`**

New downloads are explicitly chmodded 0400 even on a team home (`acquisition/transfer.py:481`). If a member cancels after verification but before handoff, `host.cancel` reconciles grants, not staged files. The daemon excludes cancelled accounts and paused runs (`acquisition/supervisor.py:236–240`). The mover correctly refuses the unreadable file, but the prescribed “run their anrl-host and the worker until it is archived” cannot resolve it. One such file blocks the entire move.

**Smallest fix:** keep the refusal. Tell the member to reconcile the specific file against its task and receipts offline, or grant the mover temporary read access to that file under site policy. Do not advise resuming a cancelled task or discarding unarchived bytes.

## Low

### L1 · An idle member's host is not necessarily detected

**Bug — `src/agent_native_research_library/acquisition/maintenance.py:20–26,107–115`; `README.md:116–118`**

The owner set is the mover plus UIDs already in `accounts`. `supervisor.daemon` can hold an owner-pump lock before first enrollment. Holding such a lock for another UID did not block the move; adding an account for that UID correctly produced `host_running`. Current clients still face the ledger check, so this is not itself a demonstrated lost write.

**Smallest fix:** narrow the refusal claim and explicitly require stopping even never-enrolled members' hosts, or have every daemon hold a shared store-wide lifetime lock and the mover request it exclusively, nonblocking.

### L2 · The guarded client does not inherit the new credentials path

**Documentation — `docs/fern01-reliability.md:25,40–43`**

The weekly job passes the override to its own doctor, but the installed `anrl doctor` and MCP launcher start with `env -i` and do not forward it (`integrations/site_launcher.py:86–101`). Service drop-ins and a shell export do not change that. Removing the default login file can break clients even when backup health passes.

**Smallest fix:** document the per-login default credentials still needed by guarded clients and distinguish the operator's direct release doctor from the launcher check.

## Scope and verification

- **Behavior change:** installed format-4 stores previously caused `private_state`; they now enter the relocation path, with staged finals included and `.part` files/locks omitted. The weekly job now reads both optional paths from `backups.env`; backup and boot recovery no longer rely on a fixed systemd state directory. The unchanged defaults remain available.
- **Checks:** isolated temporary libraries, SQLite, an ACL fixture, controlled concurrency and injected failures; synthetic backup settings with subprocess execution blocked. No live backup, service, container, reboot or production-path tests. No physical power-loss or second-login test. No worktree edits.
- **OCR coverage:** `total_files: 6`, `reviewed_files: 6`, `skipped_files: 0`, `coverage_rate: 100%` of the reviewable set. All modified: `scripts/ragflow_backup.py`, `src/agent_native_research_library/acquisition/ledger.py`, `src/agent_native_research_library/acquisition/maintenance.py`, `src/agent_native_research_library/cli.py`, `src/agent_native_research_library/maintenance.py`, `src/agent_native_research_library/registry.py`.
- Preview listed 12 changed files. The requested operator audit additionally checked both changed Markdown files and both changed system units, outside OCR's extension filter. The two default-excluded test files are not counted as reviewed; the probes above were independent.
