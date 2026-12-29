# Review 8 — corrections to the owner-decision change

**Verdict: request changes. Do not release the registry upgrades or the acquisition/withdrawal changes as supplied.** An upgrade can still succeed with a rollback copy of a different library. The Unix upgrade can overwrite another upgrade's copy. I also reproduced acceptance of a retracted paper using a different paper's clearance, deletion of a reconfirmed withdrawal, and delivery after a renewed withdrawal. These are implementation failures, not requests to reverse the six decisions. I found no independent blocker in the launcher, quotation changes or removal of the transfer veto.

**Mode:** Open Code Review delegation, workspace, isolated `945945d` versus its uncommitted change. **Findings:** 8 high, 9 medium, 1 low (operator instructions). No changes to either implementation tree.

| Scope | total_files | reviewed_files | skipped_files | coverage_rate |
|---|---:|---:|---:|---:|
| OCR-selected | 24 | 24 | 0 | 100% |
| Additional documents, skill and tests explicitly requested | 30 | 30 | 0 | 100% |
| Entire workspace change | 54 | 54 | 0 | 100% |

I reviewed the **36-file, 2,300-line correction patch first**, including the tests and prose, then the whole 4,208-line workspace patch with the three OCR rule groups. I checked the `(path, status)` list against the patch and compared the patch again after testing. The correction patch overlaps the 54 files; it is not additional coverage.

**Evidence.** Using the supplied Python environment, workspace sources, temporary home/configuration and pytest root, bytecode and pytest cache disabled: **291 selected project tests passed**. An earlier, broader selection timed out at 180 seconds without a final result; it is not counted. **43 isolated characterization cases** completed in the final run. They include assertions of observed *bad* outcomes, not 43 passing tests of the intended design. I used mock HTTP, real SQLite databases, actual file modes and ACL fixtures, controlled interleavings and two child-process exits. For historical behavior I loaded the relevant `HEAD` modules separately; the old schema fixture alone does not simulate old acquisition code. No production library, external services, live deployment or other login was used.

## Disposition of review 7

Numbers here follow the actual report, not the regrouped medium entries in the handoff. The new finding numbers below are local to this report.

| Review 7 | Disposition and checks run |
|---|---|
| H1 — two deadlines | **Original header bugs fixed, deadline still partial.** Ran the five header cases through the next turn, quota and outage controls. The seven-day cap and nonzero-quota case work. `test_backoff` found a second wait from the ordinary failure calculation (M1). |
| H2 — evidence of others | **Partial.** The single-work redirect and alternating endpoints, plus three refusals with intervening service, passed. `test_served_bounds` confirmed two rows maximum per endpoint and deletion on refusal. `test_one_paper_operator` and `test_same_work_backfill` still manufactured three strikes from one work (H8). |
| H3 — clearance outlives a clean answer | **Partial.** Ran the dual-name clean/retracted sequence and applied versus dry-run repair, including no field changes. Clean comparison of a preprint is missed (H6); observation order within a repair is lost (M7). The deliberate rule about another source record is not a finding. |
| H4 — changed wording | **Partial.** The sequential A → B listing and task reason test passed. Changes beyond character 300 are indistinguishable (H7); overlapping checks can also put A back over B (H4). |
| H5 — stale check | **Partial.** Both supplied interleavings passed: a different new listing survives a clean check and a suppressed repeat does not delete it. `test_same_unchanged`, `test_stale_positive` and `test_stale_clean_ends_new_clearance` fail the broader ordering guarantee (H4). |
| H6 — upgrade target and copy | **Partial.** The supplied competing-upgrade, move-before-open, lease, write-lock, no-space, restore and rollback cases passed. `test_snapshot` and `test_crash` passed. Switching the path after lock acquisition still breaks the guarantee (H1); the separate Unix copy has no exclusive publication (H2). |
| H7 — team file made private | **Partial.** The linked home, mode `02775`, valid team, external directory and private backup cases passed. Loss of both inheritance signals and a rejected upgrade in an external directory are not covered (H3). |
| M1 — alternating cleared words | **Fixed for distinct stored notices.** Ran the A/B/A/B → clean → A test. All unended entries count; see H7 for loss before storage. |
| M2 — obsolete task reason | **Fixed in the tested sequential lifecycle.** Ran the two-notice reason/epoch, substitute restoration and submission-only tests. A surviving reason replaces the cleared one without another membership change. |
| M3 — wrong arXiv record | **Fixed.** Ran the wrong-record checker and acquisition/backfill suites. The common parser now compares the requested base; the checker records an unknown rather than clearing the listing. |
| M4 — incomplete files | **Fixed.** Ran six metadata refusals, five incomplete files, then the sixth incomplete file. Only the latter became permanently corrupt. |
| M5 — historical search | **Partial.** The supplied search reopening test and actual old 403 → new pump recovered. The old challenge → empty title-search path still loses the preprint (M2). |
| M6 — fresh permanent refusal replay | **Partial.** The supplied arXiv 451 test passes with sync before screening. I ran a real cycle with enrollment between sync and scheduling, and a DOI 451 after sync (M4). |
| M7 — clock step | **Accepted limitation, not reopened.** No evidence of lasting damage from a clock step. M1 uses a forward-only clock and advances past each legitimate wait. |
| M8 — archive order | **Partial.** Ran the placeholder, same-second, reindex, annotation, evidence and audit test. Serial new arrivals work. A delayed writer and already-promoted old rows still select the wrong edition (M8). |
| M9 — transfer veto and fields | **Fixed.** Ran older-into-newer and out-of-order two-version transfers through retrieval. Checked removal of both obsolete report keys. |
| M10 — structured CLI error | **Fixed.** Ran healthy list/clear, schema-17 list/check and `test_cli` with an explicit missing configuration. The latter exited 1 with one JSON error on stderr. |
| L1 — clearing account | **Fixed.** Compared the guide with the two projections and ran the operator/list and cleared-paper tests. |
| L2 — historical finished Prefill | **Fixed in the guide.** Checked the new distinction against `pending`, `access` and `unsearched`; `test_guard_pump` also dispatched already-selected work on a finished run. |
| L3 — migration on open | **Fixed in the guide.** Ran older-registry refusal and the Unix/working-receipt tests. A separate restore instruction still points to the wrong command (L1). |

## High

### H1 · Bug — The backup source is still selected by pathname after the write lock

`src/agent_native_research_library/maintenance.py:433–460`; `src/agent_native_research_library/registry.py:140–150`; `scripts/upgrade_unix.py:43`

- **Evidence:** `test_swap`, in both WAL and DELETE modes, used a private home and an external registry reached through a directory link. After `prepare(db)` had checked library A under `BEGIN IMMEDIATE`, I retargeted the directory to another valid schema-17 library B just before `copy_registry`. Both invocations reported success for A. A was at 18, the configured path was at 17, and the saved registry had **B's ID**. The check and migration use `db`; the backup opens a *second* connection by name. An SQLite writer lock does not pin directory entries.
- **Impact:** A storage switch during maintenance can leave no pre-upgrade copy of the changed library. Restoring the advertised file would install somebody else's registry. The supplied move test only moves the file before the first open.
- **Fix/test:** Pin the target for both connections, verify that the backup reader and writer refer to the same file, and fail closed on a changed binding before publication/commit. Verify the copy's ID and schema as a further check, not as a substitute for file identity (copies can share an ID). Test a parent switch at the copy boundary in both journal modes, including a same-ID stale clone. Do not call SQLite backup on the same connection while it has an active write transaction.

### H2 · Bug — Two Unix upgrades can both succeed with only one rollback file

`scripts/upgrade_unix.py:19–21,31–43`; `src/agent_native_research_library/registry.py:143–150`

- **Evidence:** In `test_two_unix` two schema-16 libraries chose the same absent backup filename. The second invocation completed after the first's existence check but before its copy. The first then opened the second's valid SQLite backup as the destination and replaced its contents. Both registries reached 18; only the first's old ID remained in the copy. `test_unix_copy` also observed a complete readable database of mode `0644` under umask `0022` immediately before the final chmod. Exposure to another user depends on parent traversal permissions.
- **Impact:** A routine filename collision can silently destroy a verified rollback point. A failed copy may also leave the promised final name partially built. The ordinary upgrade's private staging directory does not protect this script.
- **Fix/test:** Build a private `0600` file on the destination filesystem, close and verify it, then publish with an atomic **no-replace** operation before migration. Clean up only the invocation's own temporary file. Race two different libraries against one name; exactly one may succeed, with its own intact copy. Interrupt before publication and check both visibility and permissions.

### H3 · Bug — External registry permissions can still change, even when the upgrade is refused

`src/agent_native_research_library/storage.py:68–81,167–180`; `src/agent_native_research_library/registry.py:184–191,268–282`; `src/agent_native_research_library/maintenance.py:427–444`

- **Evidence:** `test_drift` used a separate registry directory, mode `0770` without a default ACL, with an existing group-writable `0660` registry. Upgrade succeeded and the file became `0600`. This is the shape left by a copy that preserves group access but not setgid or default ACLs. `check_home` sees neither inheritance signal and returns. In the other direction, `test_missing_acl` used a `02770` external parent without a default ACL and a `0600` registry. An upgrade with the **wrong library ID** failed but changed the file to `0660`. The `shared` branch bypasses `check_home` entirely; `_open` chmods before `prepare` checks identity.
- **Impact:** Members lose access, or gain write access to a registry the operator did not authorize changing. Schema rollback cannot roll back chmod.
- **Fix/test:** Separate validation from permission changes. Validate the actual parent, including ACLs for a claimed team directory. Do not infer private ownership of an existing group-writable registry merely from missing inheritance bits. Reject ambiguous layouts without chmod, and defer any authorized normalization until after target checks. Test both directions above, wrong ID, pending schema on ordinary open, and the valid `0660` control. See M9 for the distinct new-file case.

### H4 · Bug — Withdrawal updates still apply out of observation order

`src/agent_native_research_library/acquisition/withdrawals.py:37–48`; `src/agent_native_research_library/registry.py:387–425,467–489`

- **Evidence:** I suspended one checker just after `_history` returned, when the provider lock was free, and let a second complete. In `test_same_unchanged`, B was listed, the first answer was clean, then the second **reconfirmed B**. The equal-reason upsert changed nothing. The first check resumed and deleted B. This does not depend on a same-second collision. In `test_stale_positive`, the older positive A overwrote the later B; clearing A left nothing listed. In `test_stale_clean_ends_new_clearance`, A had been cleared and B was listed. Between the clean observation's clearance read and write, the operator cleared B. The earlier operation marked **both** clearances ended; repeating B immediately relisted it.
- **Impact:** A newer genuine warning can disappear, or an operator decision made after the observation can be undone. Comparing `(reason, observed_at)` only on deletion is insufficient; identical positive answers do not advance it, and the clearance write edits entries it never saw.
- **Fix/test:** Order observations at the provider turn or use an equivalent monotonic observation token; apply the notice, listing and clearance transitions together under a registry write lock. Preserve evidence of a fresh equal observation without counting a new withdrawal. Expire only the clearance entries covered by that observation. Add barriers after response release and before clearance mutation for all three traces. Keep the suppressed-repeat no-op.

### H5 · Bug — A clearance can cross two distinct local papers through inconsistent source identifiers

`src/agent_native_research_library/acquisition/sources.py:492–518`; `src/agent_native_research_library/registry.py:448–473`

- **Evidence:** `test_different_papers` registered paper A with DOI A and paper B, with a different title, with DOI B and OpenAlex ID X. Only DOI B's notice was cleared. A lookup for DOI A returned its matching DOI and title, `is_retracted=true`, but also X. `openalex_names` supplied both keys; `_clearances` took the union of **both local papers' aliases**. B's clearance suppressed A's retraction. A's PDF was verified, yet A's own `get_paper` showed no clearance. A alone did not match the clearance in the control.
- **Impact:** A stale source mapping or conflicting local catalog can silently authorize delivery of a retracted paper. This is not the accepted case of two source records for one paper: the registry resolves the supplied names to different paper IDs.
- **Fix/test:** Before borrowing or expiring clearances across names, resolve the names together and reject conflicting owners as `metadata_conflict` without transferring a clearance. Do the same for repair. Test both positive and clean responses, and retain the successful one-paper/two-name case.

### H6 · Bug — A validated clean preprint comparison does not end a clearance

`src/agent_native_research_library/acquisition/sources.py:815–853,445–449`

- **Evidence:** In `test_preprint` an arXiv notice A had been cleared. A DOI's preprint search obtained a valid clean history for that exact arXiv base and selected it. `_is_preprint` kept only `.facts`; the clearance remained open. On the next pump the history again gave A, with a zero-size latest version. `_arxiv` suppressed A and delivered the earlier PDF; the substitute became **verified** with no listing.
- **Impact:** The source's intervening clean answer is lost. A genuinely renewed withdrawal can be ignored even with one unambiguous identifier and no concurrent writers.
- **Fix/test:** Process validated history observations on comparison as well as direct acquisition. A negative answer must expire the appropriate clearance; an effective withdrawal must disqualify that candidate, not withdraw the unrelated DOI. Test A → clear → clean comparison → A at delivery and assert no PDF request. Do not replay an old cached comparison as a fresh observation.

### H7 · Bug — Different arXiv notices with the same 300-character prefix share one clearance

`src/agent_native_research_library/acquisition/sources.py:346–350`; `src/agent_native_research_library/registry.py:387–401,461–473`

- **Evidence:** `test_long` used two valid histories with the latest version withdrawn, a common 322-character comment prefix and different final reasons. After clearing A, checking B returned `marked=0` and left the list empty. The first saved notice did not even contain reason A. The display truncation predates this change; using that truncated string as a durable suppression key is new.
- **Impact:** A changed warning can remain invisible indefinitely. The operator may never see the distinguishing words.
- **Fix/test:** Compare the full normalized notice, or an exact stable identity of it, separately from any bounded task preview. Make the full wording available for operator review. Test differences after character 300 both before clearance and after it, plus an exact repeat.

### H8 · Bug — Operator requests about the same paper count as service to another work

`src/agent_native_research_library/acquisition/provider.py:209–240,255`; `src/agent_native_research_library/acquisition/withdrawals.py:80–90`; `src/agent_native_research_library/acquisition/backfill.py:199–209`; `src/agent_native_research_library/acquisition/sources.py:233–238,792–802`

- **Evidence:** `test_one_paper_operator` alternated a successful withdrawal check and a refused task metadata lookup three times, allowing the pauses to elapse. All six calls had **one identical URL**. The task ended `forbidden`. In `test_same_work_backfill` a single-DOI dry-run lookup before each refusal of that same DOI caused three strikes and an arXiv title query without the OpenAlex retraction answer. These callers omit `about`; the empty suffix compares unequal to every real work key.
- **Impact:** An operator check or even a dry run can manufacture the exception to the shared-source safety rule. This is not a row-growth problem: the two-row bound works.
- **Fix/test:** Unknown identity is not evidence of a different work. Keep the ordinary recovery signal separate from strike evidence. Supply comparable canonical identities for known lookups, or omit them from strike evidence when attribution is unavailable. For batches count only demonstrably served distinct works. Repeat both traces and a true different-work control.

## Medium

### M1 · Bug — Ordinary failure backoff can still override the five-minute refusal

`src/agent_native_research_library/acquisition/provider.py:147–158,173–184,283–308`

`test_backoff` used the real three-second starting delay, zero jitter, seven 503s with each wait fully elapsed, then the first 403. The refusal and work said **300 seconds**; ordinary pacing said **768 seconds**. At second 301 no request went out; the work became `cooldown`. `_heed` raises before `failed=True` is changed and `finally` doubles the prior delay. The new header test starts with no accumulated delay, and `pause_over` clears delay as well as time. Do not feed a handled refusal into ordinary failure backoff as a second failure. Preserve genuine prior pacing constraints and normal outage behavior. Test the next actual claim after accumulated errors, without resetting delay.

### M2 · Bug — A historical challenge followed by an empty title search still blocks recovery

`src/agent_native_research_library/acquisition/supervisor.py:130–138`; `src/agent_native_research_library/acquisition/transfer.py:61–66,1016–1022`

`test_legacy[challenge]` ran the `HEAD` provider, resolver and pump. A challenged DOI lookup recorded `openalex_challenged`; the old fallback title search found nothing and logged `substitute_search(found=null, stopped=null)`. The new release retried the DOI. OpenAlex now gave only a valid preprint location. Two pumps sent **one** request and left only the unavailable DOI. The old `forbidden` control recovered and verified the preprint. The migration only considers `stopped`, not the evidence that a route was skipped. Reopen a failed search whose OpenAlex leg was skipped because of that historical challenge, once, without replaying successful searches or reviving the old runtime branch. Test the actual old event sequence, a successful old substitute and a second sync.

### M3 · Bug — An edition selected on an earlier attempt hides the last OpenAlex refusal

`src/agent_native_research_library/acquisition/supervisor.py:173–181`; `src/agent_native_research_library/acquisition/transfer.py:290–302`

`test_legacy_then_published` ran the old code: OpenAlex supplied a published location, the publisher failed transiently, then OpenAlex refused the next transfer. The persisted edition was still set. After recovery the new host retried only the search, never requested the now-available published PDF, and kept `forbidden`. Requeuing the primary in the control verified it. The recorded transfer dispatches were OpenAlex → publisher → OpenAlex; the later exploration dispatch was separate. Use the provider of the last applicable transfer attempt, not presence of an edition, to distinguish the primary refusal from a publisher denial. Test both histories with the same edition field.

### M4 · Bug — A run-level first-sync marker is not a reliable boundary for individual outcomes

`src/agent_native_research_library/acquisition/supervisor.py:127–145,175–188,236–248`; `src/agent_native_research_library/acquisition/ledger.py:191–210`; `src/agent_native_research_library/acquisition/sources.py:792–802`

`test_fresh_451` enrolled and screened a new task between the cycle's separate `sync` and `pending` calls, as a concurrent binding can. The first cycle sent a 451 request before the marker existed; the next sync treated it as historical. **Two** requests were sent. Conversely `test_dropped` left an old forbidden work dropped at first sync, then took it back. It stayed unavailable with nothing pending: the run had consumed the opportunity while the key was excluded. Also, `test_451_delay` got two identical DOI lookups across passes even with sync first: the substitute route independently repeats a terminal 451 (a pre-existing route interaction).

Record the cutover when creating a new enrolled run, and preserve one-time recovery eligibility for each affected historical work until it can be used. Do not schedule dropped work. Keep the terminal response of an actual lookup distinct from an unknown historical refusal so substitution does not repeat the same legally denied lookup. Test enrollment between cycle phases, drop → sync → reinstate, and both DOI and arXiv 451s with real spacing.

### M5 · Performance — The fast path was measured on histories without reopening events

`src/agent_native_research_library/acquisition/transfer.py:61–66,1016–1022`; `src/agent_native_research_library/acquisition/supervisor.py:207–225`

`test_query` compared the former existence predicate and the new one in the same schedulers, with 1,500 unavailable DOI works and the actual ledger indexes. Times in seconds, `pending` / `unsearched`, on the final run:

| Ledger history | Former predicate | New predicate |
|---|---:|---:|
| One search each | 0.874 / 0.769 | 0.905 / 0.779 |
| All reopened, awaiting retry | Not semantically applicable | 2.469 / 2.286 |
| All searched again, nothing pending | 0.886 / 0.769 | **3.341 / 2.899** |

The completed case returns the same empty result on both sides. A second run showed the same pattern. For each historical match the nested predicate searches later reopening rows by parsing JSON. They never disappear. Both callers hold the ledger write transaction, so the cost also delays other users and repeats on idle host cycles. Compute the latest search/reopen state per key once per run/query, or give the lookup a suitable indexed key and order. Benchmark all three histories and assert the reopened set and final empty result, not just speed on a fresh ledger.

### M6 · Bug — Restoration can leave a live work permanently marked unavailable

`src/agent_native_research_library/acquisition/transfer.py:326–328,463–497,769–775`; `src/agent_native_research_library/acquisition/service.py:60–72,94–102`

`test_clear_in_guard` and `test_guard_pump` introduced a listing between metadata and PDF dispatch. The guard's `settle` logged the withdrawal inside the claim transaction, then raised, rolling the event back. The error handler separately committed `unavailable/withdrawn`. Clearing the listing before the next committed settlement left no event to restore. `test_clear_during_handoff` reached the same state when clearance and progress intervened between the handoff's settlement and its separate unavailable update; the staged file was deleted. After three real supervisor cycles, including metadata handling, all showed **`withdrawn=0`, error `withdrawn`, nothing pending**. A metadata-only pending turn initially masked the failure.

Make the exclusion and its state update one committed ledger decision. On a guard failure recheck in the transaction that stores the outcome; if already cleared, leave it retryable. Revalidate before discarding a verified file. Add both barriers and run through metadata reconciliation to eventual delivery; a submission-only withdrawal must stay excluded.

### M7 · Bug — Applied repair uses a clearance after observing the source withdraw it

`src/agent_native_research_library/acquisition/backfill.py:130–136,280–307,382–394`

`test_backfill` used a paper with one DOI and one OpenAlex ID, with the DOI notice cleared. The DOI batch returned the record clean, then the ID batch returned **the same two identifiers** with `is_retracted=true`. The pass reported `changed=1, excluded=0, errors=0` and committed the year. It ended the clearance only after using it to excuse the second response. The no-field-change variant behaved similarly. Track clean observations in source order for subsequent decisions in the same pass; a dry run can simulate that state without writing. Test false → true under the same names: reject the repair, expire the clearance on apply only, and keep a distinct record's clearance intact.

### M8 · Bug — The archive timestamp still precedes serialization, and historical promotions remain unordered

`src/agent_native_research_library/registry.py:663,810,870–871,895–915`; `src/agent_native_research_library/retrieval.py:860–862`

`test_archive_race` paused attachment A after sampling `utcnow()` but before acquiring the write lock. B attached in the next second, then A committed last with a larger rowid. The primary `created_at` sort still chose **B**. No clock step was involved. `test_old_order` also used the `HEAD` attachment method on schema 17: register B then A, attach A then B, upgrade. An unpinned read still chose A. Rewriting a placeholder at *future* attachment cannot repair rows already promoted.

Sample the timestamp under the write lock and make a serialized, stable first-attachment order authoritative for new writes. Test the delayed writer and the upgrade fixture across reads and evidence. For historic records reconstruct only from reliable available provenance; where exact order is unknowable, disclose that limitation rather than claiming it was recovered or using mutable index time. I found no foreign key or caller using the changed rowid as a permanent version identifier.

### M9 · Bug — A new private external registry can fail to open solely because of the creation umask

`src/agent_native_research_library/registry.py:184–191`; `src/agent_native_research_library/storage.py:72–81,174–180`

`test_fresh_external` used a private library with a separate owner-writable setgid directory of mode `02755`, no default ACL. Under umask `0022` SQLite created `0644`; the new check refused it, leaving a zero-length `0644` file. Starting fresh under `0077` in the same directory succeeded. `test_new_external_old` confirmed the old helper created a private `0600` registry under `0022`; the new code could reopen that `0600` file but rejected a restored `0644` copy. **This is not a blanket lockout of existing private registries.**

Distinguish newly created private files from existing shared data. Create private files restrictively and exclusively from the outset, handling concurrent first opens, or reject an unsupported layout consistently *before* creating anything. Never use this exception to privatize a pre-existing team database. Test both umasks, an existing private file and a restored group-readable file.

## Low — incorrect operator instructions only

### L1 · Documentation — Restore recommends a command that refuses pre-Unix schemas

`src/agent_native_research_library/maintenance.py:367–369,411–418`; `scripts/m3_transfer.py:161–166`; `docs/unix-upgrade.md:13`

`test_restore_instructions` restored a schema-16 backup and followed its `next` instruction to run `upgrade-registry`. That command returned `migration_required` and pointed to the Unix procedure instead. The transfer preflight also recommends the ordinary upgrade for any schema mismatch, even a newer destination. Reuse the schema-aware advice: former-UID procedure for 15/16, supported intermediate path for earlier releases, ordinary upgrade for later missing migrations, matching software for a future schema. Test the emitted recovery steps, not just refusal.

## Material changes and checks that held up

1. **Provider and task lifecycle.** Shared refusals defer delivery, publisher challenges still end an attempt, and health reports the refusing endpoints. I ran the recovery, health, explicit retry, 429/503, withdrawal-check and repair-stop cases. Served rows are intentionally shared across tasks; work keys are normalized identifier digests, not task IDs. The ordinary two-row bound held. The latest source event now controls eligibility. In the sequential tests an archived original retained its reference after restoration, a substitute came back with its request, a separate submission-only withdrawal stayed out, and an accepted job remained reconcilable (`acquisition/provider.py:187–240`, `acquisition/registration.py:125–137`, `acquisition/service.py:38–102`).
2. **Opening and recovery.** Routine opening of an older registry now refuses rather than migrates; the tested refused DELETE registry retained DELETE despite a WAL request. A schema-17 snapshot with a live reader contained a committed WAL observation. The old writer was fenced after migration, but a pre-existing read transaction still saw its old snapshot. `test_crash` exited the upgrading process after copying and separately just after publishing the directory. In both cases the registry remained at 17 and a subsequent upgrade succeeded; the first left only a partial directory, the second a complete named copy. Routine `keep=1` retained the upgrade copy. This tests process interruption, not power-loss durability (`registry.py:128–149,264–321`, `maintenance.py:259–273,423–464`).
3. **Reading, citations and transfers.** Unpinned reads, notes, evidence and quote checks no longer prefer an indexed older edition. Unpinned `auto` now returned the newest PDF's native text with the same page text as a pin; explicit `native` still requires a pin. With neither representation available the read returned no text. The v10/v2 ordering, early-cutoff holding, pinned contradiction, Chinese punctuation and non-quotation controls passed. Older cited arXiv versions can now be transferred into a destination already holding a newer one. Consumers must not expect the removed default-version diagnostics or old selection fields (`retrieval.py:860–909`, `audit.py:65–72,347–413`, `annotations.py:177`, `novelty.py:381`, `scripts/m3_transfer.py:326–340,405–412,632–639,714–720`). No live executable references to the retired selectors, migration helper or challenge marker were found in runtime, scripts or skills.
4. **Launcher.** The supplied subprocess/stub test passed: the key reached the in-process argument list, was absent from the operating-system command line, and the variable had been removed from the Python environment before the stub ran (`compose/docker-compose.override.yml:83–90`). This does not establish secrecy from privileged inspection or test a live server.

**Test selection and limits.** The completed project selection included the acquisition sources and backfill, registry, Unix collaboration, working receipts and fetch retirement modules; focused maintenance upgrade/restore, supervisor, transfer, native evidence, novelty, quote, site-guard and launcher tests. No full-suite claim. Interleavings establish reachable orderings, not frequency; the performance values are local comparisons, not production throughput. Permission checks used actual modes, not a second login. No physical disk exhaustion or power interruption. No new compatibility interface is recommended: historical outcomes need a one-time reconciliation, not a second live resolver.

## Coverage checklist

All entries **modified · reviewed**; zero skipped. Paths below are relative to the supplied workspace. The unique site-specific reliability document is identified without its machine label.

**OCR-selected (24)**

- [x] YAML: `compose/docker-compose.override.yml`
- [x] Default: `scripts/release_site.sh`
- [x] Python: `scripts/m3_transfer.py`, `scripts/site_guard.py`, `scripts/upgrade_unix.py`, `tests/conftest.py`
- [x] Python under `src/agent_native_research_library/acquisition/`: `backfill.py`, `provider.py`, `registration.py`, `service.py`, `sources.py`, `supervisor.py`, `transfer.py`, `withdrawals.py`
- [x] Python under `src/agent_native_research_library/`: `annotations.py`, `audit.py`, `cli.py`, `dossiers.py`, `maintenance.py`, `mcp_server.py`, `novelty.py`, `registry.py`, `retrieval.py`, `storage.py`

**Additional requested files (30)**

- [x] `README.md`, `docs/acquisition-host.md`, `docs/acquisition.md`, `docs/autonomy.md`, `docs/deployment.md`, the site reliability guide under `docs/`, `docs/unix-upgrade.md`, `skills/ordinary-research-survey/acquisition.md`
- [x] Under `docs/design/old/`: `acquisition-resolver.md`, `research-skills-autonomy-design-and-plan.md`, `research-skills-critical-path.md`
- [x] Under `tests/unit/`: `test_acquisition_backfill.py`, `test_acquisition_sources.py`, `test_annotations.py`, `test_deployment.py`, `test_fetch_retirement.py`, `test_m3_audit.py`, `test_m3_library.py`, `test_m3_proposals.py`, `test_m3_transfer.py`, `test_maintenance.py`, `test_native_evidence.py`, `test_novelty.py`, `test_novelty_review.py`, `test_registry.py`, `test_retrieval.py`, `test_site_guard.py`, `test_supervisor.py`, `test_unix_collaboration.py`, `test_working.py`
