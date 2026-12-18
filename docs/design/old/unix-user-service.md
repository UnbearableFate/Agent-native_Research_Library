# Trusted Unix collaboration on one ANRL host

**Candidate implementation; host acceptance pending.** Baseline: `develop` at `cf40f9d`. This replaces the service proposal. CLI and MCP now check real and effective UIDs. `doctor --json` (library check) and `get_research_policy` expose `actor.uid` and a nullable `actor.login`. Registry schema 17 and acquisition format 3 store attribution. Never upgrade a running library. Follow the [offline procedure](../../unix-upgrade.md). See the [agent setup guide](../../anrl-setup.md).

An ordinary Linux account runs the existing CLI or stdio MCP process on the library host. It calls `Library` directly. Everyone uses the same local SQLite registry, archive, queue and existing worker. SSH merely starts the same command as the login user; all paths refer to that host. Do not mount SQLite on clients.

There is one code path, even for one user. No new server, socket, adapter, identity service, shared-mode flag, database proxy, alternate ledger, file transfer, user cache or tool family. Keep existing research workflows, tool names, skills, indexing, deduplication, budgets, checks, backup and recovery semantics. Only the four changes below are in scope.

**Trust boundary:** access to writable library files is membership in a trusted team. Everyone can read the research, including drafts, proposals, queries and task history. Normal commands protect personal records from accidental edits by others. Deep Research records are jointly maintained. Anyone with database write access can bypass those checks, change attribution or damage the queue. Attribution is not a security boundary or proof of authorship. Do not use this deployment for mutually untrusted accounts, confidential submissions or credentials that must be hidden from the processes that use them.

## 1. Separate host settings from personal settings

“Host” means configuration on disk, not another process. Keep `--config`, `RESEARCH_LIBRARY_CONFIG` and the existing default `~/.config/research-library/config.yaml` as selectors for **one library configuration**. A published launcher selects the same absolute host file for every member. A sole user can own that file. Never discover configuration in the working directory.

| Source | Contents | Rule |
| --- | --- | --- |
| [Host configuration](../../../config.example.yaml) | `library` including absolute storage paths, import roots and limits; `ragflow`, `embedding`, `parser`, `native` | Maintained by the operator, readable but not writable by other members. No user-home expansion for shared paths. |
| [Personal configuration](agents.example.yaml): `~/.config/research-library/user.yaml` on the executing host | `research`: workflows, providers, targets and budget; `agents`: models, effort and Scout concurrency | Private to that Unix user. These choices cannot change the library or redirect backends. |
| Existing secrets file or environment | Credentials needed by that process | Keep outside both YAML files. Supply each account with approved credentials where needed. Never copy another user's secrets or put them in MCP arguments. |

Load disjoint sections into the existing `Config` once per ordinary load. Keep the existing fresh policy checks in `authority.py`: validate the host file against its publisher and the personal file against the current UID, not both against the caller. Reject misplaced or retired keys. Verify the actual library identity independently of personal preferences. Keep workflow and provider checks. Missing personal settings must not block ordinary reads or implicitly enable managed research. A missing configured host file must not start an empty personal library.

**No operator approval switches for research operations.** Remove the entire `grants` section and its authorization checks and capability flags. Members and their agents may append shared dossier drafts, use their own working sets and use the managed acquisition query cache without separate approval. This changes the old default, even for one user. Drafts still require explicit confirmation to become confirmed research. Preserve ownership checks, evidence validation, cache consistency and capacity checks, token budgets and Scout limits.

**No project registration.** Remove `research.projects` and `--skill-project` throughout configuration, launchers, supervisor and task binding. Keep `project` as a data label in records, tool arguments, searches and task scope. Accept any valid new label without a config change. Default new work to `default` when omitted; an unfiltered search still spans projects. A label never grants access or selects an author.

Split the current combined YAML once: back it up privately, verify the intended library, discard `grants`, `research.library_id` and `research.projects`, and move the remaining `research` and `agents` settings to the original user's private file. Preserve all stored project labels and library IDs. Verify effective settings and the changed defaults before switching. Do not retain a second combined-config reader. The worker uses its own account's settings; it never loads another user's home to attribute a job.

## 2. Remove the account dependency

- `integrations/fern01_launcher.py` uses the executing login's home for personal settings only. Resolve the login home on the **executing** host, not the workstation. Use a common operator-published release and config, independent of the login home. Preserve clean environment, quoted arguments, verified SSH and failure without fallback. Never switch users or start a worker during user setup.
- `scripts/fern01.py` guards the existing mounts and identity. Use the configured library path and operator-supplied backup destinations. Keep machine, mount, library-ID and integrity checks. Keep private backup and worker checks with the operator; do not run an operator-only ownership check as each reader. Test a non-default account with unrelated home, library and backup paths. Update the launcher fixture, installation instructions and deployment examples with that change.
- Provision a setgid team directory (2770) and inherited group read/write via default POSIX ACLs on **library data only**. Keep executable releases, host config, private settings, credentials and backups outside member-writable trees. Keep a sole user's default private. A shared root is provisioned by the operator; do not open an existing private home automatically or recursively change users' homes.

Group membership alone is insufficient. The team root must have a default ACL before startup. Verify its entries and existing subdirectories offline: a second UID cannot `chmod` the first user's database. Preserve the provisioned root and existing file ownership. Create shared mutable directories with group inheritance and group write, mutable files with group read/write, and published originals with group read, never world access. Check actual modes after creation, including restrictive umasks, temporary files published by link/rename, SQLite journal/WAL/SHM files, locks, inbox, metadata, native extraction and acquisition state. Retain private modes for private data. Review owner-only assumptions in the existing ledger and staging checks, not just the registry. Do not solve this by disabling permission checks globally.

Use the existing import allowlist and stable capture. The submitting process reads a permitted host path as itself. The worker needs the accepted inbox bytes, not access to the submitter's home. Return the existing archive path; users read it directly. No extra upload directory or download command.

## 3. Identify the Unix user and attribute research

Use the process's real numeric UID (`os.getuid()`) at CLI/MCP entry. Reject mismatched real and effective UIDs. Never infer identity from `USER`, `HOME`, project, model, agent, request arguments or the worker's account. Resolve a login name for display when available; keep the numeric UID even if lookup fails. Do not recycle a UID with retained research without explicitly resolving ownership first.

| Data | Identity and behavior |
| --- | --- |
| Papers, aliases, versions, bytes, indexes and derived jobs | Keep global keys and reuse. A second submitter does not take ownership of a paper or create a second extraction. |
| Observations, annotations, searches and receipts, submissions and import jobs | Persist `owner_uid` on the originating record. Scope caller-chosen retry keys by UID. Keep globally unique generated IDs and existing payload checks. |
| Deep Research: `dossiers`, `dossier_citations`, `dossier_pins`, `research_reviews`, `research_review_links` | All five tables are shared for reading and contribution. Any member can append drafts, explicitly confirm revisions, record reviews and link exact inputs or resolutions under the usual validation rules. `dossiers.author_uid` and `research_reviews.author_uid` record the contributing Unix account only. No owner filter or UID in shared keys. |
| Novelty proposals, claims, evidence, assessments and reviews | Include UID in author-local series keys, head queries and dependent references. Record review authors separately from their targets. |
| Managed runs and usage | Add the initiator to the existing run and its reuse key. Resolve dependent records through that run. Control and resume the caller's own run; do not duplicate the scheduler or change accounting. |

Shared search and lists include all authors and show attribution. For a local name such as a submission ID, default to the caller; allow an explicit author UID only for reads where needed to distinguish names. Global IDs still resolve directly. For personal records, check ownership in the same transaction as the write. For shared dossiers, keep one revision sequence per `(label, kind)` across users. Check the expected latest revision inside the write transaction, reject stale appends and never overwrite history. Keep citations, inventory pins and review links tied to exact global IDs. See the [table inventory](unix-uid.md). Do not accept a caller-selected writer UID. Keep existing maintenance operations distinct from author edits.

For example, Alice and Bob can both submit `survey-1/item-1` with identical bytes. Each gets a distinct receipt and observations; the archive stores one copy. `worker.py` passes the persisted job identity through `survey_intake.handle_survey_import` to observations and notes, including retries after restart. The worker's UID never replaces either author. Shared index jobs need no personal namespace.

**Migration:** stop writers and the worker, back up the registry, existing acquisition state, configuration and data, and rehearse restore. Have the operator explicitly identify the previous sole author's numeric UID; never guess from the upgrade process. If authorship is mixed or unknown, stop for a mapping. Migrate existing tables and affected unique keys, references and pending jobs together while offline. Preserve IDs, retry behavior, revision history, pins, usage and content. Verify counts, integrity, foreign keys and representative reads before admitting writers. Prevent old writers from reopening the upgraded store. On failure restore the matched snapshot and old release before resuming; never discard later writes by silently restoring an old snapshot.

## 4. Onboard another user with the existing tools

Use the [agent guide](../../anrl-setup.md), not a new installer or management command. The operator supplies a trusted release, config, expected library ID, group access and existing worker. Each member registers `research-library-mcp` under their own account and uses the existing policy and skills. A login shell on the host and SSH stdio differ only in how the command is started.

## Acceptance before rollout

Track [review findings, regression cases and deletion gates](unix-review-carryover.md) against this design, not the abandoned server proposal.

1. Run the existing single-user suite with split settings. Compare tool lists, policy, search, pinned reading, intake, managed work and backups. Test that retired settings and the removed CLI flag are rejected. Start work with a new label and with no label, then verify filtering. Exercise draft saves, working sets and cache use without prior approval; verify a draft stays unconfirmed.
2. In a disposable Linux environment use two real member UIDs, a different worker UID and a nonmember. Test new and migrated stores, concurrent opens, restarts and new files created by each account. Verify the nonmember cannot access the store and members cannot alter host settings through personal YAML.
3. Repeat the identical submission example, including a worker restart. Test the same event ID, project, dossier label and task scope across users. Check shared discovery, correct ownership, independent retries, refused cross-user edits to personal records and unchanged global deduplication. Have Bob review and extend Alice's dossier. Verify both see the same history, credits, citations, pins and review links; a concurrent append against the old head must fail.
4. Test local and SSH launches without the original account or home. Check the same library ID and different UIDs. A bad path, wrong host or missing permission must fail without creating a replacement library. Rehearse migration and restore before touching live data.
