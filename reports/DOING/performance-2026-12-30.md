# Slimming and performance, 2026-12-30

Range: `23e43a9` (before) to the commit that adds this file. The goal was less code and shorter hot paths with the same functions, interfaces, data and test coverage.

## Method

`scripts/bench_hotpaths.py` times the hot paths on a synthetic library: 6,500 papers, 1,200 indexed PDFs with 20 chunks each, and an acquisition ledger of 1,000 works. RAGFlow and the embedding service are a local stub that answers within about 15 ms, so the numbers show this project's code, SQLite, the disk and the HTTP client. Each scenario runs in a process of its own on a fresh copy.

Both source trees ran in turn, five rounds each, on one shared machine with 48 cores (load average about 10). A cell is the median of the five medians with their range.

The search was also measured on a copy of the production library (6,535 papers with vectors) against the real services, read-only: 30 queries per level, five alternating rounds.

## Results on the synthetic library

| Milliseconds | Before | After | Change |
|---|---|---|---|
| Search, papers | 249.5 (248.4–257.5) | 147.1 (143.4–151.4) | −41% |
| Search, passages | 130.6 (130.2–132.1) | 67.5 (67.0–67.8) | −48% |
| Search, local index only | 131.7 (130.7–133.2) | 86.7 (85.9–87.9) | −34% |
| `get_paper` | 11.4 (11.4–11.4) | 8.5 (8.4–8.6) | −26% |
| `read_paper` | 23.9 (23.4–24.0) | 20.7 (20.6–20.9) | −13% |
| Submit an item | 8.3 (7.8–8.8) | 5.7 (5.7–6.2) | −31% |
| Submit it again (duplicate) | 3.2 (3.1–3.8) | 1.7 (1.7–1.8) | −46% |
| Import job | 30.8 (29.9–35.4) | 22.3 (21.1–23.0) | −28% |
| Native text job | 256.9 (243.6–342.0) | 197.6 (194.8–735.7) | −23% |
| Index job | 116.7 (115.6–122.3) | 62.1 (61.1–72.3) | −47% |
| Survey status | 166.2 (165.5–172.0) | 3.8 (3.7–4.2) | −98% |
| Idle index sync | 173.5 (170.8–182.2) | 159.5 (155.9–161.3) | −8% |
| Idle index sync without RAGFlow | 599.4 (588.1–610.8) | 91.2 (90.0–96.4) | −85% |
| Acquisition: exact local match | 59.0 (58.9–61.4) | 52.9 (52.3–55.0) | −10% |
| Acquisition: screen 100 works | 26.0 (25.5–26.5) | 19.2 (19.0–19.6) | −26% |
| Acquisition: progress | 119.9 (118.4–120.7) | 73.3 (72.7–75.6) | −39% |
| Acquisition: details of 100 works | 22.2 (21.9–22.5) | 14.7 (14.6–14.9) | −34% |
| Host: find work | 147.0 (145.2–148.8) | 13.7 (13.5–13.9) | −91% |
| Host: attach | 19.9 (19.7–20.6) | 11.0 (10.8–11.1) | −45% |
| Host: tick | 125.5 (124.5–127.2) | 49.9 (49.6–51.9) | −60% |
| MCP server start | 2014.5 (1976.2–2799.8) | 1935.2 (1866.9–2017.1) | −4% |
| MCP `get_paper` | 13.5 (13.4–13.8) | 6.0 (5.8–6.5) | −55% |
| MCP search | 257.3 (252.9–265.8) | 150.5 (146.7–153.8) | −42% |

One round of the native text job took 736 ms after the change and one 342 ms before it. The job starts a process, so load of the machine is the probable cause; it was not traced.

**Throughput.** Eight agents that submit at the same time, with one worker that imports: 23.1 items/s before, 33.1 items/s after (43.2 and 30.2 ms per item).

| Peak memory, MiB | Before | After | Change |
|---|---|---|---|
| Search | 154.1 (154.1–154.6) | 107.2 (106.5–108.1) | −30% |
| MCP server | 179.2 (178.5–180.1) | 154.1 (153.4–160.5) | −14% |
| Intake worker | 82.1 (81.0–82.9) | 78.4 (77.2–79.1) | −5% |
| Eight agents | 62.2 (61.9–62.6) | 63.0 (62.2–63.0) | +1% |
| Idle index sync | 78.8 (78.5–79.3) | 79.6 (79.3–79.9) | +1% |
| Idle index sync without RAGFlow | 62.2 (61.1–63.0) | 62.6 (61.9–63.0) | +1% |
| Acquisition ledger | 72.6 (71.9–73.1) | 72.8 (72.4–72.9) | +0% |

## Results on the copy of the production library

| Milliseconds | Before: p50, p95 | After: p50, p95 | Change of p50 |
|---|---|---|---|
| Search, papers | 430.3, 466.6 | 275.6, 299.1 | −36% |
| Search, passages | 364.6, 400.1 | 261.2, 278.1 | −28% |
| `get_paper` | 6.9, 7.0 | 5.2, 5.5 | −25% |

All 60 queries gave the same results in the same order with the same scores.

## What changed

- **Search.** RAGFlow, the embedding service and the local index are asked at the same time. The local ranking runs again when the index changed before the services answered, so it serves no text that was removed meanwhile. The query now reaches the library's own embedding service before the ownership of the dataset is checked; an ownership error is the same as before and comes later. The full-text query ranks a bounded number of best hits before it reads their rows. The window sent to RAGFlow is the page size for a search of the whole dataset (290 of 290 answers unchanged). It stays at 64 for a restricted search, where a smaller one changed 8 of 30 answers. Each vector is held once in memory, and ranking no longer copies the matrix.
- **Registry connections.** SQLite makes a checkpoint with an fsync whenever the last connection to a WAL database closes. `Registry.keep` leaves the connections of a job, a submission, an MCP call or a host turn open and lends each to one read at a time.
- **Index sync and status.** Unchanged sources are recognised without a write lock. The survey status reads its jobs in one query.
- **Acquisition.** The settings files are checked on each use but parsed only when their contents change. Identifiers are parsed once. The query for accepted works makes one pass over the events.
- **Start.** numpy and `importlib.metadata` load on first use. The MCP server starts with 3 threads instead of 50 and 2.0 s of CPU time instead of 6.3 (11 runs). The time until it answers is almost the same.

## Code size

| Lines | Added | Removed | Net |
|---|---|---|---|
| `src` | 1,381 | 2,411 | −1,030 (33,170 to 32,140) |
| `tests` | 491 | 1,655 | −1,164 |
| `scripts` | 600 | 1,726 | −1,126 |
| Together | 2,472 | 5,792 | −3,320 |

Removed were helpers and branches that nothing reached, repeated wrappers of the command line, copies of queries and test helpers, tests that repeated another test, and finished one-time scripts (`bench_retrieval.py`, `gate_c_downloads.py`, `m3_gate_b.py`, the A0 experiment and two acquisition scenarios). The benchmark script is the largest addition.

On 2026-12-31 the owner decided to remove two more parts, and the table includes them. One is the session cache that no host opened (`acquisition/cache.py`, `Bridge.session` and their tests). The other is four scripts of finished work (`p0_model_gate.py`, `native_gate_muon.py`, `bench_locator_audit.py`, `check_scout_trace.py`). The measurements in this report were made before that. Nothing in the measured paths called this code.

## Checks

- 1,888 tests pass, with the type check of `src`, the linter and the formatter. There were 1,897 before the session cache and its nine tests were removed, and the coverage was measured then. Combined line and branch coverage of `src` is 91.0% (90.6% before). Both numbers come from runs in which two tests with time limits failed because of the tracing, on both trees.
- One MCP session of 59 calls gave the same answers on both trees after ids and times were normalised, the list of tools with their schemas included. The options, defaults and help of all commands are the same.
- A second agent (Claude Sonnet) worked through 12 steps on an empty library and on the copy of the production library. It reported two failures. An invented quote stays `pending` when no parsed index exists, which is the documented rule. The other step asked for an argument that the tool does not have. It also listed nine observations, among them that the status of a submission whose items were all rejected looks like that of an unknown one, and that an audit shows a paper as read only under the label it was read for. The 59 calls above include both cases, and the answers are those of the old code.
- Two rounds of review by GPT-6.3 Astra: `code_review/gpt-6.3-astra_64a4a9b_261230-1550.md`, `code_review/response_64a4a9b.md` and `code_review/gpt-6.3-astra_b1bbc3f_261230-1720.md`. The first found that an accepted file could be deleted from the inbox. That was fixed before the release of any of this work. The second confirmed ten findings. Seven are fixed, two in part and one is unchanged (`code_review/response_64a4a9b.md`). These last fixes were checked by tests, not by another review.

## Release

`c3d35d2` runs on fern01 since 2026-12-31 06:20 UTC. It replaced `0c6dbc3`. The registry schema (18) and the ledger format (4) did not change, so the earlier release can be switched back without a restore.

- Before the switch, both releases answered the same 16 searches over MCP on a restored daily backup. The tools, results, order and scores were the same.
- After the switch, the live library gave the same 16 answers. The medians of 8 searches per level were 290 ms for papers and 270 ms for passages. The old release needed 540 and 447 ms on the copy, but it ran first there, with cold caches. The alternating rounds above are the fair comparison.
- The worker and the host run without a restart. A full backup and an hourly one made with the new release were verified. The queue was empty, so no real intake job has run on it yet.

## Left as before

Python functions inside the package are not treated as an interface. Several changed or went away, `reindex(verify_remote=…)` and the re-exports of `export` among them. No caller was found outside the repository, in a search that did not cover three folders.

Two findings of the second review are older than this work and were not changed. A RAGFlow answer that names a document removed during the search is still served once. A sync does not notice when another process removes a source that this sync has just indexed; the next sync repairs it.

## Remaining bottlenecks

1. RAGFlow's vector search takes about 250 ms of the 260 to 275 ms of a real search. Nothing in this project shortens it.
2. The MinerU parse dominates the time until a paper is searchable in RAGFlow. It was not part of this work.
3. The start of the MCP server is mostly the import of fastmcp (about 1.9 s).
4. Each native text extraction starts a process and imports the PDF library, about 85 ms of 198. The process of its own is what contains a damaged PDF.
5. A durable submission or ledger write costs its fsync. This is the price of accepted work that survives a crash.
6. The exact local match of a managed task reads all papers, 53 ms at this size, and grows with the library.

## Left for the owner

- One-time upgrades and repairs: ledger 3 to 4 (`upgrade-ledger`), `supervisor.review_refusals`, `edition_required`, `refresh.legacy_row`.
- `tests/scenarios/host_smoke.py` runs only by hand. It stayed because it tests the acquisition with a real Claude agent.
- `embedding/*` was not touched. Any edit there changes the digest of the deployed adapter.
