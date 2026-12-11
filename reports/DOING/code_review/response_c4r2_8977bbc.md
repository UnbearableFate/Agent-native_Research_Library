# Response to the post-pilot review, round 2 (`claude-opus-5-5_8977bbc_261211-0022.md`)

All three findings were accepted. Each fix has a test, and each of the three behavioural tests fails
when its fix is removed (mutants checked). Offline suite: 1027 passed, 9 deselected; ruff, ruff
format and mypy clean. This was the cycle's second and last round, so these fixes are **not
re-reviewed**.

| ID | Fix | Test |
| --- | --- | --- |
| F1 | Option (b), with the outage budget instead of `Reschedule`. `_resolve_via_metadata` resolves under `wait_deadline(RESOLVE_WAIT_S = 60)`. A `rate_limited` from OpenAlex, whether its own refusal or a stored pause, raises `Outage("rate_limited", …, delay ≥ 60 s)` and does not fall over to Crossref. The job goes back in the queue with the outage back-off (at most 600 s between attempts, `outage_max_attempts`), so it is bounded, unlike `Reschedule`. It is not counted against `max_attempts` either, which a day's spent budget would exhaust. The worker is no longer held for the pause, and `fetch_paper(wait=True)` returns within its `wait_timeout_s`. The ADR note and `operations.md` now state what the code does | `test_the_worker_waits_for_a_paused_openalex_as_an_outage` (stored pause: no probe, no sleep, no Crossref; own refusal: no Crossref) |
| F2 | Before each attempt, `get_with_retry` checks whether the call's deadline has already passed. If it has, it raises `timeout: not sent: this call's time limit passed during its earlier requests`, so `SlotTooLate` means only a queue. The messages say "this call's" limit, not "this search's" | `test_a_time_limit_spent_by_earlier_requests_is_a_timeout_not_a_queue` (the R3 sequence) |
| F3 | `service._agent_provider(lib, name)` builds every provider for an agent-facing call, with the owner's contact and `per_source_timeout_s`. `search_online` and `get_related_papers` both use it, so OpenAlex references and citations now carry `mailto` | `test_agent_calls_build_providers_with_the_contact_and_the_request_timeout` (also covers round 1's F4 plumbing) |
