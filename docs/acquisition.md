# Managed literature acquisition v2 — opt-in operator guide

Status: implemented for a trusted local Linux host, **not activated**. No credential, provider run, scheduler, background daemon, task authority or migration is installed by an upgrade. See [acceptance and boundaries](../reports/DOING/acquisition/a5.md). A separately authorized, isolated host canary is still required before activation. Do not give an agent an owner shell or access to the ledger. The CLI is not an OS security boundary.

## Installation and capability check

1. Keep the same library configuration for the host, CLI, worker and MCP. Use `research-library doctor --json` and `research-library acquisition status --json`. Keep the existing `agents` structure in the main config, including **explicit** `agents.scout.max_parallel`, ordered `scout.models`, `review.models` (`model@cli`), effort and `allow_scout`. Keep cross-family verification for completed reviews. These are policy hints, not launch grants. Managed capacity is task-wide, not additive across workflows or reviewers.
2. The following is an example **separate** `~/.config/research-library/acquisition-v2.yaml`, owned by the operator, mode 0600. No default values are granted. Replace the library ID and choose authorized projects and values. Enable only needed profiles. Unknown fields, retired budgets, anchors, unsafe permissions and foreign installations are refused. Empty `providers` enables local-only work.

```yaml
acquisition:
  version: 2
  library_id: replace-with-actual-library-id
  projects: [demo]
  providers: [arxiv]
  token_budget: 900000
  workflows:
    ordinary-research-survey: {min_papers: 20}
    deep-research: {min_papers: 100}
    novelty-check.standard: {min_papers: 30}
    novelty-check.rigorous: {min_papers: 60}
    research-prefill: {min_papers: 150}
```

3. Owner only: `research-library acquisition install LIBRARY_ID --json` explicitly creates the private `acquisition-v2` subtree under `library.home`, outside legacy registry transfers. For downloads authorize its `staging` subdirectory in `library.import_dirs` (not the entire library). Recheck `installed` and `staging_approved`. Start the existing `research-library worker` separately. A stopped worker cannot make a positive screen into an archive.
4. Link all four skills together with the existing installer. The default/full MCP server does **not** include acquisition. If authorized, add a separate private stdio registration with the same executable, `research-library-mcp --profile acquisition`. Expose its single `acquisition` tool only to the principal agent for the matching run. Never pass its random run handle to Scouts, providers, logs or independent reviewers. Give each independent check a separate scope/cohort. No opt-in profile is needed for direct answers or Quick.

## Host contract and recovery

`research-library acquisition schema` prints the exact JSON types. The following are operator examples, **not** actions for a model. Use private files and an isolated account/process namespace; CLI arguments may be visible to peers. The Python API avoids putting handles on command lines.

```sh
research-library acquisition open ISSUER AUTHENTICATED_TASK REQUEST scope.json --json
research-library acquisition apply RUN local.json --json
research-library acquisition route RUN route.json --json
research-library acquisition dispatch RUN ROUTE_KEY --json
research-library acquisition apply RUN screen.json --json
research-library acquisition pump RUN --json
research-library acquisition apply RUN progress.json --json
```

Example file contents in order of first use:

```json
{"project":"demo","workflow":"ordinary-research-survey","question":"Example public topic","cutoff":"2025-01-01","providers":["arxiv"]}
{"op":"local","query":"example public topic"}
{"task_id":"demo-public","query":"all:example","facet":"replication","cursor":0}
{"op":"screen","work":{"identifier":"arxiv:2101.12345v2","title":"Example only","published":"2021-01-28"},"reason":"Tests the same mechanism"}
{"op":"progress","cursor":0}
```

Use actual checked metadata, not the example. A matching `open` resumes; a changed payload conflicts. Only an authenticated new task creates fresh spend. `parent` links a subsequent correction to an answered run in the same project and cohort. It does not confer permission. The host checks exclusions, authorized public terms, provider access and the selected edition. Do not send private questions to a provider. Route keys include run, task, purpose, facet, date window, cursor and claim/revision. Follow returned page cursors; a ranked page is not exhaustive. Replay the same key to recover its receipt; a retry is a new key with `retry_of` after a failed attempt. Check `cutoff_status` and supply full publication dates when known; year-only and unknown dates need human or agent judgment, never exact-cutoff claims.

`apply` and MCP share the same reducer. See [agent examples](../skills/ordinary-research-survey/acquisition.md). Use `adjudicate` with `key`, optional `group` (another key), `withdrawn` and `reason` to link aliases or correct a decision. This does not recall accepted jobs. Screen every relevant edition, even when already beyond the target. No reading quota. Deliver incremental progress via `next_cursor`; inspect the epoch, new events and any identity conflict before republishing a stale answer. `publish` freezes the answer, not the live status. Provisional native references cannot satisfy saved-artifact pins. A representation gap is not proof of a paper's findings. No Prefill body reads or synthesis.

* **Host scheduling:** enqueue only approved queries; a `pump` is one resumable pass, not a service. Call as work arrives and after indicated retries, not a tight loop. The host must maintain progress independently of the foreground client. The sole built-in provider is the arXiv Atom API plus exact-version arXiv PDFs. Serialize provider requests across processes, with at least three seconds between starts, jitter, Retry-After and adaptive delay. Strict direct HTTPS only, no redirects, implicit credentials or arbitrary URLs. Restart interrupted transfers from byte zero; no unvalidated range concatenation. For other sources use separately authorized existing intake and report its receipts separately. A DOI alone is not a download permission. Unsupported routes remain gaps.
* **Pressure:** installation PDF and archive safeguards are not per-task budgets. Avoid staging below two maximum PDF sizes of free space. Pause new downloads at 512 pending registry jobs, recover below 256. This is recoverable backpressure, not a lifetime file cap. There is no v1 candidate, byte, time or file budget. One eligible item is enough to submit. A stable receipt with job ID means accepted; `pump` or `reconcile` binds successful imports. Compare digest, edition and paper. Index and actual reads are separate. Staging is outside the session cache. Kernel file locks fence local owners; use a local filesystem, not a shared/network ledger.
* **Usage:** feed authenticated call reports into `acquisition.ledger.observe` using a stable per-call ID and role, or `acquisition.host.account_reports` for Claude messages. `Usage.pi` and `Usage.claude` add disjoint cache fields; do not add reasoning already included in output. Replace estimates with actuals and mark corrections explicitly. No exact visibility is assumed. No new exploration after a recorded stop. Allow final synthesis and previously identified transfers, not extra searches. Record late usage. An owner can use `acquisition extend RUN` only after increasing the policy budget above the stopped limit and signal. Never reopen a cancellation.
* **Processes:** call `ledger.schedule` then `host.dispatch` with a trusted gated launcher and nonblocking local release callback. Record grant and PID before returning from the launcher. Require a fresh Linux session, no breakaway children and a fail-closed gate. Verify the actual model/effort separately. Any exception, including a failed post-start check, requires the supervisor to kill and reap its child, then `ledger.reconcile`; an unbound grant needs independent proof that no work launched. Never guess from a timeout. With no trustworthy launcher, use zero Scouts. No bundled sandbox, CLI launcher or automatic usage hook. Do not depend on prompts to enforce isolation.
* **Stops:** `acquisition control RUN pause|resume|cancel` (choose one). Cancel fences the account first and attempts Linux pidfd termination. Follow up returned unresolved grants until confirmed exit. On revocation the supervisor must fence/cancel and reap any live children. Reconcile jobs even when no child remains. `acquisition reconcile RUN --json` is **owner-only** after revocation/rollback: no new network or submission; reconcile attempts, accepted jobs and staging. Agent progress deliberately fails closed if policy is removed. Keep lock order ledger then registry for admission. Retry `busy` without minting another ID.

## Migration and rollback

Do not convert old grants. Inventory old runs, accepted jobs, outstanding reservations and custody. Fence old dispatch, resolve uncertain attempts and finish custody through the old protocol. Reuse only authorized leads and verified library editions. Open a separate v2 task only under independent authority. To roll back, fence starts, cancel and reap active children, reconcile receipts and staging, disable the separate MCP profile and sidecar, and restore direct skills. Preserve the ledger and registry; accepted jobs remain library-owned. Do not infer a v1 deadline or reset usage on restart. No legacy reader or new-start path was deleted.
