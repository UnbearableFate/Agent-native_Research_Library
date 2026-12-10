# Response to the cross-family skill review, round 2 (`gpt-6.2-sol_skill-c44ac0c_261210.md`)

All 22 findings were accepted. The fixes are in skill commit `f5ae9f3` (branch `m3-library`) and,
for R2-08, a small library change: `audit --all` now prints which text a quote was checked against.

| ID | Fix |
| --- | --- |
| R2-01 | A `RUN_TAG` is also taken when a run directory with that prefix exists; a resumed run uses the tag in its `brief.md` |
| R2-02 | WebSearch records carry the perspective, query, date, window and outcome (failed / no hits / which papers); failed WebSearches go into `overview.md` |
| R2-03 | Refresh replays only the task prefixes the revision lists under a new "检索任务" header line (its own run and the prefixes of the revision it was based on); deduplication is by query text and window. A's RQ1 dossier carries the same header and is reused only when RQ1 and `DOMAIN_A_SCOPE` both match |
| R2-04 | Incremental results are bounded to (old cut-off, new cut-off]; backfill retries keep the original window and the new cut-off; every intake path, version updates included, respects the new cut-off; remaining gaps are written into the new inventory |
| R2-05 | Snapshots go to `<RUN_DIR>/inputs/`: inputs, not deliverables, outside the delivery audit |
| R2-06 | Seeds are retired only after a confirmed revision exists in the library actually used (not a test library), in the template and both profiles. The LLM threshold note no longer speaks of token savings and asks to check the paper's definition of speed-up |
| R2-07 | Every prescribed audit command uses `--all` (per-reference facts); `--json` when per-paper read scopes are needed |
| R2-08 | A quote verified against `stored abstract` is MINOR (drop the page or wait for the full text). The library's `audit --all` listing now shows the basis (`verified (stored abstract)`), with a test |
| R2-09 | An empty read scope means "no `read_paper` record"; the inventory says 仅摘要 only when the abstract was actually read, else 未读 (not evidence) |
| R2-10 | The F1 handoff passes the scout's local and online candidates, kept on the idea cards; the ledger supplies queries and source outcomes |
| R2-11 | The attribution table points to the one per-file mapping in "交付前" |
| R2-12 | The project label is validated before the first MCP call; an empty or over-long result gets a stable, recognisable alias recorded in `brief.md` and reused from earlier briefs |
| R2-13 | The baseline row separates what each paper documents (parameter groups only for WDDQ; EMA only for Cosmos) from the controls the profile proposes; negative findings are bounded to the 25 papers and that day's searches |
| R2-14 | The threshold note states each result with its metric and setting (image MMDiT FD-DINO at equal steps; intermediate loss for the wall-clock comparison; CelebA-64 MARS-M paired FID); the second-hand Wen citation is gone; the thresholds are proposals for the owner |
| R2-15 | P1 is priced from a run matrix: up to 4 branches (candidate, both base families, sham), 6 tuning runs at the small size and 3 at the large, plus 3 fresh confirmatory seeds per branch and size: about 500 H100-class GPU-h by linear extrapolation from WDDQ, to be recomputed in 5e after P0a. Tuning runs never count as confirmatory seeds |
| R2-16 | The autoencoder is a fixed pretrained one (or trained once, shared, counted once); the L4 multiplier is gone; conversion uses throughput measured in P0a on the brief's hardware |
| R2-17 | Final quality is compared only at the end of a full schedule; time-to-target reads preregistered intermediate evaluations from complete runs (cadence, EMA policy, target, censoring fixed in advance). P0b evaluates FVD at preregistered intervals, so both endpoints are measurable |
| R2-18 | The factor a hypothesis changes is the treatment (clipping, β, …); only factors it does not change are held fixed; non-optimizer changes are split off. Noise-level-conditioned updates are not declared equivalent to loss weighting; the loss-weighting variant is a sham unless equivalence is derived |
| R2-19 | Each invariance states its conditions (whole-stream positive scaling; ε, clipping and precision for Adam; for forced weight normalization, decay becomes an effective step-size change). The EDM2 EMA observations move to a new "已知的敏感度和交互" section that cannot eliminate ideas |
| R2-20 | The public implementation and data access are verified during screening (F3, 5e); step 7 only freezes the configuration |
| R2-21 | The controllability evaluator, inputs and threshold are fixed per dataset before selection (VPT IDM F1/L1 for Minecraft; Δt PSNR or a stated evaluator otherwise); datasets without one are not used for P1 |
| R2-22 | Units and settings are kept (Schaipp: per-epoch time on a 22.9M PDE U-Net; Bolatov: per-step wall-clock on the CelebA-64 U-Net); MAGI-1's interventions are Softcap and the longer warmup; Cosmos's smaller video gradients are labelled as its explanation |

This was the second and last round of this review cycle. The profile still awaits the owner's
confirmation (minimum meaningful effect, caps, endpoints, fairness rules); after it, the confirmed
profile and these fixes get a fresh cross-family cycle.
