# Prefill review response — 635b0d1

Scope: [first review](claude-opus-5-5_635b0d1_261215-0902.md). The reviewer acknowledged the proposed resolution of M1; the follow-up implementation and tests were checked by the author, not independently re-reviewed.

## Medium findings

- **M1:** New work stays closed on stop or expiry. Completed, charged transfers remain visible as `pending_files`. With explicit operator approval, `drain` reconciles only already-staged file intents, not new grants or downloads. It checks mutable screening, pressure and content identity. Both stop and expiry, non-admission by default, repeated drain and refusal to reopen are covered by `test_late_transfer_needs_explicit_drain`.
- **M2:** Closing a transfer and granting intake are separate decisions. A screening conflict can defer a successful transfer without holding a live slot or misreporting failure. Covered by `test_conflicting_screen_during_transfer`.
- **M3:** Actual spend wins over reservation. Record excess by grant and resource, stop further allocation and leave other outstanding children to be settled. See `test_overrun_is_charged_and_closes_admission`.
- **M4:** Reservations do not run unrelated downstream writes. Errors during reconciliation after the durable command explicitly identify a committed command. Reconcile rather than re-dispatch. See `test_reserve_does_not_replay_unrelated_pending_work` and the lost-acknowledgement tests.
- **M5, M6:** A missing abstract is not a vote. Ambiguous identities are quarantined with provenance rather than rejecting an entire reply; matching candidates in a conflict are withheld. See `test_page_quarantine_and_title_only_sightings` and `test_missing_conflicts_receipts_and_parents`.

## Lower severity and trade-offs

- L1/L2: separate continuation from retry (`page_after`); reject unknown references explicitly. L5: propagate relocation through the committed-command error and keep transient intake I/O deferrals pending, not rejected.
- L3/L4: discovery lists readable compatible runs only. An explicit pin validates the whole chain. This is deliberate fail-closed behavior for now: never infer continuous coverage from an orphan. Fall back to normal research when a pin fails.
- L6: use unique run IDs per project across roots. Progress is matched by unique submission, not inferred from the shared task prefix. No global run namespace is enforced.
- L7: the atomic manifest favors recoverability over very large campaigns. Keep runs bounded; preserve verbatim abstracts from different sources, which can disagree. No large-scale throughput claim.
- L8: inherited routes remain visible. Mark unavailable providers as gaps rather than silently dropping failed routes; start a bootstrap for a different scope.
- L9: intake reuses the library's internal validation and capture routines, not a second copy implementation. Public API extraction and lifecycle cleanup remain follow-up work. The owner retains staged files until durable acceptance.

## Verification boundaries

The author tested the frozen project environment, including the CLI example in an isolated library, both YAML examples, skill links, MCP policy overrides, scripted host traces and real local intake workers. The full source type check has the same 19 pre-existing diagnostics in eight files as the exported 9fdd21d baseline. The reviewer's independent scratch environment differed. Live Scout, service and overnight gates are not certified by these checks.
