# Review: pinned outlines and evidence reading — `20224b2..462bbff`

**Verdict: request changes.** The no-read invariant holds, and the PDF heuristic reproduces the reported caption count. The main blockers are that a supposedly bounded navigation request can return the entire contents of a large heading, and that even a tiny requested window can incur disproportionate work in the server. The reading protocol also needs a safe handoff from physical pages to parser chunks.

Reviewed `critical-path` at `462bbffa6aa403ce6ecbc972a4acc521056daac0`. Source locations below are relative to `src/agent_native_research_library/`; other locations are repository-relative.

## Execution and ownership

`cli.py:216–276` and `mcp_server.py:252–295` pass the mode and locators to one dispatcher. `retrieval.py:581–654` validates the pin against the resolved paper's archived versions. `indexed_document` only consults local metadata. Both outline branches return **before** ordinary text delivery, remote chunk fetching or `_record_read` (`retrieval.py:633,733,865,1031–1048`). They report `unknown`, not `sections`; an unavailable cache does not silently switch sources. No separate wrapper records a read. This matters because `audit.py:369–381` derives project/version scope from actual `read:` observations, not from the returned strings.

The archive owns snapshot text and line boundaries (`text_index.py:52–59,192–232`). PDFium extraction and publication belong to the worker. The outline reads usable cached pages, verifies bytes via `NativeText.page_text`, and retries the next generation on `NativeCorrupt`. `_served` preserves the actual successful build's provenance. `outline.py` owns recognition, document-wide ranking, grouping and windowing, not evidence or persistence. Keeping the whole-document **decision** independent of the requested start is correct; retaining and returning unbounded data is not necessary for that decision.

## Findings

### H1 — High: `max_chars` does not bound even the outline entries

**Location:** `outline.py:277–291,324–339`; `retrieval.py:576–579,603,936–957,971–1000`; `tests/unit/test_outline.py:212–230`.

`window` checks overflow only **if `out` is already nonempty**. This deliberate progress rule assumes a bounded atom. Markdown ATX and setext headings bypass `_heading`'s length check and have no other size cap. With a synthetic snapshot consisting of `# ` followed by 100,000 `x` characters, the pinned dispatcher returned **100,049 JSON characters in `outline` alone** for `max_chars=200`, `next_line=null`, `truncated=false`. Even the 50,000 ceiling does not help. Intake accepts UTF-8 snapshots up to 64 MiB by default (`survey_intake.py:157–185`, `config.py:34`). This is an actual context-budget failure, not merely JSON envelope overhead.

PDFs also exceed small budgets: on the seven permitted papers, 225 of 280 calls at 200 exceeded the limit **even summing just the individual entry sizes**. The largest entry was 1,502 characters (digest prefix `ded9b4ca`, p. 107). At 8,000, the individual sums fit, but two serialized lists exceeded the budget because separators/brackets were not counted. The resume test checks progress and concatenation, not size.

There is a second, independent source of context growth outside the entries. `retrieval.py:879–882,940–955` returns document-wide `gap_pages` twice (`native_text.py:138–151`) plus every gap in the spanned interval. With 2,000 image-only pages, the mock returned `outline=[]`, no continuation, and **100,679 characters for those three lists**. Gap pages are real manifest entries even beyond extraction limits (`native_child.py:290–298,327–329`).

**Fix:** Budget the actual serialized list, cap heading previews before serialization and mark clipping. For a page too large to fit, use an intra-page cursor or a bounded summary with explicit omitted counts. Never simply reject the first entry and loop on the same cursor. Give gap metadata a separate bounded representation (counts and capped ranges with overflow disclosure), without duplicating full-document arrays. Test size **and** progress, including a single giant entry, dense pages and a long gap-only suffix.

### H2 — High: Markdown recognition can stall the server before pagination

**Location:** `outline.py:65–66,258–307,310–321`; `retrieval.py:971–980`.

`_ATX` repeatedly tries overlapping whitespace suffixes as the lazy body advances; `_ANCHOR.sub` can also rescan a long run of spaces from each possible starting position. On Python 3.13.14, `lines('# X' + ' ' * n + 'Y', markdown=True)` took about **9, 37, 146 and 585 ms** at 1,000, 2,000, 4,000 and 8,000 spaces respectively. Setext alone showed the same roughly fourfold growth per doubling (13 to 51 ms at 4,000 to 8,000). These are valid, small UTF-8 inputs. Neither the worker's extraction timeout nor `max_chars` applies to this in-process scan. A late line also affects a request for only the first heading.

Memory is a separate cost of windowing last: 100,000 distinct short ATX lines (788,890 bytes) raised process peak RSS from 22,528 to 109,224 KiB in an isolated probe for just 158 returned rows. Every continuation rebuilds all candidates, position maps, groups and rows. The Gate B PDFs were fast; this is not a claim that ordinary papers are slow.

**Fix:** Parse the heading prefix and trim suffixes with bounded, linear string operations; avoid an unanchored leading whitespace repetition for anchor removal. Limit the inspected preview before expensive processing. For snapshots use a compact first pass for document-level decisions, then emit only the requested rows, or impose an explicit work limit with honest incomplete coverage. Add scaling checks for long interior whitespace and many short headings. Merely truncating in `window` leaves this failure intact.

### M1 — Medium: the new reading procedure crosses incompatible page coordinates

**Location:** `skills/ordinary-research-survey/evidence.md:19`, `skills/deep-research/SKILL.md:22`, `mcp_server.py:271–280`, `retrieval.py:534–539,649–666,698–733,955`.

An outline's `page` is physical even for an indexed version. The guide specifies native reads while waiting, then asks for the indexed table/formula and a same-page native check. Once indexed, even a default follow-up uses parser positions, not the physical locator. The index selector drops positionless chunks, accepts a whole chunk if **any** position matches, then slices concatenated parser text. Neither page nor offset is a cross-source key. The response distinguishes mappings, but the new instructions give no alignment step.

With an in-memory indexed version, the native outline found Table 1 on p. 2. An unmapped Table 1 chunk plus an unrelated chunk positioned on pages 2 and 3 made `read_paper(page=2)` return only the unrelated text and record a sections read. With only the unmapped table, the explicit index call returned `''` and `page_mapping='unknown'` despite a complete listing. This is **not** an outline observation or a claim of a particular live off-by-one error. It demonstrates the failure without assuming any systematic offset. The repository explicitly treats parser page positions as uncalibrated (`docs/design/doing/research-skills-native-search-and-scripted-steps.md:94,112`).

**Fix:** Tell callers to reopen physical leads with `source="native"` regardless of readiness. For tables/formulas, locate the same object separately in the pinned index by caption/label and surrounding row, column or equation context. Treat page equality as a hint, never reuse offsets across sources, and report an unresolved mapping as a gap or use the allowed targeted inspection. Test missing and multi-page positions and the transition to indexed between calls. `tests/unit/test_outline.py:360–364` checks keywords, not this handoff.

### M2 — Medium: one Unicode caption can abort the whole outline

**Location:** `outline.py:32–44,120–125,243–250,294–303`; `mcp_server.py:51–60`.

The case-insensitive regex accepts dotted `İ` and dotless `ı` for `i`, but `_KIND` has only ASCII keys and lookup uses `.lower()`. Both `pages` and `lines` raised `KeyError` on `FİGURE 1: Example summary of all the results`; ordinary `Figure 1:` succeeded. This is not a harmless missed label: recognition runs before windowing, so one such line anywhere prevents navigation throughout the version. The MCP wrapper masks it as an internal error, and cache fallback does not address a parser exception.

**Fix:** Restrict case-insensitive matching to ASCII within the English kind group (`(?ai:...)`), or map recognized alternatives directly to canonical kinds. Test both paths with mixed Unicode and ordinary captions, verifying that unrelated entries still survive.

### M3 — Medium: valid snapshot sections disappear before `line_start` is applied

**Location:** `outline.py:68,210–221,261–269,277–292,307–321`; `tests/unit/test_outline.py:258–310`.

Two reproducible cases are hidden by the simple, unique-heading Markdown fixture:

- `# Baseline`, `## Results[#](#results)`, `# Variant`, `## Results[#](#results-1)` on successive lines yields only lines 1–3. Cleaning anchors makes the titles identical; the PDF running-header deduplicator then discards the distinct line-4 locator. Starting at line 4 returns `([], None)`. **Fix:** Preserve distinct snapshot line occurrences; confine running-header suppression to PDFs.
- A tilde fence containing a literal triple-backtick line flips the boolean to outside; the real closing tilde fence flips it back inside. For lines `~~~text`, three backticks, `# False`, `~~~`, `# Real`, `Figure 1: Real figure`, the only result was line 3 inside the example. An ordinary matched backtick pair works. **Fix:** Track opening marker and length, and close only on a matching, sufficiently long fence with no trailing content. Apply Markdown fencing only to Markdown. Test both cases through line-based resume.

### L1 — Low: concurrent cache withdrawal can return `ready` and no native text together

**Location:** `retrieval.py:637,869–877,903–934`; `native_text.py:279–301,711–735`.

The cheap status lookup and the later candidate enumeration are independent. If revocation renames the generation between them, no candidate is tried, `corrupt` remains false, and `_served` returns the old ready dictionary. Simulating those two lookup results produced `outline=null`, `reason=native_text_not_ready`, both native states `ready` and the old generation. This is misleading recovery guidance, not a leaked read. The older native read path shares this behavior; the refactor did not introduce it there.

**Fix:** Derive served status from the same candidate selection, or explicitly invalidate stale ready provenance on an empty second lookup. Cover withdrawal, same-size corruption with an intact older build, and no intact fallback. Keep ordinary single-page reads lazy.

## Validation and priorities

- Used CodeGraph caller/callee queries for `read_paper`, `_native_read` and `read_snapshot`; the index reported two new and three changed files, so I checked current source, callers and diff directly rather than updating it. Ruff check and format check passed for all five changed Python files; `git diff --check` passed.
- Ran the seven registry-free tests in `tests/unit/test_outline.py` under `uv run pytest -m 'not live and not gpu'`: **7 passed, 7 deselected**. Inspected the remaining tests, including CLI/MCP and observation assertions, without running registry-backed fixtures. Dispatcher probes used only in-memory doubles; no library registry, research-library command, live service or production configuration was used.
- Passed 327 cached page texts from the seven authorized PDFs directly to `outline.pages`: **246 headings, 422 captions** (260 tables, 131 figures, 31 algorithms), 290 page entries. Concatenating the 16 default windows or 280 small windows reproduced the unwindowed results exactly. This confirms counts and stable-input resume, not independent recall, parser alignment or a measured reduction in image use.
- Preserve the early exits and pure recognition boundary. Consolidate duplicated candidate selection/status handling, not the different page-loading policies. Keep the detailed image budget and exceptions in the shared evidence guide; short tool hints should explain the coordinate distinction. No legacy read mode needs deletion. Add a CLI snapshot outline → `--line-start/--line-end` read test and an already-indexed outline test that fails on remote access and verifies zero observations, followed by exactly one real read. Prioritize H1/H2 and the source handoff before another cost comparison.
