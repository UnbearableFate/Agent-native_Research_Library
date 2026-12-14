# Critical-path subsystem review — round 2 (final), 8bdd052

**Verdict: request changes. Do not use this revision for publication clearance.** The original race that lost verified evidence and the original abstract override are fixed. But I still confirmed an indexed misquote by wrapping its citation, verified a false claim across two independent columns with real PDFium, and transferred a confirmed pair whose survey pin was already invalid on arrival. These are offline failures, not questions for the outstanding live gates.

**Scope and checks.** `critical-path`, `569c32f..8bdd052` (54 files, +9,186/−461), including the changes since `1344272`, the round-1 report and response, and the shipped contract and gates in `docs/design/doing/research-skills-critical-path.md`. Root: `/home/yu/workspace/Agent-native_Research_Library-critical-path`. Bare Python locations below are relative to `src/agent_native_research_library/`; other locations are relative to the root. All lines refer to `8bdd052`.

- Traced definitions and callers with CodeGraph on a temporary HEAD archive (113 files, 3,180 nodes, 10,600 edges), inspected the diff, SQL and surrounding paths. Ruff `check .` and `format --check src tests scripts` passed. Offline pytest `-q -m 'not live and not gpu'`: **830 passed, 3 skipped, 9 deselected** in 84.93 s, including the round-1 regressions.
- Additional probes used disposable homes/registries, repository fixtures, real local PDFium extraction, fake indexed documents, an in-process FastMCP client, a loopback HTTP stub and controlled interleavings. No production or pilot access, live services, code changes or commits. Gate numbers below are the author's reported results, not new live measurements.

## Architecture and ownership

The split is sound: intake owns binding immutable bytes to a source version; the registry owns jobs and leases; the child extracts derived data, not a new version or index state. Dedicated local and index workers can progress independently. Reads own read observations, not quote checks. `quotes.IndexCache` and `check_in_version` feed both fresh audits and monotone novelty evidence. Dossier save audits outside the write lock and checks dependencies, heads and consent inside it. The normal exact-confirmed-survey write and snapshot pair reads are strong parts of the change. The skills correctly tell the host to pin reads, keep draft checks local, stop on failed checkpoints and repin after approval.

The remaining failures cluster at handoffs. The audit infers which checks were required from what its regexes recognized, and infers completion from the absence of recorded failures. A derived-text hit becomes durable without proof that its words were contiguous or the entry was still approved. Transfer and MCP independently reinterpret inputs already governed by library rules. The tests cover many individual states but miss these combinations.

## High severity — publication and identity

### R2-1. A line wrap can remove the entire quote check; additional pins disappear in recognized citations too

**Location:** `audit.py:50–53, 82–87, 263–278, 516–549, 671–692, 735–750`; `cli.py:483–487`; `dossiers.py:262–284`; `skills/deep-research/SKILL.md:35,41`.

`_QUOTE` allows a line break **before** `[` but neither it nor `_BRACKET` allows one inside the bracket. A failed match leaves a plain mention, not a quote obligation. Even for a recognized quote, `found[0]` is the only selector kept, `_tail_pins` stops at the next ID, and the entire bracket is excluded from mentions. In plain prose `_ADJACENT_PIN` captures just one token.

**Reproduced:** With the indexed v3 fixture, `F.ABSENT[0]` in `"…" [arxiv:2402.12345v3, p. 1]` failed CLI checkpoint with exit 1 and `not_found`. Inserting a newline after the comma yielded `quotes={}`, zero index reads, `complete=true`, and a successful confirmed save. Putting `version_id=` plus 32 `f` characters on the continuation line also passed CLI and confirmation. In a single-line `"<present>" [arxiv:2402.12345v3; arxiv:2402.12345, version_id=zzz, p. 1]`, only v3 survived and confirmation succeeded. Plain `arxiv:2402.12345, version_id=<valid>, version_id=zzz.` also passed. The helper-only test at `tests/unit/test_critical_path_review.py:183–190` does not exercise quote-span suppression.

**Impact/fix:** Ordinary Markdown reflow changes whether the publication gate runs. Parse citation spans once, preserving offsets across soft wraps, and assign **every** ID and its entire adjacent pin sequence. If multi-source attribution or a quote-like span cannot be audited, report a strict syntax/ambiguity error rather than downgrading to a mention. Test these through CLI, confirmed save and stored occurrences, with the single-line control.

### R2-2. Format 2 still verifies text assembled across a gutter, reversing the result

**Location:** `native_child.py:94–129, 188–203`; `native_text.py:185–208`; `quotes.py:119–145, 594–625, 665–675`; `novelty.py:589–594`. Fixture contrast: `tests/native_fixtures.py:161–180`.

`regions` considers the first glyph of each line and splits on an upward jump. It cannot see two columns emitted in alternating left/right order on the same baseline. The new hard matcher borders work **if a break was emitted**. The fixture draws the entire left column before the right, giving exactly the vertical reset this heuristic detects.

**Reproduced:** Generated a one-page PDF with the fixture canvas/font, a vertical divider at x=300, text at x=45 and 335, 10 pt, baselines 720, 706 and 692. Drew each row left then right. The first two rows were:

| Left column | Right column |
|---|---|
| On the test split our method | improves accuracy dramatically. |
| does not improve accuracy. | This also reduces memory use. |

PDFium emitted each row as one line, and `NativeText.chunks()` emitted one region. `On the test split our method improves accuracy dramatically` became **verified** in novelty evidence. A complete index with one coherent chunk per column correctly missed it; audit emitted only `quote_source_disagreement` and the confirmed save succeeded. This is not an ellipsis, page-header ambiguity or a disagreement over scientific meaning: the claimed sentence crosses a drawn rule and omits the left column's negation.

**Impact/fix:** A permanent positive can override a correct negative. Derive boundaries from within-line glyph/run geometry as well as vertical transitions, including large horizontal discontinuities, repeated gutters and ambiguous line continuations. Where continuity cannot be supported, preserve the readable text but decline the native match. Bump the generation and inspect any positives created with affected builds; backfill does not revisit `verified`. Test row-major and column-major drawing orders through both consumers.

### R2-3. A checkpoint can still certify a demonstrably incomplete or entirely unconsulted index

**Location:** `ragflow.py:331–347`; `retrieval.py:407–429, 575–595`; `quotes.py:442–492, 567–574, 626–640`; `audit.py:720–721, 735–750`.

The new incomplete-map update correctly precedes interpretation of hits, but `_list_chunks` stops on an empty batch or reaching the latest reported total and then discards that total. It tests only the raw row count against the registry. There is no check for repeated chunk IDs. Separately, `check_in_version` returns before `lookup` on a short excerpt, so no consultation is registered at all.

**Reproduced:** Used an image-only native PDF and a registered two-chunk index with the quote in chunk one. (a) Returned both chunks with remote `total=3`, then `([], 3)`. (b) Returned the same first chunk with the same `id` twice, `total=2`. Both produced `complete=true`, one listing, no problems and a successful confirmed save. (c) With a listing stub that would raise 503, `"Wrong method" [arxiv:2402.12345v3, p. 1]` returned non-strict `excerpt_too_short`, **zero** reads, complete checkpoint and successful confirmation. A short excerpt should remain unverifiable; that is not evidence that an advertised index was consulted. The original 503 and short-*count* regressions now fail closed as intended.

**Impact/fix:** Partial reads can also yield conclusive negatives or `full_text` coverage. Require a stable, consistent total, actual end-of-list and unique chunk identities consistent with the stored count; reject early EOF, repeated pages and conflicting counts as incomplete. Track required indexed versions independently of match eligibility, and require a completed consultation for each at finalization. Preserve the 15-character rule and non-checkpoint positive-first semantics. Test the three cases and a normal paginated control.

### R2-4. An arXiv revision can be verified against a DOI edition with the same label

**Location:** `audit.py:292–326, 439–463`; `survey_intake.py:429–455, 475–490`; `registry.py:472–486, 546–575`.

The registry identifies a source version by paper, **source** and label, then digest. Audit tests only the label, both when resolving `vN` and when checking agreement with an explicit ID. Paper-level alias ownership does not establish that two publishers' `v1` artifacts are the same revision.

**Reproduced:** Upserted a paper with aliases `doi:10.5555/abc123` and `arxiv:2401.00001`, then submitted a PDF via the DOI URL only with `version_label=v1` and ran the local lane. The sole archived row was `source=doi, version_label=v1`. A quote pinned to `arxiv:2401.00001v1` resolved as `pinned_label`, verified natively and confirmed. No arXiv edition had been archived. Conversely an unrelated DOI v1 can make a genuine arXiv v1 appear ambiguous.

**Impact/fix:** A0's no-substitution guarantee fails even with a perfectly parsed pin. Resolve arXiv labels in the arXiv source namespace or via an explicit, validated edition-equivalence record. Apply the same rule to label-plus-ID agreement and include source in the transactional resolution facts. A DOI-only artifact remains addressable by its own ID; a missing arXiv edition stays unresolved, not verified.

### R2-5. Transfer still copies broken pins and preserves confirmation

**Location:** `scripts/m3_transfer.py:501–531, 577–610, 702, 745–776`; `audit.py:247–253`; `dossiers.py:89–128, 500–528`. Compare `tests/unit/test_critical_path_review.py:143–159` with `tests/unit/test_m3_transfer.py:249–272`.

Audit strips closing punctuation from a token; `pinned_dossiers` full-matches the raw capture. The period in a normal reference entry is enough to bypass preflight. SQL foreign keys are remapped but immutable text and nested JSON identifiers are not. Post-copy reporting is too late.

**Reproduced:** In the transfer fixture, saved a confirmed survey ending `## References` / `[1] arxiv:2402.12345, version_id=<source ID>.` and confirmed an inventory pinned to it. Source audit: one pinned selector, zero strict problems. `pinned_dossiers` returned `[]`; the full transfer succeeded. Destination `get_dossier` reported strict `citation_pin_invalid: unknown_version` on the survey but **`confirmed_pair`** on the inventory. Even the fixture's ordinary unpinned quote had the new SQL `version_id` alongside the old `occurrences[].checked_version_id`.

**Impact/fix:** A published pair can direct consumers to a non-existent local version. Share audit's canonical pin extraction with both plan and copy, cross-check stored selector details and abort before writes. For transferable citations map structured IDs consistently or explicitly namespace immutable source provenance separately from destination IDs. Never rewrite reviewed text under its original digest. Include punctuation, a confirmed pair, nested IDs and replay in transfer tests.

## Medium severity — concurrency, bounds and API contracts

### R2-6. A withdrawn native positive can still authorize a new confirmation

**Location:** `native_text.py:697–711`; `quotes.py:419–437, 594–626, 665–675`; `audit.py:439–475`; `dossiers.py:314–332`.

**Evidence:** From the fake listing callback, invoked `native_text.revoke` after a real native hit and before returning a complete same-version index miss. Revocation returned the generation it withdrew. Save then committed `confirmed=true` with a disagreement warning; immediate re-audit returned strict `quote_not_found`. The new selector/index checks see no registry change. As a control, importing conflicting v3 bytes from the same callback now correctly raises `stale_checkpoint`.

**Impact/fix:** Operator withdrawal of a bad entry cannot fence a pending publication. This is distinct from retroactively invalidating saved evidence on cache loss. Track an approval/revocation epoch for native generations used for clearance, synchronize revocation with final validation, and reject a withdrawn dependency before insert. Keep hashing and network work outside the write transaction. Test revoke between hit and commit, including republishing the same build.

### R2-7. A timed-out listing keeps running; local matching can overrun the deadline and still clear

**Location:** `retrieval.py:371–405`; `ragflow.py:93–115`; `library.py:69–80`; `mcp_server.py:44–48`; `quotes.py:119–131, 200–219, 439–470`; `audit.py:735–750`.

**Evidence:** Three sequential 200 ms checkpoints against the regression suite's one-byte-per-50-ms loopback stub returned correctly incomplete. After another 400 ms **all three `chunk-listing` threads and their server connections were still active**. `join` bounds the caller, not the HTTPX response read. A trickle keeps resetting the per-read timeout; the shared long-lived client can accumulate occupied connections and buffers. Separately, `_chain` searches the entire remaining stream for each next piece **before** enforcing the 60-token window. With a fast fake listing of `repeatedword ` × 16,000 followed by `repeatedword absentending`, the query `repeatedword ... absentending` took **0.505 s** at a 0.150 s test budget and the confirmed save reported `complete=true`. This is a scaled deadline probe, not a 30-second production measurement.

**Impact/fix:** Repeated timeouts consume resources after return, and the promised whole-audit bound is not enforced after the last fetch. Use cancellable, bounded response processing with an absolute deadline and guaranteed close, not an unbounded daemon per listing. Limit each elision search to its legal token/region window, check the deadline during long local work and refuse expired clearance at finalization. Assert both elapsed time and cleanup after repeated trickles and a late positive.

### R2-8. The inspection record still claims a check when there was no usable text

**Location:** `native_text.py:194–208`; `quotes.py:594–623, 636–647`; `audit.py:693–713, 734–735`; `dossiers.py:105–128`.

**Evidence:** `F.image_only_pdf()` yielded no matcher chunks. A local-only pinned audit still returned `pending/native_miss`, `examined=[{source: native, result: miss, …}]`, `checked_version_id=<ID>` and `checked=true`. The gap was visible in transient `sources`, not in the saved occurrence. The queued-job control at `tests/unit/test_critical_path_review.py:680–711` passes because no generation exists yet.

**Impact/fix:** Finishing extraction of a scan changes “not checked” to “checked” without supplying searchable text. Distinguish a source attempted with zero usable text from an examined source; keep the checked ID null unless another source actually searched text. Persist the gap reason and generation separately. Cover image-only, sparse-only and empty partial listings, plus a scan with a real index hit.

### R2-9. FastMCP changes validation semantics before the shared validators run

**Location:** `mcp_server.py:106–120, 557–574, 592–609`; `search_receipts.py:125–168`; `research_reviews.py:174–187, 205–218`; tests `tests/unit/test_release_b.py:55–87, 403–445` and `tests/unit/test_critical_path_review.py:596–618`.

**Evidence:** With the in-process FastMCP client, `[valid_receipt, "not an object"]` failed the whole tool call at `receipts.1` (`dict_type`), instead of recording the valid attempt and returning one indexed error as `record_many` does. In the other direction, with mixed Claude/GPT observations and one Scout, setting all three review flags to integer `1` or string `"yes"` produced `identity=verified, status=completed`. The plain `bool` annotations coerce before `record_review` sees the input. The original `"false"` inversion did **not** recur: it was coerced to false and the unauthorized Scout rejected.

**Impact/fix:** The host can lose the per-item acknowledgement contract or store an attestation that CLI/library validation rejects. Let `record_many` validate individual elements (`list[Any]` with documented item schema), and use strict boolean and count types at the MCP boundary. Test mixed replay and invalid JSON scalar types through `Client.call_tool`, not just direct Python calls. This affects recorded permission, not actual Scout execution.

## Round-1 disposition audit

“Fixed” below refers to the reported failure, not a guarantee about every related path. I ran the regression suite and varied the input or interleaving where noted.

| Round 1 | Result at 8bdd052 |
|---|---|
| H1 | **Partial.** Native hit × 503/short count and index-only partial hit now block CLI/save; complete positive control passes. Contradictory pagination and early return remain (R2-3). |
| H2 | **Fixed.** Pinned abstract-only is pending; complete miss stays strict and confirmation is refused. Unpinned legacy fallback remains (`tests/unit/test_native_evidence.py:555–586`). |
| H3 | **Partial.** Both numeric cuts, sparse negation, literal gap word, cross-page and original column-order cases now pass (`tests/unit/test_native_extraction.py:216–264`). Row-major columns still fail (R2-2). |
| H4 | **Partial.** Original inline, malformed, conflicting single-selector bracket and DOI example cases pass. Wrapped, multi-ID and repeated prose cases fail (R2-1); edition ownership is also incomplete (R2-4). |
| H5 | **Fixed for the reported race.** Repeated actual same-label conflicting intake during listing: `stale_checkpoint`, then `ambiguous_pin` on fresh audit. Withdrawal is a separate missing dependency (R2-6). |
| H6 | **Positive precedence and backlog fixed.** Both write orders pass. With 200 persistent negatives then one native-verifiable negative, publication returned `not_found: 200, verified: 1`. CLI continuation works. **Medium residual:** `novelty.py:621–642` compares equal-rank updates by state and `quote_checked_at`, but `schemas.py:12–14` has second precision. Injected a concurrent pending `ragflow_unavailable` at the real same-second timestamp; the older writer overwrote it with `native_miss`, losing `_backed_off`'s signal (`novelty.py:737–746`). The test at `tests/unit/test_critical_path_review.py:248–282` uses 2099. Compare the original detail too or use a row revision, and test identical timestamps. This does not downgrade positives. |
| H7 | **Partial.** The caller now rejects a late final page; inline budgets, HTTPX default and native-miss/outage backoff work in the serial tests. Cancellation and late local work remain (R2-7). |
| M1 | **Fixed for the reported repeat.** Replayed a local-only indexed misquote with checkpoint and review ID: `audit_failed`, not duplicate success. Stronger successful audit creates a revision; equivalent replay links the review idempotently. Retain a test for concurrent identical writers at the second duplicate exit. |
| M2 / M3 | **Partial.** Queued source and 51 occurrences pass; bare ID transfer is refused. Empty text and sentence-final pins remain (R2-8, R2-5). |
| M4 / M5 | **Fixed.** Long-lived worker keeps the import cap past the local cap with idle peers; lease filters/expiry pass. Child ENOSPC retries and replays; EFBIG and short writes are covered. |
| M6 | **Same-size corruption fixed.** Fallback, repair and no-older-generation tests pass. **Low residual:** `native_text.py:211–232` assumes decoded JSON is an object. Replacing a disposable manifest with `[]` raised `AttributeError: 'list' object has no attribute 'get'` in status, backfill and checkpoint audit instead of rejecting the candidate. Validate the top-level type before `.get`; test fallback and repair with valid JSON of the wrong shape. |
| M7 | **Fixed.** Current and import job IDs/states survive generation change/revocation. Separately resubmitted a conflicting version by existing paper/version IDs: `get_progress` returned `byte_conflict`. |
| M8 / M9 | **M8 partial** at MCP (R2-9); library/CLI reject string flags. **M9 fixed:** label and cutoff tampering invalidate the pair and selection falls back to the earlier valid pair. |
| M10 | **Material improvement, not a byte bound.** Same 1 MiB dense probe: peak RSS 119,296 → 153,092 KiB (round 1: 118,272 → 270,080). A page-3 read touched only page 3. Across twelve 256 KiB dense fake indexes, peak 121,344 → 181,352 KiB; eight memos but twelve raw listings retained. `quotes.py:384–401, 408–437, 490–493` limits memo count, not bytes or raw source lifetime. For large audits group checks by version and release source data after last use; measure multi-version peak under a byte budget. |

### Measurement scripts (low severity)

- **Muon gate — partial.** `scripts/native_gate_muon.py:43–62, 111–112, 139–141, 167–194` separates rendering RNG and counts extraction failures, but drops missing files before setting the denominator and treats zero samples as done. With a synthetic two-row registry, one absent input and one empty reference text, the actual script returned `complete=true, pdfs_missing=[], sampled=0`. Keep an independent expected inventory, list missing inputs, require the gate's ≥10 eligible samples per PDF and handle null rates. This does not disprove the recorded five-PDF 59/60 result.
- **Latency — counters fixed.** `scripts/native_gate_latency.py:184–191, 252–265, 275–298` checks for an upload and snapshots before release. The new setup exception is before the only stop/join calls; the non-daemon index loop can keep a failed run alive. Register release, stop and join in `finally`/`ExitStack` immediately on thread start; test a no-upload run in a bounded subprocess. Drain still forces retries due as disclosed.
- **Downloads — reported scope fixed.** `scripts/gate_c_downloads.py:38–60, 83–92` excludes local imports, labels the proxy and separates measured-paper from global conflicts. The race and scope tests pass. Eight observations are insufficient for the lease decision.

## Simplification, tests and release decision

1. **Use one citation parser and one consultation ledger.** Derive the set of required versions before matching. Record selected, inspected, matched, completely listed, still approved and within deadline separately. Reuse the same normalized selector representation for transfer. Do not infer success solely from an empty error map.
2. **Keep pins visible at handoff.** `novelty.py:1402–1410, 1495–1527` reads versioned evidence but prints one bare paper link and no edition per excerpt. In a v1/v3 probe two verified page-1 entries were indistinguishable. Include a source-qualified label/versioned public link and an unambiguous digest or ID when needed. Add a two-edition packet assertion; a reviewer should not need to guess which revision to open.
3. **Delete duplicated policy where possible.** Consolidate `dossiers.py:438–455` and `research_reviews.py:272–304` into one transaction-aware link helper. Stream `_latest_confirmed_pair` instead of `list(rows)` at `dossiers.py:770`. Keep old unpinned selection only for genuinely unpinned citations. Do not add a scheduler or weaken the exact-revision consent rule to work around these failures.
4. **Release tests:** make R2-1 through R2-5 full-path negatives first, then run the withdrawal, cancellation, same-second, empty-source and real MCP-boundary cases. Keep the zero-network/no-parser spies and positive controls. The reported Gate A latency and page agreement are encouraging, but do not establish continuity or checkpoint safety. Real RAGFlow coordinate agreement and strict checkpoint, the authorized live-agent B comparison, and the stalled-Scout C comparison remain outstanding. **Hold rollout and publication clearance.**
