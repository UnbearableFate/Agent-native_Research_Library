# Second and final review — corrections against `89ea9de`

## Disposition of the 17 first-round findings

| # | Finding | Disposition | Evidence on the working tree |
|---|---|---|---|
| 1 | Restore deletes another restore's output | Solved in part | Both overlapping-restore tests passed, including the original pause at `_damage`. A concurrent ordinary library opener can still lose an accepted submission. Even a refused restore deleted my pre-existing file. See A. |
| 2 | Partial snapshots searchable | Solved in part | After interruption, both search modes and `in_scope` correctly exclude an already partial build. A rebuild **during** a search can now return another paper outside the filter. See B. |
| 3 | Competing builder counted as completion | Solved | Both waiting-import tests passed, including interruption of the first builder. Success no longer follows from a changed passage ID. A separately queued maintenance rebuild can still undo that publication; see B. |
| 4 | Opposite relations verify | Solved in part | I got `not_found` for crossed `<` versus crossed `>` or no relation, and `10⁻⁴` versus `10^4`; `1e−4` versus `1e −4` now verifies. An internal punctuation dash can newly certify a minus. See D. |
| 5 | Earlier trailer certifies a cut PDF | Solved in part | My complete incremental update passed and removing its last EOF failed with `incomplete`. An EOF substring in the appended object defeats the check. See H. |
| 6 | Small page budget makes a PDF corrupt | Solved | My 11-page PDF with `max_pages=1` returned 11 records, the tail marked `truncated`. The independent listing ceiling introduces a different coverage error; see I. |
| 7 | Explicit pins disappear | Solved in part | A 32-digit pin returned `unknown_version` and `dead` returned `malformed_pin`. A bracket **inside a reference** still loses some malformed pins, and reference and selector keys diverge. See G. |
| 8 | Status recommends deletion before retry | Solved in part | `UNSTART` retried without another upload and parse calls went 1 → 2. The advice says a retry restarts the parse even for `SCHEDULED`, where I saw 1 → 1. See M. |
| 9 | Failed backup prunes last good full point | Solved in part | With fresh manifests my good → missing → registry-only sequence retained the good full point. The same failure still destroys the only usable point across an upgrade. See C. |
| 10 | Backup checks the wrong files | Solved in part | The copied-file and missing-inbox tests passed. I also restored a snapshot that passed both checks but whose queued import could not run. See J. |
| 11 | Unrelated preprint through reuse | Solved in part | The complete mismatched staging fixture now returns `title_mismatch`. Later contrary facts and a joined record missing author metadata still cause incorrect links. See E. |
| 12 | Preflight accepts incompatible stores | Solved | I built a schema-16 registry using migrations 1–16. The guard required offline upgrade and ordinary opening refused with `migration_required`. A current-format ledger with another identity was refused too. |
| 13 | Team registry private after relocation | Solved in part | I measured `0660` before reopening. The default-ACL/no-setgid case is protected. A plain `0770` root still became `0700`, the acknowledged ambiguous case. The new team restore regression is separate; see F. |
| 14 | Setting values in errors | Solved in part | The rejected service URL and the five new CLI cases are clean. YAML scalar conversion errors still print the value. See K. |
| 15 | Identical bytes bypass review scope | Solved in part | The two-label, two-project test passes when the review project is the input label. An explicit foreign input still counts when the review project matches the destination. See L. |
| 16 | A period drops a quotation | Solved | Against the same pinned fixture I got one `not_found` and one strict problem both with and without the period. The no-word-spaces test also passed. |
| 17 | Display truncation loses open issues | Solved | One completion followed by four failures produced issues 3, 2, 1, 0 in both state and export. Only the completion stood. Classification is shared in code, not in execution; see N. |

Scope: requested working-tree changes on `develop` plus `tests/unit/test_documents.py`, excluding the two unrelated files. Source paths below are relative to `src/agent_native_research_library/` unless prefixed with `scripts/` or `tests/`. I checked the first-round report, both supplied comparison trees, the correction delta, caller paths and tests. **170 selected offline cases passed** across two runs (14 rerun after removing my test-environment override of the personal-settings fixture). Ruff on changed Python files and `git diff --check` passed. The other observations below are separate disposable-store, mock-transport and fault-injection probes, not claims about the full suite or a live installation.

## New findings and remaining failure paths

### A. High — Restore still destroys files it does not own

`maintenance.py:290–324`; `library.py:74–84`.

The partial file coordinates cooperating restores, not a normal `Library` opener. I paused restore after copying the directories, opened a library in that destination and submitted a PDF. Restore saw the new registry and raised `not_empty`, but recursively removed the archive it had created. The other registry retained the accepted job with **zero inbox blobs**. Moving the pause to the `exists()`/`os.replace()` gap produced the converse: restore succeeded, the blob survived, and the other registry identity and job disappeared.

No race is needed for the new cleanup regression: with `.registry.sqlite3.partial.saved` already present, restore created its claim, refused the nonempty directory, then deleted the saved file via the prefix glob. Round one checked emptiness before that cleanup was armed. Also, suppressing a failed exclusive create is not proof of ownership if the competing claim disappears before enumeration.

**Fix:** Stage in an invocation-owned sibling, repoint to the final home, and publish only into an absent or still-empty destination with no overwrite of a competing library. Fail immediately on a lost claim. Clean only private staging, never a glob or a tree another writer can already use.

### B. High — A search can return the wrong paper and text, or crash

`text_index.py:94–112,167–218`; `registry.py:138–139,173–181`; `maintenance.py:608–617`; `retrieval.py:118–134`.

The new two-step search ranks filtered rows, saves just integer IDs, then looks up each ID without the filters. `Registry.read()` uses autocommit; the scope transaction in `search_local` has already closed. `text_passages.id` is a reusable `INTEGER PRIMARY KEY` (`migrations/0011_text_snapshots.sql:6–7`).

I ran two maintenance rebuilds against one interrupted four-line snapshot. B selected it as missing; A finished and published it. I searched for `optimizers` restricted to A's paper, then released B between ranking and lookup. B rebuilt two rows and was interrupted. With no further write, the missing fourth row caused `TypeError`. After importing another two-line paper, the same search instead returned **`oranges` from that other paper**. I reproduced both outcomes with FTS5 and literal search. The writer lock works; it cannot protect these separate reader snapshots. B also ignored the completed rebuild because only `if_needed=True` honors the state recheck.

**Fix:** Execute scope, ranking and hydration in one explicit read transaction, ideally passing the existing connection into `matches`. Fetch selected rows in one bounded query and restore rank order. Under the writer lock recheck the actual missing-index predicate for maintenance, including absent passages or FTS rows, before discarding a completed build.

### C. High — Retention mistakes an empty damage list for equivalent contents

`maintenance.py:109–119,136–153,248–270`; `cli.py:435–456`.

I made two full backups with the unmodified base, removing the sole pending blob before the second. Both format-1 manifests reported healthy. Restoring and checking them with the patch gave `ok:true`, then `ok:false`. A **registry-only** run of the patch with `keep=1` returned `ok:false`, deleted the first full backup and left zero copies of the blob. `_holds` trusts the older, weaker checks as if they verified the copied inbox. A corrupt JSON manifest is even classified as registry-only: truncating the sole full point's manifest to `{` let a failed registry-only run delete its archive.

This is not solely a format transition. With current code I backed up one accepted file, added a second and backed up both, restored the first point and backed up that restored library to the same root. `keep=1` deleted both earlier points, including the only backup of file two. Both lack sets were empty; their required digests were not equal.

**Fix:** Do not rotate unrelated kinds on an unsuccessful run. Leave unknown kinds alone. Version the verification evidence, revalidate older candidates before relying on them, and compare actual recoverable digest coverage for the same library and kind rather than comparing only failures. Align `--keep` help with the resulting policy.

### D. High — Punctuation can turn a positive effect into a verified negative one

`quotes.py:59–65,86–101,167–172`.

`find_in_text` verified the quotation `The effect was small: −0.3 units on average.` against `The effect was small—0.3 units on average.` Both the base and round one returned `not_found`. Replacing the source em dash with a comma still gives `not_found`. This is an **internal** number, not the documented quotation-start exception. The new `DASH` category accepts both `NONE` and `MINUS`, even for an em dash used as sentence punctuation.

**Fix:** Distinguish punctuation from signs and compound hyphens before comparison. Preserve the compound and line-wrap positives, but require actual sign evidence for a definite numeric minus; test both directions of this example.

### E. High — A proposed preprint match outlives contrary source evidence

`acquisition/transfer.py:241–246,298–323,430–442,555–556,577–605`; `acquisition/service.py:52–65,145–156`.

I extended the new same-run test past its last assertion. I delayed the independently selected unversioned preprint until the matching hints had caused grouping, then delivered a two-version history with a different title **and** disjoint authors and the corresponding unrelated PDF. The resolved v2 was `verified` and `accepted`, still grouped; breadth stayed one. Withdrawing the publisher record also withdrew the independent preprint. `_add_preprint` stores a decision and an event, but the existing row has no `substitute_for`, so `_select` never rechecks the relationship. `settle` follows the historical event regardless.

In a separate joined-staging run, retaining the different source title but omitting the source author list also led to `verified`/`accepted`. The first run had supplied a disjoint author hint; only its `facts` were reused. When `_akin` returns `None` (insufficient evidence), `_stands_for` accepts the link but `_add_preprint` rejects it for an already-screened work.

**Fix:** Keep a proposed association distinct from an established one. Reconcile it when edition facts arrive, before breadth credit or withdrawal propagation. Use the same evidence policy on joined and independent work, and preserve the independent item when the link fails. This is separate from the acknowledged later `repeat` outcome.

### F. Medium — A team cannot restore a backup with native data

`maintenance.py:156–164,304–311`; `storage.py:55–66`.

With two provisioned `2770` roots with default ACLs, a team backup including `native/` restored successfully on round one. The patch raised `PermissionError` on the destination `native/` even with an empty cache. Restore pre-creates it with `0700`; `_copy_native` calls `data_dir`, which finds an existing directory without team mode and refuses it. The new team restore test uses a backup without native data.

**Fix:** Have one owner create the native target with the correct inherited mode and group, while retaining exclusive creation and private backup staging. Test the full team-to-team round trip before any owner repair.

### G. Medium — References have two contradictory interpretations of the same pin

`audit.py:618–655,730–732`; `dossiers.py:96–118`.

In a references list, `[arxiv:2401.00001, version:latest]` produced zero strict problems and selected the default version, while `references[0].selector` ended in `@latest`. The base rejected that pin. A legitimate `published version: NeurIPS 2024` likewise produced an unpinned selector but a reference key ending in `@neurips`. The audit found an exact title, yet `_citations` recorded `title=None`. The occurrence pass forces prose mode for the entire entry and suppresses ordinary bracket mentions there; the reference pass reparses with the opposite default.

**Fix:** Parse each reference occurrence once, respecting bracket boundaries within it. Reuse that selector for validation, reference output and dossier attribution. Require every reference selector to resolve to an emitted selector.

### H. Medium — An EOF inside an object passes as the last trailer

`acquisition/transfer.py:156–167`.

In the new incremental PDF fixture I replaced the 11-byte note contents with `%%EOF` plus six spaces, preserving offsets. Both the complete file and a copy cut immediately after the added `endobj`, **before** its cross-reference table, passed `verify` with PDFium. The base rejects that cut. `rpartition` chose the marker inside the note and accepted `startxref` from the previous revision. Conversely, a trailing publisher comment containing the word `xref` alone failed as incomplete.

**Fix:** Match a complete line-delimited `startxref` / numeric offset / `%%EOF` sequence, then check for actual revision syntax after that sequence, not unanchored substrings in comments or data.

### I. Medium — The manifest ceiling can produce a false full-text receipt

`native_child.py:293,395`; `native_text.py:505–508,558–560`; `retrieval.py:1080–1092`.

The ceiling replaces the page count itself. When `max_pages` reaches the ceiling and the listed pages fit the byte budget, no page records the omitted tail. I reduced only `MAX_LISTED` to two in the isolated child, used a valid three-page PDF and `max_pages=10`, and obtained two pages, zero gaps, `truncated:false` and `read_scope=full_text`. This was a scaled boundary test; the production threshold is 50,000, not the normal 2,000-page budget.

**Fix:** Keep the reported count separate from listed pages, expose the omitted range and make it preclude full coverage. Account for the changed manifest semantics in cache identity or validation.

### J. Medium — Pending-file checks disagree with adoption in both directions

`maintenance.py:45–79,220–247`; `survey_intake.py:529–531,571–576`; `storage.py:104–119`; `scripts/site_guard.py:193–199`.

- **False success:** I let a worker adopt a queued file after backup copied the inbox but before it copied the archive. I damaged only the staged inbox copy. The valid archive copy short-circuited `all(...)`: backup pruned the prior point and restored verification also returned `ok:true`. The restored worker always adopts the inbox file first and failed with a digest mismatch (permanent with the test attempt budget set to one). The undamaged two-copy control succeeded. The bytes are salvageable, but the job does not resume as certified.
- **False failure:** On the live path I let the worker adopt between the archive and inbox existence checks. Both `verify_archive` and a registry-only backup reported missing bytes despite a successful job and an immediately clean recheck. Full staged snapshots do not have this moving-path race.

**Fix:** Validate the exact media path and inbox precedence the worker uses, or safely reconcile redundant files before publication. For live pending items, pin a file under the inbox lock or retry a move against the final path. Do not hold that lock while hashing the entire archive.

### K. Medium — YAML conversion errors still echo settings

`config.py:303–312`; `settings.py:40–50`; `cli.py:107–130`.

Using an explicit temporary config and CLI JSON output, `library: {max_attempts: !!int secret-marker}` printed the marker in `invalid literal for int()`. `!!float` did likewise; `!!bool` surfaced `KeyError: 'secret-marker'` via the generic handler. These are scalar values, not setting names. Sanitizing only `MarkedYAMLError.problem` cannot cover the loader's conversion exceptions.

**Fix:** At the parsing boundary emit controlled reasons and safe coordinates, not exception text. Handle the loader's typed scalar failures or disallow unsupported explicit tags. Keep the named loopback validation error.

### L. Medium — Project membership still overrides explicit reviewed coordinates

`research_reviews.py:81–101,288–300`; `dossiers.py:965–985,1003–1018`.

I saved identical survey bytes under A and B in one project, recorded a completed review explicitly naming only A revision 1, then linked it to B. Both the link and B's dossier said `reviewed_input`. This also worked across projects when the review was recorded under the destination project but named A as its only input. `_inputs` accepts those coordinates; `related` admits **all** digests, and `_reviews_of` bypasses `_may_cover` on the exact-byte branch. These were new links, not legacy links or unnamed drafts.

**Fix:** Separate permission to link from evidence of what was reviewed. For named inputs require the destination label and kind as well as the digest before granting `reviewed_input`. Keep the explicitly intended unnamed-draft rule separate.

### M. Medium — Queue status promises a restart the worker does not perform

`service.py:331–337,357–361`; `ingest.py:179–188,326–331`.

After the hard wait deadline, `SCHEDULED` received the same “restarts the parse” advice as `UNSTART`. One retry and worker pass left the former `SCHEDULED` with no new parse call. It resets the local clock and polls. A second timeout is still not evidence that the remote copy has not advanced since the observation.

**Fix:** Say that retry requeues and rechecks, restarting only restartable states. Require a current remote-state check before destructive intervention. Share this wording between the stored error and status.

### N. Low — A single classifier still reads and classifies the history repeatedly

`novelty.py:1120–1155,1186,1224–1260,1776–1779`.

Instrumenting a three-proposal export counted **five** `_review_history` calls per proposal: initial index, an all-proposal index for every report part, and selected detail. Each fetches full records and computes issues even when discarded. The calls are not one read snapshot: adding a claim immediately after `_proposal_index` returned `completed` in the index and `partial` on the standing review in the same state response. The open-issue truncation itself is fixed.

**Fix:** Compute scope and history once per proposal in a read transaction, reuse the selected summary for state and index, and avoid constructing every proposal's index inside each report part.

## Older

`maintenance.py:210–218` — Already at the base, two same-second manual backups into one root can share a staging name and remove each other's in-progress tree; this is separate from retention.

## Missing tests and verdict

- Add deterministic barriers at restore publication, reader hydration, maintenance's stale selection and inbox adoption. Check the actual accepted job, digest and returned paper, not just final directory names or state flags.
- Exercise rotation with a genuine previous-format pair, a restored older registry, an unreadable manifest and a corrupt redundant inbox file. Run the restored worker. Include a team destination with native data.
- Add paired controls for punctuation versus a definite minus, an embedded PDF marker, capped extraction coverage, brackets inside references, named inputs in a shared project, and changed preprint facts followed by withdrawal. Check emitted CLI errors and `SCHEDULED` retry behavior.

**Verdict: request changes.** The shared verification and history helpers and shorter write transactions are useful. The remaining high-impact failures arise where a path or integer ID is treated as stable across writers, where missing damage reports stand in for verified holdings, or where a tentative match is treated as final evidence. Fix the destructive restore and retention cases, the wrong-paper search result and the false evidence links before merging. Prefer a single publication boundary or shared parsed result over more post-hoc checks.
