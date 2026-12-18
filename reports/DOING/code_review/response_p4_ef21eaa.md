# Response to the protocol 4 implementation reviews

Reviews: `gpt-6.3-astra_ef21eaa_261217-1539.md` (round 1) and `gpt-6.3-astra_ef21eaa_261217-1622-r2.md` (round 2), both on the uncommitted change over ef21eaa. This cycle is exhausted after round 2, so the round 2 fixes are self-verified only.

## Round 1

| ID | Fix | Test |
| --- | --- | --- |
| 1 High | `screen` accepts a compatible repeat of an edition; operator discovery logs `metadata_conflict` and continues its batch. Round 2 changed the merge to keep the first record (see R2-1) | `test_shared_editions` |
| 2 High | A provider denial is persisted in the transaction that rechecks the stored sources; sync retries only denials whose namespace is now configured | `test_denial_after_source_added` (fails with the recheck removed), `test_delivery_follows_settings` |
| 3 High | `ledger.refresh` replaced by `supervisor.sync`: enrolled runs this host still owns, not cancelled, embedded grants untouched; runs every cycle and before bind and `continue` | `test_delivery_follows_settings` |
| 4 High | Shared guide states the order: no sharing, then a supplied operator handle (also after reconnect), then auto-bind; MCP description and server instructions match | Live runs |
| 5 Medium | `details` items carry `metadata_job` from the metadata acknowledgment | `test_bridge` in `test_retirement.py` |
| 6 Medium | Only the first `details` page computes task-wide accounting and results; later pages resolve one page | `test_500` counts lookups per page |
| 7 Medium | Controlled live harness `tests/scenarios/discovery_live.py`; outcome distinctions stated once in `search-strategy.md` | `reports/protocol4_discovery_live/` |

## Round 2

| ID | Fix | Test (fails with its fix undone) |
| --- | --- | --- |
| 1 High | `screen` no longer rewrites stored facts, so metadata intake fingerprints cannot change and a lost acknowledgment stays recoverable | `test_shared_editions` (the stored record keeps no date) |
| 2 High | `_set` logs `changed` for every update again; only the epoch bump is conditional | `test_two_consumers` |
| 3 High | Kept one meaning for the owner's sources: the providers the host may use, for routes and downloads alike. `start` refuses `--arxiv-query` before enrolling unless arXiv is configured (`arxiv_not_configured`), so no handle is minted for a route that cannot run. Not decoupled: a route that searches arXiv while the owner has not configured arXiv would grant more than the settings | `test_operator_routes_need_arxiv` |
| 4 High | All four entry points state the order instead of an unconditional auto-bind; the MCP description puts no sharing first | Live runs |
| 5 Medium | `sync` reads the settings inside its writer transaction | Not tested at the transaction boundary |
| 6 Medium | The stub uses the production `acquisition` signature, schema and description, a stateful reducer, valid local identifiers and a visible met target (Prefill resumes with 103 relevant against 100). The middleware records arguments, timing and rejection of every call; Codex shell commands are counted. Checks require observed task state, then search, then an accepted novel screen; denial retries are judged by timing | Offline smoke test with the round 1 invalid commands. Rerun of all 14 cases passes; Codex now runs with this tree's skills (a first rerun had read the installed protocol 3 skills and was discarded). `reports/protocol4_discovery_live/` |
| 7 Medium | Indexes `works(run)` and `events(run,kind)`; plans use them (no temp B-tree, no events scan). Existing ledgers get them by rerunning `acquisition install` (documented) | Query plans checked on a copy of the real ledger |
| 8 Medium | Present first authors must share a name word; `Alice Adams` versus `Bob Brown` is a conflict, initials and order variants are not | `test_shared_editions` |

Not changed: `control` and `extend` do not sync themselves; the next cycle does. The migration drill used a read-only copy of the local production ledger and registry in the scratchpad, not fern01.
