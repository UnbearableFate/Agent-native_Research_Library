# Review of the uncommitted fixes against `89ea9de`

**Request changes.** The most urgent problems are loss of restored files or the last usable backup, publication of incomplete search results, and false verification of scientific quotations.

Scope: the requested working-tree patch and `tests/unit/test_documents.py`. Locations below are working-tree lines, relative to `src/agent_native_research_library/` unless prefixed with `scripts/` or `tests/`. I traced callers and ran isolated reproductions with disposable stores, synthetic PDFs and mock transports. Nineteen selected unit cases passed; `git diff --check` was clean. I did not repeat the full suite or exercise a live deployment.

## Regressions introduced by the patch

### 1. High — A failed restore can delete another restore's successful output

**Location:** `maintenance.py:253–282`, `restore`.

The emptiness check precedes the potentially long integrity check. There is no exclusive claim on the destination. On *any* subsequent exception the handler removes all three conventional directories and every matching partial file, not just objects this invocation created. I paused A at `_damage`, completed B into the same initially empty home, then resumed A. A's first `copytree` raised `FileExistsError`; its cleanup left B's registry present but both archive and metadata gone. Publishing the registry last does not protect B. `os.replace` can also overwrite a registry created after the check.

**Fix:** Build in a unique private sibling, repoint to the final home, and publish with a no-clobber operation under a destination claim, rechecking an existing empty directory at publication. Clean only the invocation's own staging tree. Never recursively delete a path merely because it has an expected name.

### 2. High — Half-indexed snapshots are searchable, even after a crash

**Location:** `text_index.py:96–146, 179–205`; `retrieval.py:118–134, 213–221`.

Batches now commit while the version is `archived`, but neither `in_scope` nor `matches` requires `v.state='indexed'`. I interrupted a four-line snapshot after two lines. `in_scope` returned true; the first term returned a hit, the last returned none, both with the text leg reporting `ok`. A partial corpus can also make a remote outage look like an ordinary local fallback. Previously the single transaction hid intermediate rows. The new crash test at `tests/unit/test_text_snapshots.py:209–228` searches only **after** rebuilding.

**Fix:** Apply the same publication predicate to both queries, including literal search. If the previous index must stay available during rebuilds, stage a new generation and switch it atomically.

### 3. High — A competing indexer is treated as proof of completion

**Location:** `text_index.py:114–120`; `survey_intake.py:725–728`; `maintenance.py:574–581`.

A changed `MAX(id)` causes a normal return. I let writer A commit two of five lines, let B restart and commit four, then interrupted B. A returned normally with `state='archived'` and the last line missing. The import caller unconditionally reports `index_state='indexed'`, and maintenance increments `text_rebuilt`. A second import of the same bytes or a concurrent rebuild can therefore leave a successful receipt with no finishing writer.

**Fix:** Serialize builders per version without holding the global registry write lock, or use an explicit generation and verify that a winner published before returning success. Otherwise retry or return an incomplete outcome that both callers handle.

### 4. High — The new normalization can verify opposite mathematical relations

**Location:** `quotes.py:50–64, 82`.

`_CROSSED` moves the combining stroke after `<` or `>`; NFKC composes `≮` or `≯`, neither of which `_TOKEN` keeps. In equal sentence context, `find_in_text` verified `k U+0338 < p` against `k U+0338 > p`, and against `k p`. Both comparisons returned `not_found` at the base revision. The `≠` cases do work. The exponent fix is also asymmetric: `+` is retained anywhere, but a minus following a word character is discarded. I got `verified` for `10⁻⁴` against `10^4` and `not_found` for `1e−4` against `1e −4`.

**Fix:** Normalize and tokenize the entire supported relation set together, including the composed negations. Recognize signed exponents before compatibility folding loses superscript context; test negative versus unsigned as well as negative versus positive.

### 5. High — An earlier PDF trailer can certify a truncated final revision

**Location:** `acquisition/transfer.py:156–170, 279–283`.

Checking for two independent substrings anywhere in the last 2 KiB ignores their order. I appended an incremental PDF update with its own object, cross-reference table, trailer and `startxref`, then removed the final `%%EOF`. The old EOF was still in the window. PDFium opened the file and `verify` accepted both the complete and cut versions. The former end check rejected the cut one. This can archive a partial download instead of trying the next address.

**Fix:** Require a complete final `startxref`/offset/EOF sequence, with the EOF **after the last** `startxref`. Permit the intended trailing padding without treating an unfinished later revision as padding.

### 6. Medium — A small extraction budget makes ordinary PDFs permanently corrupt

**Location:** `native_child.py:287–303`; `acquisition/transfer.py:149–150, 466–467`; `native_text.py:458–465`.

`max_pages` is a truncation setting, valid down to one. With a generated valid 11-page PDF, `max_pages=1` returned `unreadable`, while `max_pages=2` opened all 11 page records and truncated normally. The former maps to `native_unreadable` and, during acquisition, permanent `corrupt`. An operator limiting work to the title page now loses entire papers.

**Fix:** Separate the defensive page-count bound from the extraction budget. Bound or compress the unvisited tail; report resource limits separately from evidence of corruption.

### 7. Medium — Explicit version pins can silently become unpinned citations

**Location:** `audit.py:91–104, 289–299, 344–379`.

The new `(?=\w*[a-f])` excludes all-digit 32-character hexadecimal IDs. With `version:` followed by 32 digits, the audit selected the available local version with `pin=None` and no error. The identical `version_id=` token produced `unknown_version`; the base parser retained the `version:` token. Short malformed tokens such as `version:dead` also disappear. This changes which bytes are checked and can suppress a strict pin error.

**Fix:** Accept the full 32-hex grammar regardless of letter content. Distinguish venue prose from explicit malformed pins without discarding unambiguous tokens in citation brackets or assignments.

### 8. Medium — Status recommends deleting a remote document when ordinary retry works

**Location:** `service.py:331–336`; `ingest.py:181–188, 298–330`.

`parse_never_started` is a clock verdict, not proof that the remote system holds a lost task. I used the queue fixture with `UNSTART` past the deadline. Status prescribed deletion. Without deleting anything, `retry_index` and one worker pass moved the same document to `RUNNING` (parse calls 1 → 2, uploads unchanged at 1). The advice can unnecessarily destroy a recoverable remote copy, including one that has advanced since the timeout.

**Fix:** Ask the operator to check the current remote state. Recommend normal retry for restartable states; reserve removal for a confirmed stuck state that the parser refuses to restart. Identify the primary document explicitly when several datasets are listed.

## Incomplete fixes

### 9. High — An unsuccessful backup can prune the last good full backup

**Location:** `maintenance.py:103–121, 230–239`; `cli.py:441–457`.

`ok` and `sound` disagree for a registry-only backup of a damaged archive. Also, every invocation rotates **both** kinds, counting damaged snapshots as replacements. I made a good full backup, moved an archived file aside, made a full backup that correctly reported failure, then made a registry-only backup with `keep=1`. It returned `ok:false` and deleted the good full backup, leaving the damaged full one. Repairing the live file before the registry-only run does not solve the cross-kind problem. The new test explicitly removes the failed snapshot before continuing.

**Fix:** Use one success predicate for reporting and pruning. Rotate only the successfully published kind, and never count a known-damaged point toward the required number of good recovery points. Keep the library-ID check.

### 10. High — Full backup health is measured against the wrong files

**Location:** `maintenance.py:32–55, 187–221`; compare `scripts/site_guard.py:174–206` and `survey_intake.py:568–573`.

`verify_archive(lib)` reads the live registry and live version files, not the snapshot and copied archive. It also ignores accepted bytes not yet bound to a version. I backed up one queued submission, removed its sole inbox blob, and ran another full backup with `keep=1`. It reported zero artifacts, `ok:true`, and deleted the previous recoverable copy. The existing offline rehearsal rejected the same snapshot as missing a survey item. Separately, damaging only a copied artifact before the check also returned success and pruned the prior backup; verification after restore failed.

**Fix:** Before allowing rotation, verify the staged files against the staged registry, including pending survey digests in the inbox or archive. Share the read-only checks with the site rehearsal. Keep live-library diagnostics separate from snapshot soundness.

### 11. High — An unrelated preprint can still be accepted through reuse

**Location:** `acquisition/transfer.py:274–276, 371–374, 401–429, 545–582`; `acquisition/service.py:52–62, 136–159`.

The fresh fetch and archived paths call `_akin`; the joined staging path imports the other run's facts and calls only `_eligible` and `verify`. `_eligible` exempts substitutes and `verify` compares the PDF to **its own** title. With the mismatched source fixture, I first fetched that arXiv work independently and left intake outstanding. A second run in the same account, project, cohort and cutoff accepted it as the unrelated DOI's substitute (`verified`, `accepted`, readable reference). In one run, independently screening both works also let `_add_preprint` group them without comparison, reducing breadth from two to one. The grouping can propagate a later withdrawal to the wrong work.

**Fix:** Check the relationship to the requested work consistently when attaching a substitute, including joined staging and already-screened candidates. If facts arrive later, validate before granting credit or propagating withdrawals. Preserve independent selections when a proposed link fails.

### 12. High — Release preflight accepts states that the new services reject

**Location:** `scripts/site_guard.py:136–150`; `scripts/release_site.sh:101–114`; `registry.py:110–119, 229–234`; `acquisition/ledger.py:90–96`.

`checked_migrations` rejects unknown versions but does not determine whether pending migrations require offline input. A genuine schema-16 registry built from the earlier migrations passed `check_release`; normal opening failed `migration_required` because migration 17 needs `previous_uid`. Independently, a current-format ledger with another library ID passed preflight but the first normal ledger transaction failed `wrong_installation`. The release pointer is switched after this guard. These are predictable startup refusals, not failures that require monitoring a live service to discover.

**Fix:** Share a read-only compatibility predicate for offline-only migration prerequisites and validate `(library, format)` against the checked registry, not just the format. Give the appropriate offline procedure for each incompatible state.

### 13. Medium — Relocation leaves a team registry private until its owner reopens it

**Location:** `maintenance.py:387–394, 427–430`; `registry.py:1363–1375`; `storage.py:165–179`.

The staging root inherits the team ACL, but `backup_to` explicitly forces the registry to `0600`. I measured `0600` immediately after `relocate` and `0660` only after reopening as the owner. The added test performs precisely that repair before asserting directory modes. A different first opener cannot open the database to repair it. Separately, a group-writable `0770` home with the setgid bit lost still fell through to `chmod(0700)` in my probe.

**Fix:** Apply and verify `data_file`'s team mode and group on the staged registry before publishing, leaving ordinary backups private. Refuse ambiguous existing group-writable roots even without setgid rather than silently revoking group access.

### 14. Medium — Service-setting errors still print values

**Location:** `config.py:200–212, 321–329`; `cli.py:107–118`.

`include_input=False` does not sanitize a custom validator's message. The loopback validator embeds `url!r`, and `load_config` copies `first['msg']` verbatim. A synthetic marker in the path of a rejected `ragflow.base_url` appeared in both `LibraryError.message` and the CLI's JSON error on stderr using an explicit temporary config. Generic redaction cannot recognize arbitrary secrets in paths.

**Fix:** Remove the value at the validator, emit a safe key-specific reason, and avoid reflecting arbitrary parser/validator text in public errors. Test the rendered error as well as the exception.

### 15. Medium — Matching bytes bypass the project restriction on review links

**Location:** `research_reviews.py:287–297`; `dossiers.py:979–985`.

The project check runs only when the digest is **not** reviewed. I saved identical survey bytes under two different projects and labels, recorded a completed review explicitly naming the first revision, and linked it to the second. Both the link and the second dossier reported `reviewed_input`. `_may_cover` never checks that branch. Byte equality establishes what text was seen, not which project's review was authorized to count.

**Fix:** Enforce the project/label boundary independently of digest matching. Respect explicit input coordinates when deriving review state, including previously stored links; retain the local-draft path within the correct project.

### 16. Medium — A period can remove a real quotation from both audit outputs

**Location:** `audit.py:63, 548–555, 601–612`; `working.py:141–150`.

The five-whitespace-word threshold is applied to punctuated direct citations and again to unchecked quotations. Against the same pinned, fully indexed fixture, `"This intervention reduced mortality" [id]` yielded `not_found` and one strict problem. Adding a period before the bracket yielded no quote, no `quote_not_checked`, and zero strict problems. Long unspaced sentences have the same problem. This is not about making the warning strict: there is no warning at all.

**Fix:** Recognize direct quote-plus-citation syntax independently of whitespace word count. Use the matcher's existing minimum verifiable length or a narrow term exception for ambiguous cases. Exercise short factual sentences and scripts without word spaces.

### 17. Medium — Review history truncation removes unresolved issues from the report

**Location:** `novelty.py:1227–1243, 1709–1733`; `tests/unit/test_novelty_review.py:905–925`.

The report computes unresolved warnings from the three-row display slice plus the standing completed review. With one completed review and four subsequent failed attempts on the same scope, each with one distinct issue, the export reported completion and issues 3, 2 and 1 but silently lost issue 0. The new test constructs this case but asserts only issue 3. Nothing resolved issue 0.

**Fix:** Compute the standing review and unresolved issues over the relevant history before truncating the display. Reuse that summary for the proposal index and report instead of loading and classifying the history twice.

## Missing tests and architecture assessment

- **Recovery:** Exercise overlapping restores with a barrier, keep damaged snapshots in place across mixed backup kinds, and verify actual recoverability of pending intake. Assert team registry permissions *before* reopening. The new ACL test should use the existing capability skip when `setfacl` is unavailable.
- **Publication:** Search during an interrupted build with and without FTS, stop a competing builder, and inspect both the version and returned job receipt. Cover staged reuse and same-run grouping, not only a fresh download.
- **Evidence and operations:** Add the negative controls above for signs, pins, short quotations, identical bytes in different projects, every unresolved issue, offline-only migrations, wrong ledger identity, and restartable queue timeouts. `tests/unit/test_deployment.py`'s unit check also accepts zero conditions or two identical conditions; require both intended patterns on each protected template.

The patch makes useful improvements in batched registry lookup, shared index status and explicit failure reporting. The recurring problem is that one path infers success from a weaker condition than the consumer requires. Centralize snapshot verification and retention eligibility, publication state, substitute validation and review selection. That removes duplicate decisions rather than adding more special cases.

**Verdict: request changes before merging.** Fix the destructive recovery paths and false evidence results first, then rerun the targeted regression cases and the offline suite.
