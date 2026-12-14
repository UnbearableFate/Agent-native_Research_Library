# Native PDF search and scripted save/refresh steps

**Plan, for review before implementation.** Branch `critical-path`, base 25e5e2f (the critical-path work, `docs/design/doing/research-skills-critical-path.md`). Scope: the three research skills and the library's search, dossier and receipt surfaces. This plan follows the constraints of the critical-path design: no scheduler, task database, workflow engine, reviewer launcher, Scout dispatch or general `prepare`/`finalize`. Each item below is a bounded, deterministic operation that replaces model-executed procedure or removes a remaining wait.

## Why

The critical-path work had two goals: remove waits on PDF parsing (MinerU, embedding, RAGFlow), and move deterministic procedure out of prompts into code. A check of the result against both:

- **Waits.** Reading a pinned page and verifying a quote no longer wait for parsing. **Finding text does.** `retrieval.search_local` searches PDF bodies only through RAGFlow (`_pdf_matches`); the local leg (`text_index.matches`) covers Markdown and plain-text snapshots only. A PDF that was just accepted has verified native text within about a second, but `search_local` cannot find a passage in it until MinerU and RAGFlow have finished. When RAGFlow is down, search returns nothing from PDFs at all. This is the largest wait left.
- **Procedure in prompts.** Judgements and validation moved into code (pins, checkpoints, evidence states, pair validation, review records, receipts, progress). Two purely mechanical sequences are still executed by the model from prompt text:
  1. Saving a pair (`skills/deep-research/SKILL.md` §4): save the survey, read back its revision and digest, save the inventory with `--base-survey`, and after the owner confirms, repin the inventory to the confirmed survey revision, regenerate its references, get approval again and confirm it separately. An interruption between the two saves leaves a half-saved pair that the model must notice and repair.
  2. Refresh planning (§1 "Refresh"): replay successful queries over the new interval with overlap and retry failures over their original windows. The model has to reconstruct this from receipt histories by hand.

## Non-goals

- No new search service, embedding or ranking model. Native search is lexical (SQLite FTS5); semantic search stays with RAGFlow.
- No change to what counts as a read, a check or evidence. A native search hit is a lead: it carries no read observation and verifies nothing.
- No automation of judgement: query design, back-search of new terms, screening, synthesis and confirmation stay with the model and the owner.
- No change to the consent rule's substance: confirmation remains an explicit owner decision bound to exact bytes (see item 2, decision D2).

## Item 1. Native passage search

### Data

A derived, disposable index next to the native text cache: `<home>/native/search.sqlite3` (WAL, `busy_timeout`), not in the registry.

- `entries(digest TEXT PRIMARY KEY, generation TEXT, published_at TEXT, passages INTEGER, indexed_at TEXT)`: which served entry each digest's rows describe.
- `passages(id INTEGER PRIMARY KEY, digest TEXT, generation TEXT, page INTEGER, region INTEGER, start INTEGER, end INTEGER)`: one row per passage. A passage is a window of at most 700 characters of one layout region, cut at whitespace. It never spans a region or a page, consistent with the matcher's hard borders. `start`/`end` are offsets in the page's normalized text.
- `passages_fts`: an FTS5 table with `content=''` (contentless). Its tokens are `text_index._terms(body)`: casefolded words, with CJK runs indexed as character bigrams, as the snapshot index does. Bodies are not stored. They are read back from the served cache entry at query time, so the index is small: tokens only, roughly the size of the text.

Why a side file and not a registry migration:
- The rows are derived from the native cache and can be rebuilt from it.
- Deleting the file loses nothing, and an older build ignores it, so rollback needs no restore.
- It keeps the registry and its backups free of a second copy of every PDF's text (about 300 KB of text per 100-page paper).
- Search-index writes never take the registry write lock that `save_dossier` and the worker use.

The cost is that a query joins across two databases. The query path below handles this explicitly.

### Write path

- `native_search.index_entry(lib, text: NativeText)`: one transaction in the side database. It deletes the digest's rows and inserts the passages and the `entries` row. It is idempotent: an `entries` row with the same generation and `published_at` is skipped.
- Called from `native_text.handle_native_extract` after a successful publication, before `recheck_after_publication`, on the local lane. The cost for a 108-page paper (about 600 passages) is expected to be tens of milliseconds; the latency gate measures it. A failure is logged and recorded in the job result (`search_index: error`), never a job failure: search is optional and evidence is not.
- `native_text.revoke` deletes the digest's rows after renaming the entries. A failure is tolerated, because the query path drops rows of entries that are no longer served.
- `native backfill` also indexes current entries whose `entries` row is missing or names another generation or publication. This is local work, with no re-extraction. A new `native search-repair` drops rows of digests without a served entry and reports counts. Deleting `search.sqlite3` followed by `native backfill` rebuilds it.

### Query path (`search_local`)

A third leg, `native`, next to `text` (snapshots) and `pdf` (RAGFlow), for the primary dataset only, as for snapshots:

1. **Eligible digests.** From the registry: PDF versions with a digest and `integrity` not `byte_conflict`, restricted by the existing filters (`project`, `paper_ids`, `source_kind`).
   - When the RAGFlow leg answered, digests that have an `indexed` document in the queried dataset are excluded. Their passages come from RAGFlow, and a second copy would only duplicate hits.
   - When the RAGFlow leg failed or was skipped, nothing is excluded: native search is then the fallback for every PDF, and the envelope says so in `note` and `legs`.
   - The allowed set is passed to the side database as a temporary table, not as a post-filter, so a narrow filter cannot be starved by over-fetching.
2. **Match.** FTS5 query with the same term rules as the snapshot leg (OR of up to 64 terms, `bm25` rank), over-fetching `max(30, 4 × top_k)` rows.
3. **Materialize.** For each distinct digest, the served candidate (`native_text.candidates`, first entry) must have the row's generation and `published_at`; otherwise the rows are stale and dropped (counted in `legs.native.stale`). The body is `page_text(page)[start:end]`, so only the hit pages are read, each through the per-page BLAKE2b check of one-page reads. A page that fails its check drops its hits.
4. **Map.** Map digests to versions (one hit per version that has the bytes) and give each hit:
   - `text_source: "native"` and `locator: "p. N"`, with page, region and offset;
   - `chunk_id: native:<version_id>:<page>:<start>`;
   - the generation, and `legs.native.rank`.
5. **Merge.** The legs are merged by reciprocal rank, as `text` and `pdf` are today. Each leg keeps its own rank, so one leg cannot crowd out the others merely by having more rows. The per-paper cap and `level=paper` grouping are unchanged.

A RAGFlow failure no longer raises when the native leg (or the snapshot leg) produced results; it degrades with a note, as the snapshot leg already does. With FTS5 unavailable the native leg reports `unavailable` and search behaves as today.

### Contract and prompts

- Tool help and `skills/ordinary-research-survey/evidence.md` step 1: a hit with `text_source: native` comes from an archived PDF whose index is not ready (or from a fallback while RAGFlow is unavailable). It is lexical, not semantic. It is a lead: read the pinned page (`read_paper(source=native, page=N)`) before relying on it. No new polling: absence from search says nothing about a version still being extracted.
- `get_progress` items gain `native.searchable` (an `entries` row for the served generation exists), as observed at call time.

### Tests and gate

- **Lifecycle.**
  - A PDF accepted with the index lane blocked is found by `search_local` once native text is published, with page and locator, while the RAGFlow fake would fail any call for that version.
  - After the version is indexed, its hits come from the `pdf` leg only (no duplicates).
  - With RAGFlow down, native hits for indexed versions return with a note instead of an error.
- **Consistency.**
  - Revoke: no hits.
  - A new generation: rows replaced, and old rows never served.
  - Deleted cache directory or corrupted page file: hits dropped.
  - Deleted `search.sqlite3` followed by `native backfill`: restored.
- **Filters and text.** The `project`, `paper_ids` and `source_kind` filters with a narrow allowed set; a CJK query; FTS5 unavailable (the leg is skipped).
- **Concurrency.** Indexing racing a revoke: no stale hit is served.
- **Gate (extends `scripts/native_gate_latency.py`).** Accepted single-PDF intake → first native search hit, with the index lane blocked (hung and refused), 20 trials: p95 ≤15 s. Native search query p95 ≤300 ms on the 108-page PDF plus 50 other indexed entries.

## Item 2. One command for a survey/inventory pair

### Command

```sh
research-library dossier save-pair "$label" --survey survey.md --inventory problem_inventory.md \
  --cutoff "$cutoff" --task-id "$run" --expected-survey "$survey_head" \
  --expected-inventory "$inventory_head" [--review-id "$review"] --checkpoint --json
# after explicit owner approval of both exact files:
research-library dossier save-pair ... --confirmed --checkpoint \
  --survey-digest "$approved_survey_digest" --inventory-digest "$approved_inventory_digest"
```

Library function: `dossiers.save_pair(lib, label, survey_text, inventory_text, …)`. It is CLI-only like `dossier save`; the MCP surface stays read-only for dossiers.

### Semantics

1. **Validate both files** as `save_dossier` does (label, cut-off, size, mode, `checkpoint` with `confirmed`).
   - The inventory must name its base survey by digest: it must contain the survey file's 64-hex digest. Otherwise `base_survey_undeclared`; the structured pin and the text cannot disagree.
   - With `--confirmed`, `--survey-digest` and `--inventory-digest` must equal the files' digests, otherwise `approval_mismatch`. The command can only confirm the bytes the owner approved.
2. **Audit both files** outside any transaction, exactly as `save_dossier` audits each, with a checkpoint when asked.
3. **One registry write transaction for both rows**:
   - **Survey.** Reuse an identical stored revision of sufficient strength (the existing duplicate rule); otherwise check `--expected-survey` and the survey audit's stale checks (index, native entries, resolution facts), then insert the survey revision.
   - **Inventory.** The same for the inventory, with `base_survey = (survey revision, survey digest)` validated by the existing `_pinned_survey`. A confirmed inventory needs the confirmed survey row, which this transaction just wrote or reused.
   - **Review.** Link the review to both rows.
   - **Commit or roll back both.** No half-saved pair can exist.
4. **Return** both rows (revision, digest, duplicate flag, audit summary) and the inventory's `pair_state`.

**Replay.**
- After a lost acknowledgement, the same call returns the stored pair (both duplicates).
- After the old two-command flow stopped between saves, the survey is reused and only the inventory is written.
- `stale_head`, `base_survey_*`, `checkpoint_incomplete`, `stale_checkpoint`, `audit_failed` and `approval_mismatch` stop the call with nothing written.

**Implementation.** Split `save_dossier` into `_prepare` (validation, duplicate detection, audit) and `_commit(c, prepared, pin)` (the checks and insert inside a write transaction). `save_dossier` becomes `_prepare` plus one `_commit`; `save_pair` is two `_prepare` calls and two `_commit` calls in one transaction. Every existing `save_dossier` test must pass unchanged.

### Decision D2: confirming the pair in one step

Today a confirming survey save may create a new survey revision (r2, the same bytes as draft r1). The inventory must then be repinned, its references regenerated, the owner asked again, and the inventory confirmed separately. The regeneration exists only because the inventory text names the survey **revision**.

This plan changes two things:
- The inventory names the survey by label and **digest** only (the revision is assigned at save and stored in the structured pin).
- `save-pair --confirmed` writes the confirmed survey row and the confirmed inventory pinned to it in one transaction.

Consent stays byte-exact and explicit. The owner approves two digests, and the command refuses any other bytes. The inventory is pinned to the confirmed survey row, never to a draft. The existing rule "identical bytes in another revision do not transfer consent" keeps holding for `dossier save`: an inventory pinned to draft r1 is still refused as confirmed. **Review question:** is a single approval of both digests an acceptable form of "approval of the exact inventory", given that the inventory bytes cannot change between survey confirmation and inventory confirmation?

### Prompt change

Replace the two commands, the read-back of the survey revision and the repin/regenerate/re-approve loop in `skills/deep-research/SKILL.md` §4 with `save-pair`. In §3, the inventory header names the survey by label and digest, not by revision number.

### Tests

- Both rows or neither, including a failure in the inventory's commit after the survey's checks passed.
- Replay after a lost acknowledgement; resume after a stopped two-command flow.
- `base_survey_undeclared` and `approval_mismatch`.
- `--confirmed` from an unconfirmed draft pair: survey r2 and inventory r2 confirmed, `latest_confirmed_pair` = the new pair; the old two-command refusal (an inventory pinned to draft r1) is unchanged.
- Stale head for each kind.
- A checkpoint incomplete on either file: nothing written.
- The review linked to both rows.
- CLI exit codes and JSON.

## Item 3. Refresh plan

### Command

`research-library refresh plan "$label" --run "$run" --cutoff "$new_cutoff" --json`, plus an MCP tool `plan_refresh(label, run, cutoff_date)`. Both are read-only: no writes, no network.

### Inputs and algorithm

The input is the label's host receipts (`search_runs`, `mode='host'`, `purpose='survey'`), excluding the new run's own tasks.

1. **Group.** Group by (normalized query text `ledger.qkey`, source). For each group take the latest attempt and the latest answered attempt; ok means status `ok`, failed means `failed` or `not_run`. The covered-through year is the answered attempt's `window_to`, or the year of its `cutoff_date` when unbounded.
2. **Replay** each group whose source answered: window from the covered-through year (that year is searched again: windows have year granularity, so the overlap is the boundary year) to the year of the new cut-off.
3. **Retry** each group whose latest attempt failed or did not run: window from that attempt's original start year (or unbounded start) to the year of the new cut-off. This covers the original hole and the new interval in one attempt.
4. **Task ids.** A task id maps to the new run by replacing its first path segment: `R1/RQ2/negative` → `<run>/RQ2/negative`. An id without a segment becomes `<run>/<id>`.
5. **Receipt ids** are content-derived: `<run>-<blake2b(task_id|qkey|source|window)[:12]>`. A second plan call yields the same ids, and items already recorded under the new run are marked `recorded: true`. The plan therefore doubles as resume state, and `record_search_receipts` deduplicates a resent attempt.
6. **Cited versions to check.** From the latest confirmed pair's `dossier_citations` and audit selectors: every cited arXiv identifier with its pinned label and the newest label archived in the library, for the host to compare with the source (the library cannot know unarchived versions).

### Output

```json
{
  "label": "...", "run": "...", "cutoff_date": "...",
  "base_pair": {"survey": {...}, "inventory": {...}, "cutoff_date": "..."},
  "items": [{"receipt_id": "...", "kind": "replay|retry", "task_id": "...", "query": "...",
             "source": "...", "purpose": "survey", "cutoff_date": "...",
             "window_from": 2026, "window_to": 2026,
             "origin": {"task_id": "...", "latest": "ok|failed|not_run",
                        "covered_through": 2026, "last_ok": "YYYY-MM-DD"},
             "recorded": false}],
  "cited_versions": [{"selector": "...", "paper_id": "...", "version_id": "...",
                      "arxiv": "...", "pinned_label": "v2", "newest_archived_label": "v3"}],
  "left_to_the_model": ["back-search of new terms", "screening, synthesis and ranking"],
  "counts": {"replay": 0, "retry": 0, "recorded": 0}
}
```

Each item is a receipt template. The host runs the query, fills `status`, `count`, `hits` (and `detail` on failure) and records it with `record_search_receipts`. Items are paged at 200 per call, with a keyset cursor over the receipt id.

### Prompt change

`skills/deep-research/SKILL.md` §1 "Refresh" points to `plan_refresh` for replay, retry and the version check list. Back-search of new terms stays model work, recorded as ordinary receipts.

### Tests

- Replay and retry windows, including unbounded and same-year cut-offs.
- Task id mapping, and stable receipt ids across calls and across ledger growth.
- `recorded` marking after `record_search_receipts`.
- The new run's tasks are excluded; legacy imported rows are ignored.
- The cited-version list with a newer archived label.
- Read-only: no writes, no remote calls, via a spy.
- Paging.

## Order, review and rollout

1. Item 1, then item 2, then item 3. Each is tested and committed separately on `critical-path`.
2. After all three: full offline suite, ruff, the extended latency gate, and the Muon search spot check: for the five pilot PDFs, a sampled sentence's rare terms find its page natively.
3. One cross-model code review cycle (AGENTS.md: at most two rounds), then update the critical-path design doc's implementation status.
4. Rollout as in the critical-path operations: stop workers and servers of the older build, upgrade, `native backfill` (which now also builds the search index), then start the local and index lanes. Rollback: run the older build. `search.sqlite3` is ignored, and no registry migration is involved.

## Review questions

1. Side database for native search versus a registry migration (item 1, Data): is the derived-file argument sound, and is the query-time staleness check enough given that revoke cannot delete side rows inside the registry transaction?
2. Excluding indexed versions from the native leg when RAGFlow answered (item 1, Query path step 1): does this lose lexical hits that RAGFlow's hybrid rank misses, and should both legs be kept with deduplication by page instead?
3. Decision D2 (item 2): one approval of two digests for a confirmed pair.
4. Year-granular refresh windows (item 3): is replaying the boundary year the right overlap, or should receipts gain a day-level window first?
