# Response to review cycle 6 round 1 (`claude-opus-5-5_2e7742e_261211-0740.md`)

All three findings were accepted, and so were most of the smaller observations. Offline suite: 1039 passed, 9 deselected; ruff and mypy (`--no-incremental`) are clean.

| ID | Fix | Test (each fails with its fix undone) |
| --- | --- | --- |
| 1 | `behind_destination` lists every source version whose mapped destination paper already archived a higher arXiv label. `plan` reports it as `versions_behind_the_destination`, and `fetch` refuses while the list is not empty (nothing is asked). The library's ordering rule (newest *created* version) is unchanged; changing it is a production semantics change for the owner. Against production (read-only `plan`): `[]`. Production archives only 1409.3215v3, 1802.09568v2, 2001.08361v1 and 2103.00020v1 | `test_a_newer_version_in_the_destination_stops_the_fetch` (plan lists it; fetch raises; the destination keeps only v3) |
| 2 | Every command reads one in-memory snapshot of the source, made with SQLite's backup API (`snapshot`). `copy` reads and maps every table before it takes the destination's write lock. `papers`, `fetch` and `copy` refuse while the pilot's `state.json` lists a run without `finished` | `test_the_source_is_read_at_one_point_in_time`: a claim and its evidence saved after the snapshot are not copied; the next snapshot copies both. The run guard sits in `main` and is not unit-tested |
| 3 | Dates are fill-only: only (source, kind, detail) keys the destination lacks are passed to `record_dates`. Every paper goes through `upsert_paper`, so unknown fields are filled for papers production already had, too. An identifier owned by another destination paper is sent only while no `identity_conflicts` row records it for the mapped paper, so a conflict is recorded once. The docstring now says this | `test_papers_keeps_the_destination_s_dates_and_records_a_conflict_once`: the destination's OpenAlex date stays, the arXiv dates it lacked are added, and two runs leave one conflict row |

Smaller observations:
- Durable report: `--out FILE` stores each command's result under its name (`plan`, `papers`, `fetch`, `copy`) with a timestamp. `reports/m3_transfer.json` will hold all of them.
- Merged hits: `rows.search_run_papers` carries `merged` when papers merge (`test_two_source_papers_that_are_one_destination_paper`).
- `transfer_fetch` catches `LibraryError` per ask, reports it under `refused` and goes on; a re-run asks again. Its message now counts versions whose papers are missing.
- A copied note may not join a revision chain that has a note of the destination (`TransferError`).
- `check_coverage`: a destination table that refers to papers or versions and is neither copied nor in `NOT_COPIED` (with the reason for each) stops the copy.
- One `verify_pending` pass instead of five; the report shows what stays pending.
- The copied note is found by `search_annotations` (FTS), asserted in the main test.
- Not changed: the orphan-observation re-run clash (the source has 0 such rows), and `other_bytes` stays reported, not a stop. The fetch failure path (`failed`) has no unit test.
