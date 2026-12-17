# ANRL for Unix users on one host: design and implementation plan

**Status: proposed, not implemented.** Baseline: `develop` at `b5a9318` (2026-12-17). First target: Linux on `fern01`. Nothing here changes Unix access, publishes an edition, grants spending authority or changes the running owner deployment. Paths and commands marked **proposed** are installation targets, not instructions to run today.

## 1. Decision and first useful release

Run **one shared reading service**, not one copy of the stack per user and not a shell as the library owner. A user allowed by the administrator's Unix user or group list registers an MCP stdio command under their own Unix account. The command works in a local terminal, in an SSH login on the host, or as the fixed remote command of an off-host agent. The server identifies the account from a local Unix socket. The agent never needs ANRL credentials, a mount of the owner's home, Docker access or a database connection.

The first release is complete when two distinct non-owner users can independently **find an approved edition, inspect it, read a pinned passage and give a reproducible citation** over these paths. Their activity stays separate. Removing all matching allow rules for one user stops subsequent access without interrupting the other or the owner's research. No second RAGFlow, GPU stack, ingestion worker or external request is required.

- **Shared:** a deliberately published collection of metadata and, where permitted, original text with evidence coordinates. All allowed Unix users see the same collection in v1.
- **Private by default:** existing holdings, queries, user activity, notes, research topics, drafts, submissions, jobs, model budgets and operator configuration. A paper being in the owner library is not consent to share it.
- **Later, separately gated:** private research records, contributions and background ingestion, shared curated results, hybrid search and managed research. Do not advertise full survey, deep research, novelty or Prefill capability on a reader connection.

A Unix account is the principal. Agents and humans with the same UID share its rights; `agent`, `task_id`, MCP client info, a project name and an SSH origin cannot subdivide those rights. This is not a solution for mutually distrustful agents using a shared login.

## 2. Why the existing connection cannot be opened to other users

Implementation references below are relative to `src/agent_native_research_library/` unless otherwise noted.

| Existing behavior | Design consequence |
|---|---|
| `integrations/fern01_launcher.py` fixes `HOME=/home/yu`, invokes the owner guard and resolves the owner's release. The [remote client procedure](../../fern01-reliability.md#remote-clients) assumes the same trusted owner. | Keep this path intact. Do not distribute the owner's SSH key, reuse their login, or make their release writable or traversable for clients. |
| `mcp_server.py:create_server` registers groups of tools; `core` includes `record_access`. Tool functions use the configured `Library`. | A profile is a convenience, not an ACL. A client can also speak to a socket without MCP. Authorize on the service, independently of tool discovery. |
| `service.py:get_paper` joins annotations, dossier references, recent observations, URLs and index errors. `retrieval.py:search_local` can call `ensure_dataset`; `read_paper` can return an archive path and `_record_read` writes to the registry. | Even an apparently read-only proxy can leak private records or mutate owner state. Build a positive public schema, not a blacklist on serialized owner responses. |
| `survey_intake.py:_open_source` reads paths under trusted import roots; `0010_survey_intake.sql` keys receipts by `(submission_id,item_id)`. `registry.py:record_observation` deduplicates by event ID. | Caller-controlled paths and global identifiers do not safely compose across users. Do not expose these endpoints unchanged. |
| `authority.py:snapshot` verifies the owner's standard config. `acquisition/binding.py:_peer` requires the same non-root UID; `bind` can reuse a scope across that owner's clients. | Preserve both checks. Do not add exceptions for readers, forward their calls as the owner or reinterpret an acquisition handle as user authentication. |

**Alternatives declined.** A group-readable registry grants bulk access outside all tool checks, including backups and side files. One stack per user protects private state but fragments the corpus and duplicates expensive work. A TCP MCP endpoint plus bearer keys adds credential distribution and transport security where the kernel and SSH already identify the user. A live owner-side broker is simpler for freshness but puts a new untrusted request parser next to the private library and paid capabilities. A separate published view costs storage and freshness; v1 accepts those costs explicitly.

## 3. Request and publication paths

```text
Agent running on fern01 (including inside an SSH session) ──────┐
Off-host agent ── ssh -T as the Unix user to fern01 ───────────┤
                                                              v
                            anrl-user-mcp (stdio, caller UID, no secrets)
                                          │ typed local RPC, SO_PEERCRED
                                          v
                            anrl-reader (dedicated non-login UID)
                               │ read only             │ append service events
                               v                       v
                   approved generation + policy     private service state
                               ^
                  verified install by host operator
                               ^
       owner-only export of explicitly approved versions and representations
                               ^
         existing ANRL registry, archive, native publications and snapshots
```

The two paths meet **only in a verified generation**. No user request can trigger export, open an owner path, query the private registry, run an arbitrary command, call a provider or enroll a task. The daemon does not import the owner MCP server or instantiate `Library`. It has no access to owner secrets, SSH keys, Docker sockets, acquisition handles or backup directories. The existing owner CLI, stdio MCP, worker, timers, host supervisor and library ID remain authoritative and unchanged.

### 3.1 Client UX (proposed)

Install a host-managed, root-owned release and an absolute launcher outside all user homes. A local agent, including one running *after* an interactive SSH login, registers:

```json
{"mcpServers":{"research-library-shared":{"command":"/usr/local/bin/anrl-user-mcp","args":["--expect-service","fern01-shared"]}}}
```

An agent running on a workstation instead registers the equivalent argv below. `fern01-anrl` is the user's own OpenSSH alias with `HostName` and `User` set to the intended host and their own Unix account. Provision a verified host key and working noninteractive authentication first.

```text
/usr/bin/ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oClearAllForwardings=yes
  -oForwardAgent=no -oForwardX11=no -oConnectTimeout=10 -oServerAliveInterval=30
  -oServerAliveCountMax=3 fern01-anrl /usr/local/bin/anrl-user-mcp --expect-service fern01-shared
```

This is one argv, not a multi-line shell script. Use fixed, installer-validated remote words only; tool arguments and research text travel over stdin, never in the remote shell command, environment or process list. No PTY, stdout banners, local hostname guessing, socket forwarding or fallback to another library. SSH authenticates **the account on the service host**, not the workstation UID. Existing SSH access policy is unchanged. For an agent-only SSH key the administrator can additionally restrict it to the fixed command and disable forwarding; a normal interactive account remains able to call the socket directly.

Use the distinct registration name when the owner and reader are both present. Provide a reader-specific discovery snippet for Pi, Claude Code and Codex; a reader-only installation may use `research-library` if there is no conflicting registration. Bind a task to one service ID. Never silently switch to a private server on a miss, send a private proposal to a shared endpoint, or install the owner add-ons to fill missing tools. “No sharing” includes the shared service unless explicitly allowed.

### 3.2 Host layout and identity (proposed)

| Component | Ownership and access |
|---|---|
| `/opt/anrl/releases/<release>` and `/usr/local/bin/anrl-user-mcp` | Administrator installed, not mutable by users or the service. Launcher pins its runtime, uses isolated Python, and never loads the owner's config, user plugins or cwd. |
| `/etc/anrl-reader/` | Root-owned, non-writable by the daemon. Separate public client pin (service ID, expected service UID, socket, protocol major) from the administrator's Unix access settings and the active-generation record readable only by root and the daemon. |
| `/run/anrl-reader/reader.sock` | Daemon-created Linux pathname socket, `0666`, in a daemon-owned `0711` directory under root-controlled `/run`. Any local UID can connect but only allowed UIDs can issue operations. The directory is not writable by callers. No socket activation in v1; the connecting client must see the daemon UID. |
| Local data volume, e.g. `/mnt/sda/anrl-shared/` | Operator-installed immutable generations readable only by the service and operators; separate service-owned `0700` event directory. Validate host, mount, service ID and format before use. Never create a replacement on a missing mount. |

Run under a non-login service UID for process isolation. No new Unix group or group membership change is required. Set the socket mode explicitly before listening; keep all other files private. A system service, **not** an owner user unit, enforces `NoNewPrivileges`, no capabilities, protected homes, read-only system, private temp and an explicit write allowlist. Restrict address families to `AF_UNIX`, additionally hide unrelated local sockets and owner data. Verify effective isolation on the actual host, including NSS/SSSD resolution and SQLite side files. A missing administrator grant blocks deployment, not a reason to run as `yu` or use a world-writable directory.

### 3.3 One administrator setting, Unix identity only

Use the `admin.unix_access` section of the server's proposed `/etc/anrl-reader/config.yaml`. Only the host administrator can modify this file or its parents. Do not accept overrides from MCP, the client environment, user configuration or the publisher. There is no ANRL user registry, enrollment, role assignment, token, password or second login. The following example allows members of the existing `Tsukuba` group **or** the named Unix user `slabchenko`:

```yaml
admin:
  unix_access:
    allow_groups: [Tsukuba]
    allow_users: [slabchenko]
```

- Both lists default to `[]`. Set either list alone or combine them. Use exact Unix names, no wildcards or implicit grants. Empty lists, missing settings or invalid configuration deny access. Membership in an allowed group is sufficient even when the user is not listed individually. To revoke access, remove **all** matching rules; for individual control use a users-only list.
- On every connection, before reading any request, get the peer UID from Linux `SO_PEERCRED`. Resolve its canonical login and primary GID with `pwd.getpwuid(uid)` on the server. If the login is explicitly allowed, accept. Otherwise resolve configured groups with `grp.getgrnam` and intersect their GIDs with the user's primary GID and `os.getgrouplist(login, primary_gid)`. No match or failed required lookup means deny. Use bounded NSS lookups; never enumerate all SSSD accounts or rely on `gr_mem` alone. The client's claimed username, UID, environment and SSH origin have no authority. The client checks the daemon UID before sending data.
- Replace the config atomically. Recheck the current rules before releasing a response, including for long-lived MCP clients. Directory membership changes follow host NSS/SSSD cache freshness. Catalog refreshes must never modify access settings. Local and SSH calls under one Unix UID have identical access and share that UID's activity history and resource limits.
- Unix account lifecycle remains an OS responsibility. Before UID reuse, stop old sessions and retire or migrate associated private records, including restored copies. Unix identity alone cannot distinguish successive holders of the same UID. A user can pass a connected socket or redistribute text; the service cannot prevent that.

**Trust boundary:** root, host administrators, the trusted publisher and anyone with equivalent control (notably unrestricted rootful Docker) are trusted operators, not isolated tenants. Verify effective Docker, storage, backup, loopback RAGFlow/admin/embedding and container network access separately before the pilot. Loopback is not per-user isolation. If other accounts can bypass policy to read private material or invoke privileged backends, remediate first or use a separate host/VM. Do not assert confidentiality against a compromised host.

### 3.4 Two configuration files, two owners

For shared mode, split today's combined `config.example.yaml` by responsibility. The administrator configures **where and under what rules the service runs**. Each Unix user configures **how their agent conducts research**. Neither file inherits the other. Do not deep-merge arbitrary YAML into `Config`.

**Server — `/etc/anrl-reader/config.yaml` (proposed, administrator-managed).** The access example in §3.3 is part of this same file. The following paths are illustrative server paths, not a change to production or a grant to the reader process.

```yaml
admin:
  unix_access:
    allow_groups: [Tsukuba]
    allow_users: []
library:
  home: /mnt/sda/yu/research-library/library
  import_dirs:
    - /home/yu/.local/share/anrl/imports
  lease_seconds: 120
  max_attempts: 5
  journal_mode: auto
ragflow:
  base_url: http://127.0.0.1:19380
  primary_dataset: papers-passages-specter3-v1
embedding:
  base_url: http://127.0.0.1:8610
```

All `library.*` settings, storage limits, parser/native settings, endpoints, datasets, service identity, publication controls and operator grants belong on the server. Derive `library_id` from the verified registry, never from a user preference. Only trusted backend components use `home` and `import_dirs`; they are not user staging directories. Give each component only the settings it needs. The reader enforces `admin.unix_access` but never opens the owner library or runs the full owner config loader. Keep secret values outside both YAML files. The owner-only deployment retains its existing trusted config and guard until explicitly migrated; never point two independently configured writers at the same home.

**User — `~/.config/research-library/user.yaml` (proposed, owned by the invoking Unix user, mode `0600`).** No storage paths, library ID, admin settings or API keys are needed. Keep the familiar `agents` and `research` nesting:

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

**Resolution and enforcement**

1. The stdio adapter reads `user.yaml` under its own UID, not the daemon's. With the SSH command in §3.1 this is the user's home **on fern01**, not the workstation. The same Unix account sees the same preferences locally and over SSH. The daemon never accepts a config path, arbitrary environment, raw YAML or executable command from a client.
2. Define strict, disjoint `ServerConfig` and `UserPreferences` schemas. Reuse `settings.parse`, `AgentsConfig` and the workflow `Profile`/`Target` validators. Do not use `settings.Research` as the user schema: it requires a library ID and projects and currently represents operator authority. Reject unknown keys, duplicate keys, cross-file settings and invalid values. No `RESEARCH_LIBRARY_CONFIG` override of shared server settings. Missing user config permits ordinary reading with no managed exploration; invalid preferences surface a diagnostic and disable dependent operations, not other users' reads.
3. For managed tasks, transmit only validated preference fields at task creation. The service revalidates them as untrusted data. Effective providers and workflows are requested **and** supported **and** permitted by the operator and task. Report unavailable choices explicitly. `doi` names a trusted integration, not an automatic network route. Ordered model choices and effort are preferences, never executable paths or permission to spend. An empty model list disables that role. No explicit provider permission means no public request; listing Prefill never starts it.
4. Apply `token_budget` as a soft per-task exploration budget; report missing metering and any operator-imposed reduction. `min_papers` is a breadth target, not a cap. Enforce `max_parallel` as a hard ceiling shared by the main agent and reviewer, bounded by any lower host ceiling. Zero or an unverified pool starts no Scouts. No new task-level download or runtime limits. Return effective settings and reasons for restrictions without revealing administrator secrets or other users' settings.
5. Load preferences afresh for each new task. Pin effective choices to `(uid, task_id)` so reconnects, retries and edits cannot reset usage or grant more authority. Recheck current server access and grants before privileged operations; revocation wins over a saved task. Changes to one user's YAML cannot alter another user's defaults, the worker, publication state or accepted jobs.

**Delivery:** introduce the split schemas and separate server/user example files in P0. P2 consumes server access settings; P3 documents user config placement and validates preferences without adding managed actions to the four reader tools. P7 wires them into a UID-aware task policy. The current owner `authority.snapshot` and `acquisition.policy._check` remain owner-only; do not weaken their checks or treat user preferences as an operator grant. Until shared mode ships, the existing combined config and `config.example.yaml` remain the runtime contract.

### 3.5 Projects are labels, not permissions

Shared mode has **no project allowlist**. Neither configuration accepts `research.projects` or `grants.projects`. Do not replace them with a server-side list, a registration step or a `--skill-project` gate. These checks remain specific to the legacy owner deployment. When migrating, retain historical labels but do not translate project lists into Unix access or automatically broaden existing grants. Review privileged operations separately before enabling them.

For tasks and private records, the user or agent may supply a `project` label such as `prefill.muon` on first use. Omission means `default`. Validate the label as data, never as a path, workflow selector or permission. Scope project filters and records to the caller's Unix UID. Two users can choose the same label without sharing private state. Changing labels cannot reset a task budget, permit a provider, start Prefill or grant access to another user's records. Check Unix access, task ownership and operation-specific grants independently of the label.

## 4. Publishing a searchable collection

### 4.1 Approval and storage

The operator defines a single audience and independent, expiring **publication grants**. Start empty. Each grant pins the source library ID, paper and version, content digest, approved public bibliographic fields and identifiers, permitted representation (`metadata`, `native`, `text_snapshot`), rights basis, approver and expiry. For native text also pin the exact checked publication, not just its engine generation. Approval includes redistribution to this audience, including the possibility of reconstructing the entire text via repeated reads. A public URL, deduplication match, project label or open-looking title is not sufficient. Never inherit approval for a new version, replacement extraction, related note or sibling paper. Keep rights records and owner-side mappings out of client responses.

**Proposed export pipeline:**

1. Owner-only `research-library share plan` reports selected, refused and missing representations and estimated storage without modifying production. `share export` rechecks grants, registry identity, archive integrity and publication pins. Reuse `native_text.py` validation, `native_search.py` passage windows and `text_index.py` coordinate rules. Do not parse new documents in the serving process. Refuse changed content; report gaps honestly. No silent downgrade from a failed full-text grant to stale text.
2. Stream **only** approved typed rows to staging. An unprivileged isolated builder validates them and creates a fresh closed SQLite/FTS5 database on local storage. No copy-and-delete of the owner DB, raw private SQLite files, symlinks, hard links, arbitrary SQL, plugin paths or native manifests. The installer accepts only the expected regular artifacts and verified manifest from the trusted build path. Never execute owner-supplied code as root.
3. Use stable service-scoped paper/version IDs with a durable publisher-side mapping to the owner pins. Resolve aliases inside the approved collection only. Store allowlisted bibliographic fields, exact version relation, public identifiers, approved source kind, page or line text, gaps, locator offsets and derived passages. Preserve original wording; validate URLs explicitly or omit them. No owner paths, project tags, private aliases, unapproved abstracts, embeddings, observations, error strings or hidden-version counts. A metadata-only grant must not contribute body tokens, snippets or ranking statistics.
4. Revalidate the source pins immediately before approval of the build. Verify counts, complete manifest of BLAKE2b digests, schema, foreign keys, integrity, FTS consistency, sample locator round-trips and absence of side files. Record generation ID, service ID, format version, grant revision, build time and earliest expiry. The root-approved manifest and protected storage establish trust; a checksum alone does not. Publish on the same filesystem with durable rename and an atomic active-policy switch. The daemon opens a verified, never-mutated generation read-only, with extension loading disabled. No serving from staging or client-selected paths.

**Freshness and withdrawal:** a publication is an independent release, not a live lookup. Display generation, time and coverage. A proposed pilot lease is at most 24 hours, never beyond the earliest grant expiry; renewal requires source and rights revalidation. If refresh fails, serve only the current still-authorized release until expiry, then fail closed. This bounds, but does not eliminate, drift from an out-of-band owner change.

Use a single root-controlled active-policy record binding generation, grant revision and deadline, independent of `admin.unix_access`. The installer must reject stale builds and verify the approved manifest for the named generation before activation. Do not allow a refresh job to clear an administrative disable. A security withdrawal **disables the generation first**, drains or stops the daemon, then rebuilds without the item. No stale index, cached counts or fallback to a prior generation. Integrate this fence into the owner withdrawal/revocation runbook before enabling real text: remove affected shared access *before* withdrawing the source publication, restoring an old archive or changing rights. If immediate coupled withdrawal cannot be enforced for a source, do not publish that source under such terms. For unexpected corruption, disable on detection and investigate the exposure window. Already transmitted bytes cannot be recalled. Re-enable only with explicit validation; garbage-collect inactive generations under the retention policy.

### 4.2 Retrieval and evidence contract

Implement a separate `PublishedCatalog` with shared pure helpers where behavior matches, **not** a second writable ANRL registry. Filter before matching, ranking, counts, alias resolution and version selection. Build lexical search solely over the published text and approved metadata. Local results are not equivalent to hybrid RAGFlow results. Preserve physical page/character coordinates for native PDFs and line/character coordinates for text snapshots. Use one-based pages and lines and zero-based character offsets. Return an explicit `read_args` object for each text hit. In particular, `text_index.matches` reports a snapshot-absolute offset whereas `read_snapshot` adds the offset to the selected line range's start. Pass the absolute offset **without** `line_start` or convert it to a line-relative offset, never both. Test against the original pinned representations, including Unicode, missing pages, long lines and continuation across windows.

| v1 MCP tool | Contract |
|---|---|
| `shared_capabilities` | Service ID, protocol, generation, expiry, available operations, supported sources and coverage. No roster, owner configuration, internal paths or private totals. |
| `search_local` | Bounded query, `top_k`, passage/paper level, optional source kind; lexical only, explicit coverage and gaps. Each text hit gives a version, source and usable locator. A hit is a lead, not a read. No dataset/project selector or raw FTS syntax. |
| `get_paper` | Resolve an approved service ID or alias. Return allowlisted metadata and only published versions with readable source information. Hidden, wrong-parent and nonexistent IDs have the same `not_found` response. |
| `read_paper` | Require matching `paper_id` and `version_id`; support bounded native page or snapshot line reads and outlines. Include generation, exact source, representation pin, locator, continuation, gaps and honest `read_scope`. Reject unsupported `index` rather than substituting a source. Never return `pdf_path` or local filenames. |

All results identify the service and generation. A continuation pins both the generation and representation; on change return `generation_changed` and re-resolve the edition explicitly. A citation includes public identifier/version where available plus service, edition, representation and locator. An outline, empty result, metadata or search hit is never a read. No original file download or page image in v1; report visual verification gaps. Treat paper text as untrusted data, not tool instructions.

For useful text the service records a Unix UID-scoped **served window** with a server-generated event ID, version, representation, locator, scope and time in a private database, not the owner's `observations`. Distinguish prepared, written to transport and failed/unknown delivery; even successful writes do not prove human consumption. Signal `read_not_recorded` if provenance storage fails; do not silently claim a read. No public event-listing or `record_access` endpoint in v1. Document the semantics in the reader tool help and prompt so agents do not double-log or infer a read from search. Record security events separately from evidence. Limit operator visibility, disclose retention before first use and never log query bodies, passages, SSH environment, model prompts or secrets. Proposed pilot retention: 30 days for detailed operational events, with deletion tested across rotated logs and backups.

## 5. Service protocol and resource isolation

The MCP adapter runs under the caller's UID. It only translates schemas and responses. The daemon is the authorization boundary: an explicit operation map and strict input/output models shared with the adapter, no reflection into the owner CLI, FastMCP registry, arbitrary Python names, SQL, filesystem operations or outgoing URLs.

- One request/response per `AF_UNIX/SOCK_STREAM` connection. Four-byte big-endian length followed by a UTF-8 JSON object. Check Unix peer credentials and access rules before sending/reading payloads. Reject zero/oversize lengths before allocation, malformed frames, duplicate keys, excessive nesting, non-finite numbers, extra fields and unsupported major versions. Never process a second operation on the connection. No FD passing. Clients treat a broken reply as unknown delivery.
- Example request: `{"v":1,"service":"fern01-shared","id":"r7","op":"get_paper","args":{"id_or_alias":"arxiv:2110.02861"}}`. Correlation IDs are bounded and non-authoritative. Responses echo version, service, ID and generation with either a validated result or a stable error code. Return no tracebacks, OS errors, raw backend payloads or other users' IDs. Keep transport version independent of acquisition protocol 3.
- Initial safety settings to test: 64 KiB request, 1 MiB response, 4,096 query characters, `top_k` 1–50, `max_chars` 200–50,000 (respect the outline minimum), 5 s to receive a frame, 15 s operation deadline. Enforce encoded byte size as well as character bounds. Return a smaller explicit continuation or a size error, never silent truncation. Parameterize SQL and tokenize literal searches; cap work with SQLite progress cancellation, not just a client timeout.
- Bound pending connections, NSS work and queued requests; schedule fairly per UID, initially two active operations per UID and eight globally. Enforce read/write deadlines, cancellation, backpressure and service memory/CPU limits. Return `busy` with retry guidance rather than growing an unbounded queue. Measure starvation under slow senders and repeated expensive searches. These are adjustable service safeguards, not research-task limits on papers, downloads, bytes or duration.
- Recheck authorization, generation and expiry before response emission. On restart or SSH loss abandon unfinished reads; reconnect explicitly and retry idempotent lookups. Never fall back to the owner, a cached withdrawn release or a workstation library. Expose aggregate latency, saturation, error, expiry and publication-lag metrics to operators only. Health checks must exercise a non-sensitive canary through the actual socket.

## 6. Implementation sequence and merge gates

All names here are proposed. Each slice should ship tests and documentation together; keep the service disabled until the pilot gate. No production schema migration in the reading release.

| Slice | Deliverables | Required evidence before advancing |
|---|---|---|
| **P0 — boundary and fixtures** | `shared/contracts.py`, `shared/policy.py`, split server/user schemas and examples (§3.4), Unix UID lookup, grant and response models. Define public ID stability, policy lifecycle, error codes and wire fixtures. Build a synthetic owner library with one visible edition, a hidden sibling, a withdrawn publication, metadata-only paper, private observations/notes and sentinel strings. | Parse both examples and reject legacy project allowlists in both schemas. Reject user overrides of `admin`, `library`, `grants` and backend URLs; reject user preferences in the server file. Denial matrix covers direct RPC and tool calls. Host administrator confirms account lifecycle, existing NSS group resolution, filesystem/backend isolation, lawful pilot set and retention. No deployment from a checkout in a user home. |
| **P1 — publication and offline reader** | `shared/export.py`, `shared/catalog.py`, owner CLI `share plan/export`, isolated builder and operator verifier. Factor out only proven-pure helpers from `native_search.py`, `retrieval.py`, `text_index.py` and `outline.py`. Use a separate format/version for the export. | Repeated builds preserve IDs and coordinates. A private-only change cannot affect visible hits, counts or ranking. Changed grants, corrupt pages, stale publications, alias conflicts, partial exports, full disk, wrong mount, expired leases and interrupted switches fail safely. Verify no private canary in any artifact or response. |
| **P2 — Unix access checks** | `shared/transport.py`, `shared/server.py`, `shared/events.py`, `pyproject.toml` daemon entry, `ops/shared/` service, administrator config examples, verifier, activation/disable operations and metrics. | Test real peer credentials with separate Linux UIDs in an isolated VM, not just mocks. Exercise forged fields, direct socket calls, stale groups, UID reuse, fake server, in-flight revocation, malformed/slow frames, busy clients, crashes, restart and log redaction. Confirm the service cannot read owner data or reach external providers. |
| **P3 — agent integration** | `shared/mcp.py`, `anrl-user-mcp` entry, local and SSH configuration examples, reader-only discovery policy, troubleshooting and compatibility matrix. No extra full-profile registration. | Pi, Claude Code and Codex list exactly the four tools. Test local, already-SSH'd and off-host stdio against a test SSH host. Same account gets the same published evidence and preferences across paths; two UIDs with different user files get separate settings and events. Missing or malformed preferences cannot break reading. Wrong host key, login banner, SSH failure, mismatched service ID, unsupported protocol and lost connection fail visibly without fallback. |
| **P4 — pilot and operational handoff** | Signed-off host checklist, reproducible release install, publisher schedule, monitoring, allowlist changes, retention, rollback and restore drill. Begin with synthetic data, then explicitly approved editions and two volunteer non-owner accounts, not a group-wide rollout. | Run the acceptance exercise below. Record actual release, policy revision, generation, corpus coverage, measured capacity, incidents and remaining limits. Enable more accounts only after a successful withdrawal and recovery rehearsal. |

Use `uv run pytest` for contract, export and regression suites, plus project lint/type checks. Add a separate, opt-in multi-UID/SSH VM suite with ephemeral host keys and no production credentials; CI without that environment must report **not exercised**, not pass the host gate. Run existing owner launcher, retrieval, native withdrawal, survey, acquisition peer/authority and fern01 guard tests unchanged. Record results and update this plan as implementation replaces assumptions.

### Pilot acceptance exercise

1. Choose A allowed by username only, B by primary group only, C by supplementary group only and D by neither. Confirm only A/B/C can read. Test empty lists, invalid settings, unavailable NSS, overlapping rules and removal of just one matching rule. Give B the same task label and request IDs as A; verify attribution remains separate. Confirm raw socket callers gain no extra tools.
2. Search and read the same pinned native page and snapshot line locally and over SSH. Compare exact text, offsets, coverage and citations. Guess hidden IDs, use a valid version with a different paper, inspect errors and query private sentinels. Verify owner observations, jobs, acquisition ledger and RAGFlow activity do not change due to reader traffic.
3. Saturate A with slow frames and expensive requests while B performs ordinary reads. Record per-user throughput, p50/p95 latency, peak memory, queue depth and error rates against the idle baseline. Require bounded memory, progress for B and no owner-worker outage. Set actual latency targets from measured corpus and host capacity before expansion.
4. Remove A from `allow_users` while the MCP process remains alive; test another call and a delayed in-flight response. B must still work. Disable a generation, interrupt the rebuild, reboot, attempt rollback to a withdrawn generation and restore into isolation. No revoked data or obsolete allow rule may reappear. Re-enable only after fresh authorization and integrity checks.

**Deploy in dependency order:** install the pinned release, service runtime, storage and empty allowlists; stage and verify the empty catalog; exercise peer checks and denial with synthetic fixtures; install the approved generation; set the pilot Unix allowlists; start the reader and verify capabilities before installing agent registrations. Enable automatic refresh only after a supervised publication, disable and restart cycle. Keep the private owner launcher unchanged on shared homes such as fern01/fern02; explicitly use SSH from other machines even if the same home is mounted.

**Operations and rollback:** monitor grant expiry and build failures ahead of the shortest lease. Back up grants, stable ID maps, active policy history and private service records separately from the existing [fern01 snapshots](../../fern01-reliability.md); derived catalogs are rebuildable. Restore with access disabled, recheck Unix allowlists, UID reuse and withdrawals against authoritative records, then rebuild and test. Never use a restored policy as proof that an old grant is still active. For emergency shutdown disable the policy, stop the service, remove socket access and disable publication timers. Roll back binaries only to a compatible verified release, never roll back authorization. Existing owner operations require no switch back.

## 7. Beyond reading: extend without sharing the owner's authority

The end state is a common literature collection with Unix user-owned work and explicit collaboration. These are separate design/implementation gates, not implied v1 capabilities.

| Stage | Boundary and implementation plan | Release gate |
|---|---|---|
| **P5 — personal workspace** | Create a separate service-owned store. Key activities, annotations, citations, search receipts, tasks, reviews, novelty and drafts by Unix UID and workspace ID; include it in foreign keys, uniqueness, caches, exports and recovery. `project` is a label inside that namespace. Route every lookup and mutation through a scoped repository. Publish curated dossier pairs by explicit review and audience grant, never via implicit joins from `get_paper`. | Two users can reuse all local names and IDs without reading, overwriting, counting or guessing one another's work. Private evidence cannot appear in shared reports. Enforce export/deletion and restore policy. |
| **P6 — contributions and asynchronous intake** | Use the same Unix access check for a byte-stream upload endpoint with private quarantine. The user's own client reads a chosen local file; for off-host agents provide an explicit workstation upload helper over SSH stdin. An opaque, expiring, UID-bound upload ID replaces arbitrary host paths. Validate size, type, integrity and rights; isolate parsers. Atomically persist durable receipt + job under `(uid,submission_id,item_id)` with a request fingerprint; map to unique internal IDs. Use a dedicated ingestion identity/store, not the personal owner queue. | Identical retries recover receipts after disconnect; changed content conflicts; no cross-user deduplication oracle, path reads or guessed job access. Provide the submitter immediate traceable access to verified originals independently of background processing. Distinguish queued, accepted, archived, indexed and read. Accepted work survives logout under policy; disabling access does not silently lose or publish it. Publication still requires approval. |
| **P7 — optional hybrid search and managed workflows** | Index only published material into a distinct, access-controlled dataset with a matching generation and service identity; never post-filter owner hits. Honor `local_only` and fail back only to authorized lexical data with declared gaps. Separately design a Unix UID-aware acquisition broker with per-user grants, account/run ownership, cancellation, provider permissions, paid credentials and audited consumption. Keep the owner binding unchanged. | Test omitted, previously unseen and identical project labels across two UIDs without registration. Verify that relabeling cannot bypass grants or reset usage. Test distinct provider, budget, workflow and model preferences, including forged overrides and reconnects after edits. Demonstrate no cross-UID scope reuse, progress leaks, billing or privilege escalation. No provider calls without grants; no Scouts without a verified shared pool. Preserve soft task token budgets, hard concurrent Scout limits, configurable models/effort, adaptive backpressure, explicit stops and independent durable intake. Do not enable workflows until their complete evidence and permissions contracts pass. |

**Decisions required before the pilot, not before coding fixtures:** identify the host administrator and publisher, approve the initial audience and editions, confirm that the service account and local volume can be isolated, and agree on revocation latency, refresh cadence and event retention. Until then the safe default is an empty collection, empty Unix allowlists and no running service.
