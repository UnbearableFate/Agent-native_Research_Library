# Weekly RAGFlow backup — `f2ec12f`

**Hold deployment.** Three high and five medium findings. The most consequential failure is that a run can report failure **after** it has replaced a good recovery point. None of the findings requires assuming a hostile operator.

## High

### H1 · A failed restart check still advances retention

**`scripts/ragflow_backup.py:143–153, 254–272` · bug**

On a health timeout the job saves the exception, writes `verified.json`, renames the point, deletes older points and only then raises. Four such runs can displace all four earlier good points. A missing primary dataset or a fingerprint mismatch can even pass silently: `doctor` exits 1 for these failures, but the job checks only RAGFlow reachability and the golden-vector text (`src/agent_native_research_library/service.py:635–675`, `src/agent_native_research_library/cli.py:173–179`). A failed check does not prove the copy is bad, but matching the source byte-for-byte does not establish that the source works either.

**Smallest fix:** Require a successful doctor exit as well as the two existing checks. Let timeout propagate **before** writing the verification marker or rotating. Keep an uncertain copy outside the published set if useful. Test both failure modes with four existing points and assert all four survive.

### H2 · An unmatched project is treated as proof that MinIO is offline

**`scripts/ragflow_backup.py:97–100, 230–245, 255` · bug**

Both container queries use the same project label. After a project rename or a stale `stack.env`, both lists can be empty while the real stack still uses the five directories. The guard passes, there is no parse wait or stop, and the second empty query permits root to delete live MinIO files. The job also skips doctor. A later rsync mismatch cannot undo those deletions. Comparing discovered IDs with one another also misses a removed service.

**Smallest fix:** For the timer, refuse an empty, stopped or incomplete project before touching the worker. Match the five store services and their volume devices to the configured directories; confirm those same containers are stopped before pruning. Test empty discovery and a missing MinIO service with the preview still present.

### H3 · A stack start error can strand the worker; a nominal start can lose the recovery request

**`scripts/ragflow_backup.py:129–138, 251–257` · `ops/system/anrl-ragflow-backup.service:8–10` · `ops/system/anrl-ragflow-recover.service:3–10` · bug**

If Compose start fails, control never reaches the previously active worker's start. `ExecStopPost` repeats the same sequence once. If the fault lasts through that retry, there is no scheduled recovery until reboot or the next weekly run. Conversely, a successful start command removes the marker before confirming the original containers stayed up. A service that exits during startup leaves both recovery hooks with nothing to do, even when doctor later times out.

**Smallest fix:** Attempt both recorded starts independently, retain any errors, and clear the marker only after checking the expected running services and worker state. Arrange bounded retries of **recovery only** while the marker remains, not another cold backup. Test a failing Compose start and a successful command that leaves one service down.

## Medium

### M1 · Preview pruning tests storage bytes, not the start of the object

**`scripts/ragflow_backup.py:26, 157–176` · bug**

Any signature anywhere in the first 4 KiB of *any* descendant, including metadata or another part, deletes the whole 16-hex directory. A non-image object containing an embedded JPEG, or a 16-hex prefix containing a child image and another object, fails the design's keep rule. This is narrower than a general PDF-loss risk: normal uploads use `v-….pdf` and the recorded census found only images under those short names.

**Smallest fix:** While the worker is stopped and parses drained, classify exact keys by reading the logical object prefix through MinIO. Delete only confirmed keys through the object API, or use a validated manifest for offline pruning and skip ambiguous layouts. A `startswith` check on raw `xl.meta` is not equivalent. Add negative fixtures for an embedded signature and nested keys.

### M2 · Root trusts redirects below the disk checks

**`scripts/ragflow_backup.py:106–111, 161–174, 208–218, 224–236` · security**

The secondary UUID check covers only `dest.parent`. An existing `ragflow` symlink can put staging and rotation on a different disk. The job also gives the operator ownership of `dest`, accepts an existing `.ledger` directory and follows links in `os.chown`. That can change ownership outside the backup tree. On the source side, `bucket.is_dir()` follows links, so a redirected bucket can move recursive deletion outside MinIO. The design explicitly permits group renames on the primary disk. The single trusted operator reduces exposure but does not make those paths stable.

**Smallest fix:** Verify the actual destination's device and reject redirected source/destination components before stopping. Anchor destructive operations to opened, no-follow directories. Create fresh ledger scratch under a protected parent and change ownership only on the newly created directory descriptor; do not chown an existing path. Test redirects using disposable fixtures only.

### M3 · A power cut can lose the only record of what to restart

**`scripts/ragflow_backup.py:237–243` · `ops/system/anrl-ragflow-recover.service:3` · bug**

`write_text` closes the marker but does not make its contents or directory entry durable before the stop commands. A hard reset can leave Docker's manual stop recorded but the marker missing or truncated. Boot recovery then skips the unit or fails JSON parsing. The later syncs cover the backup filesystem, not the state directory.

**Smallest fix:** Write a sibling temporary marker, flush and fsync it, atomically replace `stopped`, and fsync the state directory before the first stop. Sync the directory again after removing the marker.

### M4 · Unknown worker state is treated as safely inactive

**`scripts/ragflow_backup.py:232–244` · bug**

A failed user-manager connection or an `activating` result is indistinguishable from an intentionally stopped worker here. The worker has `Restart=on-failure` with a 60-second delay (`ops/site/anrl-worker.service:13–14`), so it can resume taking jobs after the parse count reached zero. A persistent timer catching up at boot can also race the user manager.

**Smallest fix:** Accept only known stable states, retry transitions briefly and abort on manager errors. Confirm inactivity after stopping and before draining parses. Test an unavailable manager and an auto-restart in progress.

### M5 · A missing acquisition ledger silently disappears from the backup set

**`scripts/ragflow_backup.py:78–80, 208–218` · `scripts/release_site.sh:147–150` · bug**

On this ledger-using host, a missing file skips the entire SQLite backup without failing publication or rotation. The success fixture actually exercises that omission (`tests/unit/test_ragflow_backup.py:81–101`). The job also reconstructs `config.yaml` and `backups.env` from a directory instead of using the release's selected files, and does not expand `library.home` as the operator. A wrong path can therefore look like a site without a ledger. Repeated omissions can age out the last ledger copy.

**Smallest fix:** Pass the selected configuration and backup paths through the units. Require the expected ledger on this host before stopping and require its integrity-checked copy before publication. If ledger-free sites are supported, make that explicit. Test a real temporary SQLite ledger and its unexpected absence.

## Scope and evidence

**Delegation mode, single round.** Commit `f2ec12ff0be0abf680e4bf6986595d81679c685d`; design reference: `docs/design/doing/ragflow-storage-migration.md:111–132`. Static review only. No job, tests, Docker commands, stack operations or systemd changes were run. No production failure or restore was observed.

| Checklist | total_files | reviewed_files | skipped_files | coverage_rate |
|---|---:|---:|---:|---:|
| OCR reviewable files | 2 | 2 | 0 | 100% |
| Requested scope including manual review | 6 | 6 | 0 | 100% |

- OCR rules and diffs reviewed: `scripts/ragflow_backup.py` (added), `scripts/release_site.sh` (modified).
- Manually reviewed as explicitly requested despite OCR extension/path filters: `ops/system/anrl-ragflow-backup.service`, `ops/system/anrl-ragflow-backup.timer`, `ops/system/anrl-ragflow-recover.service`, `tests/unit/test_ragflow_backup.py` (all added).
- Seventh commit path: `docs/fern01-reliability.md` (modified), excluded by OCR and outside the requested scope.

**Deployment impact:** Publishing on a host with `stack.env` now enables boot recovery and immediately activates a persistent Saturday 19:00 UTC system timer, rather than only restarting the user services (`scripts/release_site.sh:141–155`, `ops/system/anrl-ragflow-backup.timer:4–10`). A missed scheduled run can therefore interrupt service outside the normal window.