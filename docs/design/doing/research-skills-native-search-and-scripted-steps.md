# Native PDF search and scripted save/refresh steps

**Implemented on `critical-path` (see [Implementation status](#implementation-status-2026-12-14)); plan revised after review rounds 1 and 2** (`reports/DOING/code_review/gpt-6.3-astra_ca6eb4c_261214-1438.md` and `gpt-6.3-astra_546200a_261214-1451.md`; dispositions at the end). Branch `critical-path`, base 25e5e2f, which carries the critical-path work (`docs/design/doing/research-skills-critical-path.md`, "CP" below). Scope: the three research skills and the library's search, dossier and receipt surfaces. CP's constraints apply: no scheduler, task database, workflow engine, reviewer launcher, Scout dispatch or general `prepare`/`finalize`. Each item is a bounded, deterministic operation. It either replaces a procedure the model now carries out or removes a remaining wait.

## Why

The critical-path work had two goals: remove waits on PDF parsing (MinerU, embedding, RAGFlow), and move deterministic procedure out of prompts into code.

- **Waits.** Reading a pinned page and verifying a quote no longer wait for parsing. **Finding text still does.**
  - `retrieval.search_local` searches PDF bodies only through RAGFlow (`_pdf_matches`). The local leg (`text_index.matches`) covers only Markdown and plain-text snapshots.
  - A newly accepted PDF usually has verified native text within seconds. That figure is CP's warm-pilot measurement, not a guarantee for scans, failures or saturated lanes. `search_local` still cannot find a passage in it until MinerU and RAGFlow have finished.
  - Every search that reaches RAGFlow also waits on the remote stack: `ensure_dataset`, the embedding health probe, and two sequential retrieval calls. Their timeouts are 30 s and 60 s, with no shared budget.
  - When RAGFlow is down, PDF bodies cannot be searched at all.
- **Procedure in prompts.** Two mechanical sequences are still carried out by the model:
  1. **Saving a pair** (`skills/deep-research/SKILL.md` §4): save the survey, read back its revision and digest, then save the inventory with `--base-survey`. An interruption between the two saves leaves a half-saved pair that the model must notice and repair. After confirmation, the inventory must also be regenerated, because its text names the survey **revision**.
  2. **Refresh planning** (§1 "Refresh"): replay successful queries over the new interval and retry failures over their original windows. The model reconstructs both by hand from receipt histories.

## Non-goals

- No new search service, embedding or ranking model. Native search is lexical (SQLite FTS5); semantic search stays with RAGFlow.
- No change to what counts as a read, a check or evidence. A native search hit is a lead. It carries no read observation, verifies nothing, launches no extraction and changes no index state.
- No automation of judgement. Query design, back-search of new terms, screening, synthesis and confirmation stay with the model and the owner.
- **No change to the confirmation contract** (CP Release B item 3). Confirmation stays two explicit, separately approved saves. A one-step confirmed pair (former decision D2) is an owner decision and is deferred; see item 2.

## Item 1. Native passage search

### 1.1 Publication identity (prerequisite; fixes an existing hole)

`native_text.served` compares a manifest's `created_at`, which has one-second precision. If an entry is revoked and re-extracted within the same second, the check passes, and a checkpoint can be accepted against replaced text.

The fix:
- New manifests carry `publication`, a random 128-bit token.
- A publication is identified by the manifest's existing `check` (BLAKE2b-128 over the manifest body). The token is inside that body, so every new publication has a unique identity.
- For a legacy manifest, `check` is still the identity. Two legacy manifests share a `check` only when their page files hash identically, which means identical text and offsets.

New API in `native_text`:
- `publication(text) -> str`.
- `served(lib, digest, gen, publication) -> bool`: reads one manifest, recomputes `check` over its body (a manifest whose body does not match its `check` is not served) and compares it.
- `winner(lib, digest) -> NativeText | None`: the first of `candidates()`. This is the entry the one-page read path (`retrieval._native_read`) serves for a page that passes its hash check.

The audit's `native_observed`, the save-time stale fence, side-index rows, progress and hit provenance all use this one identity.

**Every observation is kept (round 2, H1).** `IndexCache` caches native text per version, but `native_observed` is keyed by digest. When two versions share bytes (arXiv v1 and v3 of one file), the second observation overwrote the first, so a publication withdrawn between the two reads was never fenced. `native_observed` becomes the list of every distinct `(digest, generation, publication)` the run used, copied into each result. The save fences every entry under the registry write lock. A pair's two audits share one cache, so their union is fenced.

### 1.2 Data

A derived, disposable SQLite file next to the native text cache: `<home>/native/search.sqlite3`, outside the registry. It uses the registry's journal policy (`library.journal_mode`; `auto` is WAL on local filesystems and DELETE on network ones) and a busy timeout of 5 s.

- `meta(key PRIMARY KEY, value)` holds the side schema version and the segmenter version (the `text_index` term rules and the passage cutting below). Both are versioned independently of PDFium. On a mismatch, one transaction drops and recreates the tables, and backfill rebuilds them.
- `entries(digest PRIMARY KEY, generation, publication, passages, skipped_pages, indexed_at)` records which publication each digest's rows describe.
- `passages(id INTEGER PRIMARY KEY, digest, page, region, start, end)` has an index on `digest`. `start`/`end` are offsets into the page's normalized text, the same offsets the one-page read uses.
- `passages_fts` is an ordinary FTS5 table that stores its tokens (`tokenize="unicode61 tokenchars '_'"`, as `text_passages_fts`), with rowid = `passages.id`. A contentless table cannot delete rows; the review confirmed this on SQLite 3.53.1. Storing tokens costs about the size of the text, and the gate measures it.

Why a side file and not a registry migration:
- The rows are derived from the native cache and can be rebuilt from it without re-extraction.
- An older build ignores the file, so rollback needs no restore.
- Registry backups, which already omit derived native data, do not grow by a second copy of every PDF's text.
- Index writes never take the registry write lock that saves and the worker use.
- A registry transaction cannot cover a filesystem rename anyway. Consistency therefore rests on the publication identity, a revalidation by the writer and a query-time check, all described below.

**Passages.** A passage is a window of at most 700 characters within one layout region. Only pages whose gap state is in `USABLE_GAPS` and that have a file contribute. Pages without text are legitimate gaps. A page whose file fails its hash or cannot be read is a verification failure, counted in `skipped_pages`.
- A window is cut at its last whitespace after character 350.
- If there is none (an unbroken CJK or symbol run), it is cut hard at 700, and the next window starts one character earlier so that no character bigram is lost at the cut.
- Cutting always advances. A passage never crosses a region or a page, consistent with the matcher's hard borders.

### 1.3 Write path

`native_search.index_digest(lib, digest)` runs in one side write transaction (`BEGIN IMMEDIATE`, which serializes all side writers):
1. It takes `winner(lib, digest)` inside the transaction.
   - With no winner, it deletes the digest's rows.
   - If the `entries` row already has the winner's publication and is **complete** (`skipped_pages = 0`), it does nothing. A partial entry is always re-read (round 2, M1). Otherwise a transient read error, or a page restored to its exact bytes, would leave a permanent hole under an unchanged publication.
2. Otherwise it reads the winner's pages, each checked against its hash. A failing page is skipped and counted in `skipped_pages`. Postings, passages and the entry are replaced together.
3. Before committing, it re-reads the winner's publication. If that changed, it rolls back and retries once.

Callers:
- **`native_text.handle_native_extract`.** After `extract` (published or reused), it first runs `recheck_after_publication` (evidence first), then `index_digest`, bounded by the busy timeout. A failure is logged and recorded in the job result as `search_index: {"status": "error"}`. It never fails the job and never delays the evidence recheck.
- **`native_text.revoke`.** After renaming, it deletes side rows **conditioned on the withdrawn publications** (`WHERE digest=? AND publication IN (…)`), outside the registry lock. A delayed cleanup therefore cannot delete a later publication. A failure is tolerated: the query-time check drops rows of withdrawn publications, and repair removes them.

The writer creates and migrates the side schema with the registry's initialization retry pattern. A reader that finds a missing or mismatched schema never resets tables. It reports the leg `unavailable` (`reason: search_index_schema`) until a writer rebuilds it. The busy timeout bounds only lock waiting. Indexing work after the lock is bounded by the document's size, which extraction's page limit caps.

`native backfill` reconciles the index with the cache. It covers missing, mismatched, partial and orphan entries, including digests whose winner is an older build. It re-reads pages and never re-extracts intact bytes. A new `native search-repair` runs only this reconciliation (no extraction jobs) and reports counts. A full rebuild clears the tables in one transaction and then reconciles. The file is never deleted while open.

How the races resolve:
- **Delayed writer.** Worker A loads publication A; A is revoked; B is published and indexed. When A's writer gets the lock, `winner` is B, so it indexes B (a no-op) and never A.
- **Delayed revoke cleanup.** It deletes only A's rows.
- **Writer that checked A just before revoke renamed A.** It commits A's rows. The cleanup, which was waiting on the side lock, then deletes them. The query-time check covers the interval in between.

### 1.4 Query path

`search_local` gains a `native` leg next to `text` (snapshots) and `pdf` (RAGFlow), on the primary dataset only, as for snapshots. It also gains a `local_only` flag, described after the steps.

1. **Scope.** One registry read snapshot gives the eligible tuples `(digest, paper_id, version_id)`: PDF versions with a digest and integrity other than `byte_conflict`.
   - They are restricted by `project`, `paper_ids` and `source_kind`, with the same scope definition as the RAGFlow leg (`_doc_ids_for`, refactored into a shared scope function).
   - All eligible PDF versions are searched natively **whether or not RAGFlow has indexed them**. A successful RAGFlow top-N answer does not prove coverage, and parser page positions are not calibrated physical pages.
   - Distinct digests go to the side database as a temporary table. Hits expand **only** through these tuples, so shared bytes never reintroduce a filtered or conflicting version.
2. **Match.** The term rules are those of the snapshot leg (`text_index` terms): casefolded words, CJK bigrams, at most 64 distinct quoted OR terms, ranked by `bm25` and then rowid. One side read transaction fetches passage rows, with their entry's publication, in batches of `max(30, 4 × top_k)` and at most 4 batches.
3. **Materialize.** Rows are processed in rank order, with one `winner` lookup per distinct digest per query.
   - A row whose publication is not the winner's is stale and dropped (`legs.native.stale`).
   - The body is `winner.page_text(page)[start:end]`. Only hit pages are read, each through the same per-page BLAKE2b check the one-page read applies. A page that fails drops its hits.
   - **Pool (round 2, M2).** The leg keeps a ranked pool and counts it the way the envelope will select: distinct papers for `level=paper`, and hits the per-paper cap admits for `level=passage`. It fetches until that count reaches `top_k` or the batch bound is reached (`legs.native.truncated: true`). Stopping at `top_k` raw passages would lose a paper ranked just below another paper's repeated hits.
   - **Final check.** The native leg finishes after the remote legs, so its final check comes after any remote wait. Each digest in the pool has its winner's publication re-read, and hits of changed publications are dropped. If this leaves fewer than `top_k`, the leg fetches again within the bound and checks the new digests the same way. Surviving passages are then re-ranked 1..n.
   - **What a hit guarantees.** Its page was hash-verified when materialized, and its publication was still the winner when that digest was finally checked. These are per-digest checks at stated times, not an atomic snapshot of the filesystem.
4. **Map.** Each passage expands to its eligible versions, at most 8 per passage, and the expansions share the passage's rank. Each hit has:
   - `text_source: "native"` and `media_type: application/pdf`;
   - `page`, `locator: "p. N"`, `region`, and `offset` (= `start`, in normalized page text);
   - `publication`, `generation`, and `chunk_id: native:<version_id>:<page>:<start>`;
   - `model: null`, because it is local lexical, not the envelope's embedding model.
5. **Merge.**
   - When several corpora (`text`, `native`, `pdf`) have hits, each corpus is ranked once and scored `1/(RRF_K + rank)`. Today, whenever no snapshot hit exists, a PDF hit keeps its two-leg RRF score, which biases the merge against a single local leg. This removes that case.
   - When only `pdf` has hits, its internal dense + lexical RRF score is kept, as today.
   - Ties break by corpus order (`text`, `pdf`, `native`; implemented so, keeping today's text-before-PDF order), then rank, then `chunk_id`.
   - A version indexed in RAGFlow can appear in both the `pdf` and `native` corpora. Both hits are kept with their own provenance, under the existing per-paper cap and `level=paper` grouping. Spans are not deduplicated by page, because a RAGFlow page is not a calibrated physical page.

**`local_only`** (library; CLI `search --local-only`; MCP `search_local(local_only=true)`):
- It runs only the `text` and `native` legs. It never calls `ensure_dataset`, the embedding probe or RAGFlow, and it reports `legs.pdf = {status: skipped, reason: local_only}`.
- It is the path the latency target covers. Hybrid search keeps its configured remote timeouts and is not part of the target.
- The skills use it right after intake and whenever RAGFlow is known to be unavailable.

**Degradation contract.** A RAGFlow failure normally raises. It degrades instead to `legs.pdf.status: error` with a note when a local leg covers a non-empty corpus **in scope** (round 2, M3; today's predicate is global: any snapshot row anywhere). In scope means either:
- a snapshot passage passes the same filters as matching, or
- an eligible digest's side entry has the current winner's publication and at least one passage. A scan with no searchable passages does not count.
- The failures covered are `ragflow_unavailable`, `embedding_unavailable`, `missing_secret` and a failure of both legs.
- Results may then be empty. The note says that absence from search is not absence from the library.
- Otherwise the error is raised as today. Ownership, fingerprint and drift errors are never treated as outages.
- `ensure_dataset` raises a non-degradable dataset ownership error when the readback after marking a dataset shows a foreign or missing marker. Today this case raises `ragflow_unavailable`, which the allowlist would treat as an outage. A transport failure stays `ragflow_unavailable`.

**Other states.** Without FTS5, the native leg reports `unavailable` and search behaves as today. `legs.native.without_entry` counts eligible digests that have no side entry. It is a side-database count with no filesystem work. Stale entries are caught at match time or by repair, not counted here.

**Export.** `export/model.py` warns per failed or skipped leg and names the legs that remain. Today it assumes exactly one remaining leg.

### 1.5 Contract and prompts

- **Tool help and `skills/ordinary-research-survey/evidence.md` step 1:**
  - A hit with `text_source: native` is a lexical lead from an archived PDF's native text. Read it before relying on it: `read_paper(paper_id=…, version_id=…, source="native", page=N, offset=<offset>, project=…)`.
  - Absence from search says nothing about versions still being extracted (`legs.native.without_entry`).
  - Use `local_only` after intake or during a RAGFlow outage.
- **`get_progress` items** gain `native.search`, observed at call time: `complete`, `partial` (verification failures), `empty` (no searchable passages, e.g. a scan) or `missing` (no entry for the current winner's publication). They also gain `native.passages`.
- Search and progress never record observations, change evidence, launch extraction or change index state.

### 1.6 Tests and gates

- **Lifecycle.**
  - The index lane is blocked, the RAGFlow fake fails on any call, and a PDF with a unique marker is accepted. `search_local(local_only=True)` finds it, naming the new `version_id`, the expected physical page and `text_source=native`, with no remote call.
  - After indexing, both corpora may return it, within the per-paper cap.
  - With RAGFlow down, native hits return with a note instead of an error.
  - With `dense: ok, count 0` and `lexical: error`, native hits still return.
- **Consistency.**
  - Same-second revoke and re-extract: the save-time fence refuses, and old rows are never served.
  - A paused writer and a paused cleanup, as in 1.3.
  - A new build; a deleted cache directory; corruption of a non-hit page versus a hit page.
  - A kill after the rename, then replay; repair after old files are deleted.
  - A side-database failure during extraction: the job succeeds and the evidence recheck still runs.
  - Two versions sharing one digest in one document, and split across a pair, with a replacement during the first listing: `stale_checkpoint`, with no new rows or links.
  - A one-time page read failure followed by ordinary reconciliation, without re-extraction.
  - A reader that finds a mismatched side schema: the leg is unavailable and no tables are reset.
  - Terms found only in the old text versus only in the new text after a replacement; rowid reuse.
- **Scope.** Two papers sharing one digest, one indexed and one only archived: both are found. Filter intersections, `byte_conflict` exclusion, the expansion bound.
- **Text and merge.** A CJK query; an unbroken 825-character CJK run (cutting advances and no bigram is lost); gap and truncated pages; ties, both result levels, caps; FTS5 unavailable.
- **Pool and degradation.**
  - Ranks A1, A2, B1 with `level=paper, top_k=2` return both papers.
  - Cap saturation.
  - A withdrawal between passes triggers a refill.
  - A foreign marker on readback raises.
  - A RAGFlow error is not suppressed by a filtered-out snapshot, nor by a scan that is the only local candidate.
- **Gate (extends `scripts/native_gate_latency.py`).**
  - Setup: an unrelated **indexed** primary PDF, ten queued index jobs, and health and retrieval hung or refused, independently of upload. Each trial uses a unique marker.
  - Accepted single-PDF intake to the first `local_only` hit that names the new version, its expected page and `text_source=native`: p95 ≤15 s over ≥20 trials. The target is provisional, as in CP.
  - The original quote and queue-drain gates are kept.
  - Native query p95 ≤300 ms over the 108-page PDF plus 50 other entries, for rare and common terms.
  - Report side-file size per page, WAL growth, backfill time, peak memory and work per whole call, for zero-hit queries, stale prefixes, large pages and a contended writer.
- **Muon spot check** on read-only copies of the five pilot PDFs: rare-term queries built from sampled sentences find their page natively. This is not CP's Gate B workflow measurement and is not reported as such.

## Implementation status (2026-12-14)

Commits on `critical-path`: f071e09 (1.1 publication identity), 2ca1275 and 13724b3 (item 1 and the `save_dossier` split), 88cecab (item 2), 9cef309 (item 3), then the doc and test follow-up (1ffebd2) and the fixes from implementation review round 1 (`reports/DOING/code_review/gpt-6.3-astra_1ffebd2_261214-1536.md`; dispositions in `reports/DOING/code_review/response_native_search_round1.md`), then the fixes from round 2, the last one AGENTS.md allows (`reports/DOING/code_review/gpt-6.3-astra_0a8d5dd_261214-1554.md`; dispositions in `reports/DOING/code_review/response_native_search_round2.md`). Offline suite: see the latest commit message; `ruff` clean. Not merged and not deployed.

**Deviations from the text.**
- Merge ties: `text`, `pdf`, `native` (see 1.5), not `pdf` first.
- The query pool stops materializing once it holds what the envelope selects. It does not read every match of a common term. After that, the per-digest final check runs, and withdrawals trigger a refill (at most 4 batches).
- The Muon spot check is its own script: `scripts/native_search_spot_muon.py`.
- Refresh plan output adds `counts` (per reason and status) and `scope` (`receipts` in scope, `ignored.later_cutoff`). `errors` entries carry the item id, the task id, the reasons and the validation message.
- New-run status reads receipts whose task id or receipt id lies under the run.
- Cited versions are listed per paper with an arXiv identity: a registered arXiv identifier, archived arXiv bytes or an arXiv citation.
  - `pins` holds each selector's written pin and its resolution, including a written label with no archived copy.
  - `unpinned` holds fallback selections of unpinned or legacy citations. They are never promoted to pins.
  - `newer_archived` compares the newest archived arXiv label with the highest written arXiv pin. It is `null` when no arXiv revision was pinned.
  - Each entry is one distinct resolution of a selector. `in` names the documents (`survey`, `inventory`) that saved it, because the two documents are audited at different times.
- `reconcile` clears or snapshots the side index before reading the registry. An orphan is removed only while its row still describes the observed publication and the registry still lacks its bytes.
- When RAGFlow fails, validated native hits prove a local corpus. A zero-hit leg counts only if it worked, and coverage pages through every scoped entry. Read errors of the side file are `unavailable` everywhere: search, progress and coverage.
- The empty passage that marks a whitespace-only snapshot as indexed is no local corpus. A native entry counts only with a passage outside the pages the query just found unreadable.
- The side schema is ready only when every table and index exists. Readers report anything less as `unavailable`; writers, including repair, recreate it. A file that is not a database is reported by `reconcile` as `damaged`, with offline recovery steps, and `native search-repair` then exits 1. `native backfill` keeps its own counts.
- `get_progress` reads the native cache and search state after releasing its registry snapshot, with one side-index read per page. The optional file never holds the registry's read lock while it waits.

**Gate results** on the final code, 198a3ee (AMD EPYC 9354P, ext4, warm page cache; the 108-page Muon PDF read directly from the pilot archive; 20 trials per mode):

| Check | Hung upload | Refused | Target |
|---|---|---|---|
| accepted intake → first `local_only` native hit (version, page 2, `text_source=native`), p95 | 0.11 s | 0.12 s | ≤15 s |
| search failures, remote calls during `local_only` | 0, 0 | 0, 0 | 0 |
| native query p95: quote terms / common term / zero hits (57 entries, 25 257 passages) | 0.066 / 0.033 / 0.004 s | 0.067 / 0.034 / 0.003 s | ≤0.3 s |
| intake → first quote positive, p95 (CP gate kept) | 0.77 s | 0.80 s | ≤15 s |
| side file: bytes per page with text, WAL after the run | 3.6 KB, 0 | 3.6 KB, 0 | reported |
| peak RSS of the gate process | 80.0 MiB | 84.8 MiB | reported |

Extraction p95 0.65 s and cached page read p95 9.7 ms (CP gate kept). Report: `reports/native_search_gate_latency.json`. Before the pool stopped early, the quote-term query p95 was 0.16 to 0.24 s. At 1ffebd2, before the review fixes, it was 0.09 to 0.10 s, and intake to the first hit was 0.15 to 0.17 s. Not measured by the gate: backfill time of the side index, stale prefixes, large pages, and a contended writer. The contended writer and stale entries are covered by unit tests.

**Muon spot check** (rerun on 198a3ee with the same result; seed 20261214, 12 sentences per PDF sampled from the PyMuPDF page text, query = the sentence's 4 rarest words by page frequency, `local_only`, top 10):
- The expected version and page were found for **59/60** queries, 54 of them at rank 1. Query p95 was 0.021 s. All five side-index entries were complete.
- The miss is a query made only of common words (`present figure results ablation`): it found pages 8, 14, 40, 47 and 55 of the same paper, not page 46.
- Report: `reports/native_search_spot_muon.json`. This is a retrieval spot check, not CP's Gate B workflow measurement.

**Live Gate B** ran once on afe9a4f (owner-approved, 2026-12-14). Results are in the CP doc and `reports/critical_path_gate_b_muon.json`. The agent viewed 62 rendered page images: 37 pages with figures, 13 with only tables, 12 of prose. They were about a third of its final context and an estimated 22–30 % of the run's cost. Five plot readings reached the drafts.

**Follow-up: fewer page images** (owner-approved, 2026-12-15).
- `read_paper(outline=true)` (MCP; CLI `read --outline`) lists the headings and the figure, table and algorithm captions of a pinned version: per page from a PDF's native text, per line of a text snapshot. Output is bounded by `max_chars`; `next_page`/`next_line` says where to continue. It is navigation only: nothing is recorded as read.
- The heuristic is in `outline.py`. Per kind, captions keep the document's majority separator. Numbered headings are kept as the best document-order chain. Letter headings count only after the back matter.
- On the seven Gate B PDFs it found every caption the papers define (422). One mention of another paper's "Table 5" is correctly absent. It also found the section structure, with one notation-table line listed as a heading.
- Bounds:
  - A heading or caption shows at most 160 characters.
  - A page (or line) entry lists its items in document order up to 1,998 characters of JSON and counts the rest in `more`. The largest real entry was 1,502.
  - A window holds whole entries up to `max_chars`. A budget below 2,000 is refused, so one entry always fits.
  - Gaps are reported as at most 20 runs of pages, never the document's whole list.
  - The scan examines at most 200,000 lines and keeps at most 50,000 heading and caption candidates. At either limit it stops and says where and why (`unexamined_from`, `limit`).
  - Snapshot lines are taken one at a time and Markdown is parsed by string operations, all in linear time.
  - A corrupt cache reports job diagnostics and a recovery step, never the fields of a build that failed.
- Coordinates: each lead is opened in its own coordinates, also after indexing.
  - An outline page or a native search hit is a physical page: reopen it with `source="native"`. The CLI outline prints that instruction.
  - Any other PDF hit names the parser's page: reopen it with `source="index"`.
  - A table or formula is found in the index by label and content, never by a page or offset of the other source.
- The evidence guide and the deep-research skill now set the reading rules. Locate first, with an outline or local search, and read bounded windows. Once indexed, take tables and formulas from `source="index"` and check decisive numbers against the native text. View a rendered page only for a plotted value, a disagreement or an unattributable row or column, and render it from the pinned `pdf_path`. Label plot readings as visual estimates. More than two page images per source, or twelve per run, need a reason. `LAYOUT_NOTE` and the `read_paper` tool text say the same.
- Not yet measured: the effect on a live run. That needs another Gate B run.
- Review: cycle 5 (pi gpt-6.3-astra), two rounds, the most AGENTS.md allows.
  - Round 1 found 2 high, 3 medium and 1 low.
  - Round 2 found 4 medium and 1 low.
  - All were fixed, round 2 without a third review (`reports/DOING/code_review/response_outline_c5r*.md`).

**Not done.** Production rollout (owner decision). The pair-confirmation change (2.4): the owner chose on 2026-12-14 to keep two separate approvals for now.

## Item 2. One command for a draft survey/inventory pair

### 2.1 Machine-readable base declaration

The inventory names its base survey in exactly one line:

```text
Base survey: <label> <64-hex survey digest>
```

- The structured pin (`dossier_pins`) remains the authority for the revision. The text never names a revision, so it stays valid when confirmation stores the same survey bytes as a new revision.
- A missing, duplicated or malformed declaration, another label, or a digest other than the survey's is refused (`base_survey_undeclared`, `base_survey_contradicts`).
- `dossier save` of an inventory applies the same check when a declaration is present: one that contradicts the pin is refused with `base_survey_contradicts`. Legacy text without a declaration is accepted, as today.
- Digests are the ones `dossier save` stores and that `audit` and `dossier save` report: BLAKE2b-256 over the canonical text (UTF-8, universal newlines), not over the raw file. `save-pair` decodes strictly and refuses invalid UTF-8; it never stores audit's lossy decode.
- A survey edited after review needs a new header and a refreeze of both inputs.

### 2.2 Command

```sh
research-library dossier save-pair "$label" --survey survey.md --inventory problem_inventory.md \
  --cutoff "$cutoff" --task-id "$run" --expected-survey "$survey_head" \
  --expected-inventory "$inventory_head" [--review-id "$review"] --checkpoint --json
```

The library function is `dossiers.save_pair`, CLI-only like `dossier save`. It saves **unconfirmed** revisions only: there is no `--confirmed`. Both expected heads are required.

### 2.3 Semantics

1. **Validate.** Labels, cut-off, sizes and mode are checked as in `save_dossier`, plus the declaration (2.1). Each file is read once. Nothing is written.
2. **Exact replay.** In a read snapshot, the call returns the stored pair if all of these hold:
   - The latest survey row has the survey's digest and cut-off, and its revision is the expected head or the one after it.
   - The latest inventory row has the inventory's digest and cut-off, its revision is the expected head or the one after it, and its structured pin names exactly that survey row, checked by survey `dossier_id` as `pair_state` reads it, not by the pin's revision and digest alone. The single-save `_duplicate` and `_replay` helpers are not used, because `_replay` opens its own transaction.
   - Both stored audits are at least as strong as requested.

   A write transaction then re-verifies this and links the review if one is named (idempotently). This covers a lost acknowledgement, even while the index is down. Anything else is new work.
3. **Audit both texts.** One `_Resolver`, one `IndexCache` and, with `--checkpoint`, one checkpoint deadline cover the pair, as in `audit_files`. Strict problems refuse the save, as in `save_dossier`. Nothing is written.
4. **One registry write transaction:**
   - Each head must equal its expected head exactly (`stale_head`). An interrupted legacy flow resumes by passing the observed survey head.
   - Both audits must still be fresh: resolution facts for any save (`stale_audit` or `stale_checkpoint`), and index rows and native publications for a checkpoint. This holds **even when the survey row is reused**, because a new inventory is being pinned to it.
   - **Survey.** The latest survey row is reused if it has the same digest and cut-off and its stored audit is at least as strong as requested. Otherwise a new survey revision is inserted.
   - **Inventory.** It is inserted with `base_survey = (survey revision, survey digest)`, validated by `_pinned_survey`, together with its citations and pin.
   - **Review.** It is linked to both rows.
   - **Commit or roll back everything.** No half-saved pair, review link or citation set can exist.
5. **Return** both rows (revision, digest, `reused`/`duplicate`, audit summary) and the inventory's `pair_state`.

**Implementation.** `save_dossier` is split into three parts:
- `_prepare`: validation and audit, without writes;
- `_fresh(c, result, checkpoint)`: the freshness checks;
- `_insert(c, …)`: the row, citations, pin and link.

`save_dossier` keeps its exact behavior, and every existing test passes unchanged. `save_pair` composes the same parts.

### 2.4 Confirmation (contract unchanged; decision deferred)

Confirmation remains CP's procedure: two `dossier save … --confirmed --checkpoint` calls, each with its own explicit approval.
1. Confirm the survey. This may create r2 with the same bytes.
2. Repin the inventory explicitly to the confirmed revision (`--base-survey r2:digest`).
3. Obtain approval of that exact inventory.
4. Confirm the inventory.

Because the declaration names the digest, repinning no longer changes the inventory text. For new-format inventories, "regenerate affected references" is empty. Legacy inventories that name a revision still need conversion and renewed approval.

**Deferred owner decision.** One explicit approval of a pair binding could confirm both rows in one transaction. The binding would cover label, cut-off, both digests, expected heads and the atomic repin rule. The review accepts this only as an explicit owner change to CP Release B item 3, so it is not implemented here. **Owner decision (2026-12-14): keep the two separate approvals for now.**

### 2.5 Prompt change

- `skills/deep-research/SKILL.md` §3: the inventory starts with the `Base survey:` line instead of label/revision/digest.
- §4: drafts are saved with `save-pair`, without reading back the survey revision.
  - After an interruption, rerun the same command; the exact replay returns the stored pair.
  - On `stale_head`, read, rebase and refreeze.
  - Confirmation keeps the 2.4 steps, without regeneration.

### 2.6 Tests

- **Atomicity.** Both rows or neither, including a failure in the inventory's insert after the survey row was written in the same transaction. Links, citations and pins roll back as well.
- **Replay and resume.** Replay after a lost acknowledgement with the index down. Resume after a stopped legacy two-command flow, with the observed head.
- **The review's probes.**
  - A→B→A with a stale expected head gives `stale_head`, not a duplicate.
  - A reused survey whose fresh checkpoint now reports `quote_not_found` is refused, and nothing is written.
- **Concurrency and replay checks.** A peer writer during the audit. Missing or wrong pin fields on replay.
- **Declarations.** Missing, duplicate, wrong-label, wrong-digest and legacy revision declarations. CRLF input yields the canonical digest.
- **Unchanged behavior.** `save_dossier` behaves as before. An inventory pinned to draft r1 is still refused as confirmed.
- **CLI.** Exit codes and JSON.

## Item 3. Refresh plan

### 3.1 Command

```sh
research-library refresh plan "$label" --run "$run" --cutoff "$new_cutoff" \
  [--project P] [--from-run R ...] [--out plan.json] --json
```

- It is read-only: one explicit registry read transaction, no writes, no network.
- It is CLI-only. The host that saves dossiers already has the CLI, and receipts are recorded with the existing `record_search_receipts`.
- The full plan is returned, or written to `--out` for the host to keep in its run directory. There is no paging, so there is no cursor to invalidate.

### 3.2 Scope (frozen and reported)

- **Base pair:** `_latest_confirmed_pair(c, label)`. Without one, the call fails with `no_confirmed_pair`.
- **Cut-offs:** C1 is the base pair's cut-off. The new cut-off C2 must not be earlier than C1.
- **Project:** the base survey's `project`, or `--project`. The flag is required if the row has no project.
- **Base runs:** the first task-id segments of all survey and inventory revisions of the label up to the base pair, plus any `--from-run`. These rows are read in the same snapshot as the pair. The new run must not be one of them.
  - Pairs saved without task ids have no lineage. The plan then reports `base_runs: []` and `needs_from_run: true` with no items: an empty input is never evidence of coverage.
  - `--run` and each `--from-run` must be a single canonical task-label segment (no `/`).
- **Receipts in scope:** host rows (`mode='host'`) with purpose `survey` under that project whose task id's **first segment** equals a base run, so `R1` never matches `R10`.
  - Rows with a cut-off later than C2 are excluded and counted as `ignored.later_cutoff`.
  - Rows of the new run are used only for item status.
- **`plan_id`:** a BLAKE2b fingerprint of every input that shapes the plan (round 2, M4):
  - the base pair IDs, C2, the run and the resolved project;
  - the sorted base runs and the sorted `run_id`s in scope;
  - the deterministic cited-version projection, including conflicts and unresolved entries.

  It excludes new-run status and attempt numbers, so recording receipts does not change it. A host resuming from a saved plan compares it with a fresh call to detect changed inputs.
- Attempt status is read from the host payload (`top_hits_json`), which keeps `not_run`, not from the normalized `sources_json` string (`unavailable`).

### 3.3 Obligations

Attempts are grouped by **(lineage, exact query, source)**.
- The lineage is the task id without its first segment (`R1/RQ2/negative` → `RQ2/negative`). An id without a segment is its own lineage.
- Query text is compared exactly, never case- or space-folded.
- Every origin attempt is kept in its item's `origins`.

An attempt's interval runs from `window_from` (or an open start) to its effective end: `window_to`, or the year of its cut-off when open.

1. **Retry (round 2, H2).** A failed or `not_run` attempt is discharged only by an **equivalent** `ok` attempt in the same group (an `ok` with a count of zero counts). Equivalent means the same `window_from`, the same effective end, and a cut-off no earlier than the failed attempt's. A wider answer does not discharge it: `ok` reports an observed count, not exhaustive enumeration, and a result-limited provider may return only recent papers.
   - Each distinct undischarged request becomes a retry item **with exactly its window**.
   - An open end is frozen to the original cut-off year (`window_to` = that year) when the screening date moves to C2, so it is never silently widened.
2. **Replay (round 2, H2).** A frontier answer is an `ok` attempt that reached its run's cut-off year or was open-ended. A group without one was deliberately bounded: it is listed under `bounded` and not replayed. For the other groups:
   - The frontier is continuous. Start from the earliest frontier answer, by start and then end, in the union of the group's `ok` intervals. Two year intervals connect when the next starts no later than one year after the previous end.
   - The covered-through year is the end of the connected component that contains that answer. The frontier never advances over a disconnected interval: a later bounded answer for 2024 alone does not bridge 2021–2023.
   - The replay item spans the covered-through year to the year of C2. Windows have year granularity, so the boundary year is searched again; the screening date stays C2.
3. **Coalesce.** Identical requests become one item that carries all reasons (`replay`, `retry`) and all origins.
4. **Task ids.** The new task id is `<run>/<lineage>`. Ids over 128 characters are reported under `errors`, never truncated.

### 3.4 Items, receipts and status

Each item has this shape:

```json
{"item_id": "<20 hex>", "reasons": ["replay"], "origins": [{"run_id": "...", "task_id": "...",
 "receipt_id": "...", "status": "ok", "window_from": null, "window_to": null,
 "cutoff_date": "...", "count": 12}],
 "receipt": {"receipt_id": "<run>/<item_id>/1", "task_id": "<run>/RQ2/negative",
             "query": "...", "source": "...", "purpose": "survey",
             "cutoff_date": "<C2>", "window_from": 2026, "window_to": 2026},
 "status": "pending", "attempts": []}
```

- **Receipt template.** `receipt` holds only `SearchReceipt` request fields. The host adds `status`, plus `count` and `hits` for `ok`, or `detail` for `failed`/`not_run`. It records at most 100 per batch with `record_search_receipts`. The test fills templates and records them through the in-process MCP client.
- **Item identity.** `item_id` is BLAKE2b-80 over the JSON array of the full request: new task id, exact query, source, purpose, window and cut-off.
- **Attempt identity** is separate from item identity.
  - `receipt.receipt_id` is `<run>/<item_id>/<n>`. n is one more than the highest numeric suffix stored under the prefix `<run>/<item_id>/` in the project, whatever request those receipts carry (round 2, M5), so an occupied number is never offered again.
  - Both generated labels, the task id and the receipt id, are validated as task labels of at most 128 characters, for the offered attempt and for attempt numbers up to 99. An item that cannot fit is a blocking `errors` entry before anything runs.
  - On resume, the host flushes its unacknowledged attempt files before planning again.
  - The host writes each completed attempt to its run directory before flushing.
  - It resends the same ID only with an identical payload. A duplicate is accepted only for identical content.
  - Re-executing after a recorded failure takes the next n.
- **Status.** `status` and `attempts` come from the new run's stored receipts whose request fields equal the item's. They are matched by fields, not by ID.
  - `pending`: none. `answered`: an `ok` exists. `failed`: attempts, but none `ok`.
  - A stored receipt that uses the item's ID prefix with other request fields is listed in `conflicts`.
- **Order** is deterministic: by new task id, query, source, then window.

### 3.5 Cited versions to check

The plan reads the stored `dossier_citations` (`ref`, `paper_id`, `version_id`, `detail_json`) of both rows of the base pair. The stored `audit_json` holds no selector list. Each cited arXiv paper is listed with:
- its pinned version label and version ID;
- the newest **archived** arXiv label: `source='arxiv'`, non-null digest, ordered by revision number (v10 after v9), never by ingestion date;
- flags for conflicting copies of one label and for unresolved or legacy citations.

The host checks the source for newer unarchived versions, which the library cannot know.

### 3.6 Prompt change and tests

**Prompt.** `skills/deep-research/SKILL.md` §1 "Refresh":
- Run `refresh plan`, keep the file, run the items and record receipts as each task completes.
- On resume, rerun the plan and compare `plan_id`.
- Back-search of new terms stays model work, recorded as ordinary receipts.

**Tests:**
- **Windows and grouping.** Disjoint failures; reverse recording order; several tasks in one lineage; query variants differing in case or spacing kept apart; unbounded starts; an identical replay and retry coalesced; zero counts; `R1` versus `R10`; bounded groups; an earlier C2 refused; later-cutoff rows ignored.
- **Identities and status.** `item_id` and `plan_id` stable across calls; a cut-off change within the same year yields different items; status matched by fields; the next attempt number; conflicts; a lost acknowledgement versus a new attempt; an MCP round trip.
- **Review round 2 cases.**
  - A disconnected bounded answer does not bridge a gap.
  - A wider answer does not discharge a narrower failure.
  - An open failure is frozen to its cut-off year.
  - Reversed flush order.
  - A same-year earlier answer followed by a later failure.
  - `plan_id` changes with a new archived version or a same-label conflict, and not with status-only updates.
  - Runs of 105 and 106 characters, attempt 9 to 10, a run containing a slash, and a prefix occupied by another request.
- **Cited versions.** v10 versus v9; an older version ingested last; a DOI alias; a missing base; an unarchived pinned label.
- **Read-only.** No writes and no remote calls (spies).

## Order, review and rollout

1. 1.1 (publication identity), then item 1, item 2 and item 3. Each is tested and committed separately on `critical-path`.
2. The full offline suite, ruff, the extended latency gate and the Muon spot check.
3. One cross-model code review cycle (AGENTS.md: at most two rounds), then an update of CP's implementation status.
4. **Rollout**, as in CP:
   - Stop the workers and servers of the older build, upgrade, and run `native backfill`, which also builds the search index. Then start the local and index lanes.
   - Rollback is running the older build, which ignores `search.sqlite3` and the manifests' `publication` field. Rows and receipts written in the meantime stay.
   - The skill changes ship with the code.

## Review round 1 dispositions

| Finding | Disposition |
|---|---|
| H1 remote wait on the fast path | Accepted. `local_only` mode, which the target covers explicitly. The gate uses an unrelated indexed PDF, hung or refused health and retrieval, unique markers, and an exact version, page and source. |
| M1 digest exclusion | Accepted. Native search over all eligible versions. Hits expand only through scoped tuples. One rank per corpus. Both provenances are kept. The export warning is fixed. |
| H2 contentless FTS | Accepted. Ordinary token-storing FTS5, the registry's journal policy, a versioned side schema, and no file deletion while open. |
| H3 publication fence | Accepted. A publication identity (a nonce inside the checked manifest); the writer revalidates under the side lock; cleanup is conditioned on withdrawn publications; checks at query time and at the end of the query; repair reconciles. This also fixes the existing same-second checkpoint hole. |
| H4 per-row dedupe | Accepted. Only an exact pair is replayed. Both heads are required. Both audits must be fresh, even on reuse. One cache and deadline. Preparation has no side effects. |
| H5 digest in text is not approval | Accepted. One fixed declaration line and canonical digests. D2 is not implemented, and the confirmation contract is unchanged. |
| H6 refresh grouping | Accepted. Groups by exact query and lineage; every origin kept; retries keep their exact windows; replay is separate; bounded groups are listed; the scope is frozen. |
| H7 receipt validity and resume | Accepted. Valid receipt templates, at most 100 per flush, item IDs over the full request, separate attempt IDs, status matched by fields, the full plan without paging, and a `plan_id`. |
| Q4 year windows | Kept. The boundary year is replayed inclusively. |

## Review round 2 dispositions

This was the second and last plan review round of this cycle. The changes above are not re-reviewed before implementation; the implementation review covers them.

| Finding | Disposition |
|---|---|
| H1 shared-digest observation overwritten | Accepted (1.1). Every distinct observation is kept and fenced; `served` verifies the body against `check`. |
| H2 refresh gaps and retry discharge | Accepted (3.3). The frontier is continuous, retries are discharged only by equivalent requests, and open ends are frozen. |
| M1 partial side entry stuck | Accepted (1.3). Fast return only for a complete entry; partial and empty states are exposed; a scan does not count as coverage. |
| M2 native stopping rule | Accepted (1.4). The pool is counted the way the envelope selects; final checks run after the remote legs; refill and re-rank; guarantees are stated per digest. |
| M3 ownership readback and global predicate | Accepted (1.4). Ownership readback failures cannot be degraded; the corpus predicate is scoped. |
| M4 `plan_id` inputs | Accepted (3.2). The fingerprint covers the project, the base runs and the cited-version projection. |
| M5 attempt ids | Accepted (3.2, 3.4). Runs are single segments, both labels are validated, and numbering skips every occupied suffix. |
| Resources: `not_indexed` cost, reader resets | Accepted. `without_entry` is a side-database count; readers never reset the schema. |
| Cited versions: missing lineage | Accepted (3.2). `needs_from_run` instead of an empty plan. |
