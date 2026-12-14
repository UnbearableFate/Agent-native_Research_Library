# Native search and scripted steps — final pre-implementation review, round 2

**Verdict: request changes.** Two blocking correctness issues remain: a checkpoint can forget a withdrawn publication, and refresh can skip years or silently discharge a failed search. The basic architecture is sound. Keep the disposable side index, draft-only atomic command and read-only plan; none of the fixes needs a scheduler, a task database or a change to owner consent.

Reviewed `critical-path` at `546200a5dcd14f84b8e05ae35e5697a33e3e1ef7`, root `/home/yu/workspace/Agent-native_Research_Library-critical-path`. Paths below are relative to that root; bare Python filenames are in `src/agent_native_research_library/`. Plan = `docs/design/doing/research-skills-native-search-and-scripted-steps.md`; CP = `docs/design/doing/research-skills-critical-path.md`. Compared with `reports/DOING/code_review/gpt-6.3-astra_ca6eb4c_261214-1438.md`. Only the plan and that report changed since `ca6eb4c`. “Resolved” means the **design** addresses the finding, not that an unimplemented API passed a test.

## Round 1 disposition audit

| Round 1 | Assessment against HEAD |
|---|---|
| H1 remote wait | **Resolved for the latency path.** §§1.4–1.6 explicitly bypass `ensure_dataset` and both retrieval calls on all three surfaces, including when an unrelated primary PDF is indexed. The gate checks a unique marker, new version, physical page and source; it keeps quote and drain checks. Hybrid has no such SLO (`retrieval.py:93–135,159–199`; `library.py:83–96,187–207`). Hybrid error classification is a separate defect below. |
| M1 digest exclusion and fusion | **Partly resolved.** Scoped version tuples, all eligible digests, shared passage ranks, PDF-internal RRF followed by one rank per active corpus, explicit provenance, no page dedupe and revised export warnings fix the original exclusion and score bias. The native stopping rule still loses papers before grouping (M2). Primary only is appropriate; `local_only` must not substitute primary results for a secondary dataset. |
| H2 FTS lifecycle | **Resolved.** §1.2 uses deletable token-storing FTS5, `_` tokenization, independently versioned tables, atomic replacement, journal policy and no unlink of a live DB. Use the initialization retry pattern in `registry.py:104–145` on the writer path; a reader must not reset tables on mismatch. |
| H3 publication fence | **Partly resolved.** `_check` covers every field except `check` (`native_text.py:116–120,211–236,523–538`); inserting the nonce **before** hashing works and remains readable by HEAD. A checked legacy manifest binds the page hashes and breaks. `BEGIN IMMEDIATE` before choosing the winner, final revalidation, and conditional deletion of the actual renamed publications fix the delayed A/B races if the delete predicate guards postings and metadata together. Remaining issues: H1, M1 and M2 below. |
| H4 per-row dedupe | **Partly resolved.** §2.3's latest-pair test, expected or expected+1 revisions, exact full pin, stored strength, transactional recheck and no new rows on replay address lost acknowledgement and A→B→A. For new work both exact heads, both resolution checks (including non-checkpoint), shared deadline, fresh checks even on reuse and transaction-local links are correct. The shared cache still loses freshness facts (H1). Use `pair_state` plus survey ID, not `_duplicate`'s two pin fields or `_replay`'s own transaction (`dossiers.py:416–520`; `research_reviews.py:272–298`; `tests/unit/test_release_b.py:198–275`). |
| H5 approval and text binding | **Resolved.** §§2.1–2.5 replace the contains-test with one revision-free, exact label/digest declaration; structured revision remains authoritative. D2 is deferred, drafts cannot confer consent, separate approvals and explicit repin remain. Canonical UTF-8/universal-newline text matches the CLI for valid files (`cli.py:720–775`; `audit.py:862–902`). Reject invalid UTF-8 on save; do not use audit's lossy decode to store text. A post-review survey edit requires refreshing the header and refreezing both inputs. Legacy no-header single saves remain distinct from new-format pairs. |
| H6 grouping and holes | **Partly resolved.** Exact query, source, task suffix, first-segment scope, cutoff guard, origins, zero counts and distinct retry/replay reasons are improvements. Interval containment and the maximum end are not proofs of coverage (H2). Preserve `not_run` from the host payload, not the normalized `unavailable` string (`search_receipts.py:72–119`; `ledger.py:85–147`). |
| H7 receipts and resume | **Partly resolved.** Nested valid fields, ≤100 per flush, full-request item IDs including cutoff day, durable attempts, field-based status, one explicit snapshot and no pagination solve most of the original defects. The resume fingerprint misses changing inputs (M4), and generated attempt IDs can still be invalid or occupied (M5). |
| Q4 granularity | **Resolved.** Keep inclusive boundary-year replay and exact screening day. The problem is how the boundary is computed, not year precision. |

## Findings

### H1 — High — A second version can erase the first publication from the checkpoint fence

**Location:** §§1.1, 2.3 (plan 32–41, 190–194); `quotes.py:404–413,448–470,649–694`; `audit.py:802–808,879–901`; `dossiers.py:314–344`; `migrations/0001_init.sql:46–61`; `tests/unit/test_critical_path_review_r2.py:288–315`.

**Problem and evidence.** `IndexCache._native` caches by **version ID**, but `self.native_observed[version["digest"]] = …` overwrites by **digest**. `audit_text` returns this very dict, not a snapshot. Changing its value from time to manifest check does not change its cardinality. I bound the same fixture PDF to arXiv v1 and v3. During v1's index listing, after its native-only positive, I revoked A and extracted B with a distinct time and check. v3 read B. HEAD confirmed both quotes as verified; the only observation left was B. Two `audit_text` calls sharing an `IndexCache` also returned the identical observation object. Thus even perfect nonce uniqueness and calling `_fresh` twice can validate only B, although A was withdrawn. The existing withdrawal test uses one version.

**Impact.** A confirming single save or a new checkpointed draft pair can clear a quote using a withdrawn publication, contrary to CP:15,102. This does not depend on a clock collision.

**Change/test.** Accumulate every distinct `(digest, generation, checked publication)` used in the run and verify all of them under the registry write lock, or pin the first native entry per digest for the run and reject a change. Never overwrite an earlier observation. Require `served` to validate the manifest body against its `check`, not merely compare the stored field. Test two aliases in one document and split across the pair, with replacement during the first listing, including a reused survey; expect `stale_checkpoint` and no new rows or links.

### H2 — High — A later bounded answer can jump a gap; a wider answer can cancel an exact retry

**Location:** §§3.2–3.4 (plan 257–278, 289–295); `search_receipts.py:19–69,72–119`; `ledger.py:39–51,85–147`; `skills/deep-research/SKILL.md:14–22,30`; `skills/ordinary-research-survey/evidence.md:23–25`.

**Problem and evidence.** These histories were accepted by `record_many` and retained separately by `query_ledger`. Use the same exact query and source within each lineage, base runs R1/R2, C2 in 2026:

- `R1/RQ1`: `ok` through 2020 at cutoff 2020-12-31. `R2/RQ1`: `ok` for **2024 only** at cutoff 2025-05-31. The group tracks a frontier because of R1. The maximum effective end across *all* answers is 2024. Replay 2024–2026 drops **2021–2023** without an attempt, failure or warning. Even a later frontier answer can be disconnected.
- `R1/RQ2`: failed 2016–2017. `R2/RQ2`: `ok` 2010–2025, count 100. Interval containment suppresses the retry. A result-limited provider can return only recent papers. `ok` reports an observed count, not exhaustive enumeration or equivalence to the narrower request. Conversely, a failed open-ended 2020 search copied with `window_to=null` and C2=2026 silently widens six years.

**Impact.** A complete-looking refresh omits unexplored periods and unresolved negative searches. Preserving the origin objects does not create the missing work.

**Change/test.** Track a continuous frontier from a qualifying answer; do not advance over disconnected intervals. Replay from the first unbridged boundary inclusively or emit explicit gap items. Treat bounded answers independently. Discharge a retry only with an equivalent effective request (including relevant cutoff coverage), unless exhaustiveness is separately established. Freeze an open retry's effective end to its original cutoff year when moving the screening day to C2. Coalesce only identical resulting requests. Test both histories, reversed flush order, an open failure and a same-year earlier answer followed by a later failure.

### M1 — Medium — A partial side entry can become a permanent successful no-op

**Location:** §§1.3–1.5 (plan 66–77, 114–119, 129); `native_text.py:152–183,211–263,381–397,637–696`; `progress.py:124–151`; `tests/unit/test_critical_path_review.py:536–561`.

**Problem and evidence.** A page read failure is committed as `skipped_pages`, but equal publication makes `index_digest` a no-op. A transient read error is enough: `page_text` turns `OSError` into `NativeCorrupt`. I also reproduced the equivalent state by changing a page without changing size, observing that the first candidate failed its hash, then restoring the exact bytes. `load` succeeded with the **same check**, and `extract` returned `reused=True`. The side row is neither missing, mismatched nor orphaned. Re-reading the repaired cache alone does not bypass step 1. A full reset would work, but ordinary reconciliation has no specified transition out of this state.

**Impact.** Restored text can stay absent from results indefinitely while `searchable=true` and `not_indexed=0`. An image-only scan also has a matching entry with zero searchable passages; such an entry should not establish non-empty fallback coverage.

**Change/test.** Only fast-return for a complete matching entry. Reconcile `skipped_pages > 0` even when the publication matches; distinguish legitimate gaps from verification failures. Expose partial/empty/unavailable separately from entry presence and whole-document `load` readiness. Test a one-time read failure followed by ordinary repair, no re-extraction, and a scan as the sole local candidate.

### M2 — Medium — The native leg stops before it knows how many results survive

**Location:** §1.4 steps 2–5 (plan 92–107); `retrieval.py:93–96,137–156,255–326`; `export/model.py:513–540`; `tests/unit/test_retrieval.py:113–128,213–228`.

**Problem and evidence.** `top_k` counts passages before expansion, caps, grouping and the final publication check. For `local_only`, `level=paper`, `top_k=2`, take native ranks A1, A2, B1. The rule stops at A2. Feeding these prefixes to HEAD's `_envelope` returned **one paper with two candidates, two papers with three**. B1 is already in the first 30-row batch. Likewise, if A is revoked between materialization and the second winner check, that final drop can leave zero results even with B1 in hand and no batch-bound truncation. Ranking each corpus once does not repair this loss.

**Impact.** Search and paper-level export omit an eligible paper despite remaining budget. The second check is also only a per-digest observation: checking A, then revoking A while checking B, disproves the literal guarantee that every hit was served at query end. A metadata/size check is not a fresh hash of a previously cached page (`native_text.py:152–171,211–251`).

**Change/test.** Retain a bounded ranked pool through expansion and selection. Count distinct papers for paper output and cap-admissible hits for passage output; refill after final drops within the bound, otherwise flag truncation. Re-rank surviving passages before cross-corpus scoring. Do final checks after remote waits, specify per-digest validation time and page verification at materialization, not an atomic filesystem snapshot. Test A1/A2/B1, cap saturation, and withdrawal between passes.

### M3 — Medium — The outage allowlist also catches failed ownership verification

**Location:** §1.4 degradation (plan 114–119); `library.py:187–231`; `retrieval.py:104–135`; `text_index.py:110–148`; `tests/unit/test_m3_library.py:62–89`; `tests/unit/test_text_snapshots.py:127–156`.

**Problem and evidence.** A foreign marker on initial lookup raises `DatasetNotOurs`, but **after** trying to mark a previously unmarked dataset, a readback naming a different owner raises `ragflow_unavailable`. I made the fake return a foreign marker after the update. With a real snapshot present, HEAD returned `legs.pdf.status=error` instead of raising. The proposed allowlist explicitly includes that same code. Separately, today's `SELECT 1 FROM text_passages LIMIT 1` is global: restricting the probe to the PDF's paper ID, excluding the only snapshot, still degraded. “In scope” and “today's rule” are different predicates.

**Impact.** Ownership ambiguity can be presented as a routine degraded search, and an unrelated snapshot can suppress a hard error when there is no local corpus for the request. This is not a claim that foreign hits were returned.

**Change/test.** Give failed ownership readback a non-degradable error, distinguishing transport failure from an observed wrong/missing marker. Require a scoped snapshot existence check using the same filters as matching, or a current usable native entry, not a stale side row. Keep a genuine in-scope zero-match corpus distinct from no corpus. Test both marker paths and filtered-out versus in-scope local data; retain explicit drift/fingerprint refusal.

### M4 — Medium — `plan_id` can stay equal when cited-version work changes

**Location:** §§3.2, 3.5–3.6 (plan 254–261, 306–325); `dossiers.py:89–130,755–779`; `registry.py:490–496,535–600`; `audit.py:299–345`; `tests/unit/test_critical_path_review_r2.py:247–284`.

**Problem and evidence.** The fingerprint includes pair IDs, C2, new run and scoped search-row IDs, not the current cited-version inputs. In a throwaway library I confirmed a pair citing v1, then archived v3 without a search receipt. The pair and search IDs stayed identical while the arXiv projection changed from `[v1]` to `[v1,v3]`. The same happens when a conflicting copy appears. A single explicit read transaction fixes within-call consistency, not comparison across calls. Project and explicit base-run selection are also absent when they select no receipts.

**Impact.** The host following the specified equality check can resume a stale version checklist or accept a different empty scope as the same plan.

**Change/test.** Fingerprint the resolved project, sorted base-run segments and deterministic cited-version projection (including ambiguity and unresolved state), or give that projection a separate mandatory resume comparison. Keep new-run status and next attempt numbers out of the immutable fingerprint. Test a new archive and a same-label conflict without receipt changes, plus status-only updates that must not invalidate the plan.

### M5 — Medium — A valid task can have no recordable next attempt

**Location:** §§3.2–3.4 (plan 257–260, 278, 294–304); `labels.py:7–18`; `search_receipts.py:39–55,72–90,125–183`; `migrations/0014_research_receipts.sql:2–4`; `mcp_server.py:107–121`; `tests/unit/test_release_b.py:56–89`.

**Problem and evidence.** The plan checks generated task length, but the receipt ID has a different budget. A 106-character run plus `/x` is a valid 108-character task; `<run>/<20 hex>/1` is **129** characters. `record_many` rejected it with `invalid_argument: receipt_id must be a short label (letters, digits, . _ : - /)`. Even 105 characters breaks at attempt 10. Also, task labels permit `/`, so a multi-segment `--run` cannot equal the first segment used for status. Finally, uniqueness is project-wide: I occupied a syntactically valid `/1` with another request and the intended payload got `conflict`. Listing that conflict does not make `/1` reusable if numbering considers only matching attempts.

**Impact.** A host can execute work that cannot be flushed, or regenerate a conflicting ID indefinitely. Field equality correctly avoids false `answered` but is not an allocation rule.

**Change/test.** Require canonical single segments for run inputs, validate both final labels for every generated attempt, and return a blocking error before execution if either cannot fit. Allocate past **all** occupied numeric suffixes for the prefix under the project, independently of field-matched status, or block on conflict. Reconcile durable unacknowledged shards before allocating. Test 105/106 characters, 9→10, a slash, a wrong-task occupied prefix and an identical lost-ack resend through MCP.

## Remaining contract checks and release gates

- **Why, prompts and evidence — resolved.** The plan now separates queued intake, warm measurements, pinned reads and lexical leads. The reopen example supplies both IDs, physical page and normalized offset; `USABLE_GAPS` and region borders match `native_text.py:185–208` and `retrieval.py:463–561,628–812`. Keep read-only spies and gap-only/no-observation assertions. No ordinary-survey ledger or transfer of novelty coverage is required.
- **Resources — partly resolved.** Hard cuts with overlap advance on CJK, and the four batches and eight expansions bound row counts. They do not bound all filesystem work: exact `not_indexed` across **nonmatching** digests requires inspecting their winners too, and `candidates` stats every file in every build. A 5 s SQLite busy timeout bounds lock waiting, not indexing after acquiring the lock. Include zero-hit, stale-prefix, large-page, contended-writer and backfill cases in the gate; report whole-call work and peak memory, not only MATCH latency (`native_text.py:211–251`; `config.py:93–104`).
- **Cited versions — resolved for one call, partly resolved on resume (M4).** Read both sets of stored selector details, keep written pins separate from selected IDs, order archived arXiv revisions numerically and flag conflicts. Do not use `get_dossier` or newest-by-ingest across aliases. `_latest_confirmed_pair` returns IDs, not project/task metadata; fetch those rows in the same snapshot. Existing valid pairs can lack both task IDs (`tests/unit/test_deep_research.py:77–113`); surface missing lineage and request `--from-run` rather than treating empty input as evidence of coverage.
- **Ownership and rollout — resolved at design level.** Keep CLI-only dossier publication, explicit separate confirmations, shared link and pin readers, worker cutover and coordinated skills. Backups omit derived data; downgrade ignores the extra checked field and side DB, not committed rows. No need for a second matcher, published-pair selector, replay transaction or refresh cursor. The later implementation review is distinct from this final design round.

## Verification

CodeGraph status, symbol and caller/callee traces, then source, migrations, tests and skill contracts at HEAD. In a temporary `git archive` with the project's Python environment, **155 offline tests passed** in 31.61 s across `tests/unit/test_{retrieval,text_snapshots,native_extraction,native_evidence,critical_path_review,critical_path_review_r2,release_b,deep_research,m3_dossiers,m3_ledger}.py`; **5 additional marker/foreign-dataset tests passed** in `tests/unit/test_m3_library.py`. Ruff passed on the nine reviewed Python modules. Five throwaway probes checked shared-digest observations, ownership/filters/grouping, receipt histories and validation, cited-version changes, and same-publication page recovery. These demonstrate HEAD behavior and valid counterexamples to the proposed rules, not execution of future APIs. No live tests, production library access, pilot or latency rerun.
