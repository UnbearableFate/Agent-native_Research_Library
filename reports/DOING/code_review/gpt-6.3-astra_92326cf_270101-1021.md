# Weekly RAGFlow backup — final review of `92326cf`

**Hold publication.** Four changes remain across H1, H2, H3 and M5. No remaining medium-or-higher issue in M1–M4 under the stated host and operator assumptions.

## High

### H3 · Bound each recovery attempt so a stuck start cannot strand the worker

**`scripts/ragflow_backup.py:52–55, 196–218, 384–388` · `ops/system/anrl-ragflow-recover.service:9–14` · bug**

The worker now gets its own start attempt if Compose **returns an error**, but not if Compose never returns. In boot recovery, `subprocess.run` has no timeout and systemd disables the start timeout by default for `Type=oneshot`. One hung Docker request can hold the backup lock indefinitely, never reach the worker start, and never trigger `Restart=on-failure`. The start-rate limit does not bound an individual attempt.

Give the two starts independent deadlines, record a timeout as a failure, and still attempt the other start. Keep the marker and set a finite `TimeoutStartSec` on the recovery unit as a backstop. Test a Compose timeout with an initially inactive worker. Also correct the retry guidance in `docs/fern01-reliability.md:16`: after ten rapid failures systemd stops retrying; it does not schedule another batch next hour (`systemd.unit(5)`, `StartLimitIntervalSec=`).

## Medium

### H2 / H3 · Check the expected services and their actual states

**`scripts/ragflow_backup.py:115–126, 157–168, 212–219, 344–347` · bug**

- **Removed service:** Remove only `mineru` from the eight-service project. Both discovery lists now contain the same seven names and all five volumes are still in use. Preflight passes, the job stops the stack and prunes, and recovery never looks for MinerU. Even publication can succeed: doctor explicitly does not probe the parser (`src/agent_native_research_library/service.py:676–681`). The partial-stack test leaves the missing name in the all-containers list, so it covers a stopped container, not a removed one.
- **Failed startup:** Default `docker ps` also lists restarting and paused containers. If a service enters a restart loop after Compose returns success, its name can still be present at the ten-second check. Recovery then deletes the marker, defeating both recovery hooks even if doctor later times out.

For this pinned deployment, require the expected Compose service labels, associate each volume with its intended service, and require explicit `running` state before stopping and before clearing the marker. Keep the post-stop exclusion broad: a restarting container is **not** proof of an offline store. Test an absent MinerU in both lists and a recorded name reported as `restarting`.

### H1 · Run doctor against the site being backed up

**`scripts/ragflow_backup.py:89–98, 222–233, 358–368` · bug**

The new exit-code gate still calls the operator's client launcher. That launcher prefers personal `client.toml` and can run doctor over SSH against another library, independently of the unit's `--config` (`integrations/site_launcher.py:19, 52–62, 95–112`). The operator's override matches this host today. Changing the client selection, a supported workflow, can make a healthy remote site authorize rotation after a failed local restart.

Run the deployed local CLI as the operator with the selected configuration and local reader guard, without consulting client routing. Reject a doctor report for a different library ID or dataset. Test that a successful report for another library preserves all four points.

### M5 · Verify that the copied database is this library's acquisition ledger

**`scripts/ragflow_backup.py:40–46, 155, 317–319` · `tests/unit/test_ragflow_backup.py:94, 125–133` · bug**

A missing file now aborts, but the success fixture still publishes a database containing only `t(x)`. SQLite's integrity check validates database structure, not the installation: an empty database also returned `ok` in an isolated in-memory backup check. Doctor checks ledger file presence, not its contents (`src/agent_native_research_library/acquisition/policy.py:33–38`). An empty or wrong-library replacement can therefore age out the last usable ledger copy.

Check the single `installation(library, format)` row against the storage profile's identity and the deployed ledger format, as `scripts/site_guard.py:142–155` already does. Check before stopping and on the copied database before publication. Use a matching installation in the success fixture and reject empty and foreign databases without rotating.

---

**Open Code Review · delegation mode · pass 2/2 · `f2ec12f..92326cf`.** All eight prior findings rechecked. Static review, read-only host checks and an in-memory SQLite check only; no job, test suite, stack operation or service change.

| Scope | total_files | reviewed_files | skipped_files | coverage_rate |
|---|---:|---:|---:|---:|
| OCR-selected scripts (both modified) | 2 | 2 | 0 | 100% |
| Entire requested diff, including manual review of both units, tests and both documents (all modified) | 7 | 7 | 0 | 100% |
