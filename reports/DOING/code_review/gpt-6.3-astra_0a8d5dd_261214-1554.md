# Final implementation review — native search, paired saves and refresh planning

**Verdict: request changes before rollout.** The seven original reproductions are addressed, but the new citation projection loses evidence across the two confirmed documents. I also reproduced a registry write timeout caused by optional search progress, a broken repair path, and successful empty search responses with no usable local content. **Four medium findings; no remaining high finding demonstrated.** No approval bypass, half-written pair, or new stale-publication hit was found.

Reviewed `critical-path` at `0a8d5dd35e96bb0f8963ef029afca420073559c6`: the fix commit against `1ffebd2`, then `9a9db09..0a8d5dd` against `docs/design/doing/research-skills-native-search-and-scripted-steps.md`. Locations below are at HEAD, relative to the repository; Python module names without a directory are under `src/agent_native_research_library/`.

## Round 1 verification

I ran the ten focused HEAD tests against **both** source trees, using an isolated archive of `1ffebd2` on `PYTHONPATH` and checking the imported module path. HEAD: **10 passed**. Parent: **9 failed, 1 passed**. Two failures were missing test hooks rather than behavioral assertions, and the one pass matters: the author's blanket statement that every regression test fails on the parent is incorrect.

| ID | Disposition | Trace and evidence |
|---|---|---|
| H1 · high | **Partially fixed** | `refresh.py:394–497` now reads `detail_json`, distinguishes fallback IDs from written labels and explicit ID pins, finds registered aliases and orders labels numerically. The original v9 (unarchived) + bare v1 / archive v3 case now yields `version_not_archived`, highest v9, `newer_archived=false`; a later DOI→arXiv alias changes the projection and fingerprint. `tests/unit/test_refresh_plan.py:300–359` fails on the parent at lines 313/328 (missing `pins`) and 357 (no alias result). Those tests put the citations in only one document. Different resolutions of the same selector in the pair still overwrite each other; see R2-1. |
| M1 · medium | **Fixed** | `skills/deep-research/SKILL.md:17,46,49` now carries the receipt project into the pair, both confirmations and refresh; it updates both heads, repins to the confirmed survey and keeps the approvals separate. I replayed the CLI with `--checkpoint` on the draft and task `R1`: old head 0 → `stale_head`; corrected heads but old project-less commands → 2/2 then `invalid_argument: the confirmed survey names no project: pass --project`; new commands → 2/2 and one pending replay. `tests/unit/test_save_pair.py:300–339` **also passes on the parent**: it hardcodes the corrected arguments, uses `R1/survey`, omits the draft checkpoint and never reads the skill. This is CLI integration coverage, not a guard against reverting the skill. |
| M2 · medium | **Fixed** | `native_search.py:313–378` snapshots or clears the side first and rechecks publication and registry membership under the side writer lock. `tests/unit/test_native_search.py:454–492` fails on the parent because `_registry_digests` and `_drop_orphan` did not exist. I moved the barrier to entry of the old `_reconcile` and just after the new registry scan. After an empty scan I completed a real import + extraction: parent ordinary repair removed one orphan and left **0** hits; parent rebuild also left **0**; HEAD preserved **1** marker hit in each mode. The separate orphan test also removes a real orphan and retains a re-registered digest. |
| M3 · medium | **Fixed** | `native_search.py:500–595` checks the accumulated passage count per digest after refill, discards all hits for a failed digest and never re-admits it. `tests/unit/test_native_search.py:417–451` forces A1/B1/A2, withdraws both at B's check and republishes A at the same generation. Parent fails the publication assertion at 450; HEAD passes it and the second-A-check assertion. This establishes the stated per-digest guarantee, not an atomic filesystem snapshot. |
| M4 · medium | **Partially fixed** | `retrieval.py:152–165`, `native_search.py:401–423,459–474` now trust validated hits, page through all eligible entries on a working zero-hit leg, and reject a reported unavailable leg. `tests/unit/test_native_search.py:495–522` passes with 250 earlier stale entries and both hit and miss queries; the parent raises `both retrieval legs failed: offline; offline` at 511. Separately dropping `passages_fts` with a word query gave an empty success on the parent and `ragflow_unavailable` at HEAD. But with no lexical terms the unusable leg can still report `ok` (R2-3); known unusable content can also count (R2-4). |
| M5 · medium | **Fixed** | `native_search.py:70–79,142–158,381–423` translates SQLite errors during schema inspection and the reader body, not just connect. `tests/unit/test_native_search.py:524–542` fails on the parent at 534 with `sqlite3.DatabaseError: file is not a database`; HEAD progress and local-only search return unavailable and hybrid preserves the remote error. This fixes read isolation, not writer recovery (R2-3). |
| L1 · low | **Fixed** | `dossiers.py:412–428,547–577` rechecks the same pair under the write lock and returns both stored summaries, modes and checkpoint indicators as `audit_at_save`, distinct from fresh `audit`. `tests/unit/test_save_pair.py:50–71` disables auditing on replay, verifies row identity/count and compares both summaries. Parent fails at 68 with `KeyError: 'audit_at_save'`; HEAD passes. |

## Remaining findings

### R2-1 · Medium — the new projection silently discards one document's citation resolution

**Location:** `refresh.py:400–435,464–483` (`_cited_versions`), consumed at `refresh.py:111–118`. Compare `dossiers.py:89–131,706–711` and `audit.py:287–343`. Introduced by `0a8d5dd`.

The query selects two dossiers but omits `dossier_id`. The `pins` and `unpinned` dictionaries are keyed only by `ref` within a paper. That is unique **within a dossier**, not across the pair. `ORDER BY ref` cannot distinguish the two observations. They need not agree: confirmation is deliberately two independent saves, and the inventory pins survey bytes, not the registry snapshot that audited them.

**Reproduction:** archive v1; checkpoint-confirm a survey citing both `arxiv:2402.12345` and `arxiv:2402.12345v3`; archive v3; checkpoint-confirm its correctly pinned inventory containing the same references. Both saves succeeded. The four stored rows were:

| Selector | Survey | Inventory |
|---|---|---|
| Bare | fallback v1 ID | fallback v3 ID |
| Written v3 | null ID, `version_not_archived` | v3 ID, no error |

The HEAD plan returned **only** the v3 fallback and the resolved v3 pin, with no trace of the survey's v1 selection or unresolved pin. The parent misclassified selections but at least listed both version IDs. The new highest-label comparison itself is correct. Reordering the documents would merely choose a different loser.

**Impact:** a refresh can present the survey's evidence gap as resolved at save time or hide which version a comparison used. The projection fed to `plan_id` omits the distinction. This does not require legacy data, direct database edits, or a concurrent transaction.

**Fix:** select the owning dossier ID and retain both observations with survey/inventory provenance. If compactness matters, coalesce only identical resolution tuples and retain their owners. Sort by selector and owner, compute the maximum from actual pins, and hash the full projection. Add the two-confirmation test above, including stable repeat output and both saved IDs/errors.

### R2-2 · Medium — progress waits on the optional index while holding the registry snapshot

**Location:** `progress.py:21,48–80,124–147`, `native_search.py:39,64–67,142–158,381–395`, `registry.py:40,104–122,159–177`. Present since the subsystem change, not remedied by catching read errors.

`get_progress` opens an explicit registry read transaction, then calls `entry_state` for each PDF before rollback. Every call opens another side connection with its own **5 s** busy timeout. DELETE journal mode is supported and selected automatically on some network filesystems. A large side write can acquire an exclusive lock during a cache spill, not only at commit. While progress waits, its registry read lock can prevent unrelated registry commits. Translating the eventual timeout to `unavailable` does not release the registry snapshot between items.

**Reproduction:** used real imported/extracted submissions and separate SQLite connections, both databases in DELETE mode. Held a side `BEGIN IMMEDIATE` transaction open after 6,000 FTS inserts (cache spill enabled; no `BEGIN EXCLUSIVE`), started one seven-item progress read, then attempted a separate registry update and commit with the normal 30 s timeout. Commit failed with **`database is locked`**. Progress returned seven `unavailable` search states after **35.06 s**. A two-item control took **10.02 s**. The side lock was deliberately prolonged to establish the blocking path; these are not normal workload latency estimates. A page admits 50 items.

**Impact:** a slow rebuild or stalled side writer can block authoritative job/import writes and make resume checks take minutes. This is lock amplification, not evidence of an unavoidable deadlock or a WAL failure.

**Fix:** materialize registry facts and digests under the snapshot, then release it before filesystem and side lookups (already documented as outside snapshot consistency). Batch unique digests on one connection with one bounded wait; on contention mark the batch unavailable. Test with separate DELETE-mode connections and an event barrier: a registry writer must commit while the side is blocked, and wait must not scale with item count.

### R2-3 · Medium — valid metadata hides missing postings from progress and repair; rebuild cannot restore them

**Location:** `native_search.py:70–79,113–135,239–246,324–343,381–398,459–469`; `cli.py:1015–1034`. The new `_schema_ok` narrows exception handling but still validates only two `meta` values. The repair defect also exists on the parent.

**Reproduction:** after indexing a one-page PDF, dropped only `passages_fts`, exactly the damage modeled by `tests/unit/test_native_search.py:518–522`. A normal word query now correctly reports unavailable, but:

- `entry_state` returned `complete`, one passage; `covers` returned true. With both remote legs offline, query `!!!` passed nonblank validation and returned a successful empty envelope with native `ok`: the no-terms branch never touches postings.
- Actual CLI `native search-repair --json` exited **0** with `{"digests":1,"current":1}`. `native backfill` also reported the side current. The publication fast path checks only `entries`.
- `native search-repair --rebuild --json` exited **1** with `OperationalError: no such table: passages_fts`: it issues `DELETE` against the already missing table. No normal repair command brought search back.
- As a separate boundary check, replacing the file with non-SQLite bytes made all three commands exit 1 with `DatabaseError: file is not a database`. Unlike a missing table, this need not be automatically repairable in place.

**Impact:** the supported recovery operation falsely reports success or fails on a structurally incomplete but otherwise writable index. Progress tells the host the PDF is searchable. An optional backfill failure can also obscure the extraction queue counts generated before reconcile.

**Fix:** distinguish a complete, accessible schema from missing required objects and from I/O, lock or missing-module errors. Readers must not mutate anything. For a writable incomplete schema, use the existing serialized writer reset/recreate path, then repopulate; explicitly rebuilding must not assume every table exists. Do not drop data on generic operational errors or unlink a live database. Report irrecoverable damage separately with safe offline recovery instructions and preserve backfill counts. Extend the dropped-table test through progress, repair/rebuild, and a successful marker search; retain the no-FTS and damaged-file tests.

### R2-4 · Medium — a placeholder or the only known-bad page can still mask total retrieval failure

**Location:** `text_index.py:87–100,110–129`, `retrieval.py:125–128,152–165`, `native_search.py:401–423,546–558`, `native_text.py:212–253,751–755`. Remaining scoped-fallback issue across the full range.

The outage predicate treats the existence of a storage row as proof of searchable content even when the system has evidence to the contrary. Two independent probes with both RAGFlow legs offline:

1. Imported a whitespace-only Markdown snapshot through the normal survey worker (`tests/unit/test_text_snapshots.py:14–39`) and a remotely indexed PDF with no native extraction. The snapshot was accepted and its only `text_passages.body` was `''`, the explicit indexing sentinel. Query `moonwort` returned **success, `results=[]`**, text count 0, native `no_search_index`, PDF error. `in_scope` counts the sentinel. Removing that snapshot from scope restores the primary error, as in `tests/unit/test_native_search.py:317–325`.
2. With no snapshots and one indexed/extracted one-page PDF, changed its only page bytes without changing size, as in `tests/unit/test_native_search.py:252–263`. Searching its marker returned **success, `results=[]`, `corrupt_pages=1`**. The query actually rejected the only passage. `covers` then counted that same publication because the manifest and file size still pass. This differs from an ordinary miss on intact content or one bad page alongside a valid hit.

**Impact:** callers can mistake total failure for a legitimate empty local search. The envelope does disclose the PDF error; it does not enforce the promised error boundary for an empty corpus. No corrupt text was returned.

**Fix:** exclude the empty sentinel from snapshot coverage without deleting its indexing-state role. For native zero-hit outage checks, retain failed `(digest, publication, page)` identities and require at least one candidate passage outside known failed pages, or verify a surviving candidate on that exceptional path. Do not count `corrupt_pages` numerically against passage totals: multiple passages can share a page. Preserve cheap normal search, validated-hit fast paths and legitimate in-scope zero-hit degradation. Add controls with a second healthy page and a nonempty but nonmatching snapshot.

## System assessment and validation

- **Ownership and consistency:** the registry owns eligibility, receipts, revisions and pins; checked manifests own publication identity; FTS supplies disposable leads, never quote evidence. Publication-conditioned cleanup, filtering before expansion, bounded refill and one rank per corpus are good separations. The pair write verifies both heads and audit facts, including reused surveys, and commits links, citations and pins together. Replay validates the structured pin again under the writer lock. Confirmation remains two explicit operations. Refresh uses one registry snapshot; exact request identity, continuous year coverage and independent attempt numbering are sound. The main boundary violations are discarding dossier ownership in the projection and extending registry lock lifetime across optional work.
- **Simplify:** share one snapshot scope predicate between `text_index.matches` and `in_scope` rather than maintaining two copies alongside `retrieval._paper_filter`. Keep one schema readiness check and one serialized creation/reset routine, rather than adding a second repair implementation. Batch progress instead of opening the side file per item. Keep historical replay summaries explicitly distinct from fresh audit results; do not combine the two approvals. No case for another compatibility layer or a new authoritative index was found.
- **Tests and limits:** `uv run pytest -q -m 'not live and not gpu'` → **915 passed, 3 skipped, 9 deselected** in 103.34 s. Ruff on changed Python files and `git diff --check 9a9db09..HEAD` passed. Used CodeGraph caller tracing, diff inspection, direct registry checks, isolated CLI/worker probes and the differential tests above. The new checkpoint-reuse, second-link rollback and CJK tests are useful. Add a skill-linked command check, not another hand-written approximation. Prioritize the cross-document, DELETE contention, recovery and empty-corpus regressions above. No live/GPU gate, large-corpus throughput or network-filesystem benchmark was run; synthetic contention establishes a failure path, not its frequency.

**Final disposition:** retain the architecture and the round-1 fixes. Address the four medium cases before relying on unattended refresh, concurrent recovery or outage fallback. No source files were modified in this review.
