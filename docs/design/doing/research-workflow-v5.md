# Four research skills, one acquisition workflow

**Status: protocol 5 release candidate, not deployed.** The implementation branch starts at `fbf21e8` (protocol 4). See the [isolated rehearsal and remaining gates](../../../reports/DOING/acquisition/workflow-v5.md). [Illustrated walkthrough in Chinese](research-workflow-v5.html) · [Observed Prefill failures](prefill-batch-intake.md#why) · [Current architecture](../project-overview.html) · [Current skill flows](../skills-workflow.html).

This supersedes the **solution** in `prefill-batch-intake.md`, not a second implementation. Keep that document as the incident record. This document governs all four skills. It does not authorize changing a running library, enabling a provider, spending a review budget or starting a Prefill.

## 1. Decision

**Choose the deliverable once. Discover, register and read incrementally. Finish the answer independently of delivery.** A literature request does not need a chain of four skills. Each skill uses the same acquisition operations and adds only the work its deliverable requires.

```text
Agent      scope → local sources → public gaps → select editions → screen(groups)
                                                            │
Host       ◀────────────────────── registered requests ──────┘
           reuse intact copies or resolve, enrich and verify missing originals
           ├─→ immediate access for research (not Prefill)
           └─→ durable intake → worker archives → native text and index

Research   open chosen originals → compare → answer, draft pair or assessment
                       └─→ new terms or contradictions → revisit discovery
Prefill    report selection, live status and gaps without reading bodies
```

The arrows are dependencies, not a barrier between stages. Read an existing original immediately. Register each useful group as it becomes available, including relevant editions nobody plans to read. Do not wait for a batch, archive, parser, index or all providers before giving a useful result.

### What changes and why

| Baseline observation | Decision | Observable result |
|---|---|---|
| The shared guide requires a census **and** local search. Prefill's `local` is an unpaged substring lookup. | One scoped `local` for managed work. Separate pageable phrase matches from ranked suggestions. | No empty query. A ranked page cannot be mistaken for coverage of all exact hits. |
| `screen` accepts one title-bearing object. Only `bind` crosses the host socket; other commands run in the MCP/CLI process. | Batch decisions, not network calls. The host enriches during its existing resolution step. | No model-written loop, private handle file, foreground provider wait or second online arXiv lookup. |
| An acquisition title, even a wrong one, can survive intake indefinitely. A publication date alone does not populate `papers.year`. | Separate submitted hints from source facts. Fix the entire source → intake → registry path. | Missing data stays visible; a known contradiction cannot silently become a catalog fact. |
| `progress` lacks breadth, usage, epoch and withdrawals. `details` first page bundles accounting, routes and items. | One live summary with a short exception page; targeted detail views. | A report and an early read no longer require walking the whole task. |
| `publish` finishes exploration. A frozen queue count is obsolete during background delivery. | Prefill has no answer to publish. Separate answer snapshots, research artifacts and current delivery. | A subsequent status query returns new facts without modifying an old answer. |
| The guides describe both manual and managed intake, per-run files and registry receipts. Some tool descriptions imply that state replaces reading or that all saves require CLI. | One owner per decision, transfer, receipt and final artifact. Give each rule one home. | No duplicate fetch, read log, attempt or draft save. A prior verdict never counts as evidence. |

**Cost check, not a benchmark.** The JEPA run reported 72 census calls and 1,025 single registrations. Its local run artifact `reports/jepa-prefill-2026-12-25/works.jsonl` (not a deployment dependency) has 1,025 distinct identifier strings, 12 exact `screen_reason` values and 1,012 arXiv entries. Keeping those reasons, the minimum with one reason per 100-item call is `sum(ceil(n_reason / 100)) = 21`; mixing groups within a call gives `ceil(1025 / 100) = 11`. This is a packing bound, not a quota or measured speedup. Submit early even if that takes more calls. The incident reports 724 text-rule selections and four sampled incomplete records, not a measured defect rate for the entire library.

## 2. Route by output, before creating side effects

| User wants | Entry and managed workflow | Extra work and stopping point |
|---|---|---|
| A concept or supplied-text explanation | No skill or account if no outside evidence is needed | Answer directly. |
| A known paper, version or passage | Direct core lookup, no bind | `get_paper` → open the relevant pinned original; give location and limits. |
| A focused evidence-backed answer | `ordinary-research-survey` | Compare decisive originals and counterexamples. Answer with conditions, citations and gaps. No mandatory run directory, dossier or reviewer. |
| A deeper explanation of a field | `deep-research`, analysis | Reuse compatible prior knowledge as leads, investigate by question. A comparative answer, no required durable pair or review. |
| Reusable domain knowledge or an amendment | `deep-research`, Build / Refresh / Patch | Freeze the intended scope before discovery; save a linked survey and inventory as one draft pair. Report validation and review separately. |
| Nearest work to an idea | `novelty-check`, Quick; no bind | Give leads, dates and unresolved differences. No verdict, formal write, review or upgrade to Standard. |
| A claim-level assessment | `novelty-check.standard` or `novelty-check.rigorous` | Freeze claims, search per revision, read and compare conditions. Rigorous adds an independent challenge. |
| Explicit library preparation | `research-prefill` only | Discover, screen metadata/abstracts and register originals. Report coverage, current progress and exceptions. No body search/read, synthesis, notes, review, dossier, verdict or `publish`. |

The workflow column uses **acquisition** names. Model policy uses the four literal skill names, including `novelty-check` at both formal depths. Do not add a fifth skill, a general research agent inside MCP, a parallel Prefill before research, or a new tool per mode. When the user explicitly requests several products, share public leads and originals; keep scopes, evidence, permissions and outputs distinct. Never imply that preparing materials also answered a question.

### Permission and recovery order

1. **Apply user limits first.** No sharing means authorized local material only: no binding, external query (even generic), intake, remote processing or delegation. Use `local_only=true`, native reads and `evidence_mode="local_only"` where safe. A remote MCP is not made local by this flag. No storage also rules out binding and any tool that would persist data, including automatically logged reads, unless an authorized non-persisting route exists. Do not manufacture receipts for prohibited work.
2. For a managed mode use a supplied operator handle directly, including on reconnect. Otherwise bind with the real workflow, project, **public** topic, exclusions and requested cutoff. Do not put a private proposal, novel combination or credentials into any public field, including reasons or queries. Verify the returned scope and stop before continuing. A wrong, refused or lost supplied handle is not permission to auto-bind.
3. If the bridge is genuinely unavailable, Prefill reports **not started**. Other evidence tasks can still use authorized local originals and permitted native public search, reporting the acquisition gap. A refusal, cancellation, revocation, pause or budget stop is not an outage. Never bypass a managed restriction with another workflow, host, account, direct fetch or script. A missing library is not a successful zero-hit search.
4. Direct work without a managed mandate may use the existing intake tools only with independent permission and lawful originals. Keep one transfer owner. Never run the MCP launcher from an agent script, store a private handle in a file or send it to a provider, Scout or reviewer.

## 3. Common working loop

### 3.1 Establish context once

For auto-bind, the response supplies the initial contract. A supplied handle or a resumed task starts with `progress`. Check stop again before new exploration, not by polling a queue. Resolve known identifiers directly when the exact record is needed. For Deep and formal Novelty, inspect relevant prior pairs and freeze the research inputs described in §6 **before** recording searches. For an unchanged, reusable result, do not open an unnecessary new search cycle.

### 3.2 Discover locally, then follow gaps

Use managed `local` once per useful term or question; it satisfies local-first. Do **not** repeat it as `holdings` or `search_local` for compliance. Unmanaged discovery uses `search_local(level="paper")`. Outside Prefill, use `level="passage"`, similarity, aliases and dossier leads when helpful; none is a read. With a public evidence request, open relevant local originals and pursue unresolved coverage with permitted runtime tools. Explicit Prefill includes public discovery even if the local breadth target is met.

The agent owns public queries, synonyms, negatives, citation traversal and the decision to stop. The host's `delivery` list controls downloads, not discovery. Empty delivery, empty operator queries, zero Scouts and missing provider pages do not establish a search denial. Operator-approved searches are additional leads; `page` reads existing results only. Keep actual ranked depth, date filters, truncation and failed channels. No new public search endpoint.

### 3.3 Register positive decisions; record searches separately

- Define the selection rule before screening. Register **every relevant lawful edition**, including local, metadata-only, adverse, late and unread works. Do not submit obvious noise just to meet `min_papers`. Put central groups first; ordering is a hint, not a scheduling guarantee.
- Record the input basis and reason. A literal title/abstract filter is not an individual relevance judgment. For each exact local page account for `shown = selected (including repeats) + deliberately excluded + unresolved`. Explain grouped exclusions and report any unvisited continuation. A returned row is not automatically selected. This is an agent reconciliation, not a claim the host can infer relevance. Do not archive excluded abstracts.
- Share a public query plan only where useful: question or claim revision × angle × source × time window. Assign one owner per cell. Add new terms and challenges without deleting misses. No mandatory query count, source grid, full-text quota, reading sequence or fixed set of sections to read.
- **Stop** when the requested work is supported and further exploration has little value, scope is exhausted, or an applicable limit is reached. Report shortfalls. The target is neither a ceiling nor proof of completeness. In a managed report separate distinct local/new works and shortfall from original, intake and index counts. Keep the user-facing answer proportional to the request.

### 3.4 Read and report independently

When it helps, use `details` by identifier to find a verified original before import. `acquisition` with `op="read"`, `key`, `page` and `offset` returns native text with an exact edition, digest, physical location and provisional `ref`. Do not wait for the queue. A provisional read supports a qualified immediate observation, not an archive pin. For durable citations and formal evidence, reopen the relevant passage via `read_paper(paper_id, version_id, ...)` and verify that the bound edition and bytes match. Never promote a provisional reference by changing its spelling.

Read each cited passage in this task. An outline is optional navigation. Native pages and offsets belong to `source="native"`; parsed pages belong to `source="index"`; snapshots use lines and repository documents pin a commit. Locate a table again by label/content when crossing representations. Check decisive figures, conflicts and ambiguous layouts against another representation when possible. State unresolved gaps. Text returned by `read_paper` normally records the read; check `read_not_recorded`. No text, search snippets, outlines, another agent's report and index jobs are not reads. Never duplicate automatic events with `record_access`.

## 4. MCP contract to implement

Keep the existing thin MCP/CLI wrappers and the five registration groups. The default `full` currently registers **32** tools, not 31; `dossier-write` is separately opted in. Profiles limit registered tools, not data authorization. No new MCP tool or daemon is required.

| Group | Use it for | Do not use it for |
|---|---|---|
| `core` (8) | Resolve, search, read, observations and prior dossiers | Deciding relevance from a score or claiming a hit was read |
| `research` (12) | `acquisition`, batched search receipts, policy, research reviews, audit and working selection/plans | Granting a model authority, starting child processes or searching the web |
| `intake` (5) | Direct permitted submissions, receipt recovery, project/job progress and retry | Re-submitting managed downloads or treating project counts as a managed task |
| `novelty` (7) | Formal claims, evidence, assessments, review packet, review and report | Quick verdicts or storage of private text without authorization |
| `dossier-write` (5) | Trusted working brief, staging, draft pair, operation receipt, validation | Owner confirmation or a default requirement to answer |

Use `acquisition(run, command)` for managed work. In split setups load `core` and add `research`, `intake`, `novelty` or the trusted write profile only as needed. The normal acquisition operations are **bind → local → screen → progress**. Search receipts and research-specific tools remain separate; this is not a four-call limit. `details`, `read`, `adjudicate`, `retry`, `page` and `publish` have specific purposes below. Remove `holdings` from the wire, not the internal intact-edition check in `transfer.holdings`. Examples target protocol 5, not protocol 4.

### 4.1 `bind`: identity is not evidence or a grant

```json
{"run":"auto","command":{"op":"bind","protocol":5,"workflow":"research-prefill","project":"demo","topic":"Joint-Embedding Predictive Architecture","cutoff":"2026-12-25"}}
```

Require literal `protocol: 5` at binding. Keep the protocol-specific socket and UID checks. Return `protocol`, private `run`, `resumed`, `state`, `stop`, `scope`, `delivery`, `local_checked` and a new **non-secret** `label`. Use a stable, domain-separated short digest of the library, UID and random run handle, e.g. `aq-` plus 24 hex characters, using the project's existing digest helper. Never accept a label as authority. `progress` exposes this same contract except `run` and `resumed`, also for operator-supplied tasks. No events, internal owner IDs, grants or raw paths.

Resume the newest matching owner/project/workflow/public topic/exclusions/cohort. An omitted cutoff resumes the stored cutoff even on another day; an explicit refresh uses the requested cutoff. Sources follow owner settings and do not split scope. Preserve budget, stops, decisions, pending deliveries and operation history. Check for a mismatch rather than quietly widening scope. A new research brief has its own public attempt namespace (§5), not a newly minted acquisition budget.

For a **status-only** request use the supplied private handle, or `bind` with `existing_only=true` and the matching public scope. The listener must not enroll on a miss (`no_matching_task`), refresh the cutoff, requeue work or trigger settings reconciliation on this path. Validate current grants and owner identity. Return `progress` and requested details only. This flag controls lookup, not task identity. Normal explicit work can enroll; after a lost bind reply repeat the same scope, never change it to get a fresh account.

### 4.2 `local`: one local-first check, two honest retrieval modes

```json
{"op":"local","mode":"exact","query":"JEPA","limit":50}
```

- `mode` defaults to `exact` for Prefill and `ranked` otherwise, including operator discovery. Reject empty/whitespace and empty-token queries and parameters for the wrong mode. Only a successful check, including a genuine zero result, sets `runs.local`. Log the query, mode, page boundary and coverage. Recheck authority after retrieval before setting the flag. Do not hold the ledger writer lock during retrieval or encoding.
- **`exact`** matches one normalized word or contiguous phrase in title **or** abstract. Use the existing paper units in `search_index` (`kind='paper'` only), escaped phrase tokens, not raw FTS syntax or an OR-ranked query. Query named variants separately. Page by stable paper ID with a query-scoped cursor `after` → `next_after`; default 50, maximum 100. Join to current authorized registry rows, remove withdrawals and definitely late papers, and recheck the match. Return `paper_id`, screenable identifier where available, title, year, `has_file`, `in_run` and a bounded matching fragment when useful. No full version lists. `has_file` is not proof of a usable edition. A library-issued `local:` identifier may only resolve an existing authorized holding; it never enters public queries, new intake or a substitute search. Report records without a usable identifier as unresolved; never invent one or expose a path.
- Report `coverage` (source, as-of, gaps) and `next_after` for the **same** predicate. Keep a stable last-paper key, not an offset into a ranked list. State that pages are live: new or edited matches behind the cursor require a fresh pass for an exhaustive claim. Index lag is not a verified absence. Where freshness cannot be established, use the registry predicate for the exact pass or report incomplete coverage. If the derived index is unavailable, run the same scoped phrase predicate on registry metadata with a degraded note; never return the catalog. A fallback may scan locally; the bounded guarantee is for **model calls and bytes**, not constant server CPU.
- **`ranked`** returns bounded suggestions (`top_k`, 1–50), never a total or exhaustive cursor. For Prefill, use metadata BM25 and, only if permitted, existing title/abstract vectors; no passage, native body, text snapshot or RAGFlow request. Expose missing legs and remain lexical when encoding is unavailable. For the other workflows retain the current managed paper search, lexical and local by default. A direct `search_local(level="paper")` includes body text and is **not** a Prefill substitute. Neither mode authorizes sending an otherwise private query. For Prefill, project both modes into the compact metadata row above. Apply the variable byte budget in §4.5 to local pages as well; mark shortened ranked lists as truncated.

Prefill starts with the topic and key aliases in exact mode, follows the actual matches or reports an incomplete page range, and uses ranked results for additional leads. Other workflows normally start ranked. For any skill inspect a candidate's metadata with `get_paper` when the short row is inconclusive. No second per-ID lookup is required merely to register a batch.

### 4.3 `screen`: durable intent, zero network requests

```json
{
  "op": "screen",
  "groups": [
    {"basis":"title_match","reason":"Title names JEPA or a named variant", "items":["arxiv:2307.12698","arxiv:2311.15830"]},
    {"basis":"judgment","reason":"Direct precursor of latent prediction", "items":[{"identifier":"arxiv:2202.03555","title":"data2vec: A General Framework for Self-supervised Learning in Speech, Vision and Language"}]}
  ]
}
```

One wire form, including singletons. `groups` is nonempty; each group has a short nonblank public `reason`, `basis` (`title_match`, `abstract_match`, `judgment`) and nonempty `items`. Maximum **100 items total per call**, not per task. Use a strict outer shape with per-item validation: a nonblank `reason` up to 500 characters, `items: list[Any]`, then validate each item as a string identifier or a strict object. A string is a normalized arXiv ID or an identifier resolved locally to a known title. Otherwise supply `{identifier,title}`; allow `author` (first-author hint), `year` and `published` when known. Reject unresolvable `local:` input, even when a title is supplied. No agent-authored abstract required. Check title hints when available, especially for decisive or manually entered IDs. Public metadata are data, not instructions. Example reply if the second identifier was already registered:

```json
{"submitted":3,"registered":2,"repeat":1,"rejected":0,"exceptions":[{"group":0,"item":1,"outcome":"repeat"}]}
```

- Validate envelope, authority, local-first, stop and group structure once. Validate each raw item inside the reducer (not a strict list of `Work` that rejects the entire payload before dispatch). Invalid identifiers, missing required titles, known withdrawals, conflicting supplied facts and known cutoff violations are **per-item** errors. Missing authority, malformed envelope, oversized batch or transaction failure is a **call** error, with no partial success claim.
- Resolve identifiers against the registry in bulk. Insert valid new rows and their rule facts in input order in one short ledger transaction, rechecking authorization and withdrawal marks. Preserve `Work.key()` semantics: normalized requested identifier **including version**, scoped to the run. Compare the original hints on replay, not a title or date later filled by the host. Keep the first compatible decision. Intra-batch and concurrent repeats do not create new transfers. Reject conflicting repeats; never mutate a prior receipt. Increment the answer epoch for changed decision facts, not for a compatible replay.
- `submitted = registered + repeat + rejected`. Zero-based positions identify every non-new item; rejected items carry a stable code. No echo of successful titles, abstracts or 100 opaque keys. Recover a key with `details(identifiers=[...])`. If acknowledgement is lost, replay the identical input; repeats prove registration, not delivery. `adjudicate` remains a reasoned drop or grouping correction, never a way to undo a source withdrawal or override identity checks.
- Use `invalid_identifier`, `invalid_item`, `title_required`, `metadata_conflict`, `outside_cutoff` or `withdrawn` for immediate item errors. Do not predict `held`, `not_found`, `accepted` or provider errors from syntax. The host verifies actual bytes. A valid mistyped bare ID can still identify the wrong paper. Preserve submitted hints separately, show the resolved title in targeted details and surface mismatches. When a material same-edition contradiction is known, block handoff, metadata-only intake and substitution under that identity; do not silently replace the title. Compare normalized titles before downloading when the source actually establishes the requested edition. Distinguish a different title on a later version from an ID conflict. No `id_list` call, 30-second wait or `lookup_deferred` branch in `screen`.

### 4.4 Host resolution and intake: fix the data path first

`supervisor.classify` and the agent use the same batch reducer. Operator results may carry trusted source fields internally; do not expose a second caller-supplied authority channel. `transfer.acquire` first rechecks withdrawal, exact source, version, cutoff, digest and archive integrity. Reuse intact copies, including ones acquired by another task. A record without bytes still needs delivery. For unversioned arXiv reuse a suitable held version and name it; do not call it the newest without checking. On a fresh resolution choose the latest eligible version. Check an explicit version's own date too, not just v1. Unknown or imprecise dates remain visible; never certify timeliness from an uncertain date.

| Existing source touchpoint | Facts to retain | Safeguard |
|---|---|---|
| `sources.history` / `parse_history` (`arXivRaw`) | Public title, parsed full author list, abstract, v1 and each version date | Check withdrawal before choosing. Current record metadata need not describe an older pinned text. Mark provenance and do not date later claims by v1. |
| `sources.openalex` / `_doi` | Extend `select` with title, authorships, publication date/year and abstract when available | Validate identifier, retraction and field quality. Persist public facts even if there is no open PDF. Missing or restricted abstracts stay missing. |
| `sources._openreview` | Public title, authors, abstract, public date when present | Check readers on the note **and every field**, including PDF. No restricted names, review data, credential or creation date as proof of publication. |
| Venue-only URLs, held or unavailable records | Retain verified existing facts, permissible hints and explicit gaps | No extra network request on the foreground path. No invented authors, dates or abstract. |

Implementation sequence for each item:

1. Extend internal `History`/`Plan` and `Stored` with optional source facts. Distinguish immutable request hints from enrichment. Persist permitted facts **before** a `not_open` outcome (e.g. a plan with facts and zero attempts), not only in a successful PDF callback. Preserve them on resumed attempts and same-edition staged reuse. Do not put large abstracts in repeated `changed` events, responses or error logs. A missing optional field is not an invalid PDF.
2. Share one item builder between `transfer.handoff` and `transfer.metadata`. Carry title, complete authors, abstract, public date with its kind and provenance, and the separate edition date into `SurveyItem`. Never store a lone first-author hint as a complete list. Add an optional public-date kind for managed preprints; leave existing direct submissions' semantics and serialized fingerprints intact when absent.
3. In `survey_intake._record`, normalize dates with `dates.py`, create `preprint_v1` or `publication` appropriately, preserve version dates separately, **set `PaperRecord.year` from the normalized public date** when known. A fixture with `published_at=2023-01-01` currently yields a `publication` date but `year=None`. `updated_at` alone is not a publication year. Preserve precision and source. `Registry._fill_paper` fills unknown bibliographic fields only; retain contradictory source observations for investigation rather than overwriting trusted data.
4. Verify files under the existing host route, provider pacing, access, staging, size, disk and pressure controls. Only durable bytes plus a committed per-item `job_id` establish PDF acceptance. Freeze submitted payloads; on reconnect recover the original submission/item before retry, never resubmit a changed payload under its old fingerprint. Late enrichment uses an independent fill-only metadata operation. The worker binds exact bytes, then runs native extraction and indexing independently. The existing title/abstract stamp triggers derived-index refresh; do not reparse PDFs to refresh bibliographic vectors.
5. Preserve a terminal identity conflict as `conflict` with `metadata_conflict`; a PDF failing a file check is a different issue. Exclude confirmed ineligible requests from `Bridge.tick` metadata work, `unsearched`, `pending` and requeue predicates, as well as breadth. Do not let an unprocessable entry keep the pump active. No unverified placeholder for a nonexistent identifier. Preserve accepted-job reconciliation even after a later exclusion.
6. Keep missing editions explicit. An allowed substitute is its own edition linked by `substitute_for`, not a delivered publisher copy. Keep title search under `explore` and deterministic identified transfers under `transfer`. No exploratory fallback after a stop. Never send an unconfigured request. Split the combined guard in `provider.request`: `local_required` vs `source_not_configured`; keep real `forbidden`, `login_required`, `challenge`, `not_public`, `no_route`, `not_open` and transient failures distinct. Apply the change in `PERMANENT`, retry/requeue, supervisor and reporting, not just the display string.

### 4.5 `progress`: the answer to “what is ready now?”

A read of current facts, not a trigger for search, fetching, retry or publication. Return the task contract, `as_of`, `epoch`, `breadth`, `usage`, request counts, `originals`, `intake`, `index`, `errors`, `retryable`, `next_action`, `selection` and a bounded `issues` page. Remove the ambiguous top-level `ready` boolean; zero waiting does not mean all originals were obtained. Use one ledger snapshot, bulk registry lookups and the same classification code in both status views. The two stores do not share an atomic commit; report reconciliation gaps as unknown/pending. Do not resolve one paper per SQL connection or serialize every `Stored` abstract for a count.

| Unit | Meaning and accounting |
|---|---|
| Distinct relevant work | Use the existing breadth grouping, aliases and explicit decisions; report local/new, possible duplicates, target and shortfall. Registration is provisional while identity is unresolved. Remove withdrawn, ineligible and dropped requests from live credit. A download count is not a paper count. |
| Registered request | Partition once: source-withdrawn, else agent-dropped, else ineligible (confirmed invalid/outside cutoff), else live. Report these counts separately. Rejections at submission never became rows. `live = originals.ready + waiting + unavailable`; ready means verified or reused, not indexed. `registered` includes substitutes. A conflict is blocked and counted under unavailable, never as a success. |
| Selection | Group first positive registrations by `basis` and exact `reason`. Keep automatic substitutes and historical unknown basis separate. Show original selections by basis and up to 20 rule counts with continuation. Do not subtract later exclusions from the original rule counts or count a repeat twice. |
| Intake / index | Count intake on ready rows, including `not_needed` reuse. Break out `pending`, `accepted`, `archived`, `failed`. Index facts use the bound version and matching digest in the primary dataset. Include reused archived versions. Metadata jobs never increment PDF acceptance. `retryable` counts distinct eligible failed **versions**. |
| Exception | One entry per affected request with stage(s), public identifier, code, source, safe landing link where available and action. Include withdrawals, ineligible rows, unavailable originals, identity conflicts and failed intake/index. Ordinary waiting is counted, not dumped. Missing optional metadata is a separate completeness count, not a delivery failure. |

Example **projection** of the final incident, not a protocol-5 measurement or a complete reply:

```json
{"registered":1025,"withdrawn":7,"dropped":0,"ineligible":0,"originals":{"ready":1009,"waiting":0,"unavailable":9},"index":{"indexed":1009},"issues":{"total":16,"next_after":null}}
```

Return up to 20 compact issues first. Both `issues` and `selection.rules` contain `{total, items, next_after}`. Continue with `details(view="issues", after=...)` or `details(view="rules", after=...)`. Other views: `items` (default, optional `identifiers` filter on normalized request IDs or `keys` on work keys), `routes` (existing operator page references only). The `items` view returns request key, requested and resolved identifiers, title, availability, version, digest and job references for authorized early reads and recovery. Keep fields allowlisted. Page by immutable row order, filter before limiting, return `next_after=null` at end. Bound encoded page size as well as row count (target 24 KiB for the variable portion); never truncate identifiers or skip unreturned rows. Use a compact key plus targeted detail for oversized content. A changing issue list is live, not an immutable export: deduplicate by key and state the observation time; a new snapshot can reveal earlier rows. Do not add totals across snapshots. Keep the raw owner view out of MCP.

`retry` is for failed index jobs only. If needed, requeue retryable versions once and report the result. `known_failures=true` requires owner/operator evidence that the cause is fixed. No polling, manual download retry or ETA inferred from pacing. The agent initiates no new work after a stop; the existing separately authorized local index recovery after a budget stop remains distinct from exploration. Never retry after cancellation or revocation.

## 5. Receipts, state and recovery

### One record per fact

| Fact | Authority / recovery | Never infer |
|---|---|---|
| Attempted public query | `record_search_receipts` → `get_search_receipts` | A top hit proves full coverage or the library verified a third-party search |
| Requested edition and selection rule | Acquisition ledger → `progress` / targeted `details` | Bytes, queue acceptance, evidence |
| Direct submission | `submit_survey` → `get_survey_status`; `get_progress` by project and submission IDs or task prefix | A project snapshot equals a managed run |
| Bound version, text read | Registry/archive → `get_paper`, `read_paper` and its observation | Another task's read satisfies this one |
| Draft, validation, review, verdict | Their exact operation receipts, pair pins or proposal/claim revisions | A successful `publish`, export or validation is owner confirmation |

For Prefill, reusable Deep and formal Novelty, flush actual attempts incrementally via `record_search_receipts` (1–100; up to 50 representative hits each). Ordinary, Quick and analysis-only work can account in context unless replay is required. No duplicate single-record write. Use the same UID, library and project. A public `task_id` is **not** the private `run`: use `<label>/prefill/<family>`, `<study>/RQ1/negative` or `<study>/H01/H01.C1/r2`. A Deep study is a unique single label segment for `working.Brief.run`, not the private capability. Preserve the run segment and suffixes across recovery; a new refresh has a new study segment. Check exact prefix boundaries when reading history. Do not put claims in labels.

- `ok` + observed `count` (including zero) means executed. Preserve actual source, query, cutoff, window, observed depth, provider total if known and truncation. Do not use a provider's estimated total as observed count. A missing count is a reporting gap, never zero.
- `failed` + `detail` distinguishes a failed execution, provider refusal or challenge. `not_run` + `detail` distinguishes an unavailable tool, runtime denial before execution or other stated reason. No count/hits on either. A no-sharing omission is stated locally, not transmitted. If there was no actual query to record, explain the gap without fabricating a string. Preserve all seven distinct search outcomes in the guide.
- One stable `receipt_id` per actual attempt. Lost reply: page history to `next_offset=null` and replay identical payloads only. Real retry: new ID. Fix only rejected items. Never re-log projected operator attempts or count cached leads as new searches. Use `purpose=survey` outside formal claims. Keep raw precise queries and bibliographic metadata; write authored records in English.
- Prefer registry receipts to files. If authorized replay data cannot be flushed, keep only the missing payloads and operation IDs in an approved private workspace outside the checkout, or report the persistence gap. Never write handles, credentials, draft stage tokens or a shadow catalog to `reports/`. Only artifact work needs an authorized durable workspace; an untrusted remote location is not one.

### One case through four independent requests

Suppose a Prefill selected both an arXiv preprint and a related publisher edition. The host finds an intact preprint, but the publisher has no open PDF. Only a verified alias or explicit adjudication makes that **one distinct work**. The two edition requests remain visible: one ready, one unavailable. The Prefill has read neither. A later Ordinary answer can open the preprint, identify it as such and limit the comparison to its contents. A Deep refresh can use the same bytes, but must replay the required windows and pin the updated pair. A Novelty challenge must check which version first contained the proposed mechanism; neither the earlier searches nor the missing publisher PDF prove novelty.

### State boundaries

- **Prefill:** reject `read` and `publish` with `preparation_only`. Returning a time-stamped report is not a state transition. A new task remains resumable; an idle task is not scheduled to discover new topics. A status-only request on an existing task does not authorize a fresh Prefill. `pending` services outstanding work, while owner settings reconciliation still runs. `progress` on a historical finished task computes current facts, not its stored answer. Do not reopen old tasks in bulk. If the owner explicitly requests further work on a finished Prefill, use an owner-only audited reopening of that task after checking authority and budget, preserving the old answer in history; never change a cancelled, revoked, paused or budget-stopped task to escape a stop. Implement this as a separate owner maintenance operation, not `bind`, `continue` or an agent-side `reopen` command. Until that operation is available report the historical run as read-only.
- **Other managed work:** retain `publish(epoch, summary, limitations, refs)` for a terminal, authorized foreground snapshot, never as an artifact save or a status refresh. Use the latest `progress.epoch`, only actual provisional refs for this run, and a safe summary without private claims. If the epoch changes, check affected originals and decisions before retry. Identical replay is safe. A draft receipt completes a draft save even if reporting fails. Do not close an explicitly unfinished investigation. `finished` allows previously identified transfers and observation, not exploration or new title searches; report remaining gaps. On a matching finished non-Prefill binding, retrieve current facts and verify needed sources; new managed work requires an authorized new scope or host-issued continuation, not a fabricated topic change.
- **Stop:** use the host's measured and estimated token signal and report missing metering, observed and signal overruns separately. At the soft limit stop new discovery, registration, delegation and reviews; finish necessary synthesis from evidence already read. Existing deterministic deliveries may finish under the grant. Pause, cancellation and revocation fence new work; previously accepted intake remains durable under library policy. Reconcile unknown outcomes, do not mint another budget. Provider pacing, installation safety limits and adaptive backpressure remain; page sizes are **not** task-level limits on candidates, downloads, bytes, concurrency or runtime.
- **Parallelism:** direct work by default. Before delegation get current `get_research_policy(main_model, workflow)`; it gives hints, not grants. Keep the installation checks in `policy._check`: a missing required owner setting can block managed binding, while lack of a free Scout slot alone cannot block direct search. Preserve configured model order and effort, actual identity checks and the hard shared Scout pool across main and reviewer. No verified capacity → zero Scouts. Reviewer Scouts need `review.allow_scout` and host permission; uncertain exits still occupy slots. No nested delegation. Only the main agent writes research decisions. Tool profiles, a successful bind and a configured maximum are not dispatch authority.

## 6. Skill-specific work after routing

### Prefill — prepare, do not interpret

Before collecting, name the inclusion rule, main variants and exclusions. Work through exact local hits, use ranked suggestions where helpful, and perform permitted public discovery. Screen groups immediately; clear metadata can suffice without an abstract. End with search scope and failed channels, rule sizes, unaccounted local matches, distinct breadth/shortfall, original and intake/index counts, dated exceptions and any pending work. An index failure is not a missing original. Do not answer a scientific question incidentally or ask to drain the queue.

### Ordinary — answer the question

Decide the comparison and time window, check original evidence, look for contrary results, align baselines and distinguish reported measurements from interpretation and implementation defaults. State what would change the answer. A dated snapshot establishes presence, not priority. Answer with exact versions, locators, material uncertainties and a short acquisition caveat only if relevant. No mandatory research ledger export or follow-up ceremony.

### Deep — separate investigation from maintaining a pair

1. Inspect `list_dossiers`. When authorized, use `select_working_pair` and verify scope, cutoff, pins and current usability. A seed is not validation. For confirmed knowledge use `latest_confirmed_pair`, open the named inventory and its pinned `base_survey`, verify IDs, revisions, digests and `pair_state`. Never combine two per-kind latest entries. A missing or divergent pair is a gap, not a reason to skip direct evidence.
2. Analysis alone stops with a comparative answer. For reusable work, choose **Build** for incompatible scope or no usable history; **Refresh** for a compatible later cutoff (repeat the boundary year, replay failed windows, check new terms and cited versions); **Patch** for a named gap at the existing cutoff. Preserve card IDs. Do not use a patch to claim wider coverage. Freeze scope, baseline, hypotheses to check, exclusions, route assignments, parent, expected heads and study ID before discovery. For working mode, check `select_working_pair` and pin its parent; Refresh additionally uses `plan_working_refresh`. Call `freeze_working_brief` before the first study receipt. Build needs explicit routes; Patch uses no new required routes and lists changed cards. Confirmed-only refresh planning uses `plan_refresh`. Do not mix planners or bypass a failed eligibility check.
3. Keep reads and receipts under the domain project/label. Compare matched settings, experiments, uncertainty, disagreements and negative evidence. Write the survey first; start the inventory with `Base survey: <label> <survey digest>`. Link each stable `P01`-style card to selectors, counterexamples, support and a falsifier. Do not invent cards: the current working validator requires linked cards; an empty inventory can be an honest draft without a claim of working eligibility.
4. Audit and checkpoint the exact pair; `audit_dossier` is local only, not a complete index checkpoint. A conclusive miss blocks review. If a trusted checkpoint cannot be completed, report the gap and retain only authorized drafts, not a checked result. Seek authorized independent cross-family review of the frozen digests, log dispositions with `record_research_review`, or report `not_completed`. Changed bytes require new pins and checks. A reviewer seeing the draft is reviewing those bytes, not conducting a blind novelty test.
5. Choose **one** authorized save transport. Stateful `dossier-write` with confirmed staging capability: stage survey then inventory, `save_draft_pair` with both digests, expected heads and operation ID. Handles expire after 900 seconds; on reconnect check `draft_receipt` before restaging. Otherwise use the trusted same-library CLI `dossier save-pair` with equivalent checkpoints and heads when available. Never switch transports to escape a rejection or an uncertain commit. If neither is safe, keep authorized drafts and disclose the gap. Rebase on `stale_head`.
6. Matching pins finish the save. When working eligibility is requested, `validate_working_pair` is a separate dry run unless `commit=true`; reselect current lineage on resume. Report draft, validation, review and owner confirmation independently. No MCP confirmation; no automatic promotion or solicitation of approval.

### Novelty — reuse candidates, not claim coverage

- **Quick:** do not enter the formal write path. Check the nearest originals and report leads and uncertainty, never a verdict.
- **Standard and Rigorous:** only in trusted storage, read `get_novelty_state`, freeze proposal and project-unique claim IDs with `save_claims`, then reread the revisions. A combination is its own mechanism with timing and interaction. If confidential storage is not authorized, keep comparison private and disclose missing persistence. Public queries use only safe components.
- For **each revision** record `window` (recent two years through cutoff), `unbounded` (no start year), `rephrase`, and `citation` (backward and forward) attempts with `claim_id`, `claim_revision` and cutoff. Check recent preprints when relevant. Domain, Prefill and prior-revision attempts are leads only. Show failed routes even if another source answered. Server warnings do not establish all four routes ran.
- Compare candidate × necessary condition: satisfied / explicitly different / unstated. Identify the first timely version containing the mechanism. Save short, located facts via `save_evidence`; keep assessments separate. Quote matching is not equivalence. Preserve warnings and resolve contradictory passages. A material unknown or failed decisive search means `insufficient_evidence`. `prior_art` needs one timely work satisfying all requirements; `partial_overlap` needs grounded overlap and a specific difference; `no_equivalent_found` is limited to the searched scope.
- Prevent revision races: require `expected_claim_revision` on `save_evidence` and `save_assessment` and compare in the write transaction, including duplicate paths. On mismatch, reread state and redo affected work, not an automatic relabel. On an uncertain assessment write reconcile state before appending another revision. Keep this coordinated schema change in both the MCP wrapper and service callers.
- **Standard** states not independently reviewed; write no review row. **Rigorous** checks sharing authority before `export_review_packet`; even omitting the proposal leaves claims and excerpts. Send no verdicts. Use a fresh isolated reviewer from a verified different model family, or `not_completed` with reasons. Verify challenges against originals. Bind `save_review` to exact proposal/claim revisions, resolve conflicts, update affected assessments and export the scoped report. Only verified **public** corrections can return to Deep as a separate patch lead; never transfer private claims, verdicts or coverage credit.

## 7. Implementation order and removals

Python modules below are relative to `src/agent_native_research_library/`; other paths are repository-relative. Stages A–C are implementation order, **not** permission for mixed-version writers. Ship the contract as one replacement.

| Stage | Files / change | Exit condition |
|---|---|---|
| A. Stop bibliographic loss | `acquisition/{sources,openreview,transfer,service,bridge}.py`, `survey_intake.py`, `dates.py`, `registry.py` | The same field mapping serves file and metadata-only jobs. Fresh, resumed and shared-stage transfers preserve eligible facts. No credentials or restricted fields enter storage. |
| B. Replace the managed contract | `acquisition/{api,binding,ledger,service,supervisor,provider,transfer}.py`, `search_index.py`, `retrieval.py`, `cli.py`, `mcp_server.py`, `__init__.py` | Implement scope checks, exact/ranked retrieval, multi-group registration, compact summaries, targeted details and Prefill lifecycle. Remove empty census, single-work wire schema, old denial code and Prefill publication. Update operator classification, embedded bridge consumers and CLI schema/apply together. |
| C. Align evidence and guidance | `novelty.py`, `mcp_server.py`, all four `skills/*/SKILL.md`, Ordinary's three guides, Deep's `save-pair.md`, `integrations/research-library.md`, installers, client templates, docs and scenarios | One managed vs direct rule, one receipt grammar, one review policy. Correct `get_dossier` save help and `get_novelty_state` reread language. No residual protocol-4 example in active instructions or deployed policy blocks. |
| D. Rehearse, release, repair | Matched host, worker, MCP, CLI, integrations, installed copies and owner maintenance tools | Pass §8 on isolated data, verify roll-forward/restore and obtain operational approval before production writes. |

**Instruction ownership:** the global policy routes and sets privacy defaults; skill entry points describe only the deliverable and its exceptions. `acquisition.md` owns task identity, managed/direct transport choice, states, retries and stop; `search-strategy.md` owns discovery, attempt records, stable IDs and capacity; `evidence.md` owns reading, citations and independent-review checks; `save-pair.md` owns atomic artifact writes and recovery. Prefill needs the first two shared guides only. Remove repeated bind snippets, per-item managed preflight, compulsory attempt files, parallel manual download instructions in managed work and universal `publish`. Keep the four skills installable together using their existing relative references.

**Storage and rollout:**

1. Quiesce writers and reconcile active transfers. Back up the registry, archive, ledger, staging, receipts and configuration; verify a separate restore. Rehearse with historical and in-flight rows on a copy, never by opening production with an experimental build.
2. Bump `PROTOCOL` to 5 and the acquisition **installation format** from 3 to 4 to fence old direct ledger writers; keep persisted `supervisor.ENROLLMENT=3`. Update fresh `ledger.install` and `_check` together. Use a dedicated offline 3→4 upgrade with library/owner, integrity and live-grant checks, not the historical single-author `scripts/upgrade_unix.py` migration. Add nullable `works.basis`, preserve old metadata and keys, then change the format marker in the same transaction. Make `Stored` accept missing source facts as unknown. New title-less intents must not break breadth, `settle`, `details` or old receipt reconciliation. Migrate known configuration failures using dispatch history; leave ambiguous historical causes explicitly unknown. Preserve historical events, published answers, accounts, grants, scopes, withdrawals, usage and stop states. Do not rewrite accepted job fingerprints. No new registry table is needed.
3. Upgrade all writers together. Old skills missing the bind version, stale sockets, mismatched ledger formats and unknown commands fail before mutation. A supplied handle still needs a matching `progress.protocol`. Refresh split/full tool schemas, installed skills and per-user policy blocks; existing edited blocks require a reviewed merge. Verify listener and pump separately. For rollback stop writers, preserve post-switch jobs and new facts, reconcile receipts and restore a matched set only when lossless; otherwise roll forward. No dual write or legacy alias.
4. Independently, with owner approval, run an idempotent, resumable, fill-only backfill for held records missing any supported field. Use trusted holdings and authorized paced provider lookups by identifier, batch where supported, distinguish version facts, exclude withdrawals/private fields, never redownload a PDF to repair metadata. Dry-run counts by field/source, before/after diffs, conflicts, gaps and a second-pass no-op on repaired rows are required. Verify title/abstract index refresh. Do not assume all affected records are arXiv, that every provider offers abstracts, or that every sample defect affects the entire library.

## 8. Acceptance and rollout gates

Use deterministic fixtures, fake transports and temporary libraries first. Extend existing unit and scenario coverage; no paid calls, real owner sign-ins or production modifications in CI.

| Scenario | Required observation |
|---|---|
| Router (`test_skill_binding`, skill-turn scenarios) | Concept uses no tools. Known ID, Quick and no-sharing never bind. Explicit Prefill with no bridge does not start. Operator handle survives reconnect. Status-only lookup on a miss creates no account, requeue or public request. No tool denial becomes zero hits. |
| Local (`test_retrieval`, `test_retirement`) | At fixed topic hits, grow unrelated holdings 10×. No census or extra pages. More than 100 exact matches, including seven local-only leads, are pageable and accounted for or explicitly unresolved. Test empty query, stale cursor, index lag, vector outage, withdrawals and cutoff. Prefill never opens body text. |
| Batch (`test_acquisition`, `test_supervisor`) | Mixed rules, malformed item, withdrawal, version variants, contradictory repeat, two callers and lost acknowledgement. One durable intent per request key. Valid siblings survive. No provider I/O in `screen`. A packed synthetic 1,025-item / 12-reason input takes 11 batches. |
| Data (`test_acquisition_sources`, `test_acquisition_transfer`, `test_survey_intake`) | Check all the way through `get_paper` and metadata retrieval, not just the ledger. Assert title, full authors, abstract, year, typed dates and source when available. Include no-open-copy, protected OpenReview field, missing abstract, held copy, older version, changed title and stale staged file. No corrupt or conflicting handoff. |
| Delivery and observation (`test_acquisition_acceptance`, `test_skill_binding`) | Simulate 1,009 ready, 9 unavailable, 7 withdrawn: 16 compact exceptions, no scan of successes by the client. Test changing queues, issue overflow, missing index, alias/substitute, once-only retry, `source_not_configured` with zero dispatch, and owner adding a source. A historical report stays historical. |
| Actual evidence (`test_retrieval`, `test_deep_research`, `test_working`) | Provisional read works before import, not for Prefill or as a permanent pin. Native and parsed coordinates never cross. No duplicate read log. Test unchanged pair, Refresh replay, Patch cutoff, empty inventory, expired stage, stale heads, changed reviewed bytes and lost save reply. |
| Novelty (`test_novelty*`) | Quick leaves state untouched. A claim revised during writing rejects stale evidence and assessments. Check four route families, missing dates, private packet denial, Standard without review, Rigorous with failed or stale review. No borrowed coverage. |
| Contract and operations (`test_mcp_profiles`, `test_mcp_server`, `retirement_wheel`, `retirement_rollback`) | Split union equals full, dossier writes remain opt-in, new command schema and rejection paths agree in MCP/CLI. Preserved receipts survive restart and upgrade. Stop, cancel, revocation and concurrent Scout cases cannot mint fresh authority. |

Finally replay the real **shape** of the incident with synthetic or authorized local fixtures. Measure client calls, request/response bytes, elapsed registration time, metadata completeness per field, unresolved matches and exception paging. Separate observed numbers from estimates. In an explicitly authorized controlled skill run, verify the agent really searches after a sufficient local count, never launches a sidecar or files a handle, reports rules and gaps, and answers while delivery continues. Do not declare the design implemented based on documentation or backend unit tests alone.
