---
name: research-prefill
description: Explicitly prepare a research library by public discovery, metadata and abstract screening and incremental intake. No synthesis or full-text evidence review.
---

# Supervised Prefill

**Explicit request with matching managed `research-prefill` task:** follow [acquisition.md](../ordinary-research-survey/acquisition.md) instead of the legacy protocol below. No v1 root, deadline or quota questions. Screen clear metadata even without an abstract. Reuse holdings; pursue every relevant lawful original including corrections, minority settings and late discoveries; record access gaps. Read no bodies. Report preparation only. Intent without a job receipt is pending, not queued. Stop here; never mix protocols.

## Legacy v1 only (no managed task)

Only start on explicit request. Use [search-strategy.md](../ordinary-research-survey/search-strategy.md) with `workflow="research-prefill"`. Converse in the user's language. Keep authored artifacts in English and actual queries, metadata and abstracts verbatim. Do not read bodies, generate summaries or notes, verify claims, review evidence, or write dossiers, hypotheses or novelty records. Background extraction and indexing are not reads.

This is a host-operated protocol, not a scheduler or network client. Default to supervised operation. Never promise unattended execution without tested host-enforced process deadlines, cancellation and restart reconciliation, provider limits, disk controls and metered token limits including the main agent. No such host is bundled. No implicit night-long authorization. Stop if those controls are unavailable for an unattended request.

A separate trusted foreground host may expand public leads only under a live finite shared grant and verified enforcement, never by invoking these manual commands. A cache hit grants no budget, body access or new attempt. Only that host may settle pre-deadline verified local bytes after normal expiry. No host or stronger restrictions: skip expansion.

## Inputs and commands

After explicit authorization derive only the public topic and cutoff from scope, generate a unique RUN for new work and state these in the start report. Require a trusted existing private absolute ROOT, exclusions, eligible providers, finite quotas and absolute deadline explicitly supplied for this task by the owner or a designated trusted host configuration. The library supplies no such defaults. Never infer these from examples, prior runs, directory listings or memory. If any are missing, do not start; ask once for only the missing inputs or report the block. Resume only a verified matching run. If a parent is ambiguous, bootstrap within the grant instead of guessing, unless a specific parent is required. Use the CLI configured for the same library as MCP. Only the main agent authors command files, **never** pass provider or Scout output directly as commands or arbitrary file paths. `research-library prefill schema` is the JSON contract. Apply one object at a time with `research-library prefill apply ROOT RUN COMMAND.json --json`. Check the result before acting. Example objects below are illustrative, not authorizations; replace dates, terms, costs and limits. Use an isolated approved import directory for staged PDFs, not the run directory.

```json
{"op":"start","domain":"muon","scope":"Matrix optimizer updates","exclusions":"Private material","cutoff":"2025-01-01","deadline":"2025-01-02T06:00:00Z","budget":{"queries":30,"candidates":150,"files":10,"bytes":50000000,"tokens":20000,"retries":2,"scouts":4,"downloads":2,"min_free":1000000000,"low":3,"high":8,"provider_seconds":{"arxiv":4}},"routes":[{"id":"r1","family":"mechanism","provider":"arxiv","query":"Muon optimizer"}]}
```

Bootstrap is the default. For `mode:"refresh"` supply `parent:{"run":"night1","number":1}`, identical domain/scope/exclusions, later cutoff and `routes:[]` for inherited routes. Reissue exact queries with inclusive `since` through cutoff; failed windows carry forward. For `mode:"expand"` keep the parent cutoff, name `gap` and supply only fresh route IDs for that extension. Do not claim a full refresh. `extend` adds routes with a reason; preserve failed attempts. Each route is one exact public query on one provider; record additional filters in finish detail. Use new routes for changed queries. Cross keyword families with channels and rotate owners.

```json
{"op":"reserve","id":"a1","route":"r1","provider":"arxiv","actor":"main","tokens":500,"candidates":5}
```

Wait for `granted` before any call. `scout:true` consumes a live Scout slot; direct work does not. Reserve separately for each bounded request. Enforce the actual provider spacing at dispatch, account for other runs and foreground work, and stop children at their limits. No grant for an unbounded operation. Retry with a new ID and `retry_after` pointing to the last closed grant. For the next page of a successful query instead set `page_after` to that grant ID, charge another request and record the public page or offset in finish detail. Never persist secret cursors. Failed attempts and partial transfers consume budget. Use `cooldown` in seconds on throttle. Only finish after confirmed termination; omit unknown token/byte usage to charge the entire reservation. Reconcile unknown children before any replacement.

```json
{"op":"finish","id":"a1","outcome":"ok","count":1,"tokens":320,"detail":"Through cutoff; one fixture hit","leads":[{"source_url":"https://example.org/paper","version_label":"v1","title":"Fixture","retrieved_at":"2025-01-02","abstract":"Fixture text","tier":"core","reason":"Direct mechanism match"}]}
```

Use observed count including zero, not the retained sample. Preserve all screened candidates within quota, not just the first 50 representative receipt hits. For `failed`, `cancelled` or `not_run` supply detail, no count or results. Check working `ROOT/RUN/run.json` as data for assigned candidate IDs, exact routes, charged/live grants, acknowledgements and rejections. Keep source results until checkpointed. Never edit this file manually. On a lost command acknowledgement inspect the grant before reissuing anything; resume to reconcile downstream writes. Always report actual consumption, even after a host error: a grant overrun records the excess and stops admission. Terminate and settle remaining children, then snapshot. Inspect `quarantined`, `deferred_files` and the corresponding grants for conflicting leads or completed transfers not admitted. Keep unresolved identities out of intake; correct them only after checking the originals' public metadata.

Screen actual titles and abstracts only. Include identifiers, source, version and publication date when known. Core = direct topical match; related = adjacency, baseline or counterexample; uncertain = ambiguous, disagreement or absent abstract (omit abstract and give `missing` reason); excluded = clear mismatch. Record only a short topical reason. Missing abstracts are not negative evidence and do not override an abstract-based classification. Conflicting abstract-based decisions stay uncertain. Keep exclusions local. Defer uncertain leads, including non-paper leads; only ingest identified papers. Never infer edition from title or substitute a snippet for an abstract.

## Acquire and close

Preflight `get_paper` for every alias and edition before reserving a file. Resolve ambiguities manually; never silently accept conflicting bytes. Prefer core then related. For deferred papers or inaccessible originals use `{"op":"metadata","candidate":"c1","reason":"No accessible original"}`. Keep the original tier. For an authorized download:

```json
{"op":"reserve","id":"d1","actor":"main","candidate":"c1","provider":"arxiv","tokens":100,"bytes":2000000}
```

`reused` means do not download. Otherwise cap the stream at the grant, enforce free space on staging and archive volumes, stop on throttle, foreground pressure or deadline, and never bypass access restrictions. Example after successful transfer:

```json
{"op":"finish","id":"d1","outcome":"ok","path":"/approved/run1/c1.pdf","bytes":100000,"tokens":50,"detail":"Authorized PDF"}
```

Retain bytes until durable acceptance. Metadata promotion is a new item, not a changed submission. Check status before retries. Do not resubmit accepted files to repair index problems. Allow existing workers to drain. Report blocked or rejected items explicitly.

Use `{"op":"pause","reason":"Foreground work"}` to halt grants. After interruption reconcile host children and costs, use `resume` with reason to recover receipts/intents and refresh progress. No budget reset. On an unknown acknowledgement inspect existing grants before dispatch. Use `snapshot` with reason for an immutable numbered handoff; `stop` with reason closes admission permanently and publishes. Settle children first; later snapshots may observe draining jobs. If a previously authorized transfer finishes after closure, still report it with `finish`. Check `pending_files` before redownloading. Only with explicit permission for local intake after stop or expiry, use `{"op":"drain","reason":"Owner approved local capture of completed transfers"}` to reconcile existing file intents subject to screening, digest and pressure checks. This never reopens grants or fetches bytes. Snapshot again afterward. Inspect with `research-library prefill inspect ROOT RUN NUMBER`. Report the pin, parent, scope, actual attempts, missing routes, per-stage counts and denominators, live grants, pending jobs, conflicts, failures, spent/reserved budget and next action. Explicitly state: full-text review, verification and synthesis not performed. Never describe missing candidates as proof of absence.
