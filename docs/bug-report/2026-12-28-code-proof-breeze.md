# Code proof report: identifiers, quote matching and outlines (breeze lane)

- Date: 2026-12-28. Source: `develop` at `89ea9de67ce84470fc784421e9a590609811b4c3`; the checked files are unmodified.
- Lane: `code-proof` **breeze**, sequential semantics (`wp`), Lean 4.35.0.
- Result: four defects confirmed, five smaller deviations reproduced without a proof, one property proved for an encoding.
- No source file was changed. The fixes below are suggestions: **not applied, not tested, not covered by any proof**.

## Scope

This is not a check of the whole project. The repository has about 36,000 lines of Python outside its tests. This run looked at three modules (1,653 lines) and proved or refuted properties of five places in them. Acquisition, the registry, workers, MCP, deployment and all concurrent behaviour were not checked.

| # | Place | Outcome | Severity |
|---|---|---|---|
| 1 | `identifiers.py:415` `TEXT_ID_RE` | **bug confirmed**: a DOI with parentheses is cut short | medium |
| 2 | `quotes.py:208` `_match` | **bug confirmed**: a page that holds the quote is not reported | medium |
| 3 | `identifiers.py:170` `normalize_arxiv` | **bug confirmed**: one paper gets two identity keys | medium |
| 4 | `quotes.py:229` `_chain` | **bug confirmed**: a legal elided quote is rejected | low |
| 5 | `outline.py:427` `window` | **no bug found in the encoding, under assumptions** | - |

Severity is my judgement of reachable impact. How often each case occurs in the production library was not measured.

## 1. A DOI with parentheses is cut short in running text

`TEXT_ID_RE` stops a DOI at the first `)`, `<`, `>`, `;` or `,`. The shortened text is still accepted as a DOI, so the result is a wrong identifier and no error.

| Text | Read as |
|---|---|
| `doi:10.1016/S0004-3702(98)00023-X` | `doi:10.1016/s0004-3702(98` |
| `10.1016/S0140-6736(20)30183-5` | `doi:10.1016/s0140-6736(20` |
| `10.1061/(ASCE)0733-9445(2004)130:6(880)` | `doi:10.1061/(asce` |

- **Expected:** `paper_identifier` returns "the paper identifier a `TEXT_ID_RE` match names". `normalize_doi` keeps balanced parentheses, and `test_normalize_doi_keeps_balanced_parentheses` requires it.
- **Effect, reproduced in a scratch library:** a paper registered under `10.1016/S0004-3702(98)00023-X` and cited by that DOI gives the strict problem `unresolved_identifier`. The control DOI `10.5555/example.2024.1` gives none.
- **Effect, from reading the code:** strict problems refuse a strict save. `capture.reconcile_report` uses the same pattern, so it would record the citation under the wrong identifier. DOIs that start with `10.1061/(ASCE)` all share one key; two of them were tried and gave the same one.
- **Suggested fix:** accept `(...)` groups inside the DOI and stop only at an unbalanced `)`. This keeps Markdown links such as `[x](https://doi.org/10...)` working. SICI DOIs with `<`, `>` and `;` need a separate decision.

## 2. A page that holds the quote is not reported

`_match` tries four combinations of text and quote (line-end hyphens kept or joined) and returns at the first one with a hit. Occurrences that only a later combination finds are dropped.

- **Example:** the quote `Our method improves optimization stability` is on page 2 unbroken and on page 9 as `optimi-` / `zation`. With page 9 cited, the result is `verified`, `pages_found: [2]`, `locator_page_matches: False`.
- **Controls:** with page 9 alone, page 9 is found. With both pages unbroken, both are reported.
- **Expected:** the comment in `_match` says "every occurrence counts, so every page it is on is reported".
- **Effect, from reading the code:** a correct page citation raises `quote_page_differs` (`audit.py:759`), and `working.py:146` turns it into `unverified_quote`.
- **Suggested fix:** collect the hits of all four combinations before returning, and count a place found twice once.

## 3. One old-style arXiv paper gets two identity keys

`normalize_arxiv` lower-cases the archive (`math`) but not the subject class (`GT`). `normalize_doi` lower-cases the whole DOI, so the two routes disagree.

| Input | Key |
|---|---|
| `math.GT/0309136` | `arxiv:math.GT/0309136` |
| `10.48550/arXiv.math.GT/0309136` | `arxiv:math.gt/0309136` |

- **Expected:** `identity_key` is a "stable key naming the paper", and `registry.ident_key` promises "any case".
- **Effect, reproduced in a scratch library:** registering both forms creates two papers. The control `hep-th/9901001`, which has no class, gives one.
- **Related, not part of the proof:** `math/0309136` (no class) is a third key. arXiv calls the class optional and gives `arXiv:math/0611800v2` as the preferred external form of `math.CA/0611800v2` (https://info.arxiv.org/help/arxiv_identifier_for_services.html). That both forms name the same paper follows from this table but is not stated outright.
- **Suggested fix:** choose one form for the class. Dropping it also settles the class-less form, but changes existing keys and tests, so it needs a migration for stored identifiers.

## 4. A legal elided quote is rejected

For a quote `A ... M ... C`, `_chain` takes the first `M` after `A` and never tries a later one. If `C` is within 60 tokens of the second `M` but not of the first, the search fails.

- **Example:** `A then M <40 words> M <40 words> C`. The second `M` starts 46 tokens after `A` ends, and `C` starts 40 tokens after that `M` ends. Both gaps are legal, but the result is `not_found`. Without the first `M` the result is `verified`.
- **Expected:** the docstring asks only that each part start within `MAX_ELISION_TOKENS` tokens after the end of the previous one.
- **Effect:** a false `not_found` or native miss. It never verifies a wrong quote. It needs a repeated middle part, so it should be rare: 290 of 220,606 random token streams built to provoke it.
- **Suggested fix:** for each part, keep every reachable end position instead of only the first. Keep the search inside the window, because `test_an_elided_part_is_searched_only_within_its_window` guards its running time.

## 5. Outline paging always advances (proved for the encoding)

For any number of entries and any budget of at least 2,000, `window` stays within the budget, leaves out no eligible entry before its stopping point, and holds at least one entry whenever it stops early. Paging therefore cannot get stuck.

The proof assumes that no entry is longer than 1,998 characters, which `_group` is meant to ensure. That assumption was tested, not proved: paging through 6,964 random documents returned every entry exactly once.

## Smaller deviations (reproduced natively, no Lean proof)

| Input | Behaviour | Expected by |
|---|---|---|
| `10.1000/a%2541` | becomes `10.1000/a%41`, and parsing that gives `10.1000/aa` | `PaperIdentifier.__str__`: canonical form round-trips |
| `https://arxiv.org:443/abs/2301.00001`, `https://openreview.net/%66orum?id=abc` | stored as `url:...`; parsing that gives `arxiv:` / `openreview:` | same |
| `https://example.com/` plus 250 Chinese characters | canonical form has 2,270 characters and is then rejected (limit 2,048) | `canonical_url`: "idempotent" |
| `２３０１.00001` (full-width digits) | accepted as an arXiv id different from `2301.00001`; `\d` matches any Unicode digit | canonical identifiers |
| Heading `References:` or `Appendix A: Extra` | not recognised as back matter, so an earlier line such as `A Baseline` stays a heading | `outline.py` module docstring |

`acquisition/registration.py:82` already refuses identifiers that do not round-trip, which limits the first two there.

## Checks that found nothing

Randomised checks of the real functions, with no violation. They are evidence, not proof.

- `safe_filename_component` (never empty, allowed characters only, no `..`, no leading dot, length limit) and `_strip_trailing_punct`: 680,416 inputs.
- `outline._chain` against an exhaustive search for the best numbering chain: 539,744 inputs of up to nine headings.

## Existing tests

`tests/unit/test_identifiers.py` and `tests/unit/test_outline.py`: 213 passed, 1 failed. `test_a_sparse_snapshot_costs_bounded_time_and_memory` allows 2.0 s. Alone it failed in two of three runs (2.07 s and 2.19 s) on a machine with load average 18, while its memory limit held. This looks like a timing limit that is too tight for a busy machine, but no run on an idle machine confirmed that. No other tests were run.

## Evidence

Each Lean file passed `breeze_check.py`, which audits the exact statement, the axioms and the frozen specification. Each encoding was compared with the real function; no input disagreed or failed to run.

| # | Run folder | Theorem | Inputs compared | Freeze hash (first 12) |
|---|---|---|---|---|
| 1 | `doi-in-text` | `suffix_not_ok` | 583 | `1c6f49506e6c` |
| 2 | `quote-pages` | `matchQ_not_ok` | 227 | `2a6905749728` |
| 3 | `arxiv-class` | `norm_not_ok` | 400 | `1049d57ccdd6` |
| 4 | `elided-chain` | `chain_not_ok` | 575 | `fd9ac017a53b` |
| 5 | `outline-window` | `window_ok` | 491 | `9b33f93bf7bf` |

- **Files:** `/home/yu/workspace/Agent-native_Research_Library/.code-proof/breeze/`. Each folder has the quoted specification (`INPUT.md`), the approximations (`LEDGER.md`), `Verify.lean` and, for 1 to 4, `replay.py`. The folder is excluded from git, so it exists only on this machine.
- **Library-level check for 1 and 3:** `e2e_test.py` there, run with the project's pytest fixtures.

### What the theorems do and do not say

- A theorem is about a hand-written encoding, not about the Python source. The link rests on the ledger, the comparison and the replay. The four defects are confirmed because the unmodified functions show them.
- Not covered: termination, regular-expression branches other than the bare DOI (1), matches across passages (2), and quotes with other than three parts (4).
- Process deviations: for 1 to 4 the first compile already contained the refutation, and the specification was hashed right after it. All comparisons ran after freezing. No specification was changed afterwards.

### Isolation

The checks used generated inputs, temporary directories and a fake RAGFlow. Python audit hooks blocked sockets, subprocesses, SQLite and outside writes in the random searches and the comparison. The library-level check used the network guard in `tests/conftest.py`. The four `replay.py` scripts call pure functions and ran without a hook. A kernel network namespace was not available on this machine. No production library or service was used.

## Decisions made without asking

- The functions and the reading of each specification were chosen by the agent, as agreed for this autonomous run.
- Severity ranks and fix suggestions are the agent's.
- elan and Lean 4.35.0 were installed in `/home/yu/.elan` with the user's approval. `.code-proof/breeze/` was added to `.git/info/exclude`.
