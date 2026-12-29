# Third review — corrections since round two, base `89ea9de`

## Disposition of A–M

| Finding | Disposition | Reproduction on the working tree |
|---|---|---|
| A · Restore destroys another writer's data | Solved | I opened the target and submitted a PDF during path repair and again just before the directory rename. Both restores returned `not_empty`; the other library's identity, job and inbox bytes survived. Refusal also left `.registry.sqlite3.partial.saved` alone. The overlapping-restore and same-second backup tests passed. |
| B · Wrong paper or crash during search | Solved | I deleted the selected passages between ranking and lookup, with and without reusing the IDs. For **both** FTS5 and literal search, round two returned another paper's `oranges` or raised `TypeError`; all four runs now returned the requested paper's `optimizers`. In the two-reindexer replay, the delayed builder left the winner `indexed`. |
| C · Rotation destroys the only good point | Solved in part | The genuine base-format **missing** inbox pair, older-registry rollback and invalid JSON (`{`) now preserve the good point. With a **corrupt but present** inbox file in the second base backup, restore checks were good then bad, yet a failed registry-only run with `keep=1` deleted the good full point. `_restorable` checks existence, not the legacy bytes. A parseable `{}` also still makes a full point eligible as registry-only. See 1 for new losses. |
| D · Punctuation certifies a numeric minus | Solved in part | The original `small—0.3` versus `small: −0.3` now fails in both directions. `small – 0.3` and `small--0.3` still verify against `small: − 0.3` in the same sentence. A space after the mathematical minus changes the result. See 5 for newly rejected correct quotes. |
| E · Contrary evidence ignored for a preprint | Solved in part | My delayed, independently selected v2 now stayed separate, breadth stayed two and publisher withdrawal did not remove it. The joined case with a different title and absent author list no longer created a substitute. Those controls had contrary evidence at the location lookup. Other paths regress; see 2–3. |
| F · Team restore with native data fails | Solved | A full team-to-team restore with an actual extracted PDF reopened with a readable native publication and a clean archive. The target retained `2770`, its default ACL and a `0660` registry. Round two failed on `native/`. See 4 for a different target-mode regression. |
| G · Reference and selector disagree | Solved | Bracketed `version:latest`, `version:2024` and `version:dead` each produced `malformed_pin` and one strict problem. A 32-digit unknown pin stayed explicit. `published version: NeurIPS 2024` produced matching unpinned keys and dossier title match `exact`. |
| H · Embedded EOF hides a cut update | Solved in part | The original note containing just `%%EOF` now passes complete and fails cut; a trailing comment mentioning `xref` passes. A note containing `startxref 123 %%EOF` or an embedded PDF still passes cut immediately after `endobj`. The match is not restricted to the outer trailer. See 6 for a new failure without a false end marker. |
| I · Capped page list certifies full coverage | Solved in part | With only `MAX_LISTED` scaled to two, three pages and `max_pages=10`, fresh extraction now gives a truncated second entry and `sections`. I also published the same input with the round-two child and retried with this one: same generation, `reused: true`, still `full_text`. `native_text.py:91–107,404–412` does not distinguish the changed ceiling semantics. This reuse matters if round-two publications exist; the actual ceiling is 50,000. |
| J · Pending checks disagree with adoption | Solved in part | Adoption during hashing now passes live verification and registry-only backup. The original corrupt staged inbox plus sound archive fails verification as it should. But I repeated it with a repair submission for a digest **already bound to a version**. Both checks passed (`pending: 0`), the old point was pruned and the restored job failed digest verification; the undamaged control succeeded. `maintenance.py:33–42` suppresses that job's inbox check. Track queued jobs independently of version digests. See also 7. |
| K · Settings leak through conversion errors | Solved | With an explicit disposable config I tested invalid `!!int`, `!!float`, `!!bool` and `!!timestamp` values. All emitted `invalid_config` with line 1; neither CLI JSON nor formatted tracebacks contained the marker. |
| L · Project membership overrides named inputs | Solved | For new links, identical bytes named only under A now give B `author_resolved` and dossier state `none`, both within one project and with the review recorded under B's project. A still gets `reviewed_input`. This is prospective: replaying a link created by round two retains its stored relation (`research_reviews.py:300–310`). |
| M · Status promises a restart | Solved in part | The restart promise is fixed: `UNSTART` parse calls went 1 → 2, `SCHEDULED` 1 → 1, uploads unchanged. Neither advice string explicitly requires checking current remote state before deletion. I let the remote finish after two queue timeouts; status still gave the deletion advice, while retry alone reached `indexed` with one total upload and one parse. Require that check in both messages (`ingest.py:326–332`, `service.py:331–337`). |

**Scope and checks.** I matched the supplied delta's 28 file entries against the comparison and working trees, traced callers and ran **135 selected offline tests** (all passed). Ruff on the delta's Python files and `git diff --check` on source, tests and the changed documentation passed. The reproductions below are separate disposable-store, mocked-provider and fault-injection checks against both revisions, not live observations or a full-suite claim. Source locations are relative to `src/agent_native_research_library/`.

## New High and Medium findings

### 1. High — A failed backup can now prune the last intact bytes from a damaged point

`maintenance.py:60–69,118–135,163–170,291–293`; `cli.py:437–443`.

`_restorable` gives a damaged registry an empty set. It also discards a digest from **every** location if the worker's preferred copy is bad. These are different questions: can restore proceed unattended, and is there a good original worth preserving? An empty set is a subset of every later point, even another failed one.

I tested two full-backup sequences with `keep=1`:

- I damaged a jobs index page of the copied registry. Integrity checking failed, but the library ID remained readable and the copied inbox PDF was byte-identical. The next snapshot had a sound registry but the original was missing.
- I ran the worker between copying the inbox and copying the archive, then shortened only the staged inbox file. The archived copy was byte-identical. The next snapshot lacked the original entirely.

Both newer backups returned `ok: false`. In both cases round two kept the older directory; this revision deleted it, leaving **zero intact copies in the backup root**. This is not a claim that a damaged registry is directly restorable. It is loss of recoverable files contrary to the new `--keep` guarantee.

**Fix:** Separate automatic restore eligibility from preservation. Protect points with unknown coverage, including damaged registries and invalid manifest shapes. Check each physical copy independently for salvage, and require a usable, verified replacement before deleting it. Recheck legacy candidates rather than treating a filename as proof. Test the number of good copies after pruning, not just the manifests.

### 2. High — A title-search hit can override an already verified, unrelated paper

`acquisition/sources.py:719–744,747–775`; `acquisition/transfer.py:238–245,272–287,406–414,524–556,740–751`; `acquisition/service.py:51–65,143–152`.

The new history check covers an OpenAlex location, not a title-search hit. `_add_preprint` now groups an existing item by arXiv ID alone. On a new item the later eligibility check exempts substitutes, and PDF title verification uses the substitute's **own** resolved title. None of those checks reconciles conflicting evidence with the publisher work.

- I independently verified an orchard paper, then requested an optimizer paper. The title-search feed returned the former's ID with the latter's title and author. Round two kept two works; this revision counted one and withdrew the orchard paper when I withdrew the publisher work. The independent paper already had contrary source facts before the search.
- Without the independent row, the same feed followed by disjoint history and a matching orchard PDF went from `title_mismatch` **before download** to `verified` / `accepted`. I also got acceptance when a positive location lookup was followed by contrary v2 history or contrary joined v1 staging. A consistent feed/history control succeeded on both trees.

**Fix:** Keep a proposed association distinct from a confirmed one. Use a shared comparison for every route and reconcile with existing and selected-edition evidence before grouping, withdrawal propagation or substitute handoff. Reject the association, not the independently selected paper. A historical search event must not enforce a disproved relationship.

### 3. Medium — New candidate lookups continue after exploration closes

`acquisition/sources.py:197–218,347–356,722–737`; `acquisition/provider.py:255–269`; `acquisition/ledger.py:229–235`.

`_is_preprint` calls `history` in the default `transfer` mode. That mode correctly lets delivery continue after the token budget closes, but here the host is still exploring unselected candidates. The check after the loop cannot undo those requests.

I closed the budget through `observe` while the exploratory OpenAlex response was in flight. The ledger recorded usage followed by **four new arXiv transfer dispatches** for four different candidate locations. No candidate was selected. Round two dispatched zero; the title-search request was correctly suppressed in both. This is new exploration, not completion of an already dispatched PDF transfer.

**Fix:** Pass `mode="explore"` through `history` for candidate checks so authorization is repeated at dispatch, including after pacing. Keep transfer mode for selected editions. Test closure midway through a multi-location response.

### 4. Medium — Restore silently replaces a guarded team directory with a private one

`maintenance.py:174–179,314–341`; `storage.py:55–58,165–181`.

`_keep_team` recognizes exactly `2770`. For an empty group-accessible root carrying a default ACL but missing setgid, or one with mode `2775`, normal opening deliberately refuses to privatize it. Renaming the private staging directory over that root now removes the evidence that would have triggered the guard.

I restored the same team backup to `0770` plus default ACL and `2775` plus default ACL. Round two retained both modes and ACLs and opening refused pending repair. This revision returned success, replaced each root with `0700` and no default ACL, wrote a `0600` registry and opened as private. Other members lose access. The properly provisioned `2770` control passed.

**Fix:** Share a non-mutating home-mode check with `ensure_dirs` before replacement. Refuse ambiguous team provisioning without changing the destination. Test the root mode and default ACL after refusal as well as after success.

### 5. Medium — Whitespace alone now invalidates correct numeric quotations

`quotes.py:63–76,97–110,179–183,211–216`.

`1e-4` receives `DASH` because the hyphen follows a letter. In `1e −4` the space immediately before the sign makes it `NEGATIVE`, as though the preceding operand were absent. The masks are disjoint. The same problem affects `n-1` versus `n −1` and `-0.3` versus `- 0.3`.

I tested both directions with the matcher and pinned the first pair in a full sentence in the audit. Round two verified it and saved the strict dossier. This revision returned `not_found`, one strict problem and `audit_failed`. The unspaced Unicode `1e−4` control still matched `1e-4`; dropping a definite internal minus still failed.

**Fix:** Recognize exponent and operand context across layout whitespace, and distinguish a spaced numeric sign from sentence punctuation. Do not globally allow `DASH` versus `NEGATIVE`: that would reopen D. Add strict-save tests with spaces on either side of a sign.

### 6. Medium — A cut incremental PDF is accepted and archived without its last trailer

`acquisition/transfer.py:156–169,282–287,740–751`.

The new revision-start expression requires consecutive digits/whitespace fields for an object and line-start whitespace for `xref`. PDF comments can separate tokens, and PDF whitespace includes NUL. A preceding valid trailer is then enough to pass the check.

I appended a revision beginning `% revision\n12 % updated\n0 obj` with a new information dictionary. In the complete file PDFium reported a valid cross-reference table and read the revised title. I cut immediately after `endobj`, before the new table and trailer. Round two returned `retry_wait / incomplete`; this revision returned `verified / accepted` and the worker **archived** the cut file. Removing the intervening comment restored rejection. A cut cross-reference-only update after NUL padding also changed from rejected to accepted.

**Fix:** Parse the suffix as PDF tokens, skipping comments and PDF whitespace, rather than treating the suffix as lines of ordinary text. Validate that the chosen end belongs to the outer revision. Test the complete and cut forms through handoff, including a nested trailer as in H.

### 7. Medium — Verification can block on a path the worker skips

`maintenance.py:46–71,264–271`; `storage.py:36–38`; `survey_intake.py:570–576`.

The new checker opens each candidate without the worker's regular-file test. With valid bytes in the archive and a directory at the waiting path, verification and full backup raised `IsADirectoryError`; the worker succeeded. With a named pipe there, verification blocked until I supplied a writer, then reported corruption. Round two skipped the non-file and verified the archive. A directory in place of the sole archived file also turned a reported missing original into an aborted backup.

**Fix:** Open candidates nonblocking, check the opened descriptor is a regular file before hashing, and keep the move-on-disappearance behavior. Skip non-files as the worker does. Test both the valid fallback and missing-original paths without leaving a blocked reader.

## Overall verdict

**Request changes.** The single-directory publication, read transaction and shared reference selector fix the original races and attribution mismatch. The two merge blockers are loss of recoverable originals and the use of tentative preprint matches as settled identity. Keep one explicit decision for each of file preservation, worker readiness and confirmed paper identity; they cannot safely be inferred from one damage list or search event. The most valuable regression tests are the paired failure sequences above, checking surviving bytes, actual worker outcomes, withdrawal scope and strict-save results.
