# Response to review cycle 5 round 1 (`claude-opus-5-5_d41ab40_261211-0555.md`)

All four findings were accepted. The fixes are in `02c529e`. Offline suite: 1029 passed, 9 deselected. ruff and mypy are clean.

| ID | Fix | Test (each fails with its fix undone) |
| --- | --- | --- |
| F1 | Migration 0009 adds `jobs.outages`. An `Outage` refunds its attempt (`finish_job(..., outage=True)`). The outage limit and back-off read `outages`, and `Retry`, `LibraryError` and the generic branch read `attempts`. `requeue_job` resets both counters. Index jobs after an embedding or RAGFlow outage benefit too | `test_outages_do_not_spend_the_retries_of_the_job_s_own_failures`: five outages, then one `Retry` with `max_attempts` 2, end in `retry_wait` with attempts 1 and outages 5. A revived job has both counters at 0 (`test_a_parked_index_job_is_revived_by_asking_again`). `test_transient_ragflow_errors_never_spend_the_ordinary_retry_budget` now states the new invariant: outages above the budget, attempts 0 |
| F2 | An OpenAlex `budget_exhausted` (402) in `_resolve_via_metadata` raises `Outage("budget_exhausted", ..., 600 s)` and does not fall over to Crossref | `test_an_openalex_out_of_budget_is_an_outage_too` |
| F3 | `wait_deadline`'s docstring is now the one statement of who waits how long. It names the worker's arXiv resolve (direct and through an alias), its arXiv version dates and its Unpaywall lookup as calls that still wait out a stored pause. `_bounded` points to it. The ADR note limits the `wait_timeout_s` promise to a paused OpenAlex and names the remaining waits. `operations.md` says the same. Whether arXiv calls should become outages is left as stated (arXiv has no fall-over) | docs only |
| F4 | The run guard compares `worker_commit` or, when it is missing, the setup `commit`. `restart_worker` refuses without the S2 key. The usage block lists `worker --tag` | not unit-tested (pilot tooling). The refresh run will exercise it, because the test library's worker started before `923deb6` |

Mutation checks on `02c529e`, each run against the four tests above:

| Mutant | Result |
| --- | --- |
| An outage does not refund its attempt | 2 failed |
| The outage limit reads `attempts` | 1 failed |
| An OpenAlex 402 falls over to Crossref | 1 failed |
| `requeue_job` keeps `outages` | 1 failed |

Go-live notes taken from the review:
- `operations.md` "Upgrading the library" now says to restart the worker and every agent session right after an upgrade. It names the old MCP server's lazy-import `ImportError` and says to run no `relocate` while a pre-upgrade process is alive.
- Migration 0009 is additive (one column with a default). The main code's plain `UPDATE`s and `INSERT`s into `jobs` work on it.
