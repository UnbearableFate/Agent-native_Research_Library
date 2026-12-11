# Response to the cross-family skill review, cycle 3 round 1 (`gpt-6.2-sol_skill-91ef814_261211.md`)

All 7 findings were accepted. The fixes are in skill commit `f7c9699` (branch `m3-library`).

| ID | Fix |
| --- | --- |
| C3-01 | The "视角未完成" gap line also copies the scout's assignment (the perspective's question, keyword patterns and year windows). The redo scout gets that assignment with the original windows extended to the new cut-off (`references/problem-inventory.md`, `references/library.md`) |
| C3-02 | The gap closes only when the ledger shows an answering source for every keyword group in every window. Groups or windows not covered become ordinary gap lines (query, source, interval); a scout that again returns no report leaves "视角未完成" with the assignment |
| C3-03 | Step 2 dispatches one scout per perspective only for a full survey. A refresh replays the recorded searches, backfills the previous gaps, and sends a scout only for an unfinished perspective. The README says refresh also backfills the recorded gaps |
| C3-04 | The P1 table states its assumption: shams of the candidate's family, at that family's base per-step cost. Screening and the P0a recheck price each sham by its actual family and per-step cost, for example an overhead-matched sham at the candidate's cost |
| C3-05 | The extended baseline runs as many seeds as the confirmation runs (default 3), paired with them. With n confirmation seeds, a branch costs 5 + n runs and the extended baseline n runs, and both are recomputed |
| C3-06 | The 8% evaluation allowance covers FVD and controllability, and controllability's cost is recomputed after P0a. Reruns after an external interruption are not in the table: if a rerun would take P1 past `P1_CAP`, the run stops for the user |
| C3-07 | The controllability guardrail applies to P1 and to any later comparison that generalizes P1's result, such as the larger scale in P2, under the same preregistered protocol |

Not changed: the pilot's confirmed inventory (revision 2) was written before C3-01. Its two stopped perspectives (`methodology`, `applications`) have no gap line, so the refresh run cannot redo them. This known defect was confirmed by the owner as is.
