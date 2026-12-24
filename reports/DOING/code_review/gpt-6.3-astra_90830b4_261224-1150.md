# Acquisition resolver — final review of 90830b4

**Verdict: request changes before deployment. Four High and three Medium findings.** The original ten reproductions now have substantial fixes. The main remaining failure is that a source withdrawal is stored against the works visible at one instant, not necessarily against the paper to which it applies. I could reuse an earlier version after a confirmed withdrawal, and publish evidence from a preprint of a retracted work.

**Scope.** `feature/acquisition-resolver`, `2fafedc..90830b4`, with a separate pass over `330e506..90830b4` and the first review. Contract: `docs/design/doing/acquisition-resolver.md`, especially lines 44–82, 94–114 and 117–130. Root: `/home/yu/workspace/Agent-native_Research_Library-acq`. Source locations below are relative to `src/agent_native_research_library/acquisition/`; `../` denotes its parent. Test line numbers refer to `tests/unit/test_acquisition_sources.py` unless stated otherwise.

**Validation.** Ruff on all changed Python files and `git diff --check` passed. Source and transfer suites: **93 passed, 5 deselected**. I replaced session lookup and storage with in-memory stubs and excluded tests that access the token path. I also ran **20 in-memory pytest characterization cases** using the test fixtures, including hosted `cycle → attach → Bridge.tick`, mock transports, temporary registries, fixture worker imports and a controlled clock. These cases assert observed behavior, including defects, not acceptance of that behavior. Temporary HOME, isolated environment and test network guard; no live providers, credential files, existing library, installed host or CLI. No full-suite or live interoperability claim. The CodeGraph directory had no index, so I traced callers directly.

## Round-one disposition

| # | Result at HEAD | Execution-path evidence |
|---|---|---|
| 1 | **Partial** | `settle`, `LIVE`, `CITABLE`, `read` and `admission` now exclude recorded keys independently of `decisions`. Tests 292–337 cover both pre-import and archived siblings, stale publication and re-adjudication. They stop before a late import or a newly screened sibling (findings 1–2). |
| 2 | **Original cases fixed; reach still incomplete** | `sources.py:367–385,530–548` checks retraction on both OpenAlex calls. `transfer.py:389–449` handles it before retries and rechecks the parent in the child-insertion transaction (tests 338–355). This does not protect an already-created child or prevent every further dispatch (2–3). |
| 3 | **Fixed** | `withdrawals.py:32–50` keeps missing records out of the restoration branch. 404, 410 and OAI missing-ID cases pass, as does the resumable positive restoration test. |
| 4 | **Fixed for screened URLs** | `sources.py:75–138,266–275` separates venue parsing from publisher destinations. The supplied Nature URL did not get a publisher GET. Positive and negative venue patterns pass (374–433). |
| 5 | **Partial** | `provider.py:98–203,238–275` claims each hop and rechecks run access. Cancellation, destination cooldown and deferral pass (444–469). A destination 429 charged the destination only, with one logical attempt. Fresh work exclusions and long redirect delays still fail (3, 5). |
| 6 | **Disclosure fixed** | `sources.py:481–505` checks note visibility before extracting a marker; `openreview.py:181–197` returns a boolean. The host stores only a generic withdrawal reason, not restricted text (521–549). The scope of that generic exclusion is wrong for an existing substitute (2). |
| 7 | **Fixed** | `sources.py:303–304,344–361` → `transfer.py:209–213,317–325,513–525` → `../survey_intake.py:492–542`. Worker import retained the selected date without SQL repair; an earlier cutoff selected v1. A separate same-cutoff shared-stage case retained v2's day as well. |
| 8 | **Fixed** | `transfer.py:119–158,215–225` rejects engine `unreadable`, zero pages and digest mismatch, but retains parser-failure gaps. Invalid-only and invalid-then-good tests pass (550–573); a generated, valid textless page was accepted with `title_unchecked`. |
| 9 | **Partial** | An ordinary challenged PDF stops location iteration, a challenged title search records completion, and OpenReview's JSON challenge differs from expiry. Header/redirect ordering and same-login retries remain wrong (6–7). |
| 10 | **Fixed** | `sources.py:212–221,546–564` checks before searching and requests `explore` again at dispatch; `transfer.py:393–408` records a stopped search. No title GET after a prior stop, a stop inside the second OpenAlex response, or publication. Identified transfers remain permitted. |

## Findings

### 1. High — A withdrawal before first import can be bypassed by a new edition, shared staging or later local reuse

**Locations:** `transfer.py:228–258,271–294,306–326,552–593`; `service.py:119–165`; `../survey_intake.py:510–526`.

`withdraw` marks the registry only if `resolve` succeeds at that moment. Otherwise the durable facts contain just a run, work key and reason for each existing target. `settle` does not derive exclusions for new keys from them. The shared-stage query also selects verified donors with pending or accepted intake without checking their source events. Import and successful reconciliation never apply the earlier paper withdrawal to a newly created record.

**Reproduced:** v1 was accepted but not imported when the v2 lookup returned a withdrawal stub. Both existing keys were correctly excluded. Before import a second run of the same account/project/cohort acquired the excluded v1 from staging and returned a read reference without any GET. After the original worker import and reconciliation the new paper had no mark; a third run reused v1 without a GET. Separately, screening v1 *after* a v2 withdrawal in the same run raised breadth to one; when history then returned 404, v1 metadata was accepted.

**Fix:** persist a paper-scoped fact by normalized identity even before a registry row exists, distinct from submission-only exclusions. Consult it on screening, sharing and admission, exclude withdrawn donors, and bind it when an accepted import establishes identity. Preserve accepted jobs and historical receipts. Extend test 292 through actual import, reconciliation and another run, plus a later sibling screen.

### 2. High — Paper and submission withdrawal propagation are reversed for existing substitutes

**Locations:** `service.py:119–141`; `transfer.py:234–258,419–450`; `sources.py:497–501`; design lines 64–80.

**The owner's submission-only choice is sound.** Withdrawing an OpenReview submission is not evidence that the paper or an independent arXiv edition was withdrawn. The code correctly skips the paper mark, but `theirs.substitute_for == key` is outside the `paper` condition. Conversely, a paper mark learned via `settle` reaches only a matching identifier or registry ID, never a separate preprint linked by `substitute_for`.

**Reproduced in hosted cycles:** (a) A missing DOI produced a pending arXiv substitute from an OpenAlex location. Marking the DOI record retracted before the next cycle excluded the DOI but the host downloaded the child. `read` returned a reference and `publish` accepted it. (b) `login_required` led to a verified, readable arXiv substitute. After sign-in the public OpenReview note reported withdrawal. Both works became excluded and reading the preprint failed. Test 531 has an independently screened edition, not a generated substitute.

**Fix:** give immediate and registry-derived facts the same reach calculation. For a paper, first find all affected editions, then their generated substitutes. For a submission, exclude only that work; do not mark the record or exclude an existing independent edition. Keep relevance propagation separate. Test both orders above, including already-issued references.

### 3. High — Per-hop authorization misses fresh paper marks and loses the parent on substitute requests

**Locations:** `provider.py:238–255`; `sources.py:188–208,530–564`; `transfer.py:269–273,341–373,383–408,417–429`; `supervisor.py:120–154`.

The new callback rechecks run access, source and local lookup. For ordinary downloads it checks only *already projected* ledger exclusions, not a registry mark committed since the last `settle`. For substitute lookups `fetching=False` drops the key entirely because the same parameter also activates the work and increments attempts. Checking again at handoff or child insertion is too late to prevent the request.

**Reproduced:** while returning a Research Square redirect I marked the existing DOI record withdrawn. The host still fetched the asset PDF; only handoff stopped it. Dropping a parent in the fallback OpenAlex response still caused an arXiv title query. As a control, a relevance drop on the ordinary redirect stopped the asset GET, but persisted the reversible stop as permanent `error=withdrawn`. After reinstatement the hosted task had `withdrawn=0`, an accepted metadata job, no delivery and an empty pending list.

**Fix:** separate the identity being authorized from attempt activation. At every physical dispatch check the effective paper/submission status and current decision for that identity, including fallback requests. A temporary relevance drop should suspend delivery without creating a permanent source failure; re-inclusion must be runnable. Retain the final admission checks.

### 4. High — Manual intake can accept a new file after a mark, while rejecting replay of an existing receipt

**Locations:** `../survey_intake.py:235–261,269–285,305–326,510–526`; `transfer.py:454–464`.

The only manual file check runs before capture, on separate registry reads. The final registry writer inserts the job without rechecking; manual `submit_survey` has no acquisition `admission` guard. The early check also precedes the idempotency lookup.

**Reproduced:** with v1 archived, I set the paper mark at the end of the real v2 `_copy`, before the job transaction. The submission returned `accepted` and the fixture worker imported v2 successfully. In a different case an identical submission returned its duplicate receipt before the mark but `rejected/withdrawn` after it. This is different from allowing an already accepted job to finish.

**Fix:** after matching any existing receipt, verify all resolved identities for a *new* file using the same registry write transaction that creates the job and survey item. Do not turn an existing receipt into a new refusal. Test a mark during capture, a matching replay and a genuinely new file after marking.

### 5. Medium — A redirect with a long relative Retry-After never reaches its destination

**Locations:** `provider.py:160–166,186–203`; `transfer.py:209–217,326–328,353–371`; `supervisor.py:157–198`.

If the requested pause exceeds `MAX_WAIT` (15 seconds), `paced` raises `Cooldown` and discards the validated next hop. The work stores only the retry time. The next cycle rebuilds the plan from the origin, which may validly return the same relative delay on every redirect.

**Reproduced:** with a stable 302 and `Retry-After: 30`, I advanced the clock past each persisted retry. Three eligible hosted cycles made three origin GETs and zero destination GETs, each ending in another cooldown. Test 444 proves the first deferral, not eventual delivery.

**Fix:** resume the validated hop after its deadline rather than requesting a fresh redirect on every wake. Preserve the hop limit, revalidate authority, destination and pacing at resume, and keep credentials and sensitive redirect parameters out of audit logs. Test across cycles and cancellation during the wait.

### 6. Medium — Challenge headers are checked too late on redirects and OpenReview errors

**Locations:** `provider.py:183–213`; `openreview.py:148–168`; `sources.py:488–495`; `transfer.py:215–225,390–408`.

The dispatcher handles a redirect before callers can run `check`. OpenReview also interprets some statuses before generic challenge detection. Stopping the location loop once a `challenge` exception is raised does not help when that exception never occurs.

**Reproduced:** a 302 carrying `cf-mitigated: challenge` was followed and the destination PDF became `verified`. An OpenReview notes 403 with that header and no JSON challenge name became `not_public`; a 401 with `x-amzn-waf-action` became `login_required`. A challenged primary OpenAlex lookup also caused the identical lookup again in the substitute path, rather than retaining that refusal as the lookup result.

**Fix:** detect challenge headers on each physical response before redirects or provider status mapping. Keep the JSON challenge distinction. Do not replay the same challenged endpoint merely because resolution changed phases; retain independently permitted fallback routes. Exercise challenged redirects, header-only errors and duplicate lookup counts.

### 7. Medium — The current OpenReview session is retried as new, then masks a newly held PDF

**Locations:** `supervisor.py:92–113,126–154,157–198`; `sources.py:481–495`; `transfer.py:271–294`; test 921.

`done` records only `requeued` events, not the login used on the initial attempt. A first challenge with an existing session therefore permits another request without a new sign-in. Once that login cause is recorded, the same `elif login` still wins over `held`; the later deduplication check discards it without considering the holding.

**Reproduced:** an enrolled work started with a synthetic valid session and got two notes requests on consecutive cycles for the same challenge, with no login change. I then submitted and imported a matching public PDF by hand. `transfer.archived` found it, but another cycle left `error=challenge` and `pending=[]`. Test 921 starts signed out, so the first actual session is already recorded as a requeue cause.

**Fix:** remember the non-secret session generation actually used for each failed attempt, including the first. Consider unconsumed causes independently, preferring an intact local edition. Test initial signed-in challenge, unchanged login, actual replacement login and a new holding while the same login remains configured.

## Architecture and test priorities

The plan/transport split, durable intake receipts, sourced edition date and separate relevance decisions are useful boundaries. The remaining duplication is consequential: `withdraw` and `settle` compute different reach; work authorization is coupled to attempt accounting; `pending`, `requeue`, `pump` and `Bridge.tick` infer runnable work separately. Replace the parallel reach checks with one scope-aware calculation and derive runnable reasons before deduplicating them. Keep the event history for audit, not as the sole identity of a paper withdrawal.

Prioritize cross-cycle tests ending in an observable result: allowed or denied read/publication after a worker import, the correct substitute after a later source fact, and either successful delivery or an explicit terminal outcome after a cooldown or login change. The passing single-step tests do not establish those properties.
