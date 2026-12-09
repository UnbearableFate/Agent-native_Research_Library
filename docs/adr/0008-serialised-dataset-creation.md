# ADR 0008: dataset creation is serialised and duplicate names fail closed

**Status:** accepted after the live load/kill test (`reports/P4.md`).

**Context.** RAGFlow v1.1.0's duplicate-name check is not atomic. Three processes bootstrapping the
same dataset at once (an index worker, another worker and a `reindex`) produced three datasets with
one name. `find_dataset` then returned a different one than the registry knew, `reindex` concluded the
dataset was lost and dropped its registry rows, and documents ended up split between datasets.

**Decision.** (1) `Library.ensure_dataset` creates under a cross-process `flock` (per dataset name, in
`<home>/locks/`), re-reading the registry inside the lock; the lock is released by the kernel if the
process is killed. (2) `RagflowClient.find_dataset` raises when more than one dataset has the exact
name instead of returning the first. (3) A regression test makes the race deterministic, with a
control that shows the hazard exists without the lock.

**Consequences.** Concurrent workers cannot create duplicates through this library. A second library
home (or a person using the RAGFlow UI) can still create one; that now surfaces as an explicit error
naming the dataset ids rather than silent data splitting, and an operator deletes the empty extras.
`flock` is advisory and per host; two hosts sharing one registry are out of scope.
