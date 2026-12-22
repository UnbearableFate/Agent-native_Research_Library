# fern01 reliability (P0)

## Site configuration

The guarded SSH launcher and release script retain their historic filenames and fern01 defaults. Set `ANRL_HOST` (short hostname), `ANRL_ROOT` (release directory) and `ANRL_CONFIG` (absolute host YAML path) consistently on the release host and clients. The launcher passes the selected config as `RESEARCH_LIBRARY_CONFIG` through its clean environment. The release script also accepts `ANRL_BACKUPS_ENV` (defaults to backups.env beside the config) and renders the systemd templates under ops/fern01. Do not install raw templates. Use root-controlled absolute paths without whitespace for this deployment.

For a different host or configuration publish a root-owned, non-writable-by-others `storage.json` beside the YAML, based on [the original profile](../ops/fern01.json). Set both disk UUIDs, filesystem type, mount targets, NFS source and type, expected library identity and dataset. Optional `imports` selects the absolute staging directory checked and copied during daily backup. It defaults to the imports sibling of the library home. Configure trusted import paths separately in YAML. The bundled fallback profile applies only to the original host with the original config path. [WSL](wsl.md) uses its own user service and requires none of this storage topology.

## Original host


These are host-specific user units, not a generic installer. The primary library is on XFS under the configured `library.home` on `/mnt/sda`; the second XFS disk and NFS are independent backup destinations. The disks share a host; NFS is not necessarily off-site. Neither target is immutable. The shared home also contains fern02-only units: do not replace or start them on fern01.

## Schedule and recovery points (UTC)

| Timer instance | Schedule | Content | Recent copies |
|---|---|---|---|
| hourly | HH:05 | SQLite registry only on sdb | 48 |
| daily | 01:20 | Registry, metadata, archive including the pending survey inbox, supplementary imports on sdb | 14 |
| nfs-daily | 02:20 | SQLite registry only on NFS | 14 |
| nfs-weekly | Sunday 03:20 | Registry, metadata, archive including the pending survey inbox on NFS | 8 |

Set `ANRL_LOCAL_BACKUP` (absolute path on `/mnt/sdb`) and `ANRL_NFS_BACKUP` (absolute path on `/home`) in `/etc/anrl/backups.env`. Use existing private destinations outside the shared tree. Each tier has its own directory. Full tiers also retain the latest successful point in each of the last 8 represented ISO weeks and 12 represented months, without duplicating overlapping points. Rotation runs only after a successful new publication, using that tier's timestamped verification markers and library ID. Keep milestones outside these directories. The migration backup is never rotated. Budget for complete copies, including a second temporary archive for restore testing; there is no incremental deduplication. Imports are best-effort regular files, not transactional intake. The service does not archive the legacy import directory, cache, logs, secrets, config, or RAGFlow. Keep operational credentials separately.

An hourly point protects registry records only. It may reference files newer than the last full backup. Never blindly overlay it on an older archive. Whole-library recovery depends on a verified full snapshot. No scheduled offline native copy: stopping writers is required for `--include-native`. A full recovery must regenerate native data; previously withdrawn generations need operator review before re-extraction. Keep manual offline milestones where that history matters.

## Install/update

Follow the [offline upgrade](unix-upgrade.md). Run on fern01 with lingering enabled. Publish with `scripts/release_fern01.sh` from a clean checkout of the commit to release, as the operator with sudo. It builds the root-controlled `/opt/anrl/<rev>` (bundled Python, `venv/`, `ops/fern01.py` from `scripts/fern01.py`, skills, policy and `SETUP.md`), installs the unit files, switches `/opt/anrl/current` and restarts `anrl-worker` and `anrl-host`; `--no-switch` only builds. `/etc/anrl/config.yaml` is the single library config: every command, unit and MCP server reads it unless `--config` or `RESEARCH_LIBRARY_CONFIG` selects another, and no per-user `config.yaml` is read. If it is absent the script installs it from `config.example.yaml` (root-owned, group-readable, 0640) and stops before switching; set its paths and rerun. An existing file is never overwritten. The sibling `imports` of `library.home` must exist on the same primary volume. The operator owns the data root. Keep library data on the primary XFS volume. Save a separate private backup of configuration and acquisition state; snapshot tiers do not include them. Validate the UUIDs, NFS export, host, dataset, ID and paths in the storage profile before deploying. Worker and timers use the same pinned runtime, not the development tree. Upgrade both service files with the script when changing the release. Never run older incompatible code after a schema upgrade.

```bash
install -m 600 ops/fern01/* ~/.config/systemd/user/
systemctl --user daemon-reload
systemd-analyze --user verify ops/fern01/*
# Ensure no leases or other fern01 worker; stop the transient migration unit if active.
systemctl --user enable --now anrl-worker.service
for t in hourly daily nfs-daily nfs-weekly; do
  systemctl --user start "anrl-snapshot@$t.service" || exit 1
  systemctl --user enable --now "anrl-snapshot@$t.timer" || exit 1
done
```

`ConditionHost` limits shared user units to fern01. The guard opens an existing primary registry read-only before initialization. A missing/wrong disk must fail, not generate a new library or backup on the root filesystem. Guards run at service start, not continuously. Worker restart is automatic on failure. Persistent timers catch up a missed run, not every lost interval. Snapshot failures retry at the next calendar tick only, not in a restart loop. The start timeout is three hours; allow fifteen minutes for termination cleanup. Inspect failures and rerun a missed full tier manually rather than waiting a week. There is no external notification channel. Check freshness as well as timer activation:

```bash
systemctl --user list-timers 'anrl-snapshot@*'
systemctl --user status anrl-worker.service
journalctl --user -u 'anrl-snapshot@*.service' --since yesterday
```

Investigate repeated failures, low space, unexpected mount IDs or stale verification dates before pruning anything. A killed job may leave `.pending-anrl`. The next run reclaims only its own marked scratch directory under the tier lock. Investigate a mismatched or missing marker manually; do not remove published points. To pause, stop timers first and let in-flight snapshots finish. Do not disable the old home's relocation marker.

## Remote clients

Only for trusted members, each using their own login. The launcher executes the existing stdio server on fern01, directly there and over SSH elsewhere. No new listener, tunnel, remote database mount or workstation worker. A profile controls tool visibility, not authorization. The existing worker and host supervisor stay on fern01; run the optional supervisor under each participating UID with personal research settings.

1. Install the guarded release above on fern01 first. On a remote Linux client with `/usr/bin/python3` (3.8+) and `/usr/bin/ssh`, configure `fern01` for noninteractive SSH as yourself with a verified host key. Check `ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes fern01 true` succeeds with empty stdout. Shell startup messages on stdout break MCP.
2. Run `integrations/install-fern01.sh` once per distinct client HOME (fern01 and fern02 share one). This replaces only previous launcher files. Verify and remove any obsolete release link yourself before installing; the installer refuses symlinks. Keep these files when switching `current`; rerun the installer for launcher updates. Do **not** relink MCP directly to the release. Register `$HOME/.local/bin/research-library-mcp` expanded to an absolute path, preserving all profile arguments. Existing registrations at that path need only a client restart. The general checkout installer is for local deployments.
3. Check `~/.local/bin/anrl doctor --json` for library ID `c160051cdf0498ceee6b6de2479beb25`, then test `search_local` and a pinned `read_paper`. `anrl` also supports `search`, `get` and `status`; arguments travel in process command lines, not suitable for secrets. Run administrative commands on fern01 only. SSH or preflight failure never selects a local library. After a disconnect, reconnect and recover outstanding submission receipts by ID before retrying.

Paths are on fern01. Use a private per-task subdirectory under an operator-approved import root for shared staging, or transfer completed files there using SFTP before submission. Only remove staged files after checking each acceptance receipt. Use `read_paper` for remote text; `pdf_path` does not transfer a PDF. Never mount the registry remotely.

To disconnect, stop clients and remove only the installed launcher registrations and files. Roll back the library only with its matching offline backup and release.

## Deployment check — 2026-12-16 UTC

The migration branch was fast-forwarded into develop before creating the reliability branch. On fern01, `anrl-worker.service` replaced the transient `anrl-fern01-worker.service` with no live lease. User lingering was already enabled. All four timers were enabled and their next triggers inspected. No host reboot was performed. All four oneshot services ran against production; both full tiers restored 648 valid archive artifacts, zero unbound items. Initial daily and NFS weekly points: `20261216T090923Z` under their respective tiers. The NFS weekly run took about 196 seconds. After the interruption fix, hourly, daily and NFS daily jobs ran again; all seven registry digests were rechecked against their markers. The local daily import copy matched 224 source files. The migration snapshot and fern02 units were left intact.

For deployment smoke checks, compare `systemctl --user show anrl-snapshot@daily.service -p Restart -p TimeoutStopUSec` with `Restart=no` and `TimeoutStopUSec=15min`. The worker instead uses `Restart=on-failure`. To exercise interruption recovery without touching production, run `uv run pytest tests/unit/test_fern01.py`.

## Restore

Every run uses SQLite online backup, checks integrity, foreign keys and identity, restores to an isolated empty directory, and for full snapshots rehashes archive and outstanding submissions. Only verified results are published by same-filesystem rename. `verified.json` records the registry BLAKE2b digest (project `storage.hash_file`), not a signature. Metadata and imports are auxiliary, not a guarantee of point-in-time filesystem state.

For recovery, stop writers, timers and worker; keep the failed home. Select a verified **full** point. Recheck the registry digest, use `research-library restore SNAPSHOT --home EMPTY_HOME`, verify identity, integrity, survey inbox and `verify-archive` against an isolated configuration. Do not run a second worker or write to the production dataset from the rehearsal. Restore imports separately if needed. Check dataset ownership and fingerprint; reconcile or rebuild the derived index only if necessary. Review native withdrawals before `native backfill`. Switch one authoritative home only, update the pinned guard and config if paths change, then restart and validate doctor, worker and MCP before resuming writes.
