# Response to the cross-family skill review, cycle 3 round 2 (`gpt-6.2-sol_skill-f7c9699_261211.md`)

All 6 findings were accepted. The fixes are in skill commit `53a2bc7` (branch `m3-library`). This was the last round of
the cycle, so these fixes are not re-reviewed.

| ID | Fix |
| --- | --- |
| C3R2-01 | The redo scout for an unfinished perspective runs under its own `task_id`, `<RUN_TAG>/survey-b/<perspective>-backfill`. It is told to search each frozen window in full and not to resume from `last_full_run`. Closure is checked against that task's ledger entries only |
| C3R2-02 | The scout maps the queries it ran to each keyword pattern and window. A failed source or an unreliable filter with an exact query becomes an ordinary gap. A pattern or window with no query run stays "视角未完成", with that part of the assignment |
| C3R2-03 | The scout reports `search_online`'s `unsupported_filters`. A window closes only on an answering source that does not report its year filter as unsupported or approximate (OpenReview filters years only after retrieval) |
| C3R2-04 | The shared cost rule in the experiment ladder prices each sham by its actual family and per-step cost, so an overhead-matched sham is priced at the candidate's cost, in both P0 and P1. The printed ranges state their assumption: same-family shams at the family's base cost |
| C3R2-05 | When an external interruption forces a fresh seed, every branch in that pair switches to the new seed, so the runs stay paired. Before the rerun, the cap check counts the runs already spent and all the runs still to do |
| C3R2-06 | P0a also times one evaluation (rollout generation, FVD, the controllability evaluator used in P1). With the planned sample counts and evaluation frequency, this reprices P0b and P1 evaluation |
