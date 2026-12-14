# Response to review round 2 (gpt-6.3-astra, 8bdd052)

Review: `reports/DOING/code_review/gpt-6.3-astra_8bdd052_261214-1323.md` (verdict: request changes).
Author: claude-opus-5-5. This was the second and last review round that AGENTS.md allows, so no
third round was requested. Every high and medium finding and every low residual was fixed and
verified by the author. One part of M10 (raw listings) is deferred; see Residuals. The new
regression tests were run against the source of 8bdd052: 21 fail there, each for the reason it
targets. The three controls (single-line citation, paginated listing, a single split row read left
to right) pass on both trees. The transfer tests for a punctuated pin and nested ids fail against
the 8bdd052 script. Regression
tests: `tests/unit/test_critical_path_review_r2.py` (24 cases) unless noted. Offline suite after the
fixes: 857 passed, 3 skipped, 9 deselected; `ruff check` and `ruff format --check` clean on
`src tests scripts`.

## High

| ID | Disposition | Change | Tests |
|---|---|---|---|
| R2-1 | fixed | The quote and bracket patterns accept soft line wraps inside a citation bracket (`_SOFT`: any character but brackets, or a newline not followed by a blank line). The bracket is read with wraps as spaces at unchanged offsets. Every identifier in a quote bracket gets its own tail pins. The first identifier is checked; the others are registered as selectors, so their pins are validated, and the quote is the strict kind `quote_source_ambiguous`. A prose pin is a sequence (`, version_id=…, version_id=…`, wraps included), so a malformed or conflicting second pin is no longer dropped. | wrapped vs single-line misquote through library, `audit --checkpoint` (exit 1), confirming save and the stored occurrence; a pin on the continuation line (`unknown_version`); a multi-source quote (`quote_source_ambiguous` + `malformed_pin`, save refused); prose pin sequences (`malformed_pin`, `conflicting_pins` across a wrap) |
| R2-2 | fixed | Normalization v3 (`regions-up-gutter`, new generation). The child splits each row at a horizontal gap wider than 0.8 font sizes and twice the line's typical word gap (always beyond 2 font sizes). Lines on one baseline that do not overlap form one row. A row with two parts of ≥3 words is columnar. Columnar rows at most 3 rows apart with gutters aligned within one font size form a run (columns printed row by row). A run is cut at every gutter and around every row, and one-sided rows near a run that do not overlap their neighbour also start a region. Text on the two sides of a gutter is never one region. A single split row (run-in heading, equation and number, running header, numeric table row) is read left to right, as PDFium order, PyMuPDF and RAGFlow read it. The first variant cut around every split row: on the Muon gate it lost run-in headings, numbered equations and the running header (55/60, one PDF at 75 % < 80 %), so it was narrowed to runs. Against v2, the v3 borders on the five Muon PDFs fall only in tables (14 pages); none was removed. Not deployed, so no positives from v2 builds exist in production; the operations note says that `verified` rows from a v2 build are never revisited. | your reproduction (row-major, 1.0 em gutter) through native chunks, `save_evidence` and a checkpoint with a two-chunk index (strict `not_found`, save refused); blank cells inside the columns; run-in heading and numbered equation stay verifiable; gutter sweep on the fixture: every row split from 1.0 em (LaTeX's default column separation at 10 pt); at 0.8–0.9 em a row with wide word spacing can stay joined |
| R2-3 | fixed | `retrieval._list_chunks` completes only with one stable total, no repeated chunk id, no empty page before the total, and as many chunks as the index row's `chunk_count`; otherwise `chunk_list_incomplete`. `quotes._consult` reads every advertised index of a cited version in a checkpoint before any early return, including for an excerpt too short to verify (still `unverifiable/excerpt_too_short`, now with the read counted). A listing without text is `index_no_text`. | early empty page, repeated chunk ids, short excerpt with a 503 listing (incomplete, one read), paginated control of 156 chunks (complete, two pages of 100) |
| R2-4 | fixed | `audit._pin` matches an arXiv label only against editions with `source='arxiv'`. A pin to a DOI edition under an arXiv label is `contradictory_pin`, with `version_source`. `resolution_facts` includes the source. A DOI edition stays addressable by its own identifier. | DOI-only v1 vs `arxiv:…v1` (`pending/pin_not_archived`), pinned (`contradictory_pin`, source doi), DOI selector verifies |
| R2-5 | fixed | `pinned_dossiers` uses the audit's own extraction (`audit._pins`, punctuation stripped). Paper and version ids inside every copied `*_json` column are mapped to the destination's (32-hex tokens that are source ids; other hex values are untouched). Reviewed text is never rewritten. | `tests/unit/test_m3_transfer.py`: bracket, prose with a final period, wrapped bracket (all refused before writing); destination citation details and audit results contain no source id |

## Medium

| ID | Disposition | Change | Tests |
|---|---|---|---|
| R2-6 | fixed | `IndexCache.native_observed` records the generation and publication time of each native entry a check used, and the audit result carries it. `save_dossier` with a checkpoint verifies, inside its write transaction, that each is still served (`native_text.served`: one small manifest read, no hashing). `native_text.revoke` renames under the registry write lock, so a withdrawal precedes the validation (refused) or follows the commit. | revoke between the native hit and the commit, with and without republishing the same build (`stale_checkpoint`) |
| R2-7 | fixed | `RagflowClient._call` streams the response with the remaining time as its timeout, checks the absolute deadline per piece, caps a response at 64 MiB and always closes it. A trickle cannot outlive the budget, and the listing thread ends with the call. `Hay.find` takes a token window that bounds the scan, and `_chain` searches each later part only within its 60-token window. The checkpoint summary marks an audit whose local work ended after the deadline as `deadline_exhausted` (refused at finalization). | three trickling checkpoints leave no `chunk-listing` thread; overrun after the last read is incomplete and the save is refused; frequent first part + absent later part: 0.24 s (8.1 s on 8bdd052); window unit check |
| R2-8 | fixed | Native text without chunks is `native_no_text`: a source attempted, not examined, so there is no checked version. It is recorded in `sources` with its generation and gap pages, and audit occurrences persist `sources`. The index can still clear the quote. | scan: local-only `pending/native_no_text`, `checked_version_id` null, occurrence `sources`; real index hit verifies with only the index examined and a complete checkpoint |
| R2-9 | fixed | `record_search_receipts(receipts: list[Any])`: items are validated one by one by `record_many`. `record_research_review` uses `StrictBool` for the three flags and `StrictInt` for `scouts_used`. | through `fastmcp.Client.call_tool`: mixed batch (1 recorded, 1 indexed error); `"yes"` and `1` rejected for each flag, `"1"` for `scouts_used`; `true` accepted |

## Residuals and low items

| Item | Disposition | Change | Tests |
|---|---|---|---|
| H6 residual | fixed | An equally strong write is skipped unless state, check time **and** the stored detail are unchanged. | concurrent `ragflow_unavailable` in the same second survives |
| M6 residual | fixed | `_load_generation` rejects a manifest that is not an object with a page list (no `AttributeError`). | manifest `[]`: not served, status `missing`, backfill requeues, checkpoint pending |
| M10 | partly fixed, rest deferred | Memos are bounded by count (8) and by token index bytes (64 MiB, the newest document always kept). The per-version listings stay for the whole run: they are what makes "one listing per version" hold, and dropping them would mean re-listing (a remote call) and could change a result mid-audit. Grouping checks by version and releasing after last use is a refactor, deferred as low severity. | byte budget evicts below the count limit; existing memory tests |
| Muon gate | fixed | Every archived PDF of the pilot registry is the expected inventory; missing inputs are listed; a PDF counts only with ≥10 samples; `complete` needs all. Null rates are excluded from the minimum. The script now writes the redacted form itself (positives as BLAKE2b-64, misses as 160-character prefixes). | live re-run below |
| Latency script | fixed | Release, stop and join are registered on the exit stack as soon as the index thread starts. | live re-run below |
| Downloads | unchanged | (fixed in round 1) | |
| Simplification 2 | done | The review packet names the edition of each excerpt (versioned arXiv link or source and label, plus the version id). | v1 and v3 excerpts distinguishable |
| Simplification 3 | done | One transaction-aware review-link helper (`research_reviews.link_in`, `review_inputs`) is used by `save_dossier` and `link_review`. `_latest_confirmed_pair` streams its rows. | release-B and review tests |
| Simplification 1 | partly | Citation parsing has one bracket reader with soft wraps, used for quotes and selectors, and transfer uses the audit's pin extraction. Required versions are consulted before matching (R2-3), and the native and index ledgers are recorded separately (`observed`, `native_observed`, `incomplete`). There is no single consultation object. | |

## Live gates after the fixes

- Gate A, Muon (seed 20261214, same sample as round 1): 59/60 = 98.3 %, min per PDF 91.7 %,
  page agreement 100 %, all five PDFs present. The only miss is the same figure-axis sample as
  before. Positives on 2502.16982v1 p2 (running header, numbered equation, two body sentences) and
  2509.02046v3 p8 were checked on rendered pages. `reports/critical_path_gate_a_muon.json`.
- Gate A, latency (108-page PDF, 20 trials): extraction p95 0.65 s (0.40 s before gutter geometry;
  target 2 s), cached page read p95 9.8 ms, intake to first positive p95 0.74 s (hung upload) and
  0.80 s (refused), batch of 5: last item 3.51 s, index lane drained 36/36.
  `reports/critical_path_gate_a_latency.json`.
- Not run, as before: real RAGFlow checkpoint and page coordinates (RAGFlow unreachable), the live
  Gate B agent comparison (owner approval needed, as it redoes finished work), the Gate C Scout
  pilot.
