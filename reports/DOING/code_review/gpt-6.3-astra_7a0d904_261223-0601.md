# Retrieval subsystem review — 7a0d904

**Verdict: request changes before deployment.** I reproduced a project-filter violation during ordinary index maintenance, ingestion of chunks from a dataset that online search correctly rejects, and silent degradation on explicit embedding drift. These are correctness issues independent of ranking quality. **3 High, 6 Medium, 2 Low.**

Scope: `feature/retrieval-quality`, `f63e450..7a0d9040fd01fdaca0d0c7bcfcf1d1588332b9b8`. Paths below are relative to `/home/yu/workspace/Agent-native_Research_Library`; unqualified product modules are in `src/agent_native_research_library/`. Design and evaluation checked against `docs/design/doing/retrieval.md` and `reports/R1.md`. Line numbers refer to HEAD unless noted.

## High

### H1. Reused SQLite source IDs bypass the search filter

**Location:** `search_index.py:139–150,231–247,251–279,793–811`; `retrieval.py:392–417,435–437,553–587`.

`lexical` converts allowed keys to integer source IDs, exhausts that SELECT, then runs MATCH constrained only by the integers. The connection is in autocommit, not a read transaction. Deleting the largest `INTEGER PRIMARY KEY` makes it reusable. `_lexical` trusts a returned paper key without checking membership and `_envelope` fetches its title, identifiers and abstract. An unexpected chunk or native key can instead fail a dictionary lookup.

**Reproduction:** Create an unsynced metadata paper B under `other`, then extract a PDF A under `fixture` so A's native entry is the sole source. In an SQLite trace hook immediately before MATCH on a local paper search restricted to `fixture`, use separate connections to revoke A and run `sync_papers`. B reused ID 1. Searching B's unique word returned B's title and abstract; repeating the identical search returned nothing. I also reproduced this with rebuild instead of withdrawal. Neither a malformed registry nor a change to project membership is needed. Project is a filter, not necessarily an ACL, but the response violates the requested scope.

**Fix/test:** Use one short read transaction for source selection, MATCH and statistics, or join allowed `(kind,key)` pairs directly in the ranking statement. Check returned keys before expansion. Test ID reuse with a coordinated second connection. The registry scope reads at `retrieval.py:118–123` also need an explicit snapshot if they are to represent one point in time (`registry.py:130–131,165–174`); release it before network or side-index work.

### H2. Background chunk backfill bypasses dataset ownership

**Location:** `worker.py:244–258`; `search_index.py:405–451,455–479,675–678`; `retrieval.py:649–666`; compare `ingest.py:250–275`, `library.py:229–275`.

Normal indexing and dense search call `ensure_dataset`. Idle/CLI backfill instead enumerates registered documents, uses `fetch_chunks` with the stored remote ID, and persists the listing if counts agree. A registry row is not proof that the remote dataset still carries this library's marker. There is no ownership check on this path, including for secondary datasets. Local-only search then serves those cached chunks under local version IDs without a remote call.

**Reproduction:** After normal fake indexing, change the remote marker to another valid library ID, change one chunk body without changing the count, and construct a fresh `Library` (empty ownership cache). Rebuild reported one updated document and zero failures. Local-only search returned the changed body. Online search on the same instance raised `dataset_not_ours`. This is not an artifact of a previously cached ownership decision. The marker test at `tests/unit/test_search_index.py:478` exercises `ensure_dataset`, not backfill.

**Fix/test:** Validate the existing dataset ID and marker once per dataset before fetching any listing; do not create an absent dataset or silently adopt a foreign one. Share the ownership policy with the normal path, keep hard failures distinct from transient listing failures, and surface them to the operator. Assert zero listings and zero newly cached chunks on wrong ownership in both sync entry points. Keep user-requested local-only queries network-free.

### H3. Paper-vector search treats explicit runtime drift as an outage

**Location:** `embedding/server.py:121–140,239–247`; `library.py:119–167`; `retrieval.py:132–174,188–200`; `search_index.py:351–380,679–683`; `cli.py:230–233`.

For metadata-only holdings or a filter with no indexed PDFs, `ensure_dataset` is skipped. The paper leg calls `encode` directly. The adapter's structured HTTP 503 `embedding_drift` becomes `embedding_unavailable` through `raise_for_status`, which is degradable. A successful response is also taken as the authority for its own runtime without checking the configured pin on this path. Sync checks health, but reads it twice and stores `made_by` without comparing it to the validated runtime. It converts even hard fingerprint failures to a nested error that does not make the CLI exit nonzero.

**Reproduction:** With a synced metadata-only paper, restore the real `Library.encode` and supply the adapter's drift response via a mocked HTTP transport. Paper search returned a lexical result with a generic `HTTPStatusError` leg instead of raising. With health also reporting drift, sync returned `vectors.error=embedding_drift` and no top-level failure. The server refuses to generate bad vectors; the demonstrated defect is the client's loss of the hard failure, not proof that incompatible vectors were compared. This contradicts the design's line 43. The runtime-change test at `tests/unit/test_search_index.py:156–177` changes health but leaves the fake encoder returning `fake`; it checks only the first update count.

**Fix/test:** Preserve the structured drift code, validate the runtime even without PDF candidates, and compare each response's embedding fingerprint to the same validated embedding runtime (not the composite dataset fingerprint). Fail closed on mismatch, including in sync/CLI. Test drift versus ordinary overload, a model switch between health and encode, and convergence on a second sync.

## Medium

### M1. A withdrawn publication still votes for a paper and can mask an outage

**Location:** `retrieval.py:188–200,405–470`; `search_index.py:793–802,822–839`; `native_text.py:759–767`.

Native paper IDs are appended before the last publication check. That check removes passage objects, not the paper votes. Separately, `any(held.values())` and `pdfs_without_text` trust unit counts even for publications no longer served. This affects both result provenance and whether an outage raises.

**Evidence:** Revoking a real temporary publication at the last check during a local paper query for a body-only term returned `lexical.rank=1`, `matches=[]`, even though the leg reported `count=0, stale=1`. No withdrawn excerpt was returned, but the paper falsely appeared to match by metadata. In a separate passage query, I left withdrawn rows behind by simulating failed cleanup, removed local chunk coverage for an indexed PDF and took retrieval offline. The only native hit was rejected, yet search returned an empty success with `pdfs_without_text=0` rather than raising. The withdrawal test at `tests/unit/test_search_index.py:354` checks passage mode only; the prior unreadable-corpus regression at `f63e450:tests/unit/test_native_search.py:645` was removed.

**Fix/test:** Keep ordered candidates with their origin through validation, then derive both ranks and matches from survivors. For outage decisions, distinguish current searchable sources from mere rows, including no-hit queries and known failed pages. Test both levels and failed cleanup, with and without another healthy in-scope source.

### M2. Indexing one version hides a different paper sharing its PDF

**Location:** `search_index.py:449–450,568–618,725–770`; `retrieval.py:118–123,183,294–328`; `progress.py:101–126`.

Chunk eligibility is per filtered version, but native removal and exclusion are global by digest. If A and B share bytes and only B has an indexed document, A loses native search even when B is out of scope. Progress gives A credit for B's chunks. This persists after a full sync if A's parse never succeeds.

**Evidence:** With A under `fixture`, native search for a body word returned one result. Indexing B under `survey` on the same bytes and syncing reduced the same `fixture` search to zero, with both lexical gap counters zero. `entry_states` reported `complete`, three passages. The existing shared-byte test (`tests/unit/test_search_index.py:289`) stops before either version is indexed.

**Fix/test:** Retain one physical native source while any eligible binding still needs it, and exclude only versions with their own indexed document at expansion time. Report searchability per version, not the maximum over the digest. Do not relabel another version's parser positions as A's. Test mixed states and disjoint project filters through progress and retrieval.

### M3. Schema repair can leave a long-running process on the old matrix indefinitely

**Location:** `search_index.py:195–209,336–337,865–909`; `retrieval.py:232–259`; `tests/unit/test_search_index.py:517–534`.

The process cache uses path, fingerprint and `vectors_rev`. Schema recreation resets the revision to zero; equal numbers of embedding batches produce identical revisions even with different contents. The normal `--rebuild` path bumps the existing revision, but automatic schema repair and file replacement do not preserve it.

**Evidence:** Warm the matrix with one paper. Add a second, drop `units_fts` as in the repair test, and sync. Both builds took one vector batch. Status showed two papers and two vectors, but `nearest` still saw one and `similar_papers` returned no neighbor. No further write is needed, so the stale result survives subsequent idle syncs.

**Fix/test:** Include a fresh persistent database generation in the cache identity on every schema creation; read generation, revision and rows under one snapshot. Test repair from a separate writer while the query process remains warm. Clearing one writer's Python cache is insufficient.

### M4. One oversized input silently truncates unrelated paper vectors

**Location:** `search_index.py:340–380`; `embedding/model.py:164–176`; `tests/unit/test_search_index.py:179–192`.

`_embed` halves the character cap for **every** record on one input's 413. Sync stamps each result with the original full metadata, so a shortened neighbor is treated as current. Vector content depends on batch grouping, including whether a worker filled one paper incrementally or an operator rebuilt the corpus.

**Evidence:** Using the test's 3,000-character fake limit, a 2,534-character document and an oversized neighbor were both encoded at 2,000 characters. A unique trailing term of the short paper disappeared. The next sync updated zero vectors. With `limit=1` the same short paper retained all 2,534 characters and the term.

**Fix/test:** Split rejected batches and reduce only oversized singleton inputs, preserving order and validated fingerprint. Version the deterministic input policy in the vector stamp so affected vectors are rebuilt. Compare accepted inputs and vectors for joint and separate syncs.

### M5. Bounded reconciliation can spin on partial entries and starve later PDFs

**Location:** `search_index.py:532–565,585–607,697–701`; `worker.py:41–44,244–258,293–303`.

A partial native entry is retried on every pass. If the same page remains corrupt, `_replace` still rewrites the same partial source and returns `indexed`. That consumes a slot and counts as progress. The next pass restarts in the same registry order. A full prefix of persistent partials leaves every later entry pending and triggers an immediate next pass. The job loop still checks for due jobs; it is the remaining index work that starves.

**Evidence:** With `limit=1`, two PDFs, a same-size hash failure on the first and a clean rebuild, three consecutive passes each reported `updated=1,pending=1`; `pending()` stayed true and the second PDF stayed missing. The default threshold is 64 partials. The ordinary repair test at `tests/unit/test_search_index.py:389` restores the page before retrying. Conversely, `sync_documents:465–479` limits successes, not attempts, so a backlog of incomplete listings can all run in one supposedly bounded pass.

**Fix/test:** Track attempts separately from actual changes, rotate the starting point or queue retries behind untouched work, and back off unchanged failures. Bound attempts without sacrificing the no-starvation behavior tested at `tests/unit/test_search_index.py:251`. Verify eventual coverage, no immediate no-progress loop and recovery after the page is repaired.

### M6. The lexical cutoff is applied before paper diversity and passage caps

**Location:** `retrieval.py:176–186,204–226,499–538`; `search_index.py:802–811`.

The raw BM25 limit is 200 passage units or 500 paper-mode units at `top_k=10`. Deduplication, stale rejection and per-paper caps happen later, with no refill or truncation signal. A single long document can consume the entire pool. This differs from the previous native pool, which counted usable results against the requested level and cap.

**Evidence:** Using the fake RAGFlow listing with matching registry counts, I synced one document with 510 strong matches and a second with one weaker match. Local-only top 10 returned five passages, all from the first document, and just one paper. Restricting to the second paper returned it immediately. The index was complete; the second paper had merely fallen below the raw unit limit. The old diversity test at `f63e450:tests/unit/test_native_search.py:155` used only five strong units.

**Fix/test:** Select best units per paper before capping or progressively refill under a stable snapshot until enough distinct, valid candidates exist or the ranking is exhausted. If an explicit work bound ends selection, expose that truncation. Test both levels above the current limits.

## Low — measurement integrity

### L1. Non-arXiv papers disappear from measured rank positions

**Location:** `scripts/bench_e2e.py:40–47,101–122`.

The paper metric filters out results without an arXiv ID before applying rank and cutoff. Passage scoring correctly enumerates first. In a synthetic ranking with a DOI-only first result and the target at 11, the paper calculation scored rank 10 and nDCG@10 of 0.289 instead of a miss. This behavior pre-dates the branch but is carried into the expanded benchmark. I did not establish how often it affects R1.

**Fix/test:** Keep one position per returned paper, matching any verified expected alias at that position or using a non-relevant sentinel. Pin the rank-11 example and retain original positions in the output.

### L2. The claimed paper-disjoint held-out split has one shared target

**Location:** `tests/fixtures/scale_queries.json:1055–1063`, `tests/fixtures/heldout_queries.json:276–283`, `reports/R1.md:11–15,83`.

Set intersection over `expect_papers` yielded exactly `2609.37745`: scale `xt-11` and held-out `hix-14`. These are different queries, not duplicated text; 59 of 60 held-out targets are outside scale. The stated split is nevertheless not paper-disjoint. This does not establish that the measured gain is spurious.

**Fix/test:** Assert disjoint target sets in a fixture test, replace and rerun that item or explicitly report the overlap and the disjoint subset. Avoid claiming paper-level independence for the current 60.

## Architecture, simplification and verification

The registry remains the authority for identity and version bindings. A disposable SQLite file is a sensible boundary for lexical data and vectors; removing the old native search store rather than dual-writing it is sound. Metadata-only hits, local-only operation, rank-based fusion and the separation of search from recorded reads are useful. Backup/relocation correctly leave this derived file behind. I found no new SHA-256 use or active old native-search compatibility path in the changed runtime.

The main weakness is that **stored**, **eligible** and **actually usable** are computed independently. Consolidate version coverage across `_pdfs`, `_indexed_digests`, `_documents`, `entry_states` and progress. Delete the parallel pre-validation `ranked_papers` bookkeeping and the second health read. Keep ownership and embedding validation in the library client rather than rebuilding those rules per caller. Status/doctor currently count rows, not stamp or runtime validity (`search_index.py:704–722`, `service.py:686–699`); label physical counts as such or derive readiness from the same validated coverage.

**Checks:** Reviewed the branch diff, design, measurements, callers including acquisition and export, and relevant current and deleted tests. CodeGraph's index was behind HEAD; I used it for caller leads and checked the current source directly without rebuilding it. Ruff passed on added/modified Python files. Two targeted `uv run pytest` runs passed **90 + 194 = 284** tests across retrieval, local index, native text/migration, snapshots, outline, MCP, ingestion, maintenance, library identity, drift, acquisition and related callers. Additional in-memory probes used temporary explicit library homes, test PDFs, fake remote services and controlled SQLite interleavings; they exposed the gaps above without editing tests. No live stack, default/production configuration or evaluation-copy runs; I did not remeasure R1. Prioritize the filter race, ownership and drift tests before deployment, then cover mixed bindings, withdrawal, warm repair and bounded retries.
