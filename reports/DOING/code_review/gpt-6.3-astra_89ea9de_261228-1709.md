# Review 7 — shared refusals, withdrawal corrections, registry upgrades and edition selection

**Verdict: request changes before rollout.** I reproduced a refusal that stops the provider for 30 days despite a seven-day limit, a renewed retraction that is silently ignored, and an upgrade that reports success without producing its promised backup. These are implementation defects, not objections to the six decisions.

**Mode:** Open Code Review delegation, workspace, isolated `HEAD` (`945945d`) versus the supplied working tree. **Findings:** 7 high, 10 medium, 3 low (documentation only). No repository changes made as part of the review.

| Coverage | total_files | reviewed_files | skipped_files | coverage_rate |
|---|---:|---:|---:|---:|
| OCR reviewable files | 23 | 23 | 0 | 100% |
| Additional files explicitly requested | 27 | 27 | 0 | 100% |
| Entire change | 50 | 50 | 0 | 100% |

**Evidence.** I ran the selected unit tests with the supplied Python environment, the workspace source tree, an isolated home, test-only configuration, a temporary test root and the pytest cache disabled: **350 passed**. I also ran **41 isolated probe cases** with fixture registries, mocked HTTP, actual SQLite transactions and controlled interleavings. The probes characterize observed behavior, including failures of the intended contract; they are not 41 passing regression tests for the desired behavior. Probe names below identify the experiments, and each entry gives the sequence to reproduce in a permanent test. No live services, external providers or deployment were used.

## High

### H1 · Bug — The effective refusal can be much longer or shorter than the one reported

`src/agent_native_research_library/acquisition/provider.py:270–273,291` (also `:128–131,147–149,183,220–223`)

- **Observed:** In `test_cap`, a 403 with `Retry-After: 2592000` stored **7 days** in the refusal row and **30 days** in ordinary pacing. Advancing the clock beyond day seven made no request. The work changed from `source_refused` to `cooldown` until day 30. `_heed` caps one value, but the `finally` block writes the uncapped header into the other; `_claim` takes the maximum. Conversely, `test_quota` got **300 seconds** for a 403 asking for 1,800 seconds with a nonzero remaining quota. The successful-response quota heuristic discarded the refusal's explicit pause.
- **Impact:** All tasks sharing that provider can be stalled far beyond the limit, or retry during a requested pause. Health and the first work deadline do not predict actual dispatch. The existing long-header test checks only the first refusal and work rows.
- **Fix/test:** Give a refusal one authoritative, bounded deadline. Parse its explicit wait independently of the successful-response quota exception; do not feed a second raw wait into `_settle`. Retain ordinary 429/5xx pacing. Test both headers through a second real claim immediately before and after the effective deadline, including a sibling endpoint.

### H2 · Bug — A single work can supply all the evidence that the source serves *other* works

`src/agent_native_research_library/acquisition/provider.py:215–219`; `src/agent_native_research_library/acquisition/sources.py:233–238,265–267,778–788`

- **Observed:** `test_same_work_redirect` sent only one DOI. On each of three turns the lookup redirected within the same service and the destination returned 403. The redirect deleted the refusal marker. The third refusal became permanent `forbidden`, and the host sent an arXiv title query despite never obtaining a retraction answer or serving another work. `test_cross_host` independently reproduced permanent failure with **one** arXiv work: PDF refused, metadata refused, metadata served but PDF refused, metadata refused. Host-specific first refusals accumulate under one provider-wide work counter.
- **Impact:** A service-wide problem is misclassified as a paper-specific denial. This both loses the work and incorrectly enables the exception to the OpenAlex retraction check.
- **Fix/test:** Distinguish the host pause from evidence of service to a different work. Do not count a redirect, a successful hop of this work, or a first visit to a different host as intervening service to others. Record qualifying service and work identity in the shared ledger; count at most one strike per qualifying interval. Keep the existing three-refusals-with-other-works test and add the two single-work traces; neither may reach the permanent exception.

### H3 · Bug — A clearance survives positive evidence that the source took the notice back

`src/agent_native_research_library/registry.py:403–435`; `src/agent_native_research_library/acquisition/backfill.py:220–221,276–283`

- **Observed:** `test_alias` registered a single paper with DOI and OpenAlex aliases, cleared its DOI retraction, then obtained validated `is_retracted=false` and `true` records via the OpenAlex ID in two new tasks. Both ended `not_open`; the paper remained unlisted. Matching searches all aliases, but `notice(None)` expires only the exact key. In `test_refusal_previous_date`, even a clean response on the **same** DOI did not suffice when both aliases had been cleared. In `test_backfill_end`, an applied repair accepted the clean DOI record and changed one paper, but the next matching retraction was still ignored: backfill only consults `cleared`.
- **Impact:** A genuine subsequent retraction can remain invisible to search, intake and tasks indefinitely. This is not a request to expire an arXiv clearance on an OpenAlex answer.
- **Fix/test:** On a validated negative observation, end all active clearances **from that source** for the resolved paper, atomically, including aliases joined after clearance. Apply the same observation on an applied repair, never on a dry run, malformed response or missing record. Test clean → retracted through the other alias, two previously cleared aliases, and dry-run versus applied repair; an unrelated source's clearance must survive.

### H4 · Bug — Different wording can be lost before the operator clears a notice

`src/agent_native_research_library/registry.py:360–370,382–400`; `src/agent_native_research_library/acquisition/withdrawals.py:44–45`

- **Observed:** `test_notice_changed_live` checked two valid withdrawal histories for the same arXiv identifier, first notice A and then different notice B, before any clearance. The listing and task still said A. Clearing A returned `still_listed=null` and restored the work even though B had already been observed. `INSERT OR IGNORE` treats a different reason as an exact repeat.
- **Impact:** The owner is asked to adjudicate obsolete words. The library can reinstate a paper against a newer, never-cleared warning until another successful check, which may be much later.
- **Fix/test:** Preserve the current source observation when its words change, updating the reason and observation time atomically rather than ignoring the collision. Keep equal observations idempotent and associate a clearance only with the actual notice being removed. Test A → B before clearance, including the list, task and subsequent repeated B. Do not silently discard B as a duplicate of A.

### H5 · Bug — Ignoring a cleared observation can delete a newer, unrelated listing

`src/agent_native_research_library/acquisition/withdrawals.py:44–47`; `src/agent_native_research_library/registry.py:420–435`

- **Observed:** In `test_inflight_notice` the operator had cleared A. A check saw A again. After `notice` suppressed A, I interleaved a second writer's successful `mark_withdrawn` for B immediately before `clear_withdrawn`. The old check reported one clearance and deleted B. These are separate transactions after the provider lock has been released. The same `None` represents both “the source says nothing” and “ignore these already-cleared words.”
- **Impact:** A stale check can remove a genuine newer notice and release every affected task. Individual SQLite write locks do not protect this read/decide/delete sequence.
- **Fix/test:** Treat a suppressed repeat as a no-op, not an instruction to delete. Apply a check's comparison, expiry and listing transition in one transaction, conditional on the observation being superseded when requests overlap. Use a two-writer barrier test: B committed between the old observation and its application must remain listed. Do not end a newly appended clearance via an earlier read of the prior array tail.

### H6 · Bug — Upgrade can certify a different registry or a backup it never made

`src/agent_native_research_library/maintenance.py:420–451`; `src/agent_native_research_library/registry.py:240–258`

- **Observed:** The copy itself is under `BEGIN IMMEDIATE`, but identity, relocation, lease and migration checks run on a **closed earlier connection**. I inserted operations at that actual boundary. `test_double_upgrade`: another upgrade won, then the first reported 17 → 18 and returned a backup directory containing only `manifest.json`. `test_failed_upgrade_create`: moving the file aside caused the constructor to create a new library with a different ID and return success for the old ID. `test_busy_after_precheck`: a worker took a live lease after preflight; the upgrade succeeded and its own backup contained the lease that `_require_idle` rejects.
- **Impact:** A repeated administrative invocation, storage move or still-connected writer can invalidate the promised rollback point or leave the operator using an empty library. Stopping writers remains necessary, but these checks must describe the file actually changed.
- **Fix/test:** Use an existing-file-only upgrade path (`mode=rw`, no bootstrap), acquire the write lock and repeat the decisive checks on that connection before copying. Reject an already-current or changed target. Return success only for the actual ID and migrations backed up and committed; avoid publishing a complete-looking manifest before the copy exists. Reproduce all three interleavings with a barrier before lock acquisition.

### H7 · Bug — Upgrading can privatize a team registry that normal opening correctly refuses

`src/agent_native_research_library/maintenance.py:417–420,445`; `src/agent_native_research_library/registry.py:161–168`; `src/agent_native_research_library/storage.py:55–58,68–79,165–178`

- **Observed:** `test_team` provisioned a setgid team home with a default ACL and a schema-17 registry of mode `0660`. An ordinary upgrade kept `0660` and made a `0600` backup. With the same home reached via a directory symlink, or with its mode misconfigured to `02775`, normal `Library` opening correctly refused it. `upgrade_registry` skipped the home check, reported schema 18 and changed the shared registry to **`0600`** in both cases. The file-mode helper treats a parent it does not recognize as shared as private.
- **Impact:** Other members lose access even though the owner gets a success result. The change happens before migration rollback could protect it.
- **Fix/test:** Validate the home and actual registry parent, including an external registry directory, before any mode-changing connection. Reject unsafe/ambiguous team layouts without chmod rather than normalizing them as private. Cover valid inherited ACLs, a linked team home and a drifted mode; rejected attempts must preserve both file mode and schema.

## Medium

### M1 · Bug — Only the most recent cleared wording remains effective

`src/agent_native_research_library/registry.py:403–413`

`test_repeated_words` ran valid arXiv checks A → clear A → B → clear B → A, with **no clean response**. All three checks reported a new listing. The JSON history is append-only but `$[#-1]` hides the earlier unexpired clearance. The very same false notice can repeatedly remove the paper. Search all unended entries for the matching words, and expire the relevant active set only on a genuine clean observation. Test alternating cleared wordings, then a clean record and another A; only the last A should relist.

### M2 · Bug — A task can keep attributing its exclusion to a notice the operator cleared

`src/agent_native_research_library/acquisition/service.py:60–68,312–314`; `src/agent_native_research_library/acquisition/registration.py:125–137`

`test_task_reason` applied a DOI notice, settled the task, added an arXiv notice on the same paper, then cleared the DOI notice. The registry correctly showed only arXiv; `details.correction` still attributed exclusion to OpenAlex. `settle` updates only membership, not the reason for an already excluded key. This gives the researcher a false explanation, potentially indefinitely. Pick a deterministic surviving reason and refresh the task's last effective reason when it changes without momentarily restoring the work or double-counting breadth. Test two notices, clearing either first, then clearing the last, for both a request and its substitute.

### M3 · Bug — The withdrawal checker can use another paper's record to remove a listing (pre-existing validation gap)

`src/agent_native_research_library/acquisition/withdrawals.py:44–48,88–89`

`test_wrong_record` requested one listed arXiv ID and supplied a well-formed, clean OAI response for a **different** ID. The checker returned `checked=1, cleared=1`. The normal history path checks identity (`acquisition/sources.py:386`); this one does not. This pre-existing gap now also expires operator clearances and restores task access. Share the history identity check before applying either outcome. Test a mismatched clean record and a mismatched withdrawn record; neither may alter a listing or clearance, or be counted as a successful check.

### M4 · Bug — Refusals consume the truncated-file retry allowance

`src/agent_native_research_library/acquisition/transfer.py:319–324,460–461,471–486`

`test_refusal_then_incomplete` gave one work five consecutive metadata refusals, allowing each pause to lapse. `attempt` reached five without a PDF request. When the source recovered, its **first** truncated PDF was classified permanently `corrupt`; the complete response available next was never requested. The old incomplete-file threshold is now fed a long sequence of new retryable source refusals. Count actual incomplete-file outcomes separately from scheduling attempts, for example from the work's recorded outcomes. Add this sequence and a control where genuinely repeated truncation still ends the work.

### M5 · Bug — A historical failed substitute search blocks the promised recovery

`src/agent_native_research_library/acquisition/supervisor.py:163–173,203–210`; `src/agent_native_research_library/acquisition/transfer.py:992–1001`

`test_real_recovery` ran the `HEAD` provider, source and transfer modules against mocked 403 responses. The old pump recorded `substitute_search(found=null, stopped=forbidden)`. The new host requeued the primary DOI. OpenAlex now answered with only a valid preprint location, but after two pumps there had been one request, no comparison and no substitute. Both schedulers treat **any** old `substitute_search` as completion. `test_legacy_substitution_only` also left a primary `not_open` with a historical challenged search entirely unscheduled. Retry the affected unsuccessful legacy search once, using event order or a one-time recovery marker shared by both predicates; retain successful searches and all history. Test the old-to-new trace and a second sync to prove no loop, and preserve exploration stops.

### M6 · Bug — Newly issued permanent denials are mistaken for legacy refusals

`src/agent_native_research_library/acquisition/supervisor.py:134–140,163–168`; `src/agent_native_research_library/acquisition/provider.py:305`

`test_false_403_for_task` used a new hosted arXiv work and a **451** response, not a 401, 403 or challenge. Three sync/pump passes sent two requests. The first `forbidden` has no `refused` event, so the legacy rule replays a fresh legal restriction. Restrict one-time recovery to pre-change outcomes, e.g. mark current terminal outcomes in the existing event log and check their provenance. Test fresh 451 → exactly one request, alongside historical `forbidden` → one recovery and no further replay.

### M7 · Bug — Wall-clock corrections can defeat the refusal interval

`src/agent_native_research_library/acquisition/provider.py:147–158,220–223`; `src/agent_native_research_library/acquisition/transfer.py:949–951`

`test_refusal_ahead_and_then_back` advanced wall time by six minutes after a 403. Two requests were sent in under a second of actual elapsed time. `test_artificial_clock` modeled a machine starting ten days fast and correcting its clock: the first five-minute wait became more than ten days. Both the provider and the work use absolute wall time, so repairing just `_claim` cannot wake the work. Keep a shared same-boot elapsed-time deadline alongside the UTC display/restart value and reconcile affected retry rows on discontinuity, with a bounded reboot policy. Test independent wall and elapsed clocks, including a restart, and check the actual sends, not merely the timestamp strings.

### M8 · Bug — Metadata arrival is not archive order for non-arXiv editions

`src/agent_native_research_library/retrieval.py:860–862`; `src/agent_native_research_library/registry.py:608,755,841–855`; `src/agent_native_research_library/survey_intake.py:564–569,585–612`

`test_archive_order` used ordinary survey submissions and the worker: register metadata for DOI edition B, archive A, then attach B's bytes. B retains its earlier placeholder row. Unpinned `read_paper` and the audit's latest version both selected **A**, although B was archived last. `edition_order` expects archive order; the input is creation order. Notes and evidence consume the same ordering. Record a stable first-attachment order for promoted placeholders and use it consistently; mutable index/update time and source retrieval dates are not archive order. Test this three-step workflow across reads, quotes, annotations and evidence, including promotion within one timestamp unit and indexing A again afterward.

### M9 · Bug — The transfer script still enforces and reports the removed default-edition rule

`scripts/m3_transfer.py:294–299,324–340,389–395,475,706`

`test_m3_default` showed that transferring v2 into a destination holding v3 still aborts because v2 would supposedly become the default. After ingesting v2 through normal intake and ordering its creation after v3, the script reported default **v2** while unpinned retrieval returned **v3**. The older script assumptions are also asserted by `tests/unit/test_m3_transfer.py:341–353,452–472`. This prevents transfer of an older cited edition and produces false diagnostics. Remove the obsolete default-downgrade veto and index-based diagnostic, or calculate a real conflict with the common archived-edition selector. Keep the independent digest, identity and index-completion checks. Test v3 followed by v2 and compare the script's result to retrieval.

### M10 · Error handling — `withdrawals list --json` loses the migration error

`src/agent_native_research_library/cli.py:1473–1476`

`test_list_failure` invoked the command through `CliRunner` with an explicit schema-17 fixture. Exit was 1 with an uncaught `LibraryError` and **empty stdout and stderr** in the runner, not the machine-readable `migration_required` object returned by the guarded commands. The executable's `main` only catches broken pipes. Add `@_guard` to the list command. Test an older registry and a missing configuration, asserting one JSON error and no traceback, as well as the healthy listing.

## Low — inaccurate documentation or help only

- **L1 · Documentation — `docs/acquisition.md:66`.** The guide says `get_paper` shows the clearing account alongside time and reason. Registry output deliberately projects only identifier, notice, reason and time (`src/agent_native_research_library/registry.py:626–629`); the operator list contains the account. Direct readers to the operator list instead of exposing more identity data. Compare the two response shapes in the clearance test.
- **L2 · Documentation — `docs/acquisition-host.md:36`.** “A historical finished Prefill remains read-only” is too broad. `test_historical_prefill` started with such a task and a previously refused arXiv work. One sync and pump sent two requests and accepted intake while the task stayed `finished`, without reopening. The new recovery path applies to previously selected deliveries; the explicit reopen is for further selection/exploration. Document that distinction and test both continued delivery and refusal of new exploration. If operators need **no traffic**, they cannot rely on `finished` alone.
- **L3 · Documentation — `docs/autonomy.md:5`.** The active guide still says migration 0016 runs on opening with no separate installation step. The schema-15 upgrade test and `registry.py:128–137,252–260` contradict this. Point to the offline Unix procedure for 15/16 and the owner upgrade for later releases. Check the instruction against both schema fixtures. Historical design notes also mention the former behavior; those are not runtime callers.

## Material behavior changes and checks in order

- **Acquisition.** A shared refusal now defers work rather than ending each request. A two-process local probe held the provider turn in one process: a sibling endpoint in the other got `busy` during the request and `source_refused` after the 403, without dispatch. The supplied tests for 429/503 between refusals, later recovery, health, early exit of operator passes, and ordinary publisher challenges passed. This is coordination through one library ledger, not a machine-global inter-library lock (`acquisition/provider.py:106–114,147–158,199–225`).
- **Task membership.** The last withdrawal/restoration event now governs eligibility instead of any past withdrawal excluding a work forever (`acquisition/registration.py:125–137`, `acquisition/service.py:23–68,90–99`). In the lifecycle probes a second withdrawal advanced the epoch and removed the restored work again. Dropped, paused and cancelled work did not get scheduled. Previously selected delivery remained eligible after a budget stop or publication; the frozen answer retained its original epoch. The supplied accepted-job, substitute, OpenReview-only withdrawal and publication tests passed.
- **Registry.** Normal opening now refuses a pending schema instead of migrating it, and a successful owner upgrade keeps a registry-only rollback copy (`registry.py:128–137,240–299`, `maintenance.py:411–452`). With an external absolute registry path, an open reader and a committed row still in the WAL, the standalone backup contained that row and schema 17. The old registry writer was fenced after upgrade. An injected out-of-space exception at backup left schema 17 intact; a routine `keep=1` backup retained the upgrade copy. The supplied SQL-error, foreign-key, restore and former-UID tests passed. The schema fence is not a substitute for stopping clients: an existing read transaction still saw its old snapshot. Also, the refusal is **not** a byte-for-byte read-only open: `test_changed_journal` observed DELETE → WAL before the schema rejection (`registry.py:161–188,241`). Use matching storage settings even during checks.
- **Evidence and quotations.** With a newer unindexed arXiv edition, older indexed text no longer wins. An unpinned PDF read may return the newest version ID and no text **even if native text is ready**; native reading requires a pin. Explicit pins still work (`retrieval.py:860–862,904–924`). Unpinned quote checks now use that newest archive directly; callers lose the former alternate-selection fields and `newer_version_unchecked` branch (`audit.py:347–413,465–471`). Tests for numeric edition order, pinned evidence and Chinese separators passed (`audit.py:65–71`). Searches found no executable references to `readable_version`, `select_version`, `newer_version_unchecked`, `checked_migrations` or `openalex_challenged` in the runtime, scripts or skills. M9 is a behavioral copy of the old rule, not a surviving import.
- **MinerU.** The launcher now adds the key to Python's argument list inside the process rather than the operating-system command line (`compose/docker-compose.override.yml:83–90`). The supplied subprocess/stub test confirmed the argument reached the stub, the value was absent from the process command line, and the environment variable had been popped before the stub ran. No claim about a live container, service logs or privileged container inspection.

**Limits:** No full-suite rerun, physical power-loss test, live multi-login deployment, or real provider/server test. The process-lock test used one operating-system identity; the ACL probe checked actual filesystem modes, not a second login. The out-of-space test injected a backup failure rather than filling a disk. Controlled races demonstrate reachable interleavings, not their frequency. The review used only the supplied workspace and isolated fixtures.

## Coverage checklist

All entries below were **modified · reviewed**. I matched the `(path, status)` checklist to the complete patch and compared the patch again after testing. Zero skipped. The 27 additional entries were read separately at the requester's direction, not counted as OCR-selected files.

**OCR-selected (23), by rule group**

- [x] YAML — `compose/docker-compose.override.yml`
- [x] Default — `scripts/release_site.sh`
- [x] Python — `scripts/m3_transfer.py`, `scripts/site_guard.py`, `scripts/upgrade_unix.py`, `tests/conftest.py`
- [x] Python under `src/agent_native_research_library/acquisition/` — `backfill.py`, `provider.py`, `registration.py`, `service.py`, `sources.py`, `supervisor.py`, `transfer.py`, `withdrawals.py`
- [x] Python under `src/agent_native_research_library/` — `annotations.py`, `audit.py`, `cli.py`, `dossiers.py`, `maintenance.py`, `mcp_server.py`, `novelty.py`, `registry.py`, `retrieval.py`

**Additional (27)**

- [x] Markdown — `README.md`, `docs/acquisition-host.md`, `docs/acquisition.md`, `docs/deployment.md`, `docs/unix-upgrade.md`, the modified site-reliability guide under `docs/` (site label omitted), `skills/ordinary-research-survey/acquisition.md`
- [x] Under `docs/design/old/` — `acquisition-resolver.md`, `research-skills-autonomy-design-and-plan.md`, `research-skills-critical-path.md`
- [x] Under `tests/unit/` — `test_acquisition_backfill.py`, `test_acquisition_sources.py`, `test_annotations.py`, `test_deployment.py`, `test_fetch_retirement.py`, `test_m3_audit.py`, `test_m3_library.py`, `test_m3_proposals.py`, `test_maintenance.py`, `test_native_evidence.py`, `test_novelty.py`, `test_novelty_review.py`, `test_registry.py`, `test_site_guard.py`, `test_supervisor.py`, `test_unix_collaboration.py`, `test_working.py`
