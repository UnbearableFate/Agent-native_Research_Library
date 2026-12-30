# Second and final review — `64a4a9b..b1bbc3f`

**Request changes.** The original open-cursor reproducer and the in-place index deletion test now pass. I could still lose an accepted file in a narrower file-replacement interleaving, and could still get deleted chunks back from a search. The latter does not require a caller to retain a registry connection.

I reviewed `6beb43c`, `1a99391` and `b1bbc3f` and read the author's response. Module paths below are relative to `src/agent_native_research_library/`; test and script paths are repository-relative. **Serial** below means the earlier `23e43a9` implementation, run as a control for the first review, not the base of this three-commit range. I distinguish incomplete fixes and pre-existing behavior from new regressions.

## Confirmed findings

### 1. High · data loss — the kept file identity can describe a different database from the connection

**`registry.py:236–252, 257–280`; `survey_intake.py:356–376`**

`keep()` records the pathname's device and inode **before** `_connect()` opens it. It never verifies which file it actually opened. `read()` checks the name against that earlier value, not the connection. A new connection opened on an empty idle list can also enter that pool without verification.

**Reproduced, DELETE journal, two pathname changes.** I backed up an empty registry as B, accepted a Markdown file into A, removed the submitter's copy and left the import queued. Between `keep()`'s stat of A and its real `_connect()` I parked A and put B at the registry path. Once `keep()` had opened B I restored the same A inode, **before** calling `submit_survey` for an unrelated metadata-only `web_doc`. At this point A was current for the entire second submission. Its nested `keep()` reused the pool; the read under the inbox lock passed the identity check but queried B. `_collect` deleted the staged digest. Both submissions returned `accepted`; `verify_archive` reported `pending=1`, one missing digest, `ok=False`, and the first job was still `queued`. Without the switch it reported `ok=True`. A separate two-library probe returned B's `library_id()` inside the keep and A's immediately afterward.

This is an injected A → B → A switch, not a claim about a normal single restore or `relocate`. The ordinary single replacement test passed. No use of a connection outside its lease was necessary for this case.

**Smallest fix:** give destructive collection an independent, non-pooled connection opened under `_inbox`, including when an enclosing MCP keep exists. For pooling, verify the identity surrounding **each** open before admitting that handle; discard on mismatch. If a switch back during the open itself must be covered, a pair of pathname stats is not proof of the handle's identity: serialize replacement with opening or avoid reuse for that operation.

**Separate, qualified reproduction — use after lease.** In WAL mode, within `keep()`, I exited `with reg.read() as c: pass`, then used the retained `c` to start `SELECT version FROM schema_migrations` and fetch one row. A second thread committed the first receipt. The next read got that same handle with the old snapshot; the second submission again deleted the accepted file. `_finished` ran **before** the new cursor existed. This uses the raw object outside its context; I found no in-tree caller relying on this and do not count it as a second normal-use regression. Checking for a busy handle again on checkout would catch this sequence. The independent collection read also protects the file here.

### 2. High · search consistency — `data_version` misses removal or replacement of the watched file

**`search_index.py:930–940`; `retrieval.py:181–190, 213–219, 239–244`**

`PRAGMA data_version` observes commits to the open database. It does not establish that the pathname still leads to it. `changes()` also watches a different connection from the one used by `lexical()`.

**Reproduced.** With one indexed fixture PDF and three matching chunks, fake `retrieve` waited until the first real lexical ranking completed, dropped the registry document, marked the paper withdrawn, then changed the index as below before returning either no hits or a retryable `RagflowError`. No snapshot text or other passage corpus was available.

| Index action during `retrieve` | Empty dense answer | Outage |
|---|---|---|
| In-place `sync` or `sync(rebuild=True)`, WAL and DELETE | 0 hits, ranked twice | `ragflow_unavailable` |
| Unlink index, WAL and DELETE | **3 deleted chunks**, lexical `ok` | **3 deleted chunks** plus degradation note |
| Move index aside and build a fresh one with `sync`, DELETE | **3 deleted chunks**, only one ranking | **3 deleted chunks** plus note |
| Replace by an unreadable file, WAL and DELETE | **3 deleted chunks**, lexical `ok` | **3 deleted chunks** plus note |

The next local-only search returned zero. Serial returned no hits or raised the outage for the removal cases. The fresh-file WAL run did rerank; I am not claiming every replacement is missed. In-place writes followed by `wal_checkpoint(TRUNCATE)` were detected too.

**Smallest fix:** rerank after the services finish, as on serial. To keep overlap, invalidate on disappearance or change of file identity as well as `data_version`, and discard the early `held` and rows when the final read is unavailable. Do not use old `held` to justify degradation.

### 3. Medium · availability — an initially unavailable index is never reconsidered after recovery

**`retrieval.py:181–199, 239–244`; `search_index.py:231–249, 930–940`**

An `Unavailable` entering `changes()` or running the first ranking jumps past both `wait` and the retry. The futures are still collected, but the empty `held` and failure reason are final.

**Reproduced in both journal modes.** I started respectively with no index, an unreadable file, and a missing `units_fts` table. After the main thread observed `Unavailable`, fake `retrieve` let a real `sync(vectors=False)` restore the document before it answered. For the damaged file I first moved the unusable data out of the way. With an empty answer the target reported lexical `unavailable` and zero hits; with an outage it raised `ragflow_unavailable`. A subsequent local-only search saw three hits. Serial saw all three on the original call, including when degrading. The missing-table case needs no pathname replacement.

**Smallest fix:** if early observation or ranking fails and a remote leg was launched, wait and make one final ranking attempt. Set the lexical status and make the outage decision from that attempt. A persistent failure should still be `unavailable`.

### 4. Medium · provenance — the checked fingerprint is lost when `retrieve` raises

**`retrieval.py:190–205, 392–425, 663–667`**

`_dense` returns the fingerprint only on success. A degradable failure after `ensure_dataset` falls through to `reg.get_dataset(name)` again, which may now refer to an unrelated replacement.

**Reproduced.** After checking dataset A, fake `retrieve` called `drop_dataset(name)` and `put_dataset(name, 'replacement', 'new', ...)`, leaving A's lexical chunks in the derived file, then raised a retryable outage. The target returned three A chunks, dense status `error`, and fingerprint `new`. Serial reported A's fingerprint. With a successful dense reply the target now correctly reported A. The response's fingerprint explanation is therefore true only on success.

**Smallest fix:** pass the checked record back on degradable retrieval errors too, e.g. return the fingerprint and either hits or a retrieval error. Do not infer the attempted dataset from a later name lookup.

### 5. Medium · consistency — reranking drops lexical rows but not the same removed document's dense hit

**`retrieval.py:119–146, 181–205, 251–254, 403–425`**

**Reproduced, pre-existing on serial.** I repeated the in-place removal and withdrawal from finding 2 but let the fake service finish an in-flight response containing one of the old chunks. The lexical counts went **3 → 0**, yet the result contained **1** hit for the removed document. The next local-only search returned zero. `_dense` tests membership only against the initial `docs`; the second ranking replaces only lexical data. This is distinct from missing an index write. The new regression test exercises empty and failed replies, not a nonempty late reply.

**Smallest fix:** before fusion, intersect the original document mapping with the currently indexed, in-scope `(document, paper, version)` mapping and reject hits whose mapping no longer matches. Carry the document ID internally until that check. Do not widen scope to new documents.

### 6. Medium · error handling — disappearance during the native outage check raises `UnboundLocalError`

**`search_index.py:1035–1058` (`searchable`); `retrieval.py:239–244`**

**Reproduced on target and serial.** I left one readable native source and one remote document with no cached chunks, made `retrieve` fail, and searched for a nonmatching word. I removed the index after `publication_of` obtained the current publication in `searchable` but before its `_reader` opened. `suppress(Unavailable)` skipped the assignment to `units`; the loop then raised `UnboundLocalError: cannot access local variable 'units' where it is not associated with a value`. On a later digest the same code can instead reuse the previous iteration's `units`.

**Smallest fix:** use `try/except Unavailable: continue` around the read, or initialize `units = []` inside each digest iteration. No readable corpus should propagate the original outage.

### 7. Medium · native sync — the final check misses changed stamps and newly indexed sources that disappeared

**`search_index.py:677–700, 792–805`**

`current` contains only cache-hit digests. `held` records only keys and skipped-page counts. Consequently a different stamp under the same key looks current, and a successful `index_native` is not checked at all.

- **Reproduced:** between taking `have` and returning the real `publication_of`, I interposed a delayed `index_native(lib, digest, 'OldTitle')` for the same publication. The registry title was `A Test Paper`. The outer sync reported `updated=0, pending=0, failed=0, partial=0`; searching `OldTitle` returned the PDF, and the next sync updated it. This interposed writer models a previously captured title; I did not run two full concurrent metadata updates.
- **Reproduced, also on serial:** with RAGFlow disabled, I removed the source, let the outer `index_native` really commit it, then ran `sync(rebuild=True, limit=0)` before the outer final inventory. The outer result said `updated=1, pending=0, failed=0, partial=0`; both `pending(report)` and `failed(report)` were false. There were zero native rows and zero hits. The next sync restored one. The author's regression test passes for a removed **skipped** source, but not all work goes through that branch.

**Smallest fix:** record the expected stamp for skipped sources and include those that returned `indexed` or `current` in the end-of-pass reconciliation. Compare against final `(key, stamp)` rather than membership alone. Do not count `none`/intentional removals as missing publications.

### 8. Medium · lifecycle — a read outliving its keep returns to an abandoned list

**`registry.py:238–252, 261–271, 281–289`**

**Reproduced** with ordinary context managers, no thread switch:

```python
with ExitStack() as reads:
    with reg.keep():
        c = reads.enter_context(reg.read())
    c.execute('SELECT 1')  # still legitimately leased
c.execute('SELECT 1')      # still succeeds after BOTH contexts have exited
```

`keep` closed only idle handles. The late `read` appends to the captured list after its owner has finished closing it. There is no later explicit close; retaining `c` keeps the connection open. This is not a claim that an unreferenced handle is never garbage collected.

**Separate injected cleanup failure:** denying only `ROLLBACK` through SQLite's authorizer after `BEGIN` made `_finished` raise `DatabaseError` instead of the original block exception. The connection was still usable and `in_transaction` was true after keep exit. An ordinary block exception with an unfinished cursor propagated correctly and the handle closed.

**Smallest fix:** give the pool a closed flag set before draining it; return only to a live pool. Close the checked-out handle in a `finally` unless it was successfully returned, including if `_finished` raises. Do not close a still-leased connection merely because the keep ends.

### 9. Low · lexical boundary — `limit=0` now loses native matches even in broad scopes

**`search_index.py:951–958, 986–991`**

**Proved from the diff.** The new guard requires `0 < limit <= eligible`. At zero, `rows` stays empty and the fallback compares `0 < 0`, so neither query runs. `_ALL` would cap only non-native rows and return every native match as documented. `64a4a9b` already failed for narrow scopes; the new guard extends the failure to broad scopes. Normal `search_local` uses positive limits.

**Smallest fix:** run `_ALL` unconditionally when the fast path was not chosen; put the insufficient-results fallback inside the fast path. The new `eligible` upper bound itself is sound for positive caps.

### 10. Low · test fixture — the second submission in the new intake test is rejected

**`tests/unit/test_survey_intake.py:152–166`; `survey_intake.py:87–103`**

**Reproduced.** `dict(doc, item_id='later', path=None, media_type=None, note=None)` retains `read_scope='sections'`. The second receipt is `rejected`, `invalid_item`, “a fulltext note or read needs a file or an exact existing version”. `_collect` does run before validation, so this does not invalidate the test's original deletion check. It does not exercise two successful submissions.

**Smallest fix:** use an unrelated metadata-only item, or reset the read scope, and assert the second receipt is accepted.

## Examined but not finished — not additional confirmed regressions

- **`6beb43c`, `search_index.py:1078–1124` — vector ranking.** `frombuffer(bytearray)` and reshape share the backing storage; I saw no retained second full vector array in the loader. The product now includes out-of-scope rows before selecting scores. I confirmed a numerical difference with NumPy 2.5.5, one BLAS thread: `v = default_rng(7).normal(size=1024).astype('<f4')`, normalized in place. `tile(v,(2,1)) @ v` gave two `0.99999994` scores; `tile(v,(3,1)) @ v` gave two `0.99999994` and one `1.0` for identical rows. Thus changing matrix height can affect ties before the stable sort. **Unfinished:** I did not replay a changed top-k through `nearest`/MCP or measure narrow-scope runtime or peak memory. I do not claim an observed user-visible rank reversal. If strict equivalence is required, compare filtered duplicate-vector cases against the previous selected-row product before accepting bitwise or ordering equivalence.
- **Thread and nesting limits.** The target's normal nested reads, nested keeps, shallow-copy actors, explicit owners, thread separation, unread query, and single replacement tests passed. I did not find a wrong UID or a handle shared by simultaneous valid leases. I did not test context entry and exit on different threads, process inheritance, or arbitrary non-LIFO overlaps of different registries' keeps. The late-lease result above is independent of these cases.
- **Declined findings.** I found no in-tree use of the removed call forms or `verify_pending` with an empty or unsupported state. The Python breakages remain real but the author's product-interface boundary is a scope decision. I did not check other projects, host settings, or repeat the claimed CLI/MCP equivalence census. The statement that ownership failure costs **at most one encoding** is too strong if meant as a latency bound: `retrieval.py:176–195, 428–433` waits for the entire `_nearest` future, including the index read, matrix lock/load and product after `encode`. `library.py:155–183` also probes health before encoding. This follows from the code; I did not time a blocked matrix in this round. I found no evidence that a failed ownership check led to a successful dense search of the foreign dataset.

## Verification and limits

Open Code Review, delegation mode: `total_files=12`, `reviewable_files=8`, `reviewed_files=8`, `skipped_files=0`, `coverage_rate=100%` of reviewable files. I also inspected the diffs of all four excluded test files. The eight selected files were `scripts/bench_hotpaths.py`, `acquisition/supervisor.py`, `mcp_server.py`, `registry.py`, `retrieval.py`, `search_index.py`, `survey_intake.py` and `worker.py`.

**170 tests passed** on a clean rerun of the registry, survey intake, intake race, search index, retrieval, Unix collaboration, MCP server, MCP profiles and supervisor unit files. The first run had 169 passes and one failure caused by my network guard rejecting the fixture's local abstract Unix socket; allowing local Unix sockets fixed the harness. File and service interleavings above used temporary libraries, real SQLite operations and local doubles. No production library, other host or commits. I did not run the full suite, the eight-process benchmark, live services, a full ranking-equivalence sweep, or another round of independent review.

## Verdict

**Request changes.** Protect inbox collection from a misidentified kept connection and make the final search decision use a current, usable index or explicitly report its absence. The passing in-place deletion tests do not cover file replacement, recovery during a failed leg, or a nonempty late dense answer. The outliving lease also needs deterministic cleanup.
