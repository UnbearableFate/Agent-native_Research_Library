# Implementation review: native search, paired saves and refresh planning

**Verdict: request changes before rollout.** The clearest correctness failure is in refresh: the planner can report a newer version where none exists and omit a cited paper that the host should check. The documented workflow also cannot refresh the pair it just published without an extra argument. On the search side, I reproduced lost or incorrectly attributed hits under specific interleavings and incorrect fallback decisions during an outage. I found no approval bypass or half-committed pair.

## Scope and validation

- `critical-path`, `9a9db09..1ffebd24132e73786b4c9595a103332b5187a7e8`. Inspected `git log 9a9db09..HEAD` and `git diff 9a9db09..HEAD`: seven commits, 25 files, +4,418/−221. The pool/split commit in this history is `13724b3`, not the status section's `34dce62`.
- Reviewed the design, its implementation status, both design reviews (`ca6eb4c` and `546200a`), code, tests, skill instructions, gate scripts and recorded results. Used CodeGraph and source inspection to follow the calls through intake, workers, registry, citation resolution, CLI and MCP. Treated the stated tie order, bounded early stop, status matching by request, and separate confirmation steps as intentional.
- `uv run pytest -q -m 'not live and not gpu'`: **904 passed, 3 skipped, 9 deselected** in 98.02 s. Ruff on the changed Python files and `git diff --check 9a9db09..HEAD` passed. Additional probes used disposable library homes, the repository's fake RAGFlow, real SQLite and PDF fixtures. Interleavings below were forced at specified call boundaries rather than inferred from timing. No source changes, production writes, live/GPU tests or gate reruns.

Locations below are repository-relative; Python module paths without a directory are under `src/agent_native_research_library/`.

## Findings

### H1 — High: refresh misidentifies pins and omits arXiv aliases

**Location:** `refresh.py:389–452` (`_cited_versions`), consumed at `refresh.py:111–116`. Compare `audit.py:299–343,585–605`, `dossiers.py:89–131` and design §§3.5 and Implementation status, especially line 183.

The query fetches `detail_json` but never reads it. A non-null citation `version_id` is treated as a pin even when audit selected a legacy fallback. Conversely, a written arXiv label with no archived copy has a pin but no version ID. This is a permitted, unresolved checkpoint outcome, not a strict refusal. The identity filter also requires either archived arXiv bytes or a literal arXiv ref; neither is required for an arXiv identifier to exist in the registry.

**Reproduced through confirmed saves and `refresh.plan`:**

1. Archive v1. Cite both `arxiv:2402.12345v9` and the unversioned identifier, then confirm and archive v3. The stored selectors were respectively `pinned=true, pin.label=v9, pin_error=version_not_archived, version_id=null` and `pinned=false, selection_reason=latest_archived` with v1's ID. The plan listed **only v1 as pinned**, no unresolved/legacy flag, and `newer_archived=true` for v3. The highest written pin is v9, not v1.
2. Confirm a DOI citation, then associate an arXiv identifier with that same paper via `registry.upsert_paper`, without archiving arXiv bytes. Both identifiers resolved to the same paper. `cited_versions` stayed `[]` and `plan_id` did not change.

**Impact:** the host can skip a required source check or mistake a fallback for the author's selected evidence. Resume cannot detect work that is missing from the fingerprinted projection. The v1/v9/v10 test at `tests/unit/test_refresh_plan.py:300–319` exercises only a resolved, archived pin.

**Fix:** derive identity from `identifiers` as well as the stored citation and version evidence. Project each selector's written pin, resolution/error and legacy selection separately. Include explicit arXiv labels without IDs and resolve explicit ID pins by source; never promote fallback IDs. Compare numeric archived labels to the highest actual arXiv pin. Include these deterministic facts in the existing fingerprint and test both cases above, including legacy rows lacking detail.

### M1 — Medium: the skill's save → confirm → refresh sequence loses its project

**Location:** `skills/deep-research/SKILL.md:17,21,46,49`; `cli.py:749,844,1074–1097`; `dossiers.py:289,396,675–698`; `refresh.py:99–104`.

The skill records receipts under the domain label, but omits `--project` from both save forms and from refresh. `project=lab` in the audits controls read attribution, not the `project` persisted by `_insert`. Confirmation writes a separate row and does not inherit draft metadata. The refresh guard is correct; silently guessing a receipt project would be unsafe.

**Reproduced with `CliRunner`:** the documented pair command produced revisions 1/1. Reusing the original `$survey_head=0` for confirmation yielded `stale_head`. Using the returned heads and confirming separately produced 2/2 with both projects null. The skill's refresh command then failed with `invalid_argument: the confirmed survey names no project: pass --project`. Adding `--project "$label"` produced the expected one pending replay. The helper in `tests/unit/test_refresh_plan.py:27–54` always supplies the project, masking the integration failure.

**Impact and fix:** a normal build blocks at the next refresh, even with recorded receipts. Pass the actual receipt project (here `"$label"`) to the pair save, both confirmations and refresh, including refresh of older null-project pairs. Explicitly update both head variables from `save-pair` before confirmation, then repin to the confirmed survey. Test the literal CLI sequence with a recorded receipt; keep the two independent approvals.

### M2 — Medium: repair can delete a newly indexed, still-registered PDF

**Location:** `native_search.py:307–346` (`reconcile`, `_reconcile`); `cli.py:1014–1034`; contrast the conditional cleanup at `native_search.py:282–304`.

The registry digest list is frozen **before** reading or clearing the side index. Ordinary repair deletes every later side-only digest unconditionally, under a new side transaction. Neither serialization of individual writers nor `forget`'s publication check protects this path. Full rebuild clears the rows and repopulates from the same older registry list.

**Reproduced:** pause at entry to `_reconcile` after an empty registry scan. Complete a real survey import and native extraction, observe one local marker hit, then resume normal repair. It returned `{'digests': 0, 'orphans_removed': 1}`. The identical search now had zero hits and `without_entry=1`. The registry row, cache and successful job remained; no worker was left to restore searchability. This does not require a revoke or a failed job.

**Impact and fix:** running recovery alongside workers can create a persistent search gap until another repair. Snapshot side candidates **before** checking registry membership, revalidate orphan candidates and condition deletion on the observed publication under the side writer lock. For rebuild, clear first and take a fresh registry worklist afterward. Preserve lock ordering; do not hold a registry write transaction across page processing. Add a barrier test for both repair modes. The simulated publication mismatch at `tests/unit/test_native_search.py:211–229` does not interleave repair and import.

### M3 — Medium: refill can attach a withdrawn publication to a newly read page

**Location:** `native_search.py:477–479,503–546` (`_pool`); `native_text.py:148–170,719–755`.

`final[digest]=True` survives every refill. An earlier winner object still points at the same generation path after republication. A later page read can therefore pass its hash against the old manifest while reading the replacement's identical bytes. The positive check predates that page's materialization and is never repeated.

**Reproduced in WAL mode:** rank three passages A1, B1, A2 with `top_k=2`. Let A pass its final check. At B's check, revoke A and B and re-extract A at the same generation. B is dropped; the original side read snapshot supplies A2. The final check trace was just **A, B**. Both returned A hits named the old publication, including page 2 first read **after** replacement. The test at `tests/unit/test_native_search.py:399–413` drops the only initial digest, so it cannot exercise this path.

**Impact and fix:** the page content passed its hash, but its reported publication was already withdrawn before that hit was constructed. This is narrower than asking for an atomic filesystem snapshot or objecting to a revoke after a completed check. Mark a digest dirty whenever refill adds a passage, recheck dirty digests after materialization, and drop all their hits on mismatch. Keep negative caching, the batch bound and survivor reranking.

### M4 — Medium: the outage decision can discard proven hits or count a failed search leg

**Location:** `retrieval.py:145–159`; `native_search.py:42,371–385,423–438`.

After `matches` returns, the outage branch ignores both its hits and its availability. It asks a separate metadata probe whether any of the first 200 eligible, nonempty entries in digest order still has a winner.

- **False negative:** with no snapshots, one genuine matching PDF and 200 synthetic earlier eligible stale entries, `local_only` returned the hit. With both remote legs offline, hybrid search raised `ragflow_unavailable`. Raising only the probe bound to 201 returned the hit. The bound is not the four-batch match limit: matching had already succeeded. Zero-match queries can also miss a valid corpus beyond this prefix.
- **False positive:** after indexing a marker, remove only `passages_fts` in the disposable side database. `matches` correctly reports `unavailable`; `covers` still trusts `entries`. With both remote legs offline and no snapshots the caller got a successful empty envelope claiming to return local matches. No usable corpus was searched. The current missing-FTS test exercises creation failure, not a reader with valid metadata and unusable postings.

**Impact and fix:** the same failure can hide a usable result or turn total search failure into a misleading empty answer. Only count a functioning leg. Accept already validated native hits as positive evidence; for a successful zero-hit leg, check scoped nonempty entries in pages until a winner is found or the set is exhausted. If an explicit budget is necessary, expose an indeterminate outcome rather than equating a prefix with the corpus. Keep ownership and fingerprint errors outside this fallback.

### M5 — Medium: damage to the disposable side file breaks progress and masks the primary error

**Location:** `native_search.py:70–75,138–152,351–385`; `progress.py:141–147`; `retrieval.py:152–158`.

`_reader` translates connection failures, but SQLite may first detect corruption when reading `meta` or executing the caller's query. `_schema_ok` catches `OperationalError`, not all database errors. Only `matches` has the broader boundary; `entry_state` and `covers` catch only `Unavailable`.

**Reproduced:** replace a previously working temporary side file with non-SQLite bytes. `local_only` reported `native.status=unavailable`, as intended. `get_progress` for the previously complete submission instead raised `sqlite3.DatabaseError: file is not a database`. With RAGFlow down, hybrid search raised that same database exception instead of the primary outage. No registry or native cache file was damaged.

**Impact and fix:** one optional derived file can take down an entire progress batch, including independent import, index and evidence state. Normalize SQLite read failures around schema inspection and query execution in one reader boundary. Return unavailable progress, count no coverage and preserve the original remote error. Readers must not reset the database. Test damage after successful creation, not just a failed writer.

### L1 — Low: exact pair replay omits the audit summaries needed after a lost acknowledgement

**Location:** `dossiers.py:415–428,547–570,665–675,845–862`; `tests/unit/test_save_pair.py:50–69`.

I repeated the same checkpointed `save_pair` with expected heads 0/0. The first response included `survey.audit` and `inventory.audit`; the duplicate returned the same row IDs without either summary. `_pair_out` only adds them for live audit results, although both stored rows contain `audit_json`. The no-reaudit test checks IDs and row count, not the response contract in §2.3 step 5.

**Impact and fix:** recovery loses the checkpoint and warning summary exactly when the original response was lost. Populate replay summaries from the stored JSON without re-auditing or contacting the index. Distinguish a fresh reuse audit from a historical row summary if both are exposed. Assert the replay shape with audit disabled.

## Architecture, simplification and remaining tests

- **Good boundaries:** the registry owns eligibility, revision history and approvals; manifests own native text identity; FTS stores disposable candidates, not evidence. The extraction worker rechecks evidence first. The separate local-only route, scoped expansion and per-corpus scoring are sound choices. The save transaction checks both heads and both audits, and the replay path verifies the exact structured pin again under the write lock. The refresh snapshot, continuous frontier, request-based status and separation of attempt IDs from item IDs are worth retaining.
- **Simplify ownership:** move the repeated project/paper/source-kind predicates in `text_index.py:110–165` and `retrieval.py:212–244` to one scope helper. Let the search leg own its availability and coverage result rather than reconstructing it from unrelated metadata. Keep the pair's union of freshness observations separate from per-file reporting: `audit.py:777–806` returns the mutable shared `cache.observed` and cumulative read count. Do not delete the legacy single-save path: explicit approval and existing inventories still depend on it.
- **Test priorities beyond the reproductions:** genuinely race repair, a writer and cleanup on separate connections; cover DELETE journaling as well as WAL. Test an already checkpoint-strength reusable survey with a changed inventory and a withdrawal across the two audits, plus rollback on the second review link. The current “reused” failure case (`tests/unit/test_save_pair.py:137–151`) upgrades a local-only draft, which cannot qualify for checkpoint reuse. Add an actual CJK FTS round trip; `tests/unit/test_native_search.py:166–177` verifies cutting only.
- **Performance evidence:** the recorded warm latency and 59/60 Muon page hits support the intended fast path, not production capacity. `index_digest` holds the single side writer while reading, tokenizing and inserting the document; the busy timeout limits lock waiting, not that work. Measure concurrent backfill, stale prefixes and large pages before extrapolating. The live Gate B rerun remains separate.

**Disposition:** preserve the architecture and approval contract. Fix the refresh projection and skill handoff, repair ordering, refill validation and fallback/error boundaries before deployment. Repeat the focused probes as regression tests alongside the offline suite.
