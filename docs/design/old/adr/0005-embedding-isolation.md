# ADR 0005: The embedding runtime is isolated from the development checkout

Status: accepted (review round 1, finding 10)

## Context
The first deployment mounted the development `.venv` and `src/` into the embedding container.
A `uv sync`, a dependency bump or an edit to `embedding/model.py` therefore changed the vectors a
running index was queried with, *without* changing the dataset fingerprint (which only covers the
model revision, dtype, pooling, normalisation and instruction versions). Mixed vector spaces fail
silently: retrieval just gets worse.

## Decision
1. `services/embedding/` holds an exact-pinned project (`uv.lock`) and its own `.venv`; that venv
   is what the container mounts (read-only).
2. The adapter source is copied to `$LIB_STACK_DIR/embedding-src` by `scripts/stack.sh
   freeze-embedding` (with a BLAKE2b manifest); the container mounts that copy, not the checkout.
3. A golden-vector check (3 fixed probes, recorded once with `scripts/embedding_golden.py` or
   `LIB_EMBED_GOLDEN_WRITE=1`) runs at startup and on `/healthz?deep=1`. Cosine < 0.999 (or a
   golden file recorded for another fingerprint) gives status `drift`. The guard is enforced
   **where the vectors are produced** (review round 2, finding 2): the adapter answers `503
   embedding_drift` on `/v1/embeddings` and `/internal/encode`, so RAGFlow parses fail visibly
   (`parse_failed`, retryable) instead of succeeding into the wrong space, and `/healthz` returns
   503 so the compose healthcheck turns unhealthy. The library also refuses
   (`Library.current_fingerprint()` raises `embedding_drift`), and an index job re-checks the
   runtime once more before it marks a finished parse `indexed`. A missing golden file is
   `unverified`: it still serves, and `doctor` warns. The golden directory is mounted read-only
   except on the one deliberate first start (`LIB_EMBED_GOLDEN_WRITE=1`).
4. Library versions (torch, transformers, sentence-transformers, CUDA, GPU, adapter source digest)
   are reported as an informational `runtime` object, deliberately *not* part of the fingerprint:
   existing datasets stay valid, and the golden vectors, not version strings, decide
   comparability.

## Verification (2026-12-09)
The golden file was recorded from the service the corpus had been indexed with; the isolated
runtime then reproduced it with `min_cosine = 1.0` and the same `fingerprint_id`
(`8c0eb0b4d1ae08ab9c1f47844fbad52a`). Drift detection is unit-tested with a fake encoder
(`tests/unit/test_embedding_drift.py`).

## Related recovery rules (round 2)
- A restart of the embedding service or RAGFlow is an *outage*, not the paper's fault: index jobs
  retry with capped exponential backoff (<= 10 min) for `library.outage_max_attempts` (40, about
  6 h) and are not charged to the ordinary retry budget. Polling a running parse does not call the
  embedding service at all; the fingerprint/drift check happens at upload, parse start and before
  `indexed`.
- A job parked after the outage budget is revived by asking again (`fetch_paper`) once
  `library.refetch_failed_after_s` has passed, provided its error was a dependency error
  (`TRANSIENT_INDEX_ERRORS`); genuine parse failures are never auto-revived.

## Consequences
Upgrading torch/transformers is a deliberate act: change the pin, re-lock, restart, read the
`golden` result. If it drifts, either revert, or treat it as a new vector space (new dataset +
reindex). The extra `embedding` optional dependency group in the root `pyproject.toml` is only for
local GPU tests and scripts; it no longer affects the service.
