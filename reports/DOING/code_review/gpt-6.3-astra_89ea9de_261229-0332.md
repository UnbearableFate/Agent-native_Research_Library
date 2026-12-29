# Review 9 — final review of the corrections

**Request changes. Do not ship either registry upgrade, the acquisition/withdrawal changes, or the affected quotation and PDF verification paths as reviewed.** I reproduced an upgrade that reported success for the wrong physical copy, permission changes to an unrelated registry on failure, a lost staged file, use of a withdrawn submission, and a checkpoint verifying the opposite sign of a result. The six decisions stand; none of the fixes below requires an old interface or a compatibility switch.

**Mode:** Open Code Review delegation, workspace, isolated `65fc82d` versus the working tree. **Findings:** 10 high, 6 medium, 1 low (documentation). Numbers below are local to this report. Some findings in adjoining code predate the corrections; they are identified separately from what the patch fixes.

| Scope | total_files | reviewed_files | skipped_files | coverage_rate |
|---|---:|---:|---:|---:|
| OCR-selected, Python rule group 1 | 13 | 13 | 0 | 100% |
| Explicitly requested additional context (7 documents/instructions, 12 test files) | 19 | 19 | 0 | 100% |
| Workspace change | 32 | 32 | 0 | 100% |

**Checklist — all `modified`, reviewed:** `scripts/m3_transfer.py`, `scripts/upgrade_unix.py`; under `src/agent_native_research_library/`: `library.py`, `maintenance.py`, `registry.py`, `storage.py`; under its `acquisition/`: `backfill.py`, `ledger.py`, `provider.py`, `sources.py`, `supervisor.py`, `transfer.py`, `withdrawals.py`. No untracked files. The plain Git diff of the selected files matched their supplied patches; the entire workspace diff still matched the 3,248-line patch after testing. I read that patch in full, then the 929-line post-review-6 patch, checked the current implementations and followed affected callers, contracts and earlier event formats. The earlier patch and adjoining code are not additional workspace-file counts.

**Execution:** 618 project tests passed in the supplied environment (308.60 s): the complete `test_maintenance`, `test_unix_collaboration`, `test_registry`, `test_acquisition_sources`, `test_acquisition_backfill`, `test_acquisition_transfer`, `test_m3_audit`, `test_embedding_drift` and `test_novelty_review` unit modules. Also completed **47 temporary characterization cases** (46 together and one real ledger-target case), including assertions of *undesired* behavior and diagnostic comparisons. These are not 47 passes of a corrected implementation. Used workspace sources, isolated test home/config and temporary roots, no bytecode or pytest cache, real SQLite, POSIX modes/ACLs, mocked HTTP, local PDF extraction, test indexes and controlled interleavings. No live deployment, external queries, second login or actual power cut. I did not rerun the full suite. The two journal modes need not give the same error on a directory move; I checked the resulting files in both.

## Disposition of report 8

| Prior finding | Result and evidence run |
|---|---|
| H1 — wrong backup source | **Original trace fixed; target pinning incomplete.** Ran `test_an_upgrade_changes_only_what_it_has_copied` for writes, another library and an old copy under WAL and DELETE. The checked connection supplies the copy, and intervening writes stop the change. `test_aba` still migrated the wrong physical copy at open (H1 below). |
| H2 — colliding Unix backups | **Fixed for the collision.** Ran `test_two_upgrades_cannot_share_one_copy`, `test_existing_store_upgrade`, same-second ordinary backups and failed-copy tests. The winner's ID and old schema survive; the loser does not migrate. New durability and validation gaps: H3, M1. |
| H3 — modes on refusal | **Partial.** Ran ambiguous shared layouts inside/outside the home, missing ACLs, wrong ID, pending migrations, valid team/private use and ACL-less team subfolders. The original early refusals preserve modes. `test_wrong_mode` and `test_migration_error` show late failures do not (H2). |
| H4 — observation order | **Fixed for the reported races.** All eight provider-turn cases, clearance during the response, repeated notice, wrong record and resumable checker passed. The source lock covers the registry update; expiry is bounded by the pre-request count. A separate overlapping-exclusion defect remains (H6). |
| H5 — borrowed clearance | **Fixed for the positive answer.** Ran all four held/unheld and cleared-name variants of `test_a_clearance_excuses_no_other_paper`. A conflicting local owner cannot excuse the requested paper. Clean answers still expire entries under every returned name; see M4 for the dry-run consequence. |
| H6 — clean comparison lost | **Original trace fixed; recovery partial.** Ran clear → clean comparison → renewed withdrawal, both single-candidate cases, and interrupted search. No PDF on renewed withdrawal. `test_two_passed` and `test_second_revived` show the second skipped candidate can be lost (M2). |
| H7 — truncated notice | **Fixed.** Ran the long common-prefix A/B/A/B → clean → A check. Distinct endings survive in operator history and exact repeats remain suppressed. |
| H8 — one paper as evidence of another | **Partial.** Operator check, different arXiv version, both repair paths, redirects and a genuinely different work passed. Two locally linked identifiers of one paper still create three strikes (`test_alias_strikes`, H7). |
| M1 — two waits | **Fixed for the reported sequence.** Ran seven outages then a refusal with the real starting delay, the next actual claim on either side of the deadline, quota/header cases and intervening 429/503 cases. |
| M2 — historical skipped lookup | **Fixed for the recorded forms.** Ran all three historical search endings, including `openalex_challenged` plus an empty search, and a completed control; checked the earlier writer's keys against the fixtures. |
| M3 — stale edition field | **Fixed.** Ran the historical dispatch matrix, including lookup → publisher → lookup and later exploration. The last transfer dispatch, not stale metadata, decides. |
| M4 — first-sync boundary | **Partial.** New enrollment, both 451 paths and dropped → reinstated historical work passed. An old paused run resumed between scheduling phases can still repeat a new 451 (`test_resumed_451`, M3). |
| M5 — repeated history scan | **Fixed in the measured cases.** Ran the two-run latest-event tests and `test_search_cost` on 1,500 unavailable DOI works. See timings below. |
| M6 — stranded restored work | **Partial.** Both guard-clear timings and the supplied progress-during-handoff case passed. A second pump, not just progress, can lose the verified bytes (`test_unlink_race`, H5). |
| M7 — repair order | **Fixed within one paper.** Ran both modes of `test_a_source_that_changes_its_answer_during_a_pass` and the full repair module. A different row in the same pass does not see the simulated expiry (M4). |
| M8 — archive order | **Fixed for new attachments.** Ran both delayed-writer variants, same-second ordering, index, annotation, evidence and audit checks. `registry.py:925–955` now samples time under the writer lock and advances row order. No claim of reconstructing historical order; accepted limitation. |
| M9 — creation mask | **Fixed for the reported layouts.** Ran private external creation under `000`, `022`, `077`, restored `0644`, valid team and concurrent first-open controls. The private registry was `0600` before migration. |
| L1 — wrong upgrade advice | **Fixed.** Ran the Unix restore instructions, ordinary upgrade/restore and `test_destination` at schemas 16 and 17. The transfer error names the right procedure in each case. |

## High — workspace and adjoining paths

### H1 · Bug — the pre-open stat is not the identity of the opened database

`src/agent_native_research_library/registry.py:287–300,348–350`

**Sequence and evidence:** `test_aba` made schema-17 A and its same-ID clone B, then added an observation only to A. The actual registry parent was a private directory. A switchable ancestor pointed to A for `self.path.stat()`, B for the SQLite open, and back to A immediately after the open. Neither database had a competing writer. In **both WAL and DELETE**, the command returned `to=18`; the configured A still had schema 17 and the latest observation, while B had schema 18 and no latest observation. The copy and migration now agree with *each other*, but both concern B. The final `samestat` compares two observations of A. This needs a switch and switch-back, not merely a single move during the copy.

**Impact:** A storage cutover followed by a rollback can upgrade the wrong clone and falsely report that the active installation was upgraded. An ID check alone cannot distinguish the copies.

**Fix/test:** Resolve and pin the physical target before opening; open SQLite against that stable target, not a second resolution of the switching path. Verify the main database actually opened against the pinned identity and the configured name before making changes and before commit. Keep the single-connection backup. Add the A → B → A barrier around the open in both modes: either refuse without changing either database or migrate only A with A's latest observation in the backup. Never report success while only B changed.

### H2 · Bug — an upgrade changes permissions before it knows it can commit, sometimes on a different file

`src/agent_native_research_library/registry.py:311–314,345–353`; `src/agent_native_research_library/storage.py:72–91`

**Sequence and evidence:** `test_wrong_mode` used two real team directories, both `02770` with default ACLs, no link. Just after copying the checked database, rename its directory aside and put the second directory in its place. The second registry has a different ID and mode `0600`. WAL raised `registry_moved`; DELETE failed with SQLite's read-only error. **Both made the second file `0660`**; it remained at 17. `test_migration_error` also left the original `0600` file at `0660` when migration 18 failed on an already-present table. The SQL rollback cannot undo `data_file(self.path, …)`.

**Impact:** A failed operation grants group access to a database the operator did not select, or changes the old installation despite the failure guarantee. The new preflight tests stop before this line.

**Fix/test:** Validate mode, group and binding without changing them. Apply any required normalization only to the verified inode, not a fresh pathname lookup, after all fallible migration checks. Preserve the original mode on rollback/commit failure; if normalization is a post-commit step, handle and report that state explicitly. Test both the directory swap and a late migration failure, asserting both files' modes as well as schemas. Keep the successful team upgrade control.

### H3 · Bug — a reported backup flush failure still permits the schema change

`src/agent_native_research_library/maintenance.py:270–281,449–457`; `src/agent_native_research_library/storage.py:42–53`; `scripts/upgrade_unix.py:43–44`

**Sequence and evidence:** In `test_fsync` I injected `OSError(EIO)` at each of the three Python `fsync` calls separately: manifest, partial directory, parent after rename. **All three upgrades reported success and reached 18.** `_fsync_path` silently discards both open and sync errors. The supplied `test_the_copy_is_on_the_disk_before_the_registry_changes` checks call order only. Also, if `_building` just created the backup root, syncing the root does not by itself persist its entry in its own parent.

**Impact:** Both upgrades can proceed after the filesystem has explicitly failed to confirm the rollback point. The experiment establishes ignored errors, not that a power loss occurred.

**Fix/test:** Use a checked flush for the mandatory upgrade snapshot, propagating failures before migration. Ensure the copied database is durable, then sync the manifest, staging directory and publishing directory, and persist newly created parent entries or require an existing durable root. Keep an already published copy on a late error. Inject EIO/ENOSPC on each boundary in both upgrades; assert the original schema and Unix ledger format remain unchanged. This does not require flushing every file of a routine full backup.

### H4 · Bug — ordinary open initializes a populated, unrelated SQLite database

`src/agent_native_research_library/registry.py:181–188,301–314`; `src/agent_native_research_library/library.py:80–83`

**Sequence and evidence:** In `test_ledger_target` I installed the actual acquisition ledger, opened one run and pointed `library.registry_path` at that ledger by mistake. Ordinary `Library(cfg)` succeeded, added schema **18** and assigned a second library ID inside the ledger; its original run was still there. `test_existing_sqlite` reproduced this with a standalone 8 KiB database containing an unrelated table. A genuinely blank database initialized as expected. The existing initialization test is whether the migrations table has rows, *after* creating it. This blind spot predates the last edit.

**Impact:** A configuration mistake silently writes the entire registry schema into another store and can split future work across two library identities. File-mode validation is not database validation.

**Fix/test:** Under the initial writer lock, distinguish a genuinely empty SQLite schema from a nonempty database without a valid migration history **before** creating `schema_migrations` or changing modes. Refuse the latter. Test against a real populated ledger and a database with unrelated tables; compare schema, ID, journal mode and permissions before/after. Preserve concurrent first initialization of an empty file.

### H5 · Bug — clearing a withdrawal can let another pump reverify the file that handoff is about to delete

`src/agent_native_research_library/acquisition/transfer.py:367–369,451–472,767–789,979–1006`

**Sequence and evidence:** `test_unlink_race` staged a verified PDF with no receipt, listed it, and paused handoff immediately before `path.unlink`, after its ledger commit. The operator cleared the notice and progress restored the row. A second `pump` acquired the edition lock, verified the still-present staged file, committed `verified`, and got `busy` on the first pump's handoff lock. The original handoff then unlinked the file. Two more pumps with waits elapsed both produced **`verified / pending / path_not_allowed`, no staged file**. The supplied test interposes only progress; it does not run the competing consumer. The owner pump command and the embedded pump both reach this code.

**Impact:** The task advertises a ready original it cannot read or submit. A verified row is not sent back through `acquire`, so retrying handoff cannot repair it.

**Fix/test:** Serialize the discard decision through unlink against reacquisition using the same edition lock, always edition before handoff. Factor the already-locked reconciliation path so it does not reacquire its own lock. Alternatively, atomically detach the old stage under a private name before a restored row can refer to it, with rollback handling. Add the second pump at the unlink barrier and require eventual readable bytes and one accepted receipt.

### H6 · Bug — a paper-level notice can erase a simultaneous submission-only withdrawal

`src/agent_native_research_library/acquisition/transfer.py:344–352`; `src/agent_native_research_library/acquisition/service.py:38–72`; `src/agent_native_research_library/acquisition/sources.py:716–720`

**Sequence and evidence:** `test_competing_exclusions` registered one paper under a DOI and an OpenReview submission. During the submission metadata request another lookup listed the DOI. OpenReview returned a withdrawn submission. `withdraw()` called `settle()`, found the key already excluded and never recorded `SUBMISSION_WITHDRAWN`. Clearing **only the DOI** restored the submission to `pending`. After a separately imported copy became available, the next pump returned `reused / not_needed`; `transfer.read` returned a receipt, with **no further source answer**. In the reverse-order control the submission stayed unavailable and excluded. This is an adjoining pre-existing interaction, not a request to ban the paper's other editions.

**Impact:** The submission known to be withdrawn can be read and counted again without the source ever taking that decision back.

**Fix/test:** Always persist a submission-only exclusion, even if settlement just excluded the key under a paper notice. If already excluded, replace the temporary reason with the durable submission reason without another membership/epoch change. Preserve ordinary paper-level propagation to other works only while that listing stands. Test both observation orders, clear only the DOI, add the holding and assert the submission stays out while legitimate other editions return.

### H7 · Bug — two known aliases of one paper still count as service to another paper

`src/agent_native_research_library/acquisition/sources.py:215,247–259,838–849`; `src/agent_native_research_library/acquisition/provider.py:229–254`

**Sequence and evidence:** `test_alias_strikes` registered a single paper with DOI D and OpenAlex ID X. Before each of three 403 responses for D, another task obtained a valid OpenAlex record for X giving **both X and D**. The waits were allowed to expire. The DOI accumulated three `refused` events, became `unavailable/forbidden`, and triggered an arXiv title search without its retraction check. No other paper was served. `identity_key` strips a version but does not collapse locally resolved aliases.

**Impact:** The exception for a source that demonstrably serves other papers can be manufactured by repeated lookups of the same paper, bypassing the intended wait for OpenAlex.

**Fix/test:** Compare canonical paper identities, resolving known aliases for the served and refused keys consistently (including any aliases learned since the success). Do not infer a distinct paper from an unattributed request. Keep the bounded evidence set. Alternate D/X as above and require `source_refused` with no fallback; keep the genuine different-paper three-strike control.

## Medium — workspace

### M1 · Bug — a zero-length pre-upgrade copy passes the integrity gate

`src/agent_native_research_library/maintenance.py:121–129,449–457`

**Evidence and impact:** `test_empty` truncated the newly closed copy to zero before `_damage`, the same fault boundary as the supplied torn-page test. SQLite regards an empty database as structurally sound. The upgrade reached 18 with a **zero-byte** saved registry and no library ID. A structurally valid copy with a changed ID also passed. These are injected copy faults, not evidence that normal SQLite backup returns empty files. The operator has no usable rollback registry in the first case.

**Fix/test:** In addition to structural integrity, open the result read-only and require the checked library ID and exact pre-upgrade migration set, treating absent tables as `copy_failed`. Add zero-byte and valid-but-wrong-ID variants alongside the existing torn last page; no migration or final publication on failure.

### M2 · Bug — only the first of several skipped preprints can wake a search

`src/agent_native_research_library/acquisition/sources.py:858–892`; `src/agent_native_research_library/acquisition/transfer.py:69–78,580–583`; `src/agent_native_research_library/acquisition/supervisor.py:128–133`

**Evidence and impact:** `test_two_passed` returned two title-and-author hits A and B, both listed. `passed = passed or base` kept only A. Clearing B alone left the request unsearched by the scheduler through three sync/pump passes; `unsearched()` returned empty. Clearing A reopened it. In `test_second_revived`, explicitly running substitution with A still listed immediately found B and the next pump verified it. A permanently withdrawn duplicate can indefinitely hide the valid copy.

**Fix/test:** Store all distinct skipped bases for a fruitless search and reopen once when **any** is no longer listed. Check only the latest search generation and avoid logging a reopen for every candidate. Test clearing the second only, leaving both listed, and a successful search followed by several idle syncs.

### M3 · Bug — an old paused run can replay a new terminal 451

`src/agent_native_research_library/acquisition/supervisor.py:115–128,191–215,264–276`; `src/agent_native_research_library/acquisition/ledger.py:207–211`; `src/agent_native_research_library/acquisition/sources.py:251–253`

**Evidence and impact:** `test_resumed_451` modeled a pre-release enrollment without the marker, paused it, ran `sync`, then resumed it before `pending`. The scheduler selected the run. A new 451 was logged with `final=true`. On the next sync, `review_refusals` mistook its dispatch for historical evidence and logged `requeued(cause=refusal)`. **Two requests and two final events** versus one for a newly enrolled control. No replay is appropriate for this legal refusal.

**Fix/test:** Classify historical outcomes before a run can dispatch under this release, including paused runs, without scheduling them while paused. At minimum exclude outcomes already identified as terminal by the current code for that work and dispatch. Apply the boundary to searches too. Add the pause → sync → resume → pending interleave and check one request across subsequent cycles, retaining one retry for a genuinely old eligible denial.

### M4 · Bug — repair preview and apply disagree across two rows of the same pass

`src/agent_native_research_library/acquisition/backfill.py:50–54,140–148,293–314,395–401`; `src/agent_native_research_library/registry.py:443–470`

**Evidence and impact:** `test_backfill_dry` used distinct local papers A (DOI D) and B (OpenAlex X). X's notice was cleared. The DOI batch gave a clean record containing D and X; the ID batch listed X as retracted. Both offered a missing year. With identical answers and no other writer, preview reported **changed 2, excluded 0, errors 0**; apply reported **changed 1, excluded 1, errors 1** and left B's year empty. Apply expires X globally when answering D; the dry run stores the simulated expiry only on A. `test_unowned_clean_after_operator_clear` independently confirmed that a clean mixed record can end B's clearance. The supplied conflicting-name test explicitly expects that expiry, so this finding is about consistency, not a change of that policy.

**Fix/test:** Share the simulated ended-count map among all repairs for one invocation, across batches, updating only entries covered by each `before`. Use the same name-selection rule for real and simulated expiry. Repeat the two-row sequence in both modes and require identical proposals, exclusions and errors, with no persistent change on preview.

## Low — incorrect statement

### L1 · Documentation — the active notice need not be the source's last wording

`docs/acquisition.md:66`; `src/agent_native_research_library/registry.py:429–441`

`test_a_repeated_notice_leaves_another_listing` clears A, lists B and then receives A again. The list correctly retains B, not the latest words A. The guide says it *always* gives the words the source used last. Say “the latest notice that was not suppressed by a clearance; repeating a cleared notice leaves another active listing in place.” Keep that test as the example; do not delete B to match the prose.

## Separate findings in the post-review-6 area

These are observations on the current files at the requested older edit sites, not a claim that all were introduced by that patch.

### High

#### H8 · Bug — the strict audit verifies a changed exponent or missing mathematical minus

`src/agent_native_research_library/quotes.py:59–63,134–163,273–292`; `src/agent_native_research_library/audit.py:803–837`

**Evidence and impact:** `test_minus` indexed one page and audited a pinned quotation at a checkpoint. For a source reading `The learning rate was 1e-` followed on the next line by `4 in every replicate`, **both `1e-4` and `1e4` verified with zero strict problems**. The latter differs by eight orders of magnitude. `10-` followed by `4` also verified as `104`. `_joined` concatenates across the line hyphen and retains only the preceding token's sign. Separately, `x = −y` quoted as `x = y`, and `−(0.15)` quoted as `(0.15)`, also verified: the dash token only recognizes a following number. Ordinary signed decimal, interval and explicit exponent controls correctly failed on sign loss.

**Fix/test:** Never join through a numeric sign or exponent operator as if it were word hyphenation; restrict the joined alternative to lexical splits, retaining the unjoined stream. Preserve an explicit mathematical minus before variables and parenthesized terms as a significant operator. Test correct and incorrect versions of each pair through `audit_text(checkpoint=True)`, including the existing lexical line-wrap controls. Require `quote_not_found` on the changed formulas.

#### H9 · Bug — a truncated incremental PDF can use an embedded PDF's end marker

`src/agent_native_research_library/acquisition/transfer.py:172–197`

**Evidence and impact:** `test_revision_embedded` appended an incremental object with an `/EmbeddedFile` stream containing a complete second PDF. The complete outer update passed. Truncating after the object's `endstream/endobj` but before the outer cross-reference correctly failed. Truncating **earlier**, exactly after the inner PDF and before `endstream`, returned a verified digest. The inner `startxref … %%EOF` was the last match; the 2 KiB tail contained no evidence of the outer object, and the PDF engine could open the original revision. A partial download can thus be archived as a complete edition. Conversely `test_endobj` found that a trailing `% endobj in the comment` alone caused `incomplete` on an otherwise complete readable file; the raw object-end scan precedes comment handling.

**Fix/test:** Check that the candidate final `startxref` resolves at the stated file offset to the outer cross-reference table or an actual cross-reference stream, not just a nearby marker string. Distinguish trailing comments from an unfinished update; do not simply remove the object-end check. Exercise a complete outer update, cuts immediately before and after closing the embedded stream, a real xref stream, and a harmless trailing comment. The cut cases should remain `incomplete`, never eligible for handoff.

#### H10 · Bug — reordered given names can authorize the wrong substitute

`src/agent_native_research_library/acquisition/sources.py:793–807,895–906`; `src/agent_native_research_library/acquisition/transfer.py:265–269,587–618`

**Evidence and impact:** `test_compare` supplied a published author with synthetic tokens `Alpha Beta Gamma` and a candidate with `Beta Alpha Gamma`, the same last name, a wholly different title and no other author. The candidate was added and its unrelated PDF **verified**. The legitimate family-name-first rotation `Gamma Alpha Beta` also matched. `test_author` reproduced the swapped-given-name case with another fixture. Removing *every* shared word leaves two empty lists, so the order check never runs. Title verification checks the substitute against its own record, not against the requested work. The erroneous association affects grouping, breadth and withdrawal propagation.

**Fix/test:** Match a plausible family-name anchor, remove just that occurrence from each name and compare the remaining ordered words/initials, allowing the supported family-name rotation and omissions, not arbitrary permutations. Test swapped full given names with a shared final surname and unrelated titles, plus correct rotation and initials. The bad candidate must not be grouped or inherit a later withdrawal of the request.

### Medium

#### M5 · Bug — short capitalized surnames are split into initials

`src/agent_native_research_library/acquisition/sources.py:782–805`

**Evidence and impact:** `test_compare` used the same changed-title location and abbreviated given name in both cases. With a three-letter family name in title case, the substitute verified; spelling only that family name in capitals yielded no substitute. `test_author` reproduced it in family-first and family-last positions. In mixed-case names `_names` splits any uppercase word shorter than four characters; the only full surname is then absent. The existing two-full-word case can pass via the other shared word, so it does not catch this.

**Fix/test:** Preserve a possible whole surname when comparing short uppercase tokens and expand joined initials only in the given-name comparison. Test the synthetic abbreviated given name `A. Xyz` against `Alpha XYZ` and `Alpha Xyz`, both orders, with different titles; keep negative controls for incompatible initials and different surnames.

#### M6 · Bug — a short quoted term hides a whole uncited-form block quotation

`src/agent_native_research_library/audit.py:539–560,844–858`

**Evidence and impact:** `test_block` used an invented long Markdown block assertion, a blank line, then a pinned citation to a page saying something different. Without inner quotes the audit reported `quotes_not_checked=1`. Putting double quotes around the single word `gate` in the middle produced **zero checked quotations and zero unchecked warnings**. The presence of any marked span suppresses the block fallback even when only that short span is tested and fails the minimum length. The existing warning is non-strict; this finding is loss of that warning, not a demand to change its severity.

**Fix/test:** Keep the whole block as an unchecked candidate when inner spans cover only terms or part of its prose. Suppress duplicates only for substantially covered blocks. Test the same block with and without the short term's quotes and a complete quoted block already checked in the supported form.

## Material changes and checks in order

- **Upgrade invocation:** `scripts/upgrade_unix.py:43–44,85–92` now takes a backup **directory**, not a new file. Automation expecting a database at the argument itself must consume the timestamped child. `maintenance.py:435–457` creates a private snapshot and manifest; it is registry-only, not a replacement for the offline matched backup. An earlier writer now causes explicit refusal rather than being held behind the entire copy. `scripts/m3_transfer.py:159–166` checks the migration set, not just its maximum.
- **Team storage:** `storage.py:69–119` separates file mode/group checks from registry-directory provisioning. The normal team upgrade, group-writable ambiguous copy refusals, valid private external file and `02770` subfolder without its own default ACL behaved as intended. No claim of a physical multi-login deployment rehearsal.
- **Acquisition:** The provider turn now includes applying the answer; exact full comments, not a 300-character prefix, determine repeats (`sources.py:374–381,405–420`). An old truncated clearance may therefore require one fresh decision. The earlier-release event names are used for classification, not as a second live resolver. No request to change the accepted wait-window, wall-clock or candidate-451 rules.
- **Scheduler:** For 1,500 works the measured `pending` / `unsearched` times in seconds were **0.101 / 0.030** after one search each, **0.105 / 0.064** after reopening all, and **0.118 / 0.031** after completing all again. The returned run/work counts were `0/0`, `1/1500`, `0/0`. These are local single-run observations, not throughput guarantees.
- **Post-review-6 backup rotation:** Checked `maintenance.py:140–219,312–359` and ran damaged/missing, accepted-but-unimported, unnamed, repaired, unlike-kind, moved-library, collision and retention controls. I did not reproduce deletion of a last recoverable original. The current backup must cover the old recoverable set; other historical copies are not all rehashed. This is separate from upgrade durability.
- **Post-review-6 embedding and audit:** Checked `library.py:129–179`, `service.py:598–609` and the bundled server's authentication guard. The doctor now asks the service without sending texts instead of treating every unset key as a failure. Ran all four key combinations, drift and proxy controls. Ran exact bibliography-title exemptions, bad pins, Chinese punctuation, block wrapping and existing formula controls. No independent blocker found in the embedding change, title exemption or punctuation handling.

**Final verdict:** Keep the affected release out of production. In particular, do not run the upgrades on user data, let this build make unattended withdrawal/substitution and handoff decisions, or use its PDF and quotation checks as a release gate until the high findings are fixed and the adverse sequences above are regression-tested. The successful ordinary-path tests are useful controls, not evidence that those sequences are safe.
