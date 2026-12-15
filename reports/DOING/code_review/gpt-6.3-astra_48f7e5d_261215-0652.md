# Review cycle 5, round 2 — pinned outlines and evidence reading

**Verdict: request changes.** The outline is correctly isolated from read accounting and remote retrieval. The worst round-1 parsing and serialization failures are gone. However, a caller's small `max_chars` is still not a ceiling, the corrupt-cache response bypasses gap compaction, and two navigation paths still make it easy to reopen the wrong page. The scan limit also leaves an important input shape uncovered.

Reviewed `critical-path` at `48f7e5d79f349e8a14a3476ae7a1ad990aa0624f`, full range `20224b2..48f7e5d`, with a separate comparison of `462bbff..48f7e5d` against the first review and author response. Locations below are relative to `/home/yu/workspace/Agent-native_Research_Library-critical-path/`; Python module names without a directory are under `src/agent_native_research_library/`.

## Findings

### 1. Medium — Small accepted budgets are enlarged even when whole entries fit

**Location:** `retrieval.py:581–585,608,963–964,1030–1031`; `outline.py:35–39,394–410`; `mcp_server.py:276–279`; `cli.py:216–239`; `tests/unit/test_outline.py:213–227,330–352`.

`read_paper` accepts 200, but `window` independently uses `max(max_chars, 2000)` for the **entire** list. This is deliberate and mentioned in the MCP text, not an arithmetic error. It solves forward progress by changing the budget contract. It applies even when the next item fits and there is no progress problem. The CLI does not explain the change. Both budget tests explicitly accept it.

**Evidence and impact:** For 50 distinct short Markdown headings (`# Test 0` through `# Test 49`), three rows cost 165 characters. A request for 200 returned **35 rows, 1,976 characters**, `next_line=36`. On the seven authorized PDFs, **60/60** windows at 200 exceeded 200 (259–1,997); **56/60** exceeded 1,000 at 1,000. These are just the JSON lists, `ensure_ascii=False`, not metadata or transport overhead. At 2,000 and 8,000 all lists fit and continuation reproduced the entries exactly. The new behavior is bounded by an effective minimum, but not by the caller's accepted maximum as requested.

**Fix:** If 2,000 is a necessary minimum, reject smaller outline requests explicitly before loading the document and describe the supported range on both surfaces. Otherwise pack to the requested limit and use a compact preview plus omitted count for an oversized first entry, or an intra-entry cursor. Do not return an empty window pointing at itself. Test the public boundary at 200, 1,999 and 2,000, including multiple small entries and one oversized entry, for both media.

### 2. Medium — An all-corrupt native cache still returns every gap and can claim a build was served

**Location:** `retrieval.py:642,879–887,901–903,948–960,980–985`; `native_text.py:138–151,212–235,279–301`; `native_child.py:290–298`; `tests/unit/test_outline.py:322,377–394`.

The cheap status uses manifest and file-size checks and includes `provenance().gap_pages`. A same-size replacement passes that check but fails `page_text`. If no candidate succeeds, `_served` overlays `state` and `reason` on the cheap status, and `_native_outline` returns that dictionary verbatim. Only the **success** branch strips `gap_pages`. If the only candidate was an earlier build, `next_action` still says “an earlier build is served” both inside `native` and at the top level.

**Evidence and impact:** With an in-memory 10,000-page manifest, one usable page raising `NativeCorrupt` and 9,999 truncated pages, `_native_outline` returned `outline=null`, `state=corrupt`, **9,999 gap numbers** and a **59,533-character** minimal response at 2,000, including the contradictory earlier-build hint. The intact control was 998 characters with one gap run. The extractor retains entries even past the page limit. The existing forgery test exercises the real hash failure but checks only status and reason after both builds fail. This is an outline error-path leak, not the acknowledged ordinary-read gap duplication.

**Fix:** Project native status into a bounded outline status once, before either return. On corruption keep job diagnostics and a recovery action, not claims that an unverified build was served. Extend the forged-cache fixture with many gaps and an older-only corrupt build; assert no whole-list fields, no served-build hint and no observation. No change to evidence provenance is needed.

### 3. Medium — The candidate cap does not limit line allocation or work on sparse snapshots

**Location:** `outline.py:334–375`; `retrieval.py:1023–1031`; `survey_intake.py:157–185`; `config.py:34`; `text_index.py:52–59,86–96`; `tests/unit/test_outline.py:237–259`.

The old quadratic patterns are fixed. The remaining issue is distinct from keeping the archived body in memory: `text.split("\n")` materializes **every line before the first cap check**, including an unexamined suffix. Blank lines, fenced content and nonmatching prose then cost iterations without consuming the candidate budget. Intake accepts such UTF-8 text up to 64 MiB by default. `line_start` and `max_chars` are applied after recognition, so a small window or a retry pays the full cost.

**Evidence and impact:** On Python 3.13.14, two real headings separated by 4 MiB of newlines took **2.27 s** and raised peak RSS from **23,808 to 58,184 KiB**. Replacing the middle with 1,048,576 two-space lines (3 MiB) took 0.62 s and raised peak RSS from **23,808 to 78,652 KiB**. Both returned two rows and `stop=None`. Even with 50,000 candidates at the front, an 8 MiB newline suffix added about 62 MiB to peak RSS compared with the preceding dense-heading probe. This is linear, not the previous regex blow-up, but admits large per-request memory amplification in the server, multiplied by concurrent calls. The worker's PDF subprocess limits do not protect this path.

**Fix:** Iterate the already-decoded body by newline offsets with one-line lookahead for setext; avoid allocating the suffix. Add a scanned-line or character-work limit independent of candidate count and report the actual stop reason. Test very many noncandidates and a large suffix after an early stop, not just long single lines and dense candidates. This does not require a cross-request cache or a change to snapshot line numbering.

### 4. Medium — The physical-page handoff is correct for MCP outlines, but not for mixed search leads or human CLI output

**Location:** `skills/ordinary-research-survey/evidence.md:15,19`; `skills/deep-research/SKILL.md:22`; `cli.py:228–235,256–278`; `retrieval.py:56–61,187–218,299–318,374–397,654–669,704–738,863–868`; `tests/unit/test_outline.py:416–440,552–575,599–607`.

The guide now explicitly prohibits carrying coordinates across sources, and `OUTLINE_NOTE`, `LAYOUT_NOTE` and MCP correctly describe reopening physical leads. But step 5 still offers **either** `search_local` or an outline, then directs the reader to open “that window” for a PDF with `source="native"`. Step 1 covers native hits only. After indexing, ordinary search can return both a native hit and a parser hit for the same version. The latter gets `page` from the first parser position, a similar `p. N` locator and dense/lexical legs, **not** `text_source="native"` or a physical offset. It can also have no page. The later suggestion to use “the page as a hint” needs to name the source of that page.

In the other direction, `_outline_text` discards the JSON instruction to reopen with `source=native`. It prints only `p.N`, the items and navigation/continuation status. Removing `--outline` and reading that same pinned `--page N` defaults to `auto`, which selects parser coordinates when indexed. No change of version is needed.

**Evidence and impact:** `tests/unit/test_native_search.py:98–113` demonstrates both corpora in one response; `tests/unit/test_retrieval.py:33–81` demonstrates parser page and missing-position hits. The new passing fixture places a table on physical 3, parser 9, in a six-page PDF. Following parser 9 as native fails `_page_in`; following CLI lead 3 with the default source returns unrelated indexed text and can record a sections read. The outline itself records nothing. The current agreement test checks keywords, and the CLI test locks in a footer with no physical-page instruction.

**Fix:** Branch the reading rule on the lead: outline or `text_source="native"` → pinned native page (offset only from the native hit); dense/lexical PDF hit → pinned index, using only its own parser position if available, otherwise locate by content. Find the counterpart independently by label and context; leave unresolved alignment as a gap. The simplest alternative is `local_only=true` whenever locating a physical page. Print “physical pages; reopen with --source native --page N” in the human PDF footer, separate from how to continue the outline. Test a mixed result with different positions and an indexed CLI outline → explicit native read.

### 5. Low — A start beyond the examination cap produces a reversed coverage interval

**Location:** `outline.py:314–320,344–347`; `retrieval.py:962–979,1005–1011`; `tests/unit/test_outline.py:251–259,516–524`.

`first_page` is the requested start, while `last_page` can be the document-wide `stop - 1`, even if no requested page was examined. The check runs before the next row is classified, so the note also cannot assert that **more than** 50,000 candidates exist.

**Evidence and impact:** With the real cap, 25,000 `1 Data` lines each on pages 1 and 2, ordinary prose after the last on page 2 and only prose on pages 3–4, requesting page 4 returned `outline=[]`, `first_page=4`, `last_page=1`, `unexamined_from=2`, `next_page=null`, `truncated=false`. Both dense pages fit the default per-page character limit. There were exactly 50,000 candidates. The stop field is useful, but the interval cannot represent examined coverage and the note overstates what is known.

**Fix:** Represent an empty examined interval explicitly (e.g. `last_page=null` with the requested start retained), distinguish exhaustion of the window from incomplete examination, and say “candidate limit reached.” Test a request at and beyond the stop and exactly the cap followed by prose.

## Round-1 verification

| Prior finding | Result at `48f7e5d` |
|---|---|
| H1 — output and gaps | **Partial.** Giant Markdown titles are clipped, dense entries count omissions, list punctuation is budgeted and successful PDF responses compact gaps. Findings 1–2 remain. |
| H2 — scan cost | **Original regex and candidate-growth cases fixed.** The 200,000-space ATX and setext probes each took under 1 ms; 100,000 short headings stopped at line 50,001 in 0.20 s. Noncandidate and preallocation costs remain (3); the cap introduces (5). |
| M1 — coordinates | **Original outline-to-index instruction fixed.** Explicit native reopen and independent label/content matching are correct. Mixed search and CLI handoffs remain incomplete (4). |
| M2 — Unicode caption crash | **Fixed.** ASCII-only folding now matches the kind map. Both paths skip dotted/dotless lookalikes and retain the ordinary caption (`tests/unit/test_outline.py:261–265`). |
| M3 — repeated sections and fences | **Fixed for the reported cases.** Snapshot deduplication is off; marker, length and closing-line content are checked only in Markdown. Repeated line 22 survives resume and reopens in the CLI (`tests/unit/test_outline.py:267–292,481–513,578–596`). |
| L1 — withdrawal between lookups | **Fixed for both callers.** The withdrawal fixture passed for outline and native read; an in-memory ready-again probe returned `missing/native_cache_changed` without generation fields. Same-size corruption with an intact fallback serves the actual older generation. Finding 2 concerns the different, no-intact-candidate branch. |

## Architecture, simplification and remaining tests

- `read_paper` owns validation, alias/version binding and source selection. The pinned index lookup is local. Both outline branches exit before ordinary delivery, `fetch_chunks` and `_record_read` (`retrieval.py:593–659,1085–1101`). CLI and MCP add no observation. This preserves the project/version audit boundary (`audit.py:369–381`), including missing, empty and capped outlines.
- The archive owns normalized snapshot lines; the worker owns extraction and generation publication. `_intact` shares fallback without making a single-page native read verify unrelated pages. The outline checks usable cached pages and makes document-wide style/numbering decisions before pagination. That separation is appropriate; resume equality is for unchanged input, not a transaction across build changes.
- Keep the pure recognizer and the distinct loading policies. Centralize the outline budget decision and bounded status projection instead of maintaining separate success/error projections. `_gap_ranges` can count overflow as it goes instead of materializing all runs to discard all but 20. Ordinary read/quote provenance and a cross-call cache are separate decisions; neither needs redesign for these fixes.
- In addition to the cases above, cover the ready-again race in the suite, a read of an intact page with corruption elsewhere, and a missing/multi-position parser hit followed by content-based alignment. Check observation deltas before and after the actual reopen, not just the response strings.

## Validation

- CodeGraph caller/callee queries located the existing dispatch and native-read dependencies. Its index predated the outline and flagged stale files, so I verified the current source, tests and both diffs directly without reindexing. Ruff check and format check passed for all five changed Python files; `git diff --check 20224b2..48f7e5d` passed.
- **99 passed** with `uv run --no-sync pytest -m 'not live and not gpu' -p no:cacheprovider -q` targeting `tests/unit/test_outline.py`, `tests/unit/test_native_extraction.py`, `tests/unit/test_native_search.py`, `tests/unit/test_text_snapshots.py` and `tests/unit/test_retrieval.py`. This was a targeted offline run, not the full suite.
- Passed only the authorized cached page texts directly to the pure outline functions: **7 PDFs, 327 pages, 290 entries, 246 headings and 422 captions** (260 tables, 131 figures, 31 algorithms). Largest entry 1,502 characters; no `more` or scan stop. All 60 windows at 2,000 and 16 at 8,000 reassembled exactly. Counts do not prove recall, live parser alignment or image-cost savings.
- Additional probes used synthetic strings and in-memory doubles, no registry. No live tests, research-library command outside fixtures, production configuration or production library access.
