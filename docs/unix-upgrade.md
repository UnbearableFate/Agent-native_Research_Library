# Offline Unix upgrade and rollback

This is the one-time upgrade of a library from before Unix accounts (registry schema 15 or 16); later releases use [`upgrade-registry`](deployment.md#upgrade-an-existing-library). It is a release procedure, not permission to deploy. Use one Linux host and local SQLite storage. Team members can read and change the database directly; application attribution prevents mistakes, not tampering. Use separate personal libraries for confidential work. Never reuse a UID without resolving retained records.

## Prepare

1. Inventory every launcher, scheduled job, direct database writer, agent integration, worker and supervisor. Stop them and revoke access to the old release **before** switching. Retire old paths and credentials, including personal checkout registrations; a binary predating the schema guard cannot be fenced by a newer binary. Resolve leases, grants, pending operations and moves. Do not drop pending intake. Keep the former numeric UID and library ID from verified records, not current login or file ownership. Stop for a reviewed mapping if authorship is mixed or unknown.
2. With writers stopped, snapshot the complete library including journal files, inbox, archive, metadata, native files, `acquisition-v2`, session cache, external registry and imports, settings and release. Ordinary snapshots alone do not cover this. Keep private backups outside the team tree. Restore to a disposable isolated host at the same paths; verify database integrity, foreign keys, row counts, byte digests, task spend, version IDs, pins, recent reads and retry receipts. Rehearse the entire procedure there first.
3. Split the backed-up YAML manually. Put only library and backend settings in the [host file](../config.example.yaml). Use absolute paths, publish under trusted parents with operator ownership and no member write access. Transfer only `agents` and `research` to the previous user's [private file](design/old/agents.example.yaml), mode 0600. Discard the old grants section, project list and research library ID. Keep secrets separately. Agents can now stage drafts and use personal working sets without extra YAML permission switches. Confirmation remains explicit.

## Migrate once

For registry 15 or 16 and optional ledger format 2, use the matching source release on the **offline copy** as operator. For older releases first follow their supported upgrade path. For an empty new library skip the migration. Never invent the original UID.

```sh
uv run --frozen python -m scripts.upgrade_unix /etc/anrl/config.yaml "$EXPECTED_LIBRARY_ID" --previous-uid "$PREVIOUS_UID" --backup "$DIRECTORY"
```

`--backup` names a directory. The registry as it was is kept there, in a new folder named by the time. It does not replace the snapshot above. If the copy cannot be written, the script changes nothing. Nor does it if anything writes to the registry while it is copied (`registry_in_use`): find that program, then start again.

Registry 17 rebuilds keys and preserves historical relationships. Ledger format 3 keeps account IDs and usage; each new account is scoped by UID. These databases commit separately. On **any** error or interruption leave clients stopped, restore both from the same snapshot and verify before retrying. Never rerun against a partially upgraded store. For a pilot transfer, first upgrade a copy of the source and check that numeric UIDs represent the same people at both ends. Compare the same checks as before; verify previous records have the supplied UID, global derived jobs have none, and ownership of each import matches its receipt.

## Provision and verify

For a sole user retain private modes. For team use, provision a dedicated group and a separate data root owned by the operator. Example for a **new, empty** directory, run by the administrator:

```sh
install -d -o "$OPERATOR" -g "$TEAM" -m 2770 "$DATA_ROOT"
setfacl -d -m u::rwx,g::rwx,o::--- "$DATA_ROOT"
```

For an existing store, inspect paths, links and mount points offline. Apply that group, setgid mode and default ACL to each shared directory, 0660 to mutable data including SQLite files, locks and journals, and 0440 to immutable originals, inbox blobs and published native files. Keep scratch, personal files, backups, release and settings out of member-writable paths where private access is required. Do not recursively chmod a home or follow symlinks. A team deployment needs inherited group access even under umask 0077; group membership alone is insufficient. Check root traversal, import permissions and SQLite WAL/SHM access as each login. Do not expose storage over SSHFS.

Use the [fern01 procedure](fern01-reliability.md) on that host. Verify the library ID and `actor.uid` via the CLI and actual MCP registration under two different logins. Exercise the [acceptance checklist](design/old/unix-user-service.md#acceptance-before-rollout), including a third worker account, another nonmember and SSH, before rollout. Keep one library worker; only managed acquisition needs the existing per-user supervisor. If verification fails stop all writers and restore the matched release, data, configuration and integrations. After new writes, preserve them separately and reconcile before rollback. Never discard accepted research.
