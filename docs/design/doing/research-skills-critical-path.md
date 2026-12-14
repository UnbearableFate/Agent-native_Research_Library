# Research skill critical-path audit — 2026-12-14

Scope: `ordinary-research-survey`, `deep-research`, `novelty-check` and the shared `evidence.md` at 557a3ce. This is an inspection and proposed design, not a change to the runtime.

## What the live Muon run demonstrates

- `muon-live-7HkuY4g1` used a disposable library, two intakes, five PDFs and three text snapshots. Registry `parse_started_at → parse_finished_at` durations were 41, 120, 20, 62 and 141 seconds. They overlap and include queue/poll latency. Do not sum them to estimate research time saved.
- A separate local PDFium text-layer smoke test (`get_text_bounded` per page) on those exact PDFs returned nonempty strings on 256/256 pages in 1.076 s combined (library import and installation excluded). Nonempty does not prove correct order, complete formula/table extraction, or quote quality. This is not OCR or an alternative semantic index.
- Before independent review the Pi session made 21 single search-receipt calls, 21 paper lookups, 18 paper reads, five survey-status checks and three ingestion-status checks. These are tool result counts, not necessarily distinct serial turns. No Scouts ran; parallelism gains remain unmeasured. The intake pause was a deliberate recovery test, not a normal barrier.

## Existing boundaries

- Ordinary survey already returns after intake acknowledgement, not index completion. `survey_intake.py:580` binds versions and observations before scheduling PDF indexing. An accepted item is not a durable version yet. `ingest.py:173,324` reschedules remote polling instead of sleeping through a parse.
- Deep research inherits a wait for decisive items from `evidence.md` and serializes acquisition claims in a main-agent manifest. `retrieval.py:377` can return an archived path but no PDF text without the index. `audit.py:55,212-265` does not equate an archived PDF with readable indexed text. Pending quotes are not strict failures. A green strict audit is not proof of verification.
- Novelty uses `novelty.py:516` → `quotes.py:256-318` for full-text verification. A pending index can leave quotes pending; a direct host read is not machine verification. Existing claim revisions, cutoff filtering and review binding should stay authoritative. Do not loosen them to avoid latency.
- `research_policy.py:20` supplies ordered choices and limits, not execution, backpressure or fan-in. Prompts ask hosts to coordinate work. There is no evidence of a hard-coded serial loop over Scouts, nor any guarantee that a given host schedules them concurrently.

## Proposed implementation order

1. **One pinned page reader, two independent readiness signals.** Factor a common function for `read_paper`, quote verification and citation audit. Prefer local text for a requested physical page of an explicitly pinned, digest-checked archived PDF without contacting RAGFlow. Reuse a cache keyed by digest, extractor version and page; do not create a second paper/version. Run the parser in a bounded process (time, bytes, pages, memory); do not share PDFium threads. Return extraction method, page, offsets, quality and gaps. Keep native text and remote index states separate. Preserve the preferred-version policy unless the caller pins another revision. Only log read scope for text actually delivered. Treat scanned, sparse, scrambled, encrypted and missing pages as unknown; a native miss alone cannot prove absence. For complex evidence require inspection of the rendered original or later OCR. Keep semantic indexing asynchronous, reconcile conflicts without silently replacing prior evidence. A draft may carry unresolved gaps; never convert these into a novelty verdict or verification.
2. **Stream rather than gather all.** Start with a host-side adapter and the existing worker, not a new MCP process launcher. Key tasks by run, RQ or claim revision, lens and source. Use short atomic acquisition leases per canonical source/version with expiry and owner checks, not a lock across downloads or LLM calls. Each Scout publishes an immutable result shard; ingest each completed shard idempotently. Keep one main and one reviewer pool with independent caps, no recursive review. Resume from the queue and receipts. Main synthesizes ready comparisons while other jobs run. Bound deadlines and represent failure, not-run and zero separately. Late results create patch candidates. Keep dependencies only for exact version binding, coverage of decisive conditions, frozen review scope and final survey → inventory linkage. If host parallelism is unavailable fall back to direct search; do not pretend concurrency occurred.
3. **Move bookkeeping to tested code.** Use a shared Python service with thin CLI/MCP wrappers rather than three shell pipelines. Reuse `SearchReceipt`, `submit_survey`, `get_novelty_state`, `audit_text`, `save_dossier` and review policy. Proposed operations:

| Operation | Deterministic output | Decisions left to a researcher |
|---|---|---|
| `prepare` | Pin latest/confirmed pairs, propose resume mode, create run and question × lens or claim × window tasks | Scope compatibility, questions, search terms |
| `intake` | Batch exact identifier/version lookups, lease/download handoffs, validate and merge shards, enqueue imports, batch receipts with per-item errors | Source relevance, ambiguous aliases, reading and attribution |
| `progress` | Single local status snapshot of ready/failed/pending items and gaps; react to completions, never poll through model turns | Whether a gap is decisive |
| `review-packet` | Freeze versions and revisions, apply authorization checks, exclude private fields, verify model/CLI, enforce a single reviewer | Independent challenge, rechecking disputed claims |
| `finalize` | Recheck bases, audit once per saved draft where possible, pin returned survey digest into inventory, validate pair, resume after partial failure; no auto-confirm | Scientific synthesis, team independence, novelty judgment, approval |

Keep receipts faithful to real attempts. A task plan is not a receipt. Deduplicate acquisition, not coverage across claims. Do not infer scientific independence by counting affiliations or authors. Generate Markdown tables from structured results, not by reparsing free-form prose. Put schemas, examples and CLI syntax in tool help. Ordinary survey must not pay the full research ledger or review setup cost.

## Acceptance tests before rollout

- Disable RAGFlow and embedding. A born-digital pinned PDF yields page text, matching quote and audit provenance without contacting either service. A scanned or corrupt page yields a gap. Verify no false `full_text`, false `not_found`, version switch or silent claim promotion. Restore the index and test conflict handling.
- Two Scouts race for the same PDF and another stalls. Verify one acquisition, independent receipts, usable early results before the slow task ends, bounded outstanding work, crash recovery and rejection of expired owners. Test each pool independently. Measure time to first validated evidence, model tool round trips, and time spent waiting on the slowest lane.
- Kill between survey and inventory saves; restart without duplicate revisions or false confirmation. Change claim or proposal while review is in flight and reject stale coverage. Compare before/after on the same Muon inputs, including a held-out scan and a table where text order matters.
