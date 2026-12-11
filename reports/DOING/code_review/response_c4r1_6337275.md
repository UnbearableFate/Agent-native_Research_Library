# Response to the post-pilot review, round 1 (`claude-opus-5-5_6337275_261211-0007.md`)

All four findings were accepted. Each fix in F1–F3 has a test, and each of those tests fails when
its fix is broken on purpose (three mutants, all killed). F4 is configuration plumbing and has no
dedicated test. Offline suite: 1023 passed, 9 deselected; ruff, ruff format and mypy clean.

| ID | Fix | Test |
| --- | --- | --- |
| F1 | One owner for the policy: `service._bounded(lib, name, call)` applies `wait_deadline(SEARCH_WAIT_S)` and the backstop `wait_for`, and turns a backstop timeout into `ProviderError(name, "timeout", "no answer within N s")`. `search_online` and `get_related_papers` both use it; the latter raises `provider_error` with the reason. The worker and CLI lookups keep waiting, by an explicit decision written into the ADR note: failing a paused OpenAlex over to Crossref would archive a DOI as metadata only where a PDF may come later. The ADR also states the cost of that decision: a DOI fetch can hold the worker's queue up to 600 s, and `fetch_paper(wait=True)` can return that much after its `wait_timeout_s` | `test_related_papers_does_not_wait_out_a_pause_either` |
| F2 | `SKEW_S = 2 × MAX_AHEAD_S` (1,200 s) separates the skew guard from the push cap. A queue of slots behind a full 600 s pause is no longer read as skew | `test_a_queue_behind_a_full_length_pause_is_not_read_as_clock_skew` (the A4 sequence) |
| F3 | The delay is computed, and a 429 pushed, on every attempt. Only the sleep and the retry depend on attempts being left. A long `Retry-After` on the last attempt now pauses every process | `test_the_refusal_that_ends_a_request_is_shared` (long `Retry-After` on attempt 3; three bare 429s) |
| F4 | The providers take `timeout` (default `REQUEST_TIMEOUT_S` = 20, one constant instead of six literals). `search_online` and `get_related_papers` pass `search.per_source_timeout_s`, so the key is the request timeout its name says. The comments in `service.py` and `config.py` now say "per httpx phase" | — |

Not taken:

- **Removing `SharedIntervalLimiter.__aenter__`, and making `limiter` required in
  `get_with_retry`.** Tests use both. They are not defects.
- **Merging the two test sleep hooks.** Unrelated to this change.
- **A fixture test for `m3_pilot.parse_stream`.** A synthetic stream would only pin my reading of
  the format; it cannot catch the real risk, a change in Claude Code's output. The pilot report
  records the result count, so a format change shows up there.

`docs/operations.md` ("Provider rate limits") and two new ADR 0011 D10 notes describe the
behaviour.
