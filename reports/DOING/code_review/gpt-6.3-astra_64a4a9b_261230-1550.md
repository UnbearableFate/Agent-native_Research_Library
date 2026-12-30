# Code review — 23e43a9..64a4a9b

**Request changes.** I reproduced loss of an accepted original: the receipt and queued job survived, but a subsequent submission deleted the only staged copy. I also reproduced a search serving a removed chunk during an outage and attributing a dense result to a different dataset fingerprint. The passing unit tests do not exercise those interleavings.

## Findings

Python module paths below are relative to `src/agent_native_research_library/`; `tests/` and `scripts/` paths are repository-relative. Lines are on the target unless marked **base**. All probes used temporary libraries or in-memory doubles; A/B means the same probe against the supplied base sources and the review tree.

### 1. Critical · data consistency — a borrowed connection can delete a committed intake file

**`registry.py:236–258`, `survey_intake.py:356–376`**; also `search_index.py:181–182`.

`not outer.in_transaction` does **not** mean SQLite has no read snapshot. An unfinished `SELECT` can hold one in autocommit mode. `submit_survey` borrows that connection for `_collect`. Even though the inbox lock excludes concurrent publishers during collection, the query can predate an already committed receipt. `_collect` then unlinks its digest as an orphan. The later withdrawal check in `reg.write(durable=True)` protects a new insert, not the file already deleted.

**A/B, run:** With the WAL fixture and an initially empty inbox, the essential sequence was:

```python
with lib.registry.read() as c, ThreadPoolExecutor(1) as pool:
    cur = c.execute('SELECT version FROM schema_migrations ORDER BY version')
    cur.fetchone()  # leave more rows unread
    assert not c.in_transaction
    receipt = pool.submit(submit_survey, lib, 'first', 'p', [file_item]).result()
    assert receipt['items'][0]['status'] == 'accepted'
    source.unlink()  # the caller may now discard its copy
    submit_survey(lib, 'second', 'p', [metadata_item])
    cur.close()
```

`file_item` was a new Markdown `web_doc` from an allowed import directory; the second item was an unrelated metadata-only `web_doc`. No importer ran. **Base:** one staged file, `verify_archive()['ok'] == True`. **Target:** zero staged files, one missing digest, first job still `queued`; both submissions returned `accepted`. Draining the cursor first, using an explicit `BEGIN`, or leaving the outer connection idle preserved the file on both versions. This requires an active caller cursor, not just the idle MCP wrapper.

Two related checks, also run:

- With that cursor open, after another connection committed a withdrawal, target nested `get_paper` reported no withdrawal and local search returned one hit; base reported the withdrawal and zero hits. After `moved_to` was committed, `sync_papers` actually wrote one search source on target; base raised `library_moved`. Ordinary `Registry.write` still refused on both.
- **Separate trigger, no active cursor:** in DELETE mode, I switched the registry pathname from an earlier empty backup to the current backup containing the receipt at inbox-lock acquisition. Base opened the registry under the lock and kept the file. Target opened it before the lock, queried the old inode and deleted the file. A separate replacement with a moved registry also left nested `library_id()`/`relocation()` reading the old file until outer exit. This was an injected replacement, not ordinary `relocate`.

**Smallest safe fix:** acquire the inbox lock first and open an independent, current registry connection *under* it for destructive collection, bypassing reuse even under MCP. More generally, separate a connection keepalive from a caller's `read()` lease. Only lend an idle connection not currently handed to another reader; check file identity before reuse and reopen or fail closed on replacement. Reverting implicit sharing until then is safer than relying on `rollback()` after the query. Add the interleaving above to the intake tests.

### 2. High · correctness — parallel search can serve removed text and mislabel its source

**`retrieval.py:161–206, 229, 384, 459–477, 620–621, 656`**

`search_local` now materializes lexical rows and `held` before remote work completes. The final check at line 512 only revalidates native publications. Chunk bodies and the count used to decide whether an outage may degrade come from the early snapshot. Separately, `_dense` discards the dataset record it checked, and `_envelope` gets the fingerprint by name again, potentially from a replacement.

**A/B, run:** I indexed a single fake PDF document with one chunk `glasswort plant`. The fake `retrieve` waited for lexical ranking to finish on the parallel implementation, then called `drop_index_documents([row_id])` and `sync_documents` (one source removed) before answering. On the serial base the same removal happened inside `retrieve`, before lexical ranking.

| Remote outcome | Base | Target |
|---|---|---|
| Empty remote hit list | No hits | Returned the deleted chunk |
| Retryable `RagflowError`, no other corpus | Raised `ragflow_unavailable` | Returned the deleted chunk with a degraded-search note |
| Same outage plus withdrawal and removal | Raised `ragflow_unavailable` | Returned the withdrawn paper's chunk |

The next local-only search was empty. **Withdrawal alone** during the call, without source removal, could return the hit on *both* versions; I am not attributing that pre-existing race to this change. In a further dense-only probe, `retrieve` replaced the registry dataset under the same name before returning the original hit. Base returned the fingerprint it had checked; target returned the replacement's fingerprint.

**Fix:** simplest is to restore lexical ranking after the services and pass the verified dataset record through to the envelope. To retain overlap, invalidate/retry the early ranking when its sources change, and recheck document membership, withdrawals and dataset identity before fusion and the outage decision. Filter `held` as well as results. Do not label old hits with a newly looked-up fingerprint.

### 3. High · interface — previously exported Python operations no longer work

**`export/__init__.py:1`, `export/bibtex.py:129`, `maintenance.py:713–719, 760–789, 850–856`, `security.py:13`, `audit.py:146–212`, `ingest.py:18`**

These were public names, including explicit base `__all__` entries, not just private helpers. Updating internal callers and tests masks external breakage.

- **A/B, run:** all seven package exports disappeared, including `from agent_native_research_library.export import SelectionParams, render_bibtex`. Even from the submodule, `render_bibtex(lib, sel, keys)` now raises `TypeError`. `ingest.fingerprint_digest` also disappeared. The test at `tests/unit/test_export.py:694` was switched to the new call.
- **A/B, run:** `maintenance.reindex(lib, verify_remote=False)` previously skipped a deliberately failing `find_dataset` and returned `remote_verified=False`; now it raises `TypeError`. `project=` also raises `TypeError` and new index jobs no longer receive that argument. Dropping the keyword at the caller is not equivalent: it permits remote checks and removal of stale rows.
- **A/B, run:** `contain_path(base, 'new.txt', must_exist=False)` previously returned the contained future path, now `TypeError`; the non-existing-path tests were deleted. `audit.reference_lines('# References\n[1] Foo. arXiv:2402.12345')` lost `pos: 13`.

- **Test coverage, source comparison:** base `acquisition/host.py:16` exposed `account_reports`. The revised `tests/unit/test_acquisition_acceptance.py:119–121` feeds an already extracted usage report directly to the ledger, so it can pass without the host entry point. Similarly, base `registry.py:1008` and its deduplicated-warning assertion in base `tests/unit/test_review_round1.py:286–292` were removed together. Neither is evidence that a replacement implements the same contract.

**Fix:** keep the old public entry points, signatures and return fields, with the new implementation behind them. Restore conditional remote verification and project forwarding. Run an unmodified base API smoke test against the target. If Python is intentionally out of scope, that is a change to the stated acceptance criterion, not evidence of equivalence.

### 4. Medium · consistency — native sync can report complete with a missing source

**`search_index.py:662–688`**

`sync_native` now skips `index_native` based on an earlier `have` map and the current filesystem publication. The publication can be unchanged while the *index row* no longer exists. The old path checked both inside the index transaction.

**A/B, run:** with RAGFlow disabled, one archived native PDF and a working `glasswort` search, I interposed a second `sync(rebuild=True, limit=0)` at the first `_pdfs` call, after `have` was read. That bounded rebuild cleared the derived rows and reported one pending native source. Base's outer unbounded sync restored it (`updated=1`, one hit). Target returned `updated=0, pending=0, failed=0`, with zero hits. The next sync fixed it. This is a temporary search gap, not loss of the PDF.

**Fix:** remove the early `continue`, or validate the current index row before skipping, e.g. invalidate the cached map on another writer's `data_version` change on the same open connection.

### 5. Medium · performance and boundary behavior — the fast path can only lose on native-only searches

**`search_index.py:948–975`**

When a majority of units are in scope but only native sources are eligible, `_BEST` fetches **all** native matches, then its non-native count is necessarily zero. The fallback repeats the entire match and ranking. This affects passage search on native-heavy libraries, not just synthetic calls. In the other direction, for a narrow scope and `limit=0`, neither query runs, contrary to `lexical`'s guarantee to return all native matches.

**Run:** SQLite tracing with 85 native sources × 50 units and 85 out-of-scope paper units, `limit=200`, `per_source=5`, returned the same 4,250 matching native rows. Base ran one ranking (median 42.28 ms); target ran `_BEST` then `_ALL` (79.78 ms; ten warm timings each, illustrative, not a service benchmark). With one matching native unit in scope out of three total and zero limit, base returned one, target zero. Normal `search_local` uses positive limits.

**Fix:** while scanning sources, accumulate the maximum possible non-native result count, `sum(min(units, per_source))` for eligible non-native sources. Run `_ALL` directly unless `limit > 0`, the bound reaches `limit` and the scope is broad. Only apply the fallback test after actually running `_BEST`.

### 6. Medium · test coverage — the race test no longer checks that fetched observations point to archived versions

**`tests/unit/test_intake_race.py:90–92`** (base `tests/unit/test_gate_c_downloads.py:96–105`).

The replacement checks four task IDs, but the previous measurement joined observations to versions with a digest and required four downloads, two stored versions and project/task attribution. The earlier assertions in the new test inspect job results and version rows, not the link from each observation.

**Mutation probe, run:** I invoked the race test normally and again with `Registry.record_observation` dropping only `version_id` on the four `fetched` Scout events. The target test passed both times. The old join's `(count(*), count(distinct v.version_id))` went from `(4, 2)` to `(0, 0)`. I found no other assertion for that four-way conflict linkage. This is a coverage loss, not a claim that the current worker writes null IDs.

**Fix:** keep the compact test, join `observations` to `versions` by `version_id`, require a digest, and compare `(project, task_id, version_id)` to each Scout's receipt/status. No need to restore the retired measurement script.

### 7. Low · benchmark — a rejected submission can hang the comparison indefinitely

**`scripts/bench_hotpaths.py:399–427`**

`agents` waits for 80 successful imports. If `_agent` returns only 79 acceptances in total, `pool.map` completes normally, `stop` is never set and `thread.join()` prevents the shortfall assertion from running. A permanent import failure also does not increment `Worker.finished`.

**Run with doubles only:** a pool returning seven tens and a nine, and an idle worker at 79, left the thread alive at a bounded probe join. Only setting the stop event let the assertion run. **Fix:** check the accepted total inside `together` before joining; signal stop on shortfall and surface terminal worker failures instead of polling for an unreachable success count.

## Other observable changes

- **Medium · dispatch and latency — `retrieval.py:152–193, 384–394`:** a primary paper search starts query encoding before dataset ownership has passed. With a foreign marker on the fake dataset and a fresh `Library`, both versions raised `dataset_not_ours`, but base sent no query to `encode` and returned in 9 ms; target sent it and took 393 ms with a 250 ms fake encoder delay. Executor shutdown waits for the other leg even after a fatal error. This is extra dispatch and latency, not a successful search of the foreign dataset. To preserve fail-fast behavior, run the dataset preflight before dispatching query-bearing work. Unrestricted shallow searches also now send a rerank window of 30 for `top_k=1` instead of omitting it (default 64); restricted searches retain 64. No live ranking comparison was made.
- **Low · Python interface — `novelty.py:652–658, 688–695`:** A/B with one pending full-text quote and newly available chunks, `verify_pending(states=())` previously checked and verified it, now checks zero. `states=('verified',)` now counts an already verified row as checked even though verification short-circuits. Restore the pending/not-found allowlist and empty fallback if preserving the Python contract. The CLI supplies supported nonempty states.

## Scope and verification

**Open Code Review, delegation mode.** `total_files=112`, `reviewable_files=66`, `reviewed_files=66`, `skipped_files=0`, `coverage_rate=100%` of reviewable paths (64 modified, 2 added). OCR excluded 46: 31 default-path tests, 9 deletions and 6 unsupported document/report paths. I separately compared the unit-test changes and relevant deleted tests/helpers for the requested coverage audit. All 66 selected paths matched the captured tree after testing.

**Range limitation:** the supplied checkout's `.git` file points inside the prohibited main checkout. I did not follow it. I resolved `23e43a9dddb3930d537ee1cd5fd9064819bc2792` from an independent local scratch object store. The target commit object was unavailable there. I captured the supplied review files before testing as Git tree `735ce5f278a9d75e11ec4984053e5aa86da5acca` without making a commit. Standard OCR preview rejected a tree as a commit; for preview and rule selection I used an isolated Git adapter that verified the target **as a tree** and supplied the requested base as the comparison point. Diffs used those two objects directly. This reviews the supplied snapshots; I could not independently verify `64a4a9b`'s hash or ancestry.

**Tests:** 1,078 passed across targeted unit files using the requested Python and source path, not the full suite. The first batch had 598 passes and 26 supervisor setup errors because my temporary personal-file override shadowed the `grant` fixture. Restoring the fixture's temporary HOME-relative personal path gave 188 passes including all 26 on rerun; a further 292 passed. Network sockets to other hosts were disabled. No production services, live provider tests or commits.

**Checked without another finding:**

- Registry normal idle reuse, explicit `BEGIN`, exception cleanup, other threads, explicit owner reads and the worker's shallow registry copy. No wrong UID or unexpected closed connection observed. The shallow copy matters here: a separate `deepcopy(reg)` probe worked on base but failed on the new unpicklable `threading.local` (`registry.py:200`); I found no in-tree dependency on deep copying. A retained, unconsumed cursor blocked a DELETE-mode writer on **both** versions, so I did not count that lock as new.
- Positive-limit lexical ranking matched forced `_ALL` in **762** combinations of nonempty scopes, caps and limits, including ties, dominant sources and native rows. If a prefix fills the non-native quota after filtering and per-source caps, no later `(score,id)` can displace it; all native matches are included independently. Checked local-only suppression, hard drift errors, native revocation and same-second republication checks. The separate chunk issue is above.
- `sync_vectors` stamp/fingerprint pairing, survey follow-up state/error fields, and `authority.snapshot` after mutating a returned model, changing YAML bytes, and making the personal file unsafe. The cache did not preserve the mutation or bypass the permission check.
- `transfer.accepted` matched `NOT EXISTS` for valid and duplicate events across runs. An injected `{}` payload suppresses unrelated works in the same run via SQL `NULL`, but the current and historical acknowledgement writers I found supply `key`; no normal producer of that input was established.
- Worker lease loss, retry/outage budgets and watched-job isolation; default reindex retry decisions and concurrent rechecks; dossier duplicate strength, pinning, head races, rollback and review links; audit selector and quote checks; novelty claim revision, owner and packet filtering. The merged tests still cover the chunk-spanning quote, outage reason, unknown dataset, result caps, older/newer unrelated jobs, and same-second native replacement. I found no convincing unused new production helper; the redundant lexical work is the clearest simplification.

## Verdict

**Do not merge as behavior-preserving.** Fix the destructive stale read first. Require the intake and search interleavings, original public API calls and observation-link assertions to pass before accepting the speedup.
