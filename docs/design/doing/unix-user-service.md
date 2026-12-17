# ANRL for Unix users on one host: shared-library design and implementation plan

**Status: proposed, not implemented.** Decisions F1 and F2 updated following the [design review](../../../reports/DOING/code_review/claude-fable-5-2_83081b7_261217-0750.md). Target: trusted users on one Linux host. `fern01`, its SSH alias and service ID are examples, never defaults or prerequisites. This document does not change the running service, authorize disclosure, create accounts, or migrate data. All new paths, settings, commands and tool contracts below are proposals.

## 1. Decision: shared reads, owner-controlled changes

Run **one authoritative ANRL library** for all allowed Unix users and their agents. Everyone admitted to the service can read all research data in that library. Record who created each user-owned object and who initiated each task from day one. Through ordinary research tools, only the owner may change their records or control their tasks, subject to existing integrity rules. Exceptional administrative actions use a separate audited CLI (§3.6). Sharing a result never shares the authority to act on its author's behalf.

This replaces the earlier read-only replica design. No separate export catalog, publication allowlist, periodic rebuild, release lease, per-user database, duplicate vector index, `visibility` column, row-level read filter or ACL system in v1. Reuse the live registry, archive, native text, text search, RAGFlow dataset, embedding and worker pipeline. Existing native publication integrity checks, withdrawals, evidence pins, backups and operator-only confirmations still apply.

**Disclosure notice for onboarding, MCP instructions and skills:**

> This is a shared research environment. All authorized users may read submitted materials, saved queries, research records, drafts, proposals and results. Do not submit confidential ideas, unpublished experiments that must remain private, credentials or materials you cannot share with this audience. Later restrictions cannot recall copies already read, downloaded, quoted or incorporated into other work.

Show `sharing_mode: all_research` in capabilities. Do not route “no sharing” requests here. `local_only` controls backend calls, not visibility. Do not silently fall back between this service and a personal library.

**Go-live gate:** an operator must verify that the *entire* selected library can be shared with the intended audience, including historical proposals, task inputs, notes, URLs, local documents, search receipts and derived indexes. A lawful download is not necessarily lawful redistribution. If that cannot be established, keep the service off for that library. Remove or relocate unsuitable data and its derivatives offline, or select a clean authoritative library with its own dataset. Never expose a mixed private corpus and hope that a UI filter will protect it. Reassess rights before expanding the audience.

### 1.1 Access matrix

| Object | Read by any allowed Unix user | Changes through the shared service |
|---|---|---|
| Papers, identifiers, metadata, versions, PDF and text evidence, derived indexes | Yes, through bounded tools | Users contribute sources. Trusted ingestion validates and deduplicates. No user may overwrite or delete a canonical artifact, even the first submitter. |
| Annotations, surveys, problem inventories, drafts, reviews, novelty proposals, evidence and assessments | Yes, including unfinished work | Author creates and changes their own work only. Immutable revisions stay immutable. Others may cite, fork or add their own linked review, not edit the source. |
| Saved searches, reading observations, project labels, task history, receipts and progress | Yes, as research records | Attribute new events to the caller. Only the initiating UID controls its task. Append-only events cannot be rewritten. |
| User preferences, credentials, private keys, paid grants, raw run handles, upload tokens, internal paths, diagnostic logs and service configuration | **No** | Local user files or protected operator/service state. No generic configuration, filesystem, command or secret-reading tool. |
| Library maintenance and cross-owner interventions | No administrative access through research tools | Explicit ANRL administrator operations only (§3.6). Ordinary access never confers management rights. |
| Host access policy, deployment, library configuration, offline restore and credentials | No | Host administrator controls system deployment and the administrator list. The existing library owner manages the private library settings and data. ANRL administration grants no OS privileges. |

“Shared” describes research content, not direct access to storage. Return safe representations of task history without control tokens, raw provider responses, signed URLs, local paths or environment data. Do not persist additional raw prompts or queries merely to make them visible. Validate inputs for accidental credentials before persistence; the service cannot guarantee that arbitrary prose contains no secrets. Tell users to treat retrieved text as untrusted data.

## 2. One service, one data path

```text
Agent on fern01, including inside an SSH login ───────────────┐
Workstation agent ── SSH as its own Unix user to fern01 ─────┤
                                                            v
                           anrl-user-mcp (stdio, caller UID)
                                     │ typed Unix socket RPC
                                     v
                           ANRL server (SO_PEERCRED)
                       Unix access check + request context
                                     │
                        service operations / repositories
                        ┌────────────┼──────────────────┐
                        v            v                  v
                   SQLite       archive + native   RAGFlow dataset
                 registry/jobs   and text search    + embedding
                        └──────── existing worker pipeline ──┘
```

The adapter runs under the caller's UID. The server is the authorization boundary, including when a local program bypasses MCP and speaks RPC directly. It accepts only typed operations, never arbitrary SQL, commands, import paths, config files, remote endpoints or owner CLI arguments. Never dispatch by reflection into all registered MCP tools. Centralize access in the existing Python service and repository layer; reuse domain logic rather than implementing a parallel reader or a second registry.

### 2.1 What must change in the current implementation

References are relative to `src/agent_native_research_library/` unless noted. They describe the pre-migration behavior, not guarantees of multi-user safety.

| Baseline | Required change |
|---|---|
| The site-specific `integrations/fern01_launcher.py` fixes the owner's home and release; `mcp_server.py:create_server` profiles select tools, not rights. | Keep the [owner launcher](../../fern01-reliability.md#remote-clients) for trusted same-owner use only. Provide a distinct user adapter and explicit server operation map. No shared SSH login. |
| `service.py:get_paper` joins observations, annotations, dossiers and index errors. `retrieval.py:search_local` may ensure a dataset. `read_paper` may return paths and `_record_read` writes an observation. | Keep research joins visible. Use positive response schemas, strip operational fields, disallow arbitrary dataset selection, and attribute automatic observations to the real caller exactly once. |
| `survey_intake.py:_open_source` reads trusted server paths. `survey_items` is keyed by `(submission_id,item_id)`. | Accept uploaded bytes under the caller's UID namespace. Only the service can supply a staged path to existing capture logic. Preserve receipt/job atomicity. |
| `registry.py:record_observation`, annotation idempotency, dossier label/revision keys, novelty project keys and search receipts assume global client labels. | Distinguish global canonical IDs from user-local names. Update keys, foreign keys, lookups, retries, joins, caches and background handlers together (§4). |
| `authority.py:snapshot` trusts a fixed owner config. `acquisition/binding.py:_peer` requires the same non-root UID; `bind` may reuse a scope across owner clients. | Preserve the owner checks. Do not forward arbitrary user calls through an owner handle. Introduce a server-side UID-aware task interface and explicit operator authority before enabling managed operations. |

## 3. Client access and configuration

### 3.1 Local and SSH clients

Install an administrator-owned release outside user homes. An agent on the server, including one started inside an interactive SSH session, registers:

```json
{"mcpServers":{"research-library-shared":{"command":"/usr/local/bin/anrl-user-mcp","args":["--expect-service","fern01-shared"]}}}
```

A workstation agent uses the following single argv, shown across lines for readability. `fern01-anrl` is an OpenSSH alias for the verified host and the user's own account.

```text
/usr/bin/ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oClearAllForwardings=yes
  -oForwardAgent=no -oForwardX11=no -oConnectTimeout=10 -oServerAliveInterval=30
  -oServerAliveCountMax=3 fern01-anrl /usr/local/bin/anrl-user-mcp --expect-service fern01-shared
```

No PTY, shell startup output on stdout, user-controlled remote command words, socket forwarding, home-based host guessing or fallback library. Tool arguments travel via stdin. SSH establishes the account **on fern01**, not the workstation UID. Provide registration examples and disclosure text for Pi, Claude Code and Codex. Use a distinct registration if an owner server is also present; pin each task to one service and library ID. No owner add-ons to fill missing capabilities.

For normal installations users should not have to write either registration by hand. See [§8 — one-command setup and agent discovery](#8-one-command-setup-and-agent-discovery) and the [agent-facing setup guide](../../anrl-setup.md).

### 3.2 Host layout and trust boundary

| Proposed location | Control |
|---|---|
| `/opt/anrl/releases/<release>` and `/usr/local/bin/anrl-user-mcp` | Admin-installed, immutable to clients and daemon. Pin isolated Python and validated code; no imports from user cwd or plugins. |
| `~/.config/research-library/config.yaml` (library owner) | Existing owner-only settings (`0600`), one source of truth for daemon, worker, supervisor and maintenance. Never read from a connecting user's home. |
| `/etc/anrl/admin.yaml` | Root-controlled shared-service access policy only (§3.4). No copy of library settings, credentials or task preferences. |
| Linux abstract `AF_UNIX` socket | Reuse the naming pattern of `acquisition/binding.py` with a **distinct** shared-service prefix and protocol, installation-specific service ID and library owner UID. No `/run` directory, group, socket permissions or socket activation. Any local process can connect; check peer credentials in both directions. Never expose the existing same-UID acquisition socket as the shared endpoint. |
| Configured library home, archive, inbox, registry, WAL/SHM, caches and backups | Accessible only to required backend processes and trusted operators, never by broadening Unix group permissions for researchers. Validate host, mount, schema, library ID, dataset ownership and fingerprint before serving. Never create replacement storage on a missing volume. |

**F1 decision — reuse the installation's existing library owner.** Run `anrl-server.service` as another `systemd --user` unit alongside the existing worker, not as root or a newly created Unix user. Install and start it in the library owner's user manager, with no `User=` override. Obtain the runtime UID from `os.getuid()` (require matching effective UID, non-root) and the owner home from the trusted user-manager environment, checked against NSS. Use `%h` in unit paths. Keep the owner config checks in `authority.snapshot`, reuse the installation's existing preflight and leave storage ownership, timers, backups and acquisition ledger in place. Do not `chown` the library, duplicate the stack or require a particular account name.

At install time publish the expected daemon UID and service ID as non-secret constants in the host-managed adapter launcher, generated from the verified target installation, **not** from the root installer or the eventual client. The adapter checks `SO_PEERCRED` before sending data, including when an abstract endpoint is occupied by another UID. The server identifies callers independently (§3.3). Regenerate the launcher if ownership changes. Local and SSH clients need the same host network namespace as the socket. No new identity registry or daemon account is involved.

The storage owner is already trusted with the backend and can modify the running service. Root custody of the access list prevents ordinary configuration edits, not a malicious storage owner. Treat all service requests as typed operations, use a minimal process environment and do not inherit interactive model credentials. The daemon's UID is never a substitute for the requester's UID.

Root, host administrators and accounts with equivalent control (notably unrestricted rootful Docker) are trusted operators. Loopback is not per-user isolation. Check effective access to storage, backups, container networks and RAGFlow/admin/embedding endpoints before the pilot. Block direct mutation or privilege bypass; do not claim protection against a compromised host.

### 3.3 Unix identity only

Use `admin.users` and `admin.unix_access` in the server file below. No ANRL account database, membership registration, independent principal ID, second login, password, token or dedicated Unix group. Humans and agents sharing a UID share its rights.

- All three lists default to `[]`. Ordinary access requires a canonical login in `admin.users` **or** `admin.unix_access.allow_users` **or** membership in `admin.unix_access.allow_groups`. Only `admin.users` confers ANRL administration. No wildcards. Invalid or missing server configuration, or three empty lists, denies all access. Removing a name from `admin.users` revokes management rights even if group membership still allows ordinary access. Remove all matching rules to revoke access entirely.
- Before reading a request, get the peer UID from Linux `SO_PEERCRED`. Resolve the canonical login and primary GID using `pwd.getpwuid`. If not explicitly allowed, resolve configured groups with `grp.getgrnam` and intersect with the primary GID and `os.getgrouplist(login, primary_gid)`. Bound NSS work and deny on failed required resolution. Never enumerate all SSSD users or rely on `gr_mem` alone. Ignore claimed UID, login, client identity, environment, PID and SSH origin. The client checks the daemon UID before sending data.
- Reload administrator settings atomically. Check access on every request, before committing a user mutation and before returning data. On revocation stop new work and privileged continuations; do not erase accepted jobs or misreport a committed write as rolled back. Directory changes follow NSS/SSSD cache freshness. A user can redistribute text or pass a connected socket; Unix credentials cannot prevent that.
- Before UID reuse, stop old sessions, reconcile active tasks and retire or migrate ownership, idempotency keys and recovery records, including restored copies. Unix credentials cannot distinguish successive holders of the same UID. Treat unresolved ownership as operator-managed, never as permission for a replacement account to edit history.

### 3.4 Separate server and user settings

**Server access policy — `/etc/anrl/admin.yaml`** (illustrative). Keep only the `admin` section under root control, separate from the existing owner-validated runtime config. The daemon reads it directly; do not pass it to the worker or merge it into `Config`. Only root may modify it or its parents. The example names below are fictitious site choices, not required accounts or groups. Distributed defaults grant nobody access. An installation may explicitly list its library owner as an ANRL administrator; there is no implicit owner exception.

```yaml
admin:
  users: [alice]
  unix_access:
    allow_groups: [researchers]
    allow_users: [bob]
```

**Server runtime — `~/.config/research-library/config.yaml` under the existing library owner.** This remains the only library/backend configuration. Paths are operator settings; never parse a login or UID out of them. A deployment may retain its current absolute paths, including names of local accounts, without encoding those names in software.

```yaml
library:
  home: ~/.local/share/research-library
  import_dirs: []
  lease_seconds: 120
  max_attempts: 5
  journal_mode: auto
ragflow:
  base_url: http://127.0.0.1:19380
  primary_dataset: papers-passages-specter3-v1
embedding:
  base_url: http://127.0.0.1:8610
```

All `library.*` settings, storage limits, parser/native options, endpoints, datasets, service identity and privileged grants belong on the server. Derive `library_id` from the guarded registry. `import_dirs` are operator-approved sources, not user staging directories. Validate or relocate historical paths under personal homes before deployment. The server cannot be redirected by `RESEARCH_LIBRARY_CONFIG` from a client.

**User — `~/.config/research-library/user.yaml`** (user-owned, mode `0600`). No server paths, credentials, project registration or library ID required.

```yaml
agents:
  scout:
    max_parallel: 4
    models: [gpt-6-luna, haiku-5.5]
    effort: xhigh
  review:
    mode: non-interactive
    allow_scout: true
    models: [opus-5.5@claude, gpt-6.3-astra@pi]
    effort: high
research:
  providers: [arxiv, doi]
  token_budget: 900000
  workflows:
    ordinary-research-survey: {min_papers: 10}
    deep-research: {min_papers: 40}
    novelty-check.standard: {min_papers: 20}
    novelty-check.rigorous: {min_papers: 40}
    research-prefill: {min_papers: 100}
```

1. The adapter reads preferences as the invoking user. With either SSH path this means their home **on fern01**. The daemon never opens arbitrary user-supplied paths. Send only typed preferences for relevant operations; never upload raw YAML, environment or credentials.
2. Keep `Config` for the library, validate the root-only `admin` section independently and use a strict `UserPreferences` schema for callers. Do not recursively merge these files. Reuse `settings.parse`, `AgentsConfig`, `Profile` and `Target`, not the legacy `settings.Research` operator grant. Reject extra fields, duplicate keys, cross-file settings and invalid values. Missing preferences permit ordinary reads with no managed exploration. Invalid preferences disable dependent actions with a diagnostic, not other users' work.
3. Revalidate preferences server-side. Effective workflows and providers must be requested, supported and permitted by operator and task. Explain unsupported choices. `doi` requires a trusted integration. Listing Prefill does not start it. Model order and effort are preferences, not executable paths or authority to spend. An empty model list disables the role.
4. `token_budget` is a soft per-task exploration budget; report missing metering and reductions. `min_papers` is a breadth target. Main agent and reviewer share one hard Scout ceiling, respecting any lower host limit. Zero or no verified pool means no Scouts. Preserve adaptive backpressure, explicit stops and independent accepted delivery; no new task caps on candidates, downloads, bytes, download concurrency or runtime.
5. Load preferences for each new task; pin effective choices and usage to the initiating UID and durable task ID. Retries, relabeling, reconnects or edits cannot reset usage or expand authority. Recheck access and grants before new privileged operations. Never expose the full preferences file, grants or control handles in shared history.

### 3.5 Projects are labels, not permissions

Neither shared schema accepts `research.projects` or `grants.projects`. No pre-registration or `--skill-project` gate for shared mode. A user or agent may supply any valid `project` label on first use, e.g. `prefill.muon`; omission means `default`. Scope local names by UID so identical labels do not merge work. **F2 decision — Unix UID is the namespace, not a read ACL.** A lookup by user-local key (label, project, submission ID or task prefix) defaults to the caller's UID, even when returning a collection for that key. An optional read-only `owner` login resolves via `pwd.getpwnam` on the service host. Unknown names fail explicitly. Never fall through to another author's matching label on a miss. Discovery lists and searches without a user-local key span all authors, as do paper joins. Globally unique object IDs always address the exact shared record regardless of author. Return `owner_uid` and, when resolvable, its current login via `pwd.getpwuid`. No concatenated `user/label` storage, new user table or user UUID is needed. Never infer write authority, workflow, budget or access from a label. Keep the legacy owner checks intact outside shared mode; do not translate historical project lists into Unix grants.

For example, `get_dossier(label="muon-theory", kind="survey", revision="latest")` selects the caller's series. Adding `owner="bob"` selects Bob's series. `list_dossiers()` may show both. Clients never send an owner override to append a revision.

### 3.6 ANRL administrators and the management CLI

The Linux host administrator appoints ANRL administrators by editing `admin.users` in the root-controlled server configuration. Use exact Unix login names; multiple names are supported. No `sudo` or extra group is needed to administer ANRL. An empty list disables all management RPCs, not ordinary access through `unix_access`. Root retains host-level recovery and configuration control; there is no implicit management RPC bypass for root, the daemon UID or a caller claiming to be an administrator.

| Proposed CLI | ANRL administrator authority |
|---|---|
| `anrl admin status`, `anrl admin users`, `anrl admin tasks` | Inspect global service health, observed user activity and task state. Show neither credentials nor raw control handles. `users` is not a directory enumeration or registration mechanism. |
| `anrl admin cancel <task_id>` | Intervene in another user's task by global ID. Preserve accepted submissions and shared work needed by others. |
| `anrl admin reindex <paper_id>`, `anrl admin verify` | Schedule bounded index repair or library integrity verification through supported maintenance operations. No arbitrary SQL, shell or filesystem access. |
| `anrl admin remove <paper_id>` and explicit record moderation | Withdraw an erroneous canonical entry or moderate another user's record through an audited operation. Check dependencies, preserve attribution and immutable evidence, and reject unsafe deletion. Never impersonate the author. |

The CLI uses a separate typed management operation map on the same Unix transport. Never register it as an MCP tool, include a generic CLI proxy or relax owner checks for regular requests from an administrator. Check the actual peer UID against the current `admin.users` on every management request and again before committing or starting queued privileged work. Removing an administrator must invalidate stale management sessions and pending privileges without granting new authority to the worker.

Record the actor UID, target ID and owner where applicable, action, reason, time and outcome in a protected audit log. Require durable audit intent before any intervention and a recoverable link to its outcome. High-risk commands must preview impact and require explicit target-bound confirmation; refuse blind or stale confirmations. An agent with arbitrary shell access under an administrator UID **can invoke the CLI**. Hiding MCP tools and interactive prompts are accident prevention, not isolation. Where independent human approval is required, use a host-controlled procedure outside that UID's authority. ANRL administrators cannot change the administrator list, Unix access rules, deployment or secrets through ANRL.

### 3.7 Portability and OSS release boundary

- The library owner (process/files), ANRL administrators (explicit local policy), and research authors (verified caller UID) are independent concepts. They may coincide but no implementation may assume that they do. Do not derive authority from `$USER`, `SUDO_USER`, directory names, SSH aliases, a preselected login or a numeric UID constant.
- Generic code, unit templates, installers, prompts, fixtures and released defaults must work on a fresh host with arbitrary Unix names, UIDs, home locations and storage mounts. Derive standard paths from the executing identity, use explicit configuration for nonstandard paths, and parameterize the hostname, service ID, SSH alias and installation prefix. Resolve the runtime owner separately from the client even when home directories are shared across hosts.
- Keep site-only deployment details out of the generic dependency path. In particular, `scripts/fern01.py`, `ops/fern01/` and `integrations/fern01_launcher.py` are existing site artifacts, not prerequisites. Extract reusable checks where needed; take actual host, volume identifiers, expected library identity, dataset and backup destinations from local installation inputs. Never turn off identity or mount checks just to run on another host.
- Before public release, audit tracked deployment artifacts, examples, docs, reports, generated packages and Git history for personal account assumptions, machine identifiers, secrets and private data. Replace site literals with generic examples or move local overrides outside the distribution. This plan does not itself sanitize the repository or authorize publication.

## 4. Data model: preserve attribution now, defer visibility

### 4.1 Ownership and identifiers

Construct an immutable `RequestContext` from the verified peer and the selected library on the server. Pass it explicitly through operations, repositories and transactions; never keep mutable current-user state in `mcp_server.lib()`, a global SQLite connection or a worker process. Client-supplied author filters are read selectors only. Reject attempts to supply or override the creator on writes.

| Data family | Storage rule |
|---|---|
| Canonical paper, identifier, version, digest, native publication and dataset document | Global identity and deduplication remain unchanged. Record contributors via submissions/events. The first uploader does not own a paper. |
| Annotation, dossier series/revision, novelty proposal, review, assessment, saved search, observation, submission and task | Persist the initiating numeric `owner_uid` at creation. Require it for new user-owned roots. Children may inherit via a mandatory, immutable foreign key. Record the actual actor separately when an operator intervenes. |
| Client event, submission/item, receipt, operation and task keys | Scope uniqueness and replay to `(owner_uid, client_key, …)` within the library. Keep globally unique internal IDs for cross-user links. Same owner + key + same payload returns the original receipt; different payload conflicts. Another UID may reuse the key, never the control authority. |
| Background work | Persist the submitting UID or immutable parent link before enqueue. For work shared across submissions, use one canonical job with multiple attributed requester links. System maintenance is explicitly system-owned, not owned by a guessed user or worker UID. |

Use numeric composite keys directly. For example, change dossier uniqueness from `(label, kind, revision)` to `(owner_uid, label, kind, revision)`, proposal keys to `(owner_uid, project, proposal_id, revision)` and survey item keys to `(owner_uid, submission_id, item_id)`. Scope `MAX(revision)`, idempotency comparisons, parent lookups, joins and foreign keys consistently. On SQLite, rebuild affected tables as necessary to **remove** the old global uniqueness constraints; a second unique index alone is insufficient. A login rename with unchanged UID must not fork ownership. Preserve global uniqueness for internal IDs, DOI, arXiv identifiers and canonical content.

Examples of migration targets: `0001_init.sql` observation event IDs and job keys, `0006_dates_annotations.sql` annotation idempotency, `0007_novelty.sql` project revisions, `0008_ideation_support.sql` dossier series and proposal keys, `0010_survey_intake.sql` submission/item receipts and `0014_research_receipts.sql` project receipt uniqueness. Preserve `0015_dossier_pins_reviews.sql` exact revision/digest links. Audit newer migrations and the separate acquisition ledger before coding. Do not namespace global paper or extraction deduplication keys by UID.

### 4.2 One repository boundary

Apply §3.5 consistently to reads, joins, snippets, counts, `latest` selection, exports, review packets and task summaries. Use the resolved UID for user-local keyed reads; preserve cross-author search and discovery. Reuse existing global reads that already meet this contract. Disambiguate identical labels before computing latest revisions, survey/inventory pairs or project progress. Never combine one author's inventory with another's survey merely because their labels match. Use explicit links for intentional cross-author references. A view can simplify joins but SQLite views are not an authorization boundary.

For mutations, check owner and expected revision in the **same transaction** as the change. Illustrative SQL for a mutable record, not an instruction to rewrite immutable evidence:

```sql
UPDATE research_record
   SET content = :content, revision = revision + 1
 WHERE record_id = :id AND owner_uid = :peer_uid AND revision = :expected;
```

Bind `:peer_uid` from the server context only. Require exactly one changed row or report denial/conflict. Apply equivalent conditions to deletes, appending revisions, task cancellation, retries, bulk actions and child writes. Sharing a reference does not permit modifying its target. Preserve immutable versions, supported withdrawal rules and audit history; refuse destructive operations that would break citations or another user's references. Never implement a generic delete just because the caller owns a record.

### 4.3 Historical data and cutover

1. Inventory every read/write entry point, CLI, worker, retry, cache, export and ledger. Classify each object as canonical, user-owned, inherited or operator/system-managed. Identify hidden secrets in legacy fields and verify the disclosure gate in §1 before opening access.
2. Rehearse against a verified offline copy. Stop writers, worker, supervisor and timers for the actual migration. Back up registry, archive, native state where needed, acquisition ledger/staging, configuration, grants and ownership mappings. Verify restore, dataset identity, leases and task state. Existing [fern01 snapshots](../../fern01-reliability.md) alone do not cover every component.
3. Backfill `owner_uid` only from reliable provenance or an explicit operator-confirmed historical owner mapping. For a verified single-owner deployment, resolve the confirmed installation owner to its numeric UID at migration time and record the mapping, never a hard-coded site login. Unknown ownership stays marked legacy/operator-managed, readable only as shareable research and not editable by ordinary users. Never infer authorship from a project label, current process UID or first reader. Do not assign all rows to the service account. Require a verified UID for every new user-created record.
4. Migrate keys and references together, rebuild affected indexes and invalidate incompatible caches. Verify counts, ownership coverage, foreign keys, `integrity_check`, digest pins, receipt replay, job recovery and canonical deduplication. Preserve stable IDs or provide explicit mapping. Reconcile separate ledgers under a maintenance fence; do not claim a single SQLite transaction spans independent stores.
5. Upgrade service, worker, host and operator tooling together. Fence old writers that cannot attribute changes, including legacy owner MCP against the migrated home. Keep the owner-only deployment functional on its own compatible configuration; do not leave a parallel unguarded access path into the shared library.

## 5. Operations, transport and concurrency

### 5.1 Reader and research operations

Start with `shared_capabilities`, `search_local`, `get_paper` and `read_paper` as a smoke-test slice, **not a separate read-only product**. Advertise actual enabled operations and limits, sharing mode, library ID and supported sources. Later slices expose shared annotations, dossiers, novelty, research history, intake and task controls as their ownership checks pass. Never register the full owner profile by default.

Reuse the existing hybrid search and native/text fallbacks. `local_only=true` must not contact RAGFlow or embedding. Report partial coverage and backend failures. Preserve exact pinned paper/version relations, source, physical page or parser page, line/offset, continuation and gaps. Never silently substitute another edition. Native search hits and outlines are leads, not reads. For snapshots, `text_index.matches` gives an absolute offset while `read_snapshot` adds it to a selected line's start; provide unambiguous `read_args` without double counting. Test Unicode and continuations. Return evidence via bounded tools, not `pdf_path`, `local_path` or direct archive permissions. Any later file delivery must use validated version IDs and approved representations.

Attribute automatic text reads once to the caller in the registry. An empty result or outline must not create a read. Report `read_not_recorded` on logging gaps; do not double-log through `record_access` or claim proof of human consumption. Shared research events are distinct from operator-only security logs. Redact paths, keys, handles, raw backend exceptions and prompt bodies from diagnostics. Define operational retention and deletion before the pilot.

### 5.2 Intake and task control

- Accept uploads through a dedicated, bounded streaming operation under the same Unix checks. The caller's client opens a selected file. For workstation files use an explicit SSH stdin helper; never ask the service to read a client-supplied server path. Verify content type, size, integrity and shareability; reject unsuitable submissions before durable acceptance. Protect temporary staging and bind short-lived upload references to the initiating UID. No shared import directory or arbitrary server-side URL fetch.
- Persist a durable per-item receipt and job/link atomically. Give the submitter immediate traceable access to verified originals without waiting for the batch, archive processing or indexing. Distinguish queued, accepted, archived, indexed and actually read. Accepted work survives disconnect and worker restart. Shared research status is not an upload token, retry permit or cancellation capability.
- Separate the user task from canonical work. Cancelling A's task cannot cancel B's task, discard accepted intake, invalidate a common extraction or erase references. Reauthorize the initiator for new exploration, paid activity and controls, not the worker's process UID. Keep secrets and private run handles server-side and expose non-authorizing public task IDs. Do not enable managed workflows until cross-UID scope, billing, retry, grant and pool tests pass.

### 5.3 RPC safeguards

One typed request/response per `AF_UNIX/SOCK_STREAM` connection. Four-byte big-endian length then UTF-8 JSON. Check credentials before payloads. Reject zero/oversize frames before allocation, duplicate keys, malformed data, excessive nesting, non-finite numbers, unknown fields and incompatible majors. No FD passing. Example request:

```json
{"v":1,"service":"fern01-shared","id":"r7","op":"get_paper","args":{"id_or_alias":"arxiv:2110.02861"}}
```

Correlation IDs carry no authority. Echo service, protocol, request ID and library identity with a typed result or stable error. Keep transport version independent of acquisition protocol 3. A lost reply means unknown delivery: recover the caller's receipt before retrying a mutation. Never infer failure solely from SSH loss.

Initial control-frame settings to benchmark: 64 KiB requests, 1 MiB replies, 4,096 query characters, `top_k` 1–50, `max_chars` 200–50,000 respecting outline minimum, 5 s frame receive timeout and 15 s ordinary lookup deadline. Use explicit continuations or size errors. Separate large uploads and long jobs from control frames. Bound pending connections, NSS work and queues. Start with two active ordinary requests per UID and eight globally; measure starvation and adjust. Use SQLite cancellation, short transactions, parameterized SQL, backend deadlines and `busy` backpressure. Never hold a write transaction over network calls or parsing. These are service safeguards, not task-level research quotas.

## 6. Implementation sequence and acceptance gates

Each slice includes tests, documentation and an explicit capability gate. Keep access disabled in production until migration, disclosure and operator checks pass. Proposed Python modules live under `src/agent_native_research_library/shared/`.

| Slice | Deliverable | Merge/enable evidence |
|---|---|---|
| **P0 — contracts and inventory** | `contracts.py`, `policy.py`, root policy and separate runtime/user examples, mode notice, UID key/lookup inventory and synthetic fixtures. Verify the owner service design against existing guards (§3.2). | Reject legacy project lists, client admin/library overrides and forged actor fields. Test empty, single and multiple `admin.users` entries. Fixtures cover identical labels and IDs, unknown legacy owner, shared canonical edition and operational secrets. |
| **P1 — attribution and migration** | Registry/ledger migrations, `RequestContext`, repository methods, key namespaces, worker propagation, migration and rollback tools. | Rehearse on an isolated copy. Test identical names and independent latest revisions for two UIDs, a login rename, missing local names, explicit owner selection and cross-author discovery. Verify historical mapping, immutable references, uniqueness, stale writer rejection, concurrent edits, duplicate submissions, crash recovery and stable global paper IDs. |
| **P2 — Unix service and live reads** | `server.py`, `transport.py`, systemd user unit under the existing library owner, guarded authoritative library, hybrid and local-only read adapters, management CLI authorization and audit. Enable each management action only with its tested backend. | Real multi-UID VM tests for primary/supplementary NSS groups, direct RPC, malformed frames, revocation, daemon spoofing, missing mounts and path/secret redaction. Confirm reads see live data without republishing and are attributed once. |
| **P3a — agent transport** | `mcp.py`, `anrl-user-mcp`, local and SSH registration, shared-mode disclosure, per-user preferences and troubleshooting. | Pi, Claude Code and Codex smoke tests. Local, SSH login and workstation paths agree on host UID and library. Invalid preferences do not break reading; host-key failure, stdout banners and disconnects fail visibly without fallback. |
| **P3b — user onboarding and agent discovery** | Deliver the installer, versioned release bundle, agent guide, discovery policy, supported skills, diagnostics and lifecycle commands in §8. | From clean homes, both the one-command and natural-language paths reach verified service discovery. Test upgrades, conflicts, rollback, unsupported capabilities and uninstall. Repeat as P4–P6 add features. |
| **P4 — shared research records** | Enable attributed notes, receipts, survey/inventory revisions, reviews, novelty and task history through audited operations. | A and B can read each other's drafts, proposals and results. Only the owner can mutate supported records. Check indirect writes, same-label latest selection, exports, links, immutable evidence and stale revisions. |
| **P5 — intake and concurrent tasks** | UID-bound streaming, submission links, durable job ownership, safe progress and cancellation paths, preference snapshots. | Same client keys across UIDs do not collide. Worker restart retains attribution. A cannot use B's upload, change B's job or cancel common work. No caller-supplied server paths. |
| **P6 — managed research** | UID-aware acquisition bridge, per-task grants and budgets, provider restrictions, verified Scout pools and operator-controlled credentials. | No cross-user task reuse, privilege or billing leakage. Test unseen/omitted project labels, changed preferences, grant revocation and reconnects. No automatic Prefill, provider calls without grants or Scouts without a verified pool. |
| **P7 — pilot and handoff** | Deployment checklist, compatibility matrix, incident response, monitored service, backup/restore and rollback drill. | Two volunteer non-owner accounts complete the end-to-end exercise on approved data. Repeat installation in a clean VM with unrelated owner/login/UID, a different administrator, nonstandard home and paths, and no original site accounts or units. No code edits or ownership migration may be required. Document release, actual capacity, operational ownership and unsupported capabilities before widening access. |

Use `uv run pytest` for contract, repository, migration and regression suites, plus project lint/type checks. Maintain existing owner launcher, retrieval, withdrawal, survey and authority tests. Run a separate opt-in multi-UID/SSH VM suite with ephemeral keys and no production credentials. Missing host coverage is **not exercised**, not a pass.

### Pilot exercise and rollback

1. Exercise user-only, primary-group-only, supplementary-group-only, overlapping and denied access. Remove all matching rules for one UID while an MCP session is active. Other users continue normally. Test missing NSS, invalid settings and UID reuse handling.
2. A and B use identical project, operation and submission names with different preferences. Submit the same edition and verify one canonical artifact with two attributed submissions. Read each other's research and attempt unauthorized direct and indirect changes. Verify denied writes leave all records and queues unchanged.
3. Compare pinned native, snapshot and index reads across local and SSH clients. Verify exact locators and safe errors. Inspect nested results, status, exports and logs for secrets. Exercise disconnect after commit, replay, worker crash, shared-job cancellation and administrative withdrawal. Verify an admin-only login also receives ordinary access, ordinary users cannot invoke management RPCs directly, and no MCP profile exposes them. Test audit failure, stale confirmation, demotion during queued work and retained ordinary access via an allowed group.
4. Saturate A while B performs normal reads. Measure per-UID throughput, latency, memory, queue depth, lock waits and worker health. Require progress for B and bounded load. Test service restart and isolated restore with access disabled; reconcile current allowlists, account ownership and pending work before reopening.

For emergency shutdown, clear `admin.users` and both `admin.unix_access` lists, stop new requests and fence background work under the recovery runbook. Preserve committed submissions and reconcile in-flight writes. Roll back binaries only against compatible schemas. Otherwise restore a verified consistent pre-cutover set offline, reconcile post-cutover writes and revalidate operator settings before enabling access. Do not roll back permissions from an old backup. A rollback cannot reverse disclosure.

## 7. Future privacy is a migration, not a v1 feature

If needed later, add visibility to selected user-owned roots, initially `shared` for historical data. Make new defaults explicit. Apply policy **before** retrieval, ranking, joins, aggregates, caching, progress views, exports and downstream reuse. Audit derived results and references; test across UIDs. Centralized repositories and recorded ownership reduce this work but adding a column alone is insufficient. Private full-text documents would additionally require index-aware authorization and safe deduplication across storage and retrieval systems. Do not promise that change as a trivial switch.

For v1, there is no private research mode inside the shared library. Keep confidential work outside it.

## 8. One-command setup and agent discovery

### 8.1 User contract

After the operator deploys the service and allows the Unix account, onboarding must not require a checkout, `uv sync`, a database, a worker, sudo, credentials for ANRL, hand-written JSON or prior knowledge of MCP. Support two entry points into **the same installer**:

- On fern01, including inside an SSH login: `anrl setup`. Publish `/usr/local/bin/anrl` as the unambiguous entry point. Check for a shadowing owner launcher; never replace `~/.local/bin/anrl` silently.
- Ask an agent to read `/opt/anrl/current/SETUP.md` and configure ANRL access for itself. Ship [the English guide](../../anrl-setup.md) at that stable, administrator-controlled path, outside the library and available before MCP registration. Publish the same guide beside the release for workstation agents. It must be usable without an already installed ANRL skill, tool or discovery policy. A guide is not a grant to change other accounts or administer the host.

An agent running **on a workstation** must install into its own client environment, not just run setup on the server over SSH. With the lightweight client present, run `anrl setup --remote fern01-anrl`. For a fresh POSIX workstation with OpenSSH, Python 3 and a verified SSH alias, provide this one-line bootstrap in the released guide (proposed):

```sh
( set -eu; d=$(mktemp -d); trap 'rm -f "$d/setup.pyz"; rmdir "$d"' EXIT; scp -q -oBatchMode=yes -oStrictHostKeyChecking=yes -oForwardAgent=no fern01-anrl:/opt/anrl/current/setup.pyz "$d/setup.pyz"; python3 -I "$d/setup.pyz" setup --remote fern01-anrl )
```

The trust anchor is a host and release publisher the user already trusts to supply executable code. Use only a fixed, root-owned release artifact over verified SSH/SFTP; complete the transfer before execution. No `curl | sh`, unknown host-key acceptance, arbitrary URL, model-generated installer or shell interpolation of untrusted hostnames. Validate simple SSH aliases, reject options and shell metacharacters, and pass subprocess argv directly. A missing trusted key, client, supported runtime, Unix grant or network route is an explicit prerequisite failure. No one-line command can create that authority. Workstation setup installs a managed local launcher for subsequent update/doctor/uninstall without overwriting unrelated executables.

### 8.2 Installer behavior

| Command (proposed) | Contract |
|---|---|
| `anrl setup` | Detect supported installed clients in the invoking user's environment and configure them in one invocation. Show selected clients, global user-scope changes and the shared-data notice. Never modify repository-local settings by default. |
| `anrl setup --pi`, `--claude`, `--codex`, `--all` | Repeat selectors to target specific clients. `--all` targets all supported installed clients. The agent guide selects only the requesting client unless asked otherwise. Never install an agent CLI or guess a missing client. |
| `anrl setup --remote ALIAS` | Check the actual host via verified SSH and install the §3.1 remote argv locally. The preferences file stays on the service host (§3.4). Do not edit SSH config or create a personal library on the workstation. |
| `anrl setup --dry-run [--json]` | Show a redacted plan, capabilities, conflicts and reload requirements without mutating files or submitting research. Support machine-readable results on apply and diagnostics too. |
| `anrl doctor [--json]` | Verify managed registrations, versions, identity pins, availability, discovery policy and skills. Distinguish installer probes from actual discovery by a running agent. |
| `anrl update`, `anrl uninstall` | Update compatible managed items or remove only this install's unchanged items. Preserve user preferences, unrelated files, personal registrations, historical data and server grants. Support the same client selectors and dry run. |

1. **Preflight before writing.** Determine the current user's real config roots (including supported host overrides), OS, client versions and installation scope. Check write safety and existing registrations, policies and skills. Launch the intended adapter directly and perform MCP initialization, `tools/list` and `shared_capabilities`. Verify the service ID, library ID, protocol, sharing mode, supported operations and release compatibility. No provider calls, research writes, admin RPCs or Scout launches. Access denial or version mismatch must not leave a half-configured client.
2. **Register the service.** Use supported user-level client APIs/CLI where available; otherwise a version-tested, format-preserving adapter. Store fixed absolute commands, not shell strings. Default to `research-library-shared`, including in discovery guidance and skill references. Never overwrite or silently reuse the owner's `research-library`, split profiles or a different endpoint. Treat matching unmanaged registrations as external; do not claim ownership for uninstall. Differentiate same-home access from different machines: if a shared home needs both routes, use explicit per-host client configuration or a tested host-aware launcher with pinned routing, never silent fallback.
3. **Install discovery instructions.** Add one short, versioned English block bounded by `<!-- anrl-shared:begin -->` and `<!-- anrl-shared:end -->` in the effective user-level policy. Preserve surrounding text, detect shadowing overrides, conflicting owner policy, ambiguous markers and edited blocks. Do not blindly append another block. On conflict explain the affected item and leave it intact. The installer may support `--mcp-only` for users who do not want global instructions or skills; report discovery as intentionally omitted.
4. **Install compatible skills.** Ship a release manifest mapping each of `ordinary-research-survey`, `deep-research`, `novelty-check` and `research-prefill` to its required tools, protocol and files, including relative references. Enable only workflows whose full contracts are available. A reader-only server is a valid, clearly reported partial capability, not a working full workflow. Never install owner-oriented prompts unchanged if they assume private data, owner handles, hard-coded server names or unavailable tools. Use version-pinned links into immutable releases locally where supported. On workstations, install verified release copies into a user-owned versioned directory. Validate manifest paths, file integrity and compatibility before switching; reject traversal and unsafe links. Do not let unrelated upgrades silently replace trusted instructions.
5. **Initialize preferences and verify.** Create `user.yaml` only if absent, with safe non-spending defaults, mode `0600`, as the user on the service host. Use a fixed user-mode helper over SSH for remote initialization; never fetch the user's existing settings or secrets to the workstation. Do not overwrite an existing file, including invalid settings. Verify each registration through its actual configured argv. If the host supports safe reload, use it; otherwise instruct the user to reload or start a new session. Never kill an active agent. Return `ready`, `configured_restart_required`, `conflict`, `unsupported` or `failed` per client, with the exact next action. A successful file edit alone is not proof of discovery.

**Example managed discovery block** (render only supported capabilities):

```markdown
<!-- anrl-shared:begin -->
## Shared ANRL research library
Use `research-library-shared` for permitted literature requests. All research records here are readable by other authorized users. Do not send confidential material or use it for no-sharing requests. Check capabilities, search existing holdings before external discovery and open pinned originals before citing. Use installed research skills only when supported; never start Prefill without an explicit request. Report missing access or coverage rather than silently switching libraries.
<!-- anrl-shared:end -->
```

### 8.3 Implementation and lifecycle

- **Release packaging:** add a small standalone setup entry point, `setup.pyz`, a root-owned guide, client compatibility manifest, shared discovery template and versioned skill bundle. Stage under `/opt/anrl/releases/<release>` and atomically switch `/opt/anrl/current`. Resolve one release for an installation; abort on mismatched components. Publish no database, server YAML or secrets. Retain versions referenced by existing installations until migrated.
- **Client adapters:** build a common `detect → plan → apply → verify → undo` interface for Pi, Claude Code and Codex. Verify exact registration commands, user-scope policy precedence, skill roots and reload behavior against supported releases before enabling an adapter. Reuse conflict checks and ideas from `integrations/install.sh`, `integrations/install-policy.sh`, `integrations/fern01_launcher.py` and `integrations/pi/`, not their checkout paths, owner environment or implied grants. Keep owner installation flows independently usable.
- **Change tracking:** lock per user, check ownership and symlinks, compare preflight state again before committing, preserve file modes and unrelated bytes, use atomic replacements and an owner-only recovery journal. Track service ID, target client, release, managed registration, policy block and skill fingerprints. Never store raw credentials or entire unrelated configs in reports. Roll back only this run's changes on failure, including CLI registration side effects. If concurrent edits prevent safe rollback, report the remaining changes rather than overwriting user work. Reruns must converge without duplicate entries; update/uninstall skip edited or unmanaged items.
- **Verification:** test both entry points on supported Pi, Claude Code and Codex versions with clean and preconfigured homes, locally, inside SSH and on a clean workstation. Include a fresh agent session that receives an ordinary literature query without naming ANRL and discovers the shared search tool using synthetic data. Verify a no-sharing prompt sends nothing, an unsupported workflow is not advertised and Prefill never starts implicitly. Test denied UID, wrong host key, banner noise, old protocol, interrupted download, changed release, duplicate registration, legacy owner policy, custom skills, shared homes, failed apply, second identical run, upgrade, restart and uninstall. Capture per-client results and exact versions; an unavailable client is untested, not a pass.
