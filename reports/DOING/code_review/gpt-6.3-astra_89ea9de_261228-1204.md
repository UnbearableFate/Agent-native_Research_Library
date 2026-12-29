# Final review — fourth correction delta against `89ea9de`

## Disposition of the third review

| Finding | Disposition | Independent replay on the working tree |
|---|---|---|
| 1 · Loss of salvageable files | Solved | I damaged a jobs index while keeping the library ID readable, then made a backup missing the original. Separately I cut the staged inbox copy during adoption, leaving a sound archive copy, then backed up without that original. Both failed runs with `keep=1` pruned nothing and left one intact copy. A different replacement test fails below. |
| 2 · Title hit overrides contrary evidence | Solved in part | A stale title hit with disjoint history no longer triggered a download. The independently selected item stayed separate, breadth two, and survived publisher withdrawal. The matching control was accepted. In the acknowledged changed-history and joined-staging cases I still got `verified` / `accepted`, breadth one and propagated withdrawal. Neither case is counted as a new regression. |
| 3 · Dispatch after the budget | Solved | Closing the account through `observe` during the second OpenAlex response produced zero subsequent history or title requests, versus four new history dispatches before. The test closing during the first history request also passed. |
| 4 · Team root silently made private | Solved | Restore refused both `0770` and `2775` with default ACLs, leaving their modes and ACLs intact. A `2770` team restore reopened with native text, a clean archive and a `0660` registry. The combined relocation/restore test also checked the target inode and absence of a relocation mark. |
| 5 · Refusal of equivalent numeric quotes | Solved in part | `1e −4` / `1e-4` and `n −1` / `n-1` now passed the pinned audit and strict save. `x = −0.3` / `x = - 0.3` passed too. The acknowledged `of −0.3` / `of - 0.3` still failed. See finding 3 for an exact-copy failure outside that trade-off. |
| 6 · Comment- or NUL-prefixed PDF revisions | Solved | The complete update still exposed its revised title. The cut through the commented object now led to `retry_wait / incomplete`, not intake; the cut NUL-prefixed cross-reference update also failed. See finding 4 for a different prefix. |
| 7 · Blocking on non-files | Solved | With a directory or named pipe in the inbox and a good archived file, verification and adoption succeeded. The pipe reader finished without a writer. A directory instead of the only archive file yielded `missing` and a published `ok: false` backup rather than an exception. |
| C · Reliability of rotation evidence | Solved in part | I recreated the base-format pairs with missing, already corrupt and later damaged inbox bytes, an unreadable index and a `{}` manifest. None displaced the good point. Rollback to the older registry also retained the extra original. For **current-format** points, a file damaged in place after backup or a subsequently torn registry index can still displace the good point. The manifest describes creation, not present integrity. Finding 1 isolates a new regression even when the expected path is absent. |
| D · Punctuation versus a definite minus | Solved in part | All three earlier `small—0.3`, `small – 0.3` and `small--0.3` controls against a colon and definite minus now failed as intended, including the spaced minus. Group labels now give a different result; see finding 2. |
| E · Preprint identity | Solved in part | The delayed independent v2 and missing-author staging controls stayed separate. A shared given name alone was rejected. In the reverse collision, the preprint's surname equaled only the publisher author's **given** name: the independently verified unrelated work was grouped and withdrawn. `acquisition/sources.py:720–746` still checks against every publisher word. Using only the publisher initial prevented the link. Compare family names on both sides. |
| H · End marker inside an object | Solved in part | The complete note and embedded-PDF controls passed; cuts after the outer `endobj` failed even with a full inner trailer. Cutting immediately after the embedded PDF's EOF, before the outer `endstream`, still passed. No closing token remains to disambiguate that boundary. |
| I · Reuse of a capped extraction | Not solved | Unchanged, limited to the **unreleased round-two** cache in this replay. With the ceiling scaled to two, the old three-page extraction was reused as `full_text`; a fresh extraction reported the gap and `sections`. No evidence of a released-cache migration problem. |
| J · Pending repair hidden by a bound version | Solved | I repeated the worker interleaving on a repair submission with an existing version. The snapshot now reported `pending: 1`, detected the damaged inbox copy, and did not prune. Its restored worker failed as predicted; the intact control succeeded. Live verification and registry-only backup also passed when adoption happened during hashing. |
| M · Deletion advice after timeout | Solved | After two queue timeouts I let the remote finish. Status now requires checking that it **still** waits; retry reached `indexed` with one total upload and one parse. `UNSTART` went from one parse to two; `SCHEDULED` stayed at one. Both messages cover late completion. |

I matched all 15 delta entries to the supplied round-three tree and working files. **259 selected offline tests passed**; Ruff on the changed Python files and `git diff --check` on the reviewed source, tests and documents passed. The following are separate differential probes with disposable stores, generated PDFs, fake index data and mocked providers. Paths below are relative to `src/agent_native_research_library/`. No live provider behavior or frequency is inferred.

## New High and Medium findings

### 1. High — An incomplete repair file can authorize deletion of the only good backup

`maintenance.py:131–144,172–179,300–302`; compare `_places` at `47–53`.

The new archive walk uses `Path(name).stem` anywhere in the tree for both *possible salvage* and *sure replacement*. A canonical PDF, a partial copy named `<digest>.part` and a quarantined `<digest>.bad` all count alike. The manifest never verified the latter paths.

I made two healthy full points. In the newer one I simulated an interrupted repair: the expected PDF was absent and only the first 1,024 bytes remained under `<digest>.part`. I removed the live original. The older restore verified; the newer did not. A registry-only backup with `keep=1` returned `ok: false` but removed the older full point, leaving **zero byte-identical originals**. I got the same result after moving a shortened file into a quarantine subdirectory as `<digest>.bad`. Round three retained the good point in both cases. Simply removing the file, without leaving a matching stem, also preserved it on this tree.

**Fix:** Use the broad walk only for salvage. For replacement credit require the correct regular file at a worker/restore path, not just a matching stem. Revalidate the candidate registry and required bytes before irreversible pruning, or use equivalent current integrity evidence. Test rotation while a repair is incomplete.

### 2. High — A group label can turn a positive result into a verified negative one

`quotes.py:68–77,98–113,201,230–235`.

A single letter, digit or closing parenthesis before a space now counts as a subtraction operand. This downgrades an attached mathematical negative to `MINUS`, which the comparison table allows to match a punctuation `DASH`.

I indexed `Change in group A – 0.3 points; group B – 0.7 points.` A pinned quotation reading `Change in group A −0.3 points; group B −0.7 points.` was **verified**, with zero strict problems, and saved. Both the base and round three rejected it. I obtained the same reversal after `cohort 2` and `(n=40)`, common labels in results lists. An em dash instead of the en dash did not match the negative. The positive reading of the same en-dash line also verified.

**Fix:** Do not infer arithmetic from the last character of a prose label alone. Preserve a definite sign when a number follows a group label or parenthetical description, and distinguish punctuation dashes from subtraction in a formula. Test positive and negative readings against the same pinned text alongside `n −1`.

### 3. Medium — Strict save rejects a verbatim excerpt beginning at a spaced sign

`quotes.py:98–109,230–248`.

In `We obtain x = - 3 units from the final step.` the source sign is `NEGATIVE` because it follows `=`. Copying exactly `- 3 units from the final step.` into a quotation makes the same sign a possible bullet (`DASH`) because the excerpt has no left context. Both the base and round three verified and saved it; this tree returned `not_found` and `audit_failed`. Including `x =` or changing the quote to `-3` made it pass. This is not the stated policy for a hyphen following a word.

A related refusal occurred for `(1, − 2, 3)` copied with an ASCII minus as `(1, - 2, 3)` in a full sentence: the comma was taken as a possible list introduction even inside a tuple.

**Fix:** Resolve ambiguous excerpt-initial signs against the matched source context, or allow a literal signed-token match before the layout heuristics. Use actual list boundaries rather than every comma for the bullet exception. Do not generally equate `DASH` and `NEGATIVE`.

### 4. Medium — A publisher suffix hides a cut incremental save

`acquisition/transfer.py:156–172,286–290,439–441,721–756`.

The new start check is anchored after whitespace and PDF comments. The verifier also accepts publisher text such as the HTML comment in its own test. An editor saving incrementally can preserve those bytes and append a new object **after** them. A transfer cut inside that object has neither a recognized prefix nor an `endobj` yet.

I retained the test's `<!-- served in 12 ms -->` suffix, appended an information dictionary with a longer subject, and cut 1,024 bytes after the original PDF. The full update had a valid cross-reference table and the revised title. The cut opened with the old title. Both older trees returned `retry_wait / incomplete`; this tree returned `verified / accepted` and the worker **archived** the cut bytes. Removing the HTML comment or cutting after `endobj` restored rejection.

**Fix:** After skipping tolerated publisher material, continue looking for structural revision starts throughout the remaining suffix, outside comments. Do not rely on a closing object token to detect a transfer interrupted mid-object. Include the accepted suffix followed by both complete and partial updates in the handoff test.

### 5. Medium — A transient malformed history response permanently ends the search

`acquisition/sources.py:382–414,724–744`; `acquisition/transfer.py:505–531,976–991`; `acquisition/supervisor.py:199–206`.

`invalid_page` now returns the same negative as a missing or contradictory record. When there is no successful alternative, `substitute` writes a completed `substitute_search` with no hit and no failure reason. The supervisor and `unsearched` then exclude it.

I returned HTTP 200 with truncated XML during a title hit's history lookup, then restored the correct response and made retries due. Two more passes made **no** history request and obtained no copy. The same happened with a named location and an empty fallback feed. Both older trees recovered and accepted the PDF. A 503 control still retried on this tree. An interrupted upstream response served as a successful page is not evidence that the paper differs.

**Fix:** Continue looking for other valid hits, but keep an inconclusive lookup retryable if none succeed. Distinguish unavailable evidence from contrary evidence; do not group an unchecked hit.

### 6. Medium — The new family-name test drops valid renamed preprints with author suffixes

`acquisition/sources.py:362–380,720–733,745–746`.

Raw author strings are free text. The last multi-character word can be a suffix rather than the family name. I supplied a publisher location with a revised title and the same initial and family name on both records, but `Jr.` after the arXiv name. Both older trees accepted the matching PDF. This revision made no PDF request and completed the search without a substitute. Adding a comma before `Jr.` alone restored the match; `III` without a comma also failed. The title fallback cannot recover an edition with a genuinely different title.

**Fix:** Preserve individual names on both sides, normalize common suffixes and handle known name-order conventions before comparing family names. Include the reverse given-name collision from E as a negative control rather than reverting to arbitrary word overlap.

### 7. Medium — A paced title hit can be rediscovered indefinitely without validation

`acquisition/sources.py:732–740,749–764`; `acquisition/provider.py:99–132,136–150`; `acquisition/transfer.py:499–524`.

The title request and the new history check share one pacing key. When the next turn is more than 15 seconds away, the check defers, but the candidate ID exists only in the current call. On the next turn the search spends that turn obtaining the same ID again.

With a mocked successful feed reporting exhausted quota and `Retry-After: 30` on each response, I advanced the clock 31 seconds between passes. Five passes made five title requests, **zero history requests and zero downloads**. Both older trees made one title request and delivered the PDF. A one-off pause on this tree recovered after repeating the search. The continuing failure requires a repeated pause on successful search responses, not ordinary three-second pacing.

**Fix:** Retain the unconfirmed candidate across cooldowns and resume at history validation under fresh `explore` authorization. Do not relax pacing or grant breadth credit while waiting.

## Overall verdict

**Request changes.** The split between salvage and guaranteed replacement is useful, but the latter still needs proof at the actual restore path. The other blocker is the strict audit certifying opposite signs in ordinary results lists. Keep the shared home guard and dispatch-time budget check. For the remaining issues, preserve the context needed for the next decision: the source context of a sign, the rest of a PDF revision, and a pending candidate distinct from a completed search. The paired controls above should be regression tests, especially the surviving byte count, strict-save outcome and worker handoff rather than helper results alone.
