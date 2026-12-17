# ANRL for trusted Unix users on one host

**Design and implementation plan, not deployed.** This revision addresses F1–F12 of the [first design review](../../../reports/DOING/code_review/claude-fable-5-2_83081b7_261217-0750.md). The [second review](../../../reports/DOING/code_review/claude-fable-5-2_123f6c6_261217-0820.md) covers `123f6c6`; this version incorporates its follow-ups. See the [agent-facing setup template](../../anrl-setup.md). Commands, paths and API additions below are proposals. No deployment, migration, public release or data disclosure is authorized by this plan.

## 1. Scope and promises

One Linux host, trusted users, one authoritative ANRL library. A user can run an agent locally, in an SSH login, or on a workstation that starts the adapter over SSH as their own Unix account. Reuse the existing registry, archive, native text, RAGFlow dataset, embedding service and worker. No replica, publication workflow, per-user stack, new Unix group, ANRL login, user database, read ACL or `visibility` column.

| Data | Read | Change |
|---|---|---|
| Canonical papers, identifiers, versions, originals and derived indexes | All allowed users | Contribute through validated intake. No contributor owns a paper or can delete a shared artifact. |
| Notes, surveys, inventories, drafts, reviews, proposals, research events, saved queries, receipts and task history | All allowed users, with attribution | Only the creator changes their work or controls their task through research tools. Keep immutable revisions, append-only events, evidence pins and existing integrity checks. Others may cite or review, not impersonate. |
| User preferences, credentials, private keys, raw control handles, operational logs and server settings | Not shared research | User, operator or service only. No arbitrary SQL, CLI, path, config or URL proxy. |

**Disclosure for setup, MCP instructions and skills:** all submitted research, including unfinished proposals and drafts, is readable by other authorized users. Do not send confidential material or material that cannot be shared with this audience. `local_only` is a retrieval setting, not privacy. No-sharing requests must not use this service. Later restrictions cannot recall copies already read or reused.

**Before enabling access**, the operator must verify the entire library is shareable, including historical inputs, results, signed URLs, files and derived indexes. If not, keep access disabled until unsuitable data and derivatives are removed offline or select a clean library with its own dataset. Reassess when widening the audience. Return positive response schemas rather than raw database rows: e.g. `service.get_paper` joins research with backend diagnostics. Exclude secrets, server paths and control authority even from nested records and errors.

## 2. Deployment and identity (F1, F9)

```text
local agent or SSH as caller → anrl-user-mcp (caller UID)
                                  │ typed Linux Unix socket
                                  ↓
                        anrl-server (existing library owner)
                                  ↓
                existing service functions, registry, archive and worker
```

**Process owner ≠ administrator ≠ research author.** Reuse the existing non-root library owner's `systemd --user` manager. Add `anrl-server.service` beside the worker, with the same installation preflight. No `User=` override, `chown`, account migration, second writer stack or change to backup ownership. Use `%h` and the validated runtime home. Verify real/effective UIDs agree. Keep `authority.snapshot` and same-owner acquisition checks intact. The client never logs in as the owner. The existing [owner launcher](../../fern01-reliability.md#remote-clients) is not the shared adapter.

**Host publication (P2, root once per release, not user setup).** The guarded server running as the library owner emits a non-secret endpoint descriptor: runtime UID, abstract socket name, library ID and protocol. Root verifies it against the intended installation, publishes it as `endpoint.json` beside the tested, world-readable client runtime in `/opt/anrl/<release>/`, switches `current` atomically and links the supplied commands into `/usr/local/bin`. Create `/etc/anrl/admin.yaml` with empty lists only if absent. Add the user adapter, setup script, skills and guide to the P3 release using this same procedure. Republish on owner, endpoint or library change. The adapter and installer read this root-owned descriptor, via the same verified SSH alias for remote setup. It is a deployment input, not a source constant or a second library config.

- Reuse the abstract `AF_UNIX` naming and `SO_PEERCRED` pattern from `acquisition/binding.py`, **not its endpoint or grant**. One distinct shared endpoint per installation. Both ends need the same network namespace. Refuse a wrong peer UID before sending any bytes. Check library ID and protocol against the descriptor during a data-free handshake before sending research requests. Report an occupied socket as a startup failure, never switch endpoints. Another local user can deny service by occupying the name, not impersonate the expected UID. Get the caller UID from the accepted socket, never from a client argument, username, environment or SSH origin.
- One typed request per connection. On admission check current policy once; reuse that decision throughout the bounded request. Parse strict length-prefixed UTF-8 JSON, reject unknown operations, oversized frames and incompatible versions. Size bounds must accommodate each operation, including escaped UTF-8 up to `dossiers.MAX_TEXT` for a staged document. Use an explicit operation map independent of MCP profiles. Echo a correlation ID and stable errors, not exceptions. Use one bounded work queue, global concurrency limit, backpressure and operation-appropriate deadlines. Do not hold database locks over uploads, RPC waits or extraction. No per-UID scheduler or repeated service identifiers on every frame. The handshake returns the library ID, protocol, `sharing_mode: all_research` and enabled tools.
- Replace policy atomically. Subsequent requests, even from an existing MCP process, use the new policy. Admitted requests may finish. Recheck privileges at execution of deferred privileged actions and before starting new managed exploration. Revocation does not destroy accepted intake. NSS changes follow the host's cache. Stop the server unit for immediate shutdown; separately stop or reconcile active background work when required.
- This trusts the storage owner, host administrators and equivalent accounts (e.g. unrestricted rootful Docker). The daemon runs with owner privileges: keep operations narrow, avoid personal credentials, and verify users cannot bypass the service via group-readable files, backups, container interfaces or loopback backends. No security boundary between programs with the same UID.

### 2.1 Portability and OSS release

Use actual UID and NSS account data, not `$USER`, `SUDO_USER`, a login literal, a numeric UID constant or a directory name. Never derive the owner from a configured storage path. Paths containing personal names belong only in local configuration. Hostname, volume IDs, storage, installation prefix, SSH alias and expected library/dataset identity are deployment inputs. Keep `scripts/fern01.py`, `ops/fern01/` and `integrations/fern01_launcher.py` as site examples, not generic dependencies. Preserve mount, schema, registry and dataset verification. A missing mount must not create a new library.

Before OSS release test a clean installation with unrelated account names, UIDs, home and mount locations, separate administrator and no original site units. Audit tracked scripts, documentation, reports, packages and history for credentials, private artifacts and deployment assumptions. This plan is not a completed OSS audit.

## 3. Configuration and authority

### 3.1 Host policy

`/etc/anrl/admin.yaml` is root-controlled. It contains **only** shared access policy, not a second library configuration. It is read by the server, not merged into the worker's `Config`. Example names are fictitious; distributed defaults grant nobody access.

```yaml
admin:
  users: [alice]
  unix_access:
    allow_groups: [researchers]
    allow_users: [bob]
```

The three lists default to empty. Resolve the peer with `pwd.getpwuid`. Admit exact logins in **either** user list, or an existing allowed primary/supplementary group via `grp.getgrnam` and `os.getgrouplist`. Do not enumerate SSSD or rely on `gr_mem`. Missing/invalid policy, unavailable required resolution or no match denies access. Only `admin.users` confers management RPCs. Removing an admin may leave ordinary group access. There is no implicit admin for the owner or root. Only root edits the policy; a trusted storage owner can already change the backend, so this is not protection against that owner.

### 3.2 Library settings

The existing library owner's `~/.config/research-library/config.yaml` (`0600`) remains authoritative for the worker, supervisor, operator and server. Never redirect it from caller input. `library.*`, backend endpoints, storage limits, native/parser settings and shared operation grants stay on the server. `import_dirs` are trusted operator roots, not a way to read client paths.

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

The following **proposed** optional section of that same file requires upgrading the strict `config.Config` reader in all processes before use. Omission disables shared drafting, working operations and managed exploration. It never enables an owner-only grant by itself.

```yaml
shared:
  drafts: false
  working: false
  providers: []
  workflows: []
  max_parallel: 0
  token_budget: null
```

Add draft/working flags in P4 and managed settings only in P6. A null server budget means no additional soft reduction, not a grant. Bind service decisions to the guarded library ID. Preserve the existing owner's legacy `research` and `grants` domains for owner-only use. Never require or import `research.projects`, `grants.projects` or `--skill-project` for shared operations. Neither the new shared section nor the user schema accepts project allowlists.

### 3.3 User preferences (F6)

`~/.config/research-library/user.yaml` belongs to each caller on the **service host** (`0600`), including for workstation agents. The adapter loads it, not the daemon. This is an opt-in example, **not** an installer default:

```yaml
agents:
  scout: {max_parallel: 4, models: [gpt-6-luna, haiku-5.5], effort: xhigh}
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

- P3: use `settings.parse`, strict `UserPreferences`, `config.AgentsConfig` and `settings.Profile`/`Target`. Reject duplicate, unknown and cross-file keys; do not merge YAML. Missing preferences require no file creation. Explicitly default both model lists to `[]`, `allow_scout` to false and parallelism to zero, including omitted roles in partial files. Missing or malformed settings must not break library reads. For `get_research_policy` compute hints locally with `research_policy.research_policy`; show actual server capabilities, force Scout concurrency to zero and report managed work unavailable until P6. No server preference store.
- P6 only: read fresh preferences per new task. Send typed fields, not raw files or credentials. Revalidate on the server. Intersect requested, implemented, operator-allowed and task-authorized providers/workflows; explain unavailable choices. `doi` requires trusted delivery. No provider calls without grants, no implicit Prefill, no executable paths from model preferences. Pin effective choices and usage to the initiating UID and durable task. Changes, retries and relabeling never reset usage or expand authority. Recheck current grants, including reductions, on continuation.
- Use the lower applicable soft token budget for exploration; require a positive user budget for managed tasks and report gaps/overruns. `min_papers` is a breadth target. Main and reviewer share one hard Scout pool capped by the lower host/user setting. Zero or unverified pool means no Scouts. Preserve model and effort selection, adaptive backpressure, explicit stops and independent accepted delivery. No task-level caps on papers, downloads, bytes, download concurrency or runtime.

### 3.4 Administration (F8)

The proposed shared CLI is **`anrl-shared`**, distinct from the existing `anrl` owner launcher. Management commands are a small allowlist on the same socket, never MCP tools. Check `admin.users` on each invocation. Start with `anrl-shared admin status`. Add `verify` and `reindex` only as thin wrappers over existing maintenance operations when safe; defer task listing/cancellation until their backend exists. No generic removal, moderation or arbitrary commands in v1. Preserve operator CLI recovery and offline maintenance.

Preview and explicitly confirm high-impact changes. Record actor UID, target, operation and outcome in the mutation transaction (for a queued job, record enqueue and use the existing job outcome). If an operation cannot be safely audited, leave it operator-only. No separate audit orchestration. An agent with shell access under an admin UID can invoke this CLI; confirmation prevents accidents, not deliberate impersonation.

## 4. Attribution without a new repository framework (F2, F7, F12)

Keep existing service signatures and global search SQL. A request gets an actor-bound library facade, e.g. `lib.for_actor(peer_uid)`, reusing existing resources without mutating a singleton or connection. The verified actor is mandatory for shared writes. Trusted in-process owner commands use their actual Unix UID. Persist the initiator before enqueue; on worker restart use that UID or a required immutable parent link, never the worker process UID. Mark system maintenance separately. Shared canonical jobs can have multiple attributed requesters.

**UID is the namespace, not a read ACL.** No separate user identity table. Accept valid project labels dynamically; omitted means `default`. A project name never implies access, budget or workflow. Resolve user-local keyed reads (including progress or receipts under a project) in the caller's namespace unless a read-only `owner` login is supplied. Resolve that login with `pwd.getpwnam`; unknown or absent records never fall through to another author. For example `get_dossier(label="muon", kind="survey", revision="latest")` returns the caller's series, while `owner="bob"` selects Bob's. Unscoped lists, search and paper joins span all authors. Globally unique object IDs identify the exact shared record. Return numeric `owner_uid` and current login when resolvable. No client-selected creator on writes.

| Object | Change |
|---|---|
| Papers, DOI/arXiv identifiers, versions, archive digests, index jobs | Keep canonical global deduplication. Attribute contribution via submission/event links. |
| Notes, observations, receipts, tasks, reviews, proposals and dossier roots | Stamp numeric `owner_uid` at creation. Inherit through immutable required parent keys where possible. Scope caller keys and replay to UID. Same key and payload recovers the receipt; changed payload conflicts. |
| Series and operations | Use `(owner_uid,label,kind,revision)` for dossiers, `(owner_uid,project,proposal_id,revision)` for proposals and `(owner_uid,submission_id,item_id)` for survey items. Scope claims, revision heads, idempotency, `latest`, joins, foreign keys, exports and caches consistently. Preserve global internal IDs and exact survey/inventory and review pins. |

For edits, deletes, appends, retries and controls, bind the actor and expected revision in the **same transaction** as the mutation. Require exactly one permitted target or return denial/conflict. Check the parent for child writes. A shared reference never grants edit rights. Test indirect writes and two concurrent edits as well as ordinary updates. No wholesale SQL rewrite, visibility views or generic delete API.

### Migration and rollback

1. Inventory user-owned writes and local-key lookups, including `0001`, `0006`, `0007`, `0008`, `0010`, `0014`, `0015`, the separate acquisition ledger and **optional** `autonomy_v1` created by `draft_ops.install` outside numbered migrations. The `jobs` table mixes global index work with UID-local `survey_import` keys. Include UID in the `survey:` key built by `survey_intake` and the matching `progress` lookup, and in caller-derived annotation keys. Update existing and fresh-install key definitions and lookup/record paths, including `(library,owner_uid,project,kind,op)` for autonomy receipts. Rebuild SQLite tables where necessary to remove old global constraints; a new index alone is insufficient.
2. Rehearse offline. Stop writers, worker, host and timers. Back up registry, archive, required native state, ledger/staging, grants and config; [site snapshots](../../fern01-reliability.md) alone are incomplete. For a confirmed single-owner installation map historical **user-created** rows to that operator-confirmed numeric UID. If attribution is ambiguous, require an explicit mapping before cutover rather than adding a permanent unknown-owner state. Do not infer authors from file paths, login literals or service process defaults.
3. Check row counts, ownership, foreign keys, SQLite integrity, digest pins, receipt replay and lease recovery. Upgrade all writers together; fence incompatible versions. Do not claim atomicity across independent stores. On failure restore a consistent set offline and reconcile later writes; never restore obsolete permissions blindly. A login rename with the same UID preserves ownership. Before UID reuse retire or migrate associated records, pending work and restored copies. Unix identity alone cannot detect account recycling.

## 5. Research operations

### 5.1 Reading and original delivery (F3)

Start with `shared_capabilities`, `search_local`, `get_paper`, `read_paper` and `fetch_original`. Preserve hybrid and native/text fallback, explicit gaps, exact version pins and representation-specific locators. `local_only` never contacts RAGFlow or embedding. A hit, outline, empty result or download is not a read. Attribute actual text reads once, report logging gaps and never record them again in the adapter. Do not return backend `pdf_path` or `local_path`.

`fetch_original(version_id)` streams the exact verified edition, including scanned PDFs and pending indexes. For a verified intake item not yet bound to a version, accept its stable receipt reference instead (exactly one selector). Resolve the protected source server-side; if intake moves it, re-resolve only the same digest. Use the existing digest and byte length, verify on receipt, write an exclusive temporary file in a caller-private cache and atomically publish with mode `0600`. Return the version or receipt, digest and **caller-side** path. Discard partial or mismatched bytes. No arbitrary server path or file descriptor. Report not-yet-verified or unavailable honestly.

The adapter's cache is on the service host. Include `host`, cache path, byte length, digest and `digest_algorithm: blake2b-256` (32-byte output, as in `storage.hash_file`) in the result. A workstation agent must not open that path locally: copy the caller-owned cache file via SFTP through the same verified alias, then check length and digest before use. Apply the same procedure for pending originals. Use the same daemon streaming primitive as uploads, not a second object store or a separate workstation helper.

### 5.2 Dossier pairs (F4)

Reuse `draft_ops.stage`, `save`, `receipt`, `dossiers.save_pair` and the existing working operations. Shared-mode authorization checks the guarded library and owner-controlled `shared.drafts` or `shared.working` flags, never legacy project lists. Keep owner-only authorization unchanged. Enable only implemented operations in capabilities and tool registration.

- A single daemon retains the existing expiring in-memory stages. Use a fresh adapter nonce per stdio session and bind stages to **peer UID plus nonce**, library, label/project, role and policy. The nonce correlates calls across short socket connections; it is not authentication. Retain expiry, digest checks and the existing transactional save/replay. On reconnect check the UID-scoped receipt before restaging. An uncommitted stage lost on restart is not a save.
- A draft save produces one atomic unconfirmed pair. Confirmation is separate: expose `anrl-shared dossier confirm` only to the series author through the CLI, not MCP. Require enabled writing, explicit approval and the exact expected revisions/digests. Reuse the existing two strict checkpointed `save_dossier` operations: confirm survey first, then inventory pinned to that confirmed survey. Check owner, freshness and heads on both. Report partial success and resume against the same pins; never call two saves atomic. Until both succeed retain the previous confirmed pair as the working baseline. Only advertise the shared deep-research workflow when its full save, audit and recovery paths work.

### 5.3 Intake and task control (F11)

Keep `submit_survey` items familiar. The adapter accepts a `path` **only under the caller's `~/.local/share/anrl/uploads/` on the service host**. Create that fixed directory as the caller (`0700`), check ownership and anchor traversal to directory descriptors as in `survey_intake._open_source`. Reject escapes, symlinks and non-regular files. The owner daemon never opens the caller's path. Local users stage files there; workstation users first copy them there via SFTP. Do not auto-copy arbitrary paths into the allowed root. Stream bytes with bounded chunks and declared length after the typed header. Replace any inbound path with a daemon-private staging file and reuse `survey_intake` capture, integrity/type checks and per-item transactional acceptance. No shared imports, SSH upload helper or upload-token lifecycle. Preserve operator import restrictions and deployment safety limits; reject unsuitable material before acceptance.

Expose a verified original by receipt immediately, independent of parsing, archive processing, indexing and the rest of the batch. Distinguish queued, accepted, archived, indexed and actually read. A lost response means unknown delivery: recover by UID and item key before retrying. Accepted jobs survive disconnect. Cancellation cannot discard accepted intake or cancel another user's task or common extraction. Never relay owner acquisition handles to clients. Keep paid controls, usage, task resumption and cancellation bound to the initiating UID on the host, not an agent-supplied identifier.

## 6. One-command setup and agent discovery (F5, F10)

The public entry is the [agent guide](../../anrl-setup.md), installed as `/opt/anrl/current/SETUP.md` outside user homes. Readable before registration. On the service host run `/usr/local/bin/anrl-shared setup`, including inside an SSH login. A fresh workstation can copy and run **one small self-contained setup script** over trusted SSH as shown in the guide. No package manager, checkout, Python environment for ANRL, workstation daemon, permanent workstation CLI or `setup.pyz`. Use an absolute shared command for every diagnostic and admin operation. Do not change or call the legacy owner `anrl`.

1. Parameterize the existing logic in `integrations/install.sh`, `install-policy.sh` and `install-fern01.sh` rather than making a second installer framework. Use the same setup script locally and on workstations. Detect supported Pi, Claude Code and Codex clients; support `--pi`, `--claude`, `--codex`, `--all`, `--dry-run`, `--mcp-only` and `--remote ALIAS`. Default to detected clients; agent-assisted setup targets only the requested client. Respect actual user config roots and overrides. No sudo or repository-local edits.
2. Probe MCP initialize, tool list and `shared_capabilities` using the intended adapter argv before edits. Check the expected library ID, protocol and shared mode, not an owner `doctor` exit code. Register `research-library-shared` at user scope using supported client commands. Local argv is `/usr/local/bin/anrl-user-mcp`. Remote argv is `/usr/bin/ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oClearAllForwardings=yes -oForwardAgent=no -oForwardX11=no ALIAS /usr/local/bin/anrl-user-mcp`. Use a validated simple SSH alias, no PTY, startup banners, user data in shell commands or fallback. If homes are shared across machines, prefer one explicit verified SSH route where available or separate client profiles; never guess by hostname.
3. Install a short English discovery block with unique `anrl-shared:begin/end` HTML comment markers in the effective user policy. Say when to search `research-library-shared`, verify pinned originals, respect no-sharing and explicitly requested Prefill, and disclose shared research. Use the **same four existing skills**, with mode-aware guidance for shared tool names, original access, upload paths and dossier saves. No fork. Check required tools against capabilities before enabling each skill. Use local release links or copy supported skill directories and their relative resources over verified SSH. A partial tool set must not advertise a full workflow.
4. Skip exact matches, refuse conflicting registrations, shadowed policy or edited skills, preserve unrelated content and report partial changes. Use atomic file replacement where applicable. No installer journal, transaction manager, fingerprint database or parallel compatibility manifest. Re-running setup reconciles missing items; never overwrite an unrecognized item to upgrade it. Update by rerunning setup after removing obsolete managed items as instructed. Uninstall via client removal, exact marked block deletion and removal of confirmed ANRL links/copies only. Leave preferences and research untouched.
5. Verify the configured argv, not just the underlying host. Report actual tools, conflicts and reload requirements. A successful direct probe is not proof an active client reloaded. Confirm discovery through the agent after reload, or report **configured, restart required**. Never start provider calls or real research to test setup.

## 7. Implementation slices and acceptance

| Slice | Deliver and verify before enabling |
|---|---|
| P0 — contracts | Inventory local keys and mutations including mixed job keys and annotation replay. Test config separation, disabled defaults, synthetic single-owner migration and distinct owner/administrator/caller identities. |
| P1 — attribution | Migrate UID keys, actor-bound service calls and worker provenance. Prove the same submission/item and annotation keys work independently across UIDs, ambiguous historical owner refusal, independent latest revisions, cross-author lookup and edit denial, including indirect writes. |
| P2 — shared service | Add the owner unit, root publication step, Unix access checks, status CLI, live reads and verified original stream. Test descriptor replacement, mismatched identities and occupied endpoint. Exercise actual primary and supplementary groups, denied UID, wrong daemon UID, revocation on next call, missing mounts, bounded overload, redaction, scanned PDFs, partial downloads and single read attribution. |
| P3a/b — clients and discovery | Ship the adapter, local hints, script, guide and capability-aware skills. Test both entry paths on clean and existing Pi, Claude Code and Codex homes, locally and over SSH. Verify legacy launcher coexistence, repeated setup, policy conflicts, interrupted setup, wrong host key, reload, uninstall and real discovery on synthetic data. A no-sharing prompt must send nothing. |
| P4 — research records | Enable notes, reviews, draft and working operations, confirmation and novelty under UID ownership. Test stage expiry, restart/replay, wrong UID, stale head, changed grants, exact pins and partial confirmation. |
| P5 — contributions | Reuse intake and streaming. Test two users submitting one edition, immediate receipt-based reads before binding, restart, lost replies, deduplication, refused out-of-root and symlink paths, caller-only file access and job ownership. |
| P6 — managed work | Add shared host settings, typed task preferences and UID-aware acquisition. Test revoked grants, model/provider restrictions, task key reuse, cancellation, soft budgets and hard pool admission. No owner-handle forwarding. |
| P7 — pilot | Exercise two volunteer non-owner UIDs on approved data, then a clean portable deployment. Verify audit, shutdown, backup and isolated restore. Record actual host/client versions and gaps; unrun tests are not passes. |

Run project lint/type checks and `uv run pytest` for changed code, preserving existing owner-mode tests. Use a separate multi-UID/SSH VM for host tests. Future privacy would require a separate design for indexing, derived data, joins and exports, not simply a visibility column. It is not a v1 dependency.
