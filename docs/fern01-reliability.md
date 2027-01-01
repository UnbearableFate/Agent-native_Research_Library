# fern01 reliability (P0)

## Site configuration

This document records one historic site. Use [the current guarded deployment procedure](deployment.md#guarded-unix-site) and [storage template](../ops/storage.example.json) for new releases. Publish an explicit root-controlled storage profile beside the runtime YAML before upgrading this site. Older host defaults and the bundled storage fallback have been removed.

## Original host


These are host-specific user units, not a generic installer. The primary library is on XFS under the configured `library.home` on `/mnt/sda`; the second XFS disk and NFS are independent backup destinations. The disks share a host; NFS is not necessarily off-site. Neither target is immutable. The shared home also contains fern02-only units: do not replace or start them on fern01.

## Search stack (RAGFlow)

Since 2027-01-01 fern01 keeps the stack under `/mnt/sda/yu/research-library`: data in `ragflow/`, the stack directory in `stack/`, the model environments in `model-env/`. `/etc/anrl/stack.env` says so, and `scripts/stack.sh` reads it ([record of the move](design/doing/ragflow-storage-migration.md)). Never pass `-v` to `stack.sh down`.

`anrl-ragflow-backup.timer` (a system unit, installed by `deploy --publish` on a host with `stack.env`) takes a cold copy on Saturdays 19:00 UTC: it stops the worker and the stack for a few minutes, removes RAGFlow's chunk preview images, copies data, stack directory, `/etc/anrl`, `secrets.env` and the acquisition ledger to `$ANRL_LOCAL_BACKUP/ragflow/<stamp>` with hard links to the previous point, compares, restarts and keeps the newest 4. Nothing goes to NFS: the index can be rebuilt from the archive. Check it with `systemctl list-timers anrl-ragflow-backup.timer` and `journalctl -u anrl-ragflow-backup.service`. It changes nothing unless the whole stack is running. A point is published only when the restarted stack passes `doctor`. After a failed, killed or rebooted run, `anrl-ragflow-recover.service` retries the start every 3 minutes, and after 10 starts within an hour gives up until the next run or boot; its journal says what does not come up.

Restore: stop the worker and the stack, keep the failed directories aside, and `rsync -aHAX --numeric-ids` only `es`, `mysql`, `minio`, `kvrocks` and `nats` of one point into empty ones; start the stack and run `doctor`. Do not put the point's ledger, configuration or credentials over current ones: the host service keeps writing the ledger. Papers indexed after the point are `indexed` in the registry and missing from the index; `research-library reindex` checks against RAGFlow and queues them.

## Moving the library

1. Stop the user snapshot timers and `anrl-ragflow-backup.timer` and wait until their services and `anrl-ragflow-recover.service` are inactive: a stack backup starts the worker again when it ends. If the folder of `ANRL_BACKUP_STATE` still has a `stopped` file, start `anrl-ragflow-recover.service` and wait again. Only then stop all writers and check that they are gone: `anrl-worker`, every member's `anrl-host` (also of members who never started a task) and the agent sessions.
2. Then take a full snapshot. It leaves out `acquisition-v2`: copy that folder beside it.
3. Create the parent of `NEW_HOME` on a disk that every member can reach, and run `/opt/anrl/current/venv/bin/research-library relocate NEW_HOME`, which must be absent or empty. It copies the registry, archive, metadata, native text and acquisition ledger, checks the files, closes the old home to writers and prints the changes for `/etc/anrl/config.yaml`. Interrupted, run it again with the same target; `--cancel` opens the old home again as long as the copy is not in its place.
4. Make those changes. The guard also requires the imports folder on the library's disk: `imports` beside `NEW_HOME`, or the path in `imports` of `storage.json`.
5. Start the units and timers and run `anrl doctor`; the worker rebuilds the search index. Agents must reconnect. Before you delete anything in the old home, check a managed task of each member. Delete only the folders that the command named. Keep the old `registry.sqlite3` and `MOVED_TO`.

`storage.json` has one `primary` disk for both the library and the RAGFlow data: the guard checks the library against it and the weekly backup checks the stack. To change disks, move both in one cutover, then change `primary` and `primary_mount`. The stack has its own paths in `/etc/anrl/stack.env` ([record of its move](design/doing/ragflow-storage-migration.md)).

## Schedule and recovery points (UTC)

| Timer instance | Schedule | Content | Recent copies |
|---|---|---|---|
| hourly | HH:05 | SQLite registry only on sdb | 48 |
| daily | 01:20 | Registry, metadata, archive including the pending survey inbox, supplementary imports on sdb | 14 |
| nfs-daily | 02:20 | SQLite registry only on NFS | 14 |
| nfs-weekly | Sunday 03:20 | Registry, metadata, archive including the pending survey inbox on NFS | 8 |

Set `ANRL_LOCAL_BACKUP` (absolute path on `/mnt/sdb`) and `ANRL_NFS_BACKUP` (absolute path on `/home`) in `/etc/anrl/backups.env`. Use existing private destinations outside the shared tree. Each tier has its own directory. Full tiers also retain the latest successful point in each of the last 8 represented ISO weeks and 12 represented months, without duplicating overlapping points. Rotation runs only after a successful new publication, using that tier's timestamped verification markers and library ID. Keep milestones outside these directories. The migration backup is never rotated. Budget for complete copies, including a second temporary archive for restore testing; there is no incremental deduplication. Imports are best-effort regular files, not transactional intake. These four tiers do not include the legacy import directory, cache, logs, secrets, config, or RAGFlow (see the search stack above). Keep operational credentials separately.

`backups.env` may also set two paths for the weekly stack backup, as plain `KEY=/absolute/path` lines without quotes or `~`. A change applies to the next run, without a release:

- `RESEARCH_LIBRARY_SECRETS`: the operator's secrets file, by default `~/.config/research-library/secrets.env`. The snapshot units read `backups.env` too. The worker and the host do not: give them the same variable in a systemd drop-in, and `stack.sh` in its environment. `anrl` and the MCP launcher always read the default file of each login, so keep one there.
- `ANRL_BACKUP_STATE`: the root-only folder with the note of what a run stopped, by default `/var/lib/anrl-backup`. Keep it on the system disk, because recovery reads it at boot, when a data disk may be missing. To change it, stop `anrl-ragflow-backup.timer`, wait until `anrl-ragflow-backup.service` and `anrl-ragflow-recover.service` are inactive, check that the old folder has no `stopped` file, edit and start the timer.

An hourly point protects registry records only. It may reference files newer than the last full backup. Never blindly overlay it on an older archive. Whole-library recovery depends on a verified full snapshot. No scheduled offline native copy: stopping writers is required for `--include-native`. A full recovery must regenerate native data; previously withdrawn generations need operator review before re-extraction. Keep manual offline milestones where that history matters.

## Install/update

Run on fern01 with lingering enabled. Preview the installer build with `uv run research-library deploy --publish --dry-run --json`. Publish with `uv run research-library deploy --publish` from a clean checkout of the commit to release, as the operator with sudo. It builds the root-controlled `/opt/anrl/<rev>` (bundled Python, `venv/`, `ops/site_guard.py` from `scripts/site_guard.py`, skills, policy, `SETUP.md` and `SETUP.pyz`), installs the shared launchers in `/usr/local/bin`, switches `/opt/anrl/current`, installs the unit files and restarts `anrl-worker` and `anrl-host`. `/etc/anrl/config.yaml` is the single library config: every command, unit and MCP server reads it unless `--config` or `RESEARCH_LIBRARY_CONFIG` selects another, and no per-user `config.yaml` is read. If it is absent the script installs it from `config.example.yaml` (root-owned, group-readable, 0640) and stops before switching; set its paths and rerun. An existing file is never overwritten. The sibling `imports` of `library.home` must exist on the same primary volume. The operator owns the data root. Keep library data on the primary XFS volume. Save a separate private backup of configuration and acquisition state; snapshot tiers do not include them. Validate the UUIDs, NFS export, host, dataset, ID and paths in the storage profile before deploying. Worker and timers use the same pinned runtime, not the development tree. Upgrade both service files with the script when changing the release. If the release changes the schema, the script builds it and stops before switching. Then stop `anrl-worker.service`, the `anrl-snapshot@` timers and each user's `anrl-host.service`, [upgrade the library](deployment.md#upgrade-an-existing-library) with `/opt/anrl/<rev>/venv/bin/research-library upgrade-registry` and a `--backup` directory outside the snapshot tiers, and publish again; start the timers and the other users' hosts afterwards. Never run older incompatible code after a schema upgrade.

```bash
systemd-analyze --user verify ~/.config/systemd/user/anrl-*.service
# Ensure no leases or other fern01 worker; stop the transient migration unit if active.
systemctl --user enable --now anrl-worker.service
for t in hourly daily nfs-daily nfs-weekly; do
  systemctl --user start "anrl-snapshot@$t.service" || exit 1
  systemctl --user enable --now "anrl-snapshot@$t.timer" || exit 1
done
```

`ConditionHost` limits shared user units to fern01. The guard opens an existing primary registry read-only before initialization. A missing/wrong disk must fail, not generate a new library or backup on the root filesystem. Before `deploy --publish` switches the release, the guard of the new one also checks, read-only, that registry and acquisition ledger have the schema it needs; it also checks that each unit is active immediately after restart, not that they stay up. Guards run at service start, not continuously. Worker restart is automatic on failure. Persistent timers catch up a missed run, not every lost interval. Snapshot failures retry at the next calendar tick only, not in a restart loop. The start timeout is three hours; allow fifteen minutes for termination cleanup. Inspect failures and rerun a missed full tier manually rather than waiting a week. There is no external notification channel. Check freshness as well as timer activation:

```bash
systemctl --user list-timers 'anrl-snapshot@*'
systemctl --user status anrl-worker.service
journalctl --user -u 'anrl-snapshot@*.service' --since yesterday
```

Investigate repeated failures, low space, unexpected mount IDs or stale verification dates before pruning anything. A killed job may leave `.pending-anrl`. The next run reclaims only its own marked scratch directory under the tier lock. Investigate a mismatched or missing marker manually; do not remove published points. To pause, stop timers first and let in-flight snapshots finish. Do not disable the old home's relocation marker.

## Remote clients

Only for trusted members, each using their own login. The launcher executes the existing stdio server on fern01, directly there and over SSH elsewhere. No new listener, tunnel, remote database mount or workstation worker. A profile controls tool visibility, not authorization. The existing worker and host supervisor stay on fern01; run the optional supervisor under each participating UID with personal research settings.

1. Install the guarded release above on fern01 first. On a remote Linux client with `/usr/bin/python3` (3.8+) and `/usr/bin/ssh`, configure `fern01` for noninteractive SSH as yourself with a verified host key. Check `ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes fern01 true` succeeds with empty stdout. Shell startup messages on stdout break MCP.
2. For a single agent use [the standalone installer](anrl-setup.md#preview-apply-and-verify) from `/opt/anrl/current/SETUP.pyz` on fern01. It installs the launchers, registration, skills and optional policy; skip the manual installation commands below. For a custom checkout deployment instead run `uv run research-library deploy` once per distinct client HOME (fern01 and fern02 share one). This replaces only previous launcher files and writes `~/.config/research-library/client.toml` when absent; that file [selects the library host](deployment.md#choose-the-library-host-on-a-client). Verify and remove any obsolete release link yourself before installing; the installer refuses symlinks. Keep these files when switching `current`; rerun the installer for launcher updates. Do **not** relink MCP directly to the release. Register `$HOME/.local/bin/research-library-mcp` expanded to an absolute path, preserving all profile arguments. Existing registrations at that path need only a client restart. The general checkout installer is for local deployments.
3. Check `~/.local/bin/anrl doctor --json` for library ID `c160051cdf0498ceee6b6de2479beb25`, then run `~/.local/bin/anrl install-skills` (again after every release) and test `search_local` and a pinned `read_paper`. `anrl` also supports `search`, `get`, `status` and `install-skills`; arguments travel in process command lines, not suitable for secrets. Run administrative commands on fern01 only. SSH or preflight failure never selects a local library. After a disconnect, reconnect and recover outstanding submission receipts by ID before retrying.

Paths are on fern01. Use a private per-task subdirectory under an operator-approved import root for shared staging, or transfer completed files there using SFTP before submission. Only remove staged files after checking each acceptance receipt. Use `read_paper` for remote text; `pdf_path` does not transfer a PDF. Never mount the registry remotely.

To disconnect, stop clients and remove only the installed launcher registrations and files, `client.toml` and the skill copies that contain `.anrl-revision`. Roll back the library only with its matching offline backup and release.

## Deployment check — 2026-12-16 UTC

The migration branch was fast-forwarded into develop before creating the reliability branch. On fern01, `anrl-worker.service` replaced the transient `anrl-fern01-worker.service` with no live lease. User lingering was already enabled. All four timers were enabled and their next triggers inspected. No host reboot was performed. All four oneshot services ran against production; both full tiers restored 648 valid archive artifacts, zero unbound items. Initial daily and NFS weekly points: `20261216T090923Z` under their respective tiers. The NFS weekly run took about 196 seconds. After the interruption fix, hourly, daily and NFS daily jobs ran again; all seven registry digests were rechecked against their markers. The local daily import copy matched 224 source files. The migration snapshot and fern02 units were left intact.

For deployment smoke checks, compare `systemctl --user show anrl-snapshot@daily.service -p Restart -p TimeoutStopUSec` with `Restart=no` and `TimeoutStopUSec=15min`. The worker instead uses `Restart=on-failure`. To exercise interruption recovery without touching production, run `uv run pytest tests/unit/test_site_guard.py`.

## Restore

Every run uses SQLite online backup, checks integrity, foreign keys and identity, restores to an isolated empty directory, and for full snapshots rehashes archive and outstanding submissions. Only verified results are published by same-filesystem rename. `verified.json` records the registry BLAKE2b digest (project `storage.hash_file`), not a signature. Metadata and imports are auxiliary, not a guarantee of point-in-time filesystem state: a private or vanishing import is left out and `verified.json` then says `"imports": "partial"`.

For recovery, stop writers, timers and worker; keep the failed home. Select a verified **full** point. Recheck the registry digest, use `research-library restore SNAPSHOT --home EMPTY_HOME` (built beside that directory: its parent must be writable and have room), verify identity, integrity, survey inbox and `verify-archive` against an isolated configuration. Do not run a second worker or write to the production dataset from the rehearsal. Restore imports separately if needed. Check dataset ownership and fingerprint; reconcile or rebuild the derived index only if necessary. Review native withdrawals before `native backfill`. Switch one authoritative home only, update the pinned guard and config if paths change, then restart and validate doctor, worker and MCP before resuming writes.
