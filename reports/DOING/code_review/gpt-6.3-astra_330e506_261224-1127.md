# Acquisition resolver review — 330e506

**Verdict: request changes before deployment.** The resolver does separate a missing publication from a newly found preprint, uses the owner's OpenReview session, and introduces no browser. The no-withdrawn-papers decision does not hold across editions, retries and operator checks. The host also makes some requests outside the documented routes and stop conditions.

**Scope and validation.** Reviewed `git diff 2fafedc..330e506` on `feature/acquisition-resolver` against `docs/design/doing/acquisition-resolver.md`, including the acquisition ledger, delegated API, provider, registry, retrieval, worker intake and skill contracts. Root: `/home/yu/workspace/Agent-native_Research_Library-acq`. Code locations below are relative to `src/agent_native_research_library/acquisition/`; `../` denotes its parent. Test names without a file refer to `tests/unit/test_acquisition_sources.py`.

Ruff passed on all changed Python files. Ran the source and transfer unit suites with `-k 'not openreview and not login'` and session lookup stubbed out: **48 passed, 15 deselected**. Also ran **13 in-memory characterization cases** under pytest using the same temporary-library fixtures, network guard, mock transports and a stubbed session. Observations below describe current behavior, not passing acceptance criteria. No real credentials, provider requests, or existing library were used. No live API compatibility or full-suite claim. The local CodeGraph index directory was empty; call paths were checked directly.

## Findings

### 1. High — A source withdrawal can leave an earlier edition citable or be reversed by a relevance decision

**Locations:** `transfer.py:229–239, 414–446, 549–579`; `service.py:165–209, 297, 399, 419–422, 560–568`; `api.py:33–38, 91–93`; `bridge.py:84–100`.

`withdraw()` changes one work key and its generated children, then marks the registry paper. Already-ready sibling editions are not revisited. Task counts and publication consult the mutable `decisions` row, not the authoritative paper mark. The delegated `adjudicate` command also writes that same row, defaulting `withdrawn` to false.

**Reproduced:** archived v1, then screened v2 in the same run with a latest withdrawal stub. The registry was marked; v1 remained `verified`, withdrawal flag 0, breadth 1. A fresh task read of v1 returned a reference and `publish` accepted it. Separately, regrouping a source-retracted DOI with `withdrawn=false` changed breadth from 0 to 1 and its metadata submission was accepted. The current withdrawal test checks a different run and new screens, not a previously ready edition or later adjudication.

**Fix:** keep source status independent of reversible relevance decisions. Resolve an effective exclusion across the normalized paper identity, known aliases and dependents, including works without a registry row. Apply it to live counts, metadata admission, task reads and publication; invalidate stale task snapshots on source changes. Preserve archived bytes and historical receipts. Test both sequences above, including operator marks after a read.

### 2. High — The substitute path can download a copy after learning of a withdrawal

**Locations:** `sources.py:336–339, 466–481`; `transfer.py:356–410, 691–708`; `service.py:184–196`.

The main DOI path checks `is_retracted`; the second OpenAlex lookup in `preprint()` consumes only locations. Also, `unsearched()` checks the parent decision before the search, but `substitute()` checks only run access when inserting the result. A decision made during the search has no child to propagate to yet. The edition lock does not serialize `adjudicate()`.

**Reproduced:** the first OpenAlex response had no open version; the fallback response marked the work retracted and listed arXiv. The parent stayed `not_open` and the PDF became `verified` on the next pump. In a second test, withdrawing the parent inside the mock title-search response left it withdrawn but its new child live and verified.

**Fix:** centralize retraction handling for every OpenAlex lookup and handle `Withdrawn` before the generic retry branch. In the same ledger transaction that commits a substitute and its search outcome, recheck parent eligibility, current state and decision. Do not schedule a child of an excluded parent. Add changed-response and in-flight withdrawal tests.

### 3. High — An unknown arXiv record clears a confirmed withdrawal

**Location:** `withdrawals.py:33–47`; see `sources.py:263–269` and `provider.py:181–188`.

HTTP 404/410 and OAI `idDoesNotExist` become `not_found`. The sweep sets `reason = None` and increments `unknown`, then treats that result as proof of restoration. **Reproduced:** a marked paper receiving 404 yielded `unknown=1, cleared=1` and a null registry mark. It is again eligible for search, screening and local reuse even though the source supplied no replacement version.

**Fix:** distinguish unknown, confirmed current and confirmed withdrawn. On unknown preserve the mark and advance/report the cursor without entering the restoration branch. Test 404, 410 and OAI missing IDs alongside the positive restoration case in `test_withdrawal_check_is_resumable`.

### 4. High — Screened URLs inherit the full publisher destination list

**Locations:** `sources.py:31–64, 81–92, 108–118, 209–217, 397–411`; design routing table and Safety section.

The design allows model-entered venue identifiers for ACL, NeurIPS, PMLR and CVF, rebuilt by the host. Instead `source_of()` accepts anything `publisher_url()` permits for OpenAlex results and redirects. Normalizing the scheme and removing the query does not validate a venue identifier or rebuild its path. `_publisher()` sends arbitrary PDF paths directly and reads other paths as landing pages.

**Reproduced:** screening `https://www.nature.com/sample.pdf` caused a GET of that exact supplied URL, no DOI lookup, and a `verified` result. This is not unrestricted Internet access; it is a real expansion of the agent's authority within the publisher list, including routes that should require an independent source record.

**Fix:** separate model-input parsers from downstream destination validation. Accept only recognized venue/edition patterns, extract the identifier and reconstruct canonical URLs; otherwise return `no_route`. Test unsupported publishers, non-paper paths on supported venues and positive canonical routes. Keep broader publisher destinations available only through authorized resolution.

### 5. High — Redirect hops bypass cancellation, destination pacing and Retry-After

**Locations:** `provider.py:114–132, 149–159, 168–178, 212–257`; `sources.py:148–161`.

`paced()` runs the authorization callback and claims the initial provider once. A redirect validates the next URL but immediately sends another GET inside that original lock. It neither checks run authority again nor claims the destination's pacing slot. The redirect's own `Retry-After` is skipped, and a final response's cooldown is recorded against the original provider.

**Reproduced:** the mock Research Square endpoint cancelled the run before returning a redirect. The host still requested the asset-host PDF; cancellation was noticed only later. The existing denied-host test verifies the URL allowlist, not continued authority or timing on allowed hops.

**Fix:** make each physical GET pass through authorization and pacing for its actual provider. Close the prior response, account for its delay, then reauthorize before the next hop. Preserve logical attempt accounting and credential boundaries. Test cancellation on a redirect, a destination already cooling down, and a redirect with `Retry-After`.

### 6. High — A private OpenReview withdrawal field reaches task details and can reach the shared registry

**Locations:** `sources.py:428–438`; `openreview.py:175–191`; `transfer.py:229–239`; `service.py:399, 460–466`.

`_openreview()` extracts the withdrawal marker **before** checking public readability. `withdrawn()` returns the raw venue or invitation string, and `field()` ignores that field's readers. The string becomes the task correction and, for a known paper, the shared registry reason. The public PDF gate does not protect this metadata.

**Reproduced:** a reviewers-only mocked note with a restricted venue marker returned `OpenReview: ReviewerOnly/Workshop/Withdrawn_Submission` in delegated `details`. No private PDF was requested. The existing private-note fixture has empty content and misses the disclosure.

**Fix:** enforce public visibility before exporting any note-derived value, including field-level visibility. Keep nonpublic outcomes generic and fail closed on downloading a known withdrawal; never persist restricted venue/invitation text. Test private withdrawn notes and restricted fields on otherwise public notes in both task and registry outputs.

### 7. High — The resolver discards the arXiv date needed to enforce later cutoffs

**Locations:** `sources.py:225–243, 273–278, 283–301`; `transfer.py:89–101, 210–214, 469–479`; `../registry.py:1362–1386`; `../survey_intake.py:495–506`.

History knows the submission day, but only the version label survives the plan and handoff. The worker therefore has no version date to store. An earlier unversioned request correctly permits genuinely undated legacy holdings, but now treats a version the resolver itself dated as unknown.

**Reproduced:** acquired and imported v2 dated 2021-02-02 via the ordinary worker fixture. Its `version_date` was `None`. A new unversioned task with cutoff 2021-02-01 reused v2 without a request instead of selecting v1. `test_held_version_dated_after_cutoff_is_not_reused` inserts the missing date manually, masking the loss.

**Fix:** carry the selected source day and provenance durably with the edition through staging, restart, shared delivery and intake. Use the existing sourced version-date mechanism, not the work's publication date. Repeat the current test without its SQL insert.

### 8. High — A structurally unreadable DOI download is accepted as a textless PDF

**Locations:** `transfer.py:119–155, 216–226`; `../native_child.py:279–285`; `../survey_intake.py:156–183`.

`extract()` reports `corrupt` for a failed document open, zero pages or digest disagreement. `verify()` catches that error alongside parser unavailability and returns success with `title_unchecked`. A missing text layer on an actual PDF is allowed; a positive integrity failure is not. The intake signature check does not repair this distinction.

**Reproduced:** a mocked published DOI location returned only `%PDF-1.4`, a line of junk, `startxref`, `0` and `%%EOF`. The work became `verified`, intake `accepted`, then `archived`. This also prevents trying a later good location. `test_parser_and_pacing` in `tests/unit/test_acquisition_acceptance.py` covers a timeout, not a corrupt input.

**Fix:** preserve structured parser outcomes. Reject confirmed corruption or integrity mismatch; distinguish unavailable extraction from a successfully opened document with no text. Keep valid scans with the documented gap. Test an unreadable first location followed by a valid PDF, and a valid scan separately.

### 9. Medium — Bot challenges do not consistently terminate the attempt

**Locations:** `transfer.py:216–226, 366–375, 691–708`; `supervisor.py:172–177`; `openreview.py:148–168`; `provider.py:181–188`.

`fetch()` continues to the next location on every permanent error, including `challenge`. Conversely, a substitute lookup retries almost every `LibraryError`, even a permanent challenge, without recording search completion. OpenReview maps `ChallengeRequiredError` to `login_required`, contrary to the design's explicit `challenge` status; the refusal fixture currently expects this mapping.

**Reproduced:** after a `cf-mitigated` 403 the same attempt requested a second PDF on the same publisher and reported `verified`. A challenged arXiv title search scheduled another attempt in 60 seconds; advancing the retry gate issued the same request again while progress already reported ready. No challenge-solving code was observed.

**Fix:** give challenges a terminal disposition at every dispatch layer, distinct from expired credentials. Persist the fallback outcome separately from the missing edition's error and retry only transient failures. Test multi-location challenges, repeated host cycles and genuine login expiry.

### 10. Medium — Title discovery starts after the shared exploration budget has stopped the task

**Locations:** `sources.py:148–161, 484–500`; `transfer.py:356–368, 676–708`; `ledger.py:219–228`; `skills/ordinary-research-survey/acquisition.md`, step 5.

`Requests.get()` always requests `transfer` authority. The fallback's free-text arXiv query discovers a previously unidentified work, but only `explore` checks the shared budget. Transfer also permits finished runs. This is different from fetching a known edition or resolving a known alias.

**Reproduced:** screened an S2 identifier, then reported 1,050 tokens against a 1,000-token budget before pumping. Progress showed `budget_reached`, yet the host issued a title query and inserted a second work. The existing post-stop transfer test covers an already identified arXiv edition.

**Fix:** gate new title searches at dispatch with exploration authority, while allowing already identified deliveries and accepted jobs to finish. Represent stopped discovery explicitly so the supervisor does not continually reschedule it. Test the stop before lookup and between deterministic lookup and title search.

## Architecture and test priorities

The plan/transport split, durable staged edition, independent intake receipts and reuse of existing retrieval predicates are good boundaries. The weak point is ownership: source facts, human decisions and task eligibility currently share mutable fields, while request policy is split across several loops. A single effective eligibility check, one source-record interpreter per provider and one per-hop dispatcher would remove duplicated checks rather than add more flags. Derive pending and retry decisions from the same outcome rules used by the pump.

Prioritize end-to-end tests spanning two editions, two runs and an intervening worker import, plus state changes inside mock responses. Keep positive controls for public OpenReview PDFs, lawful preprint grouping, scanned PDFs, and deterministic deliveries after a budget stop. The existing route fixtures cover the happy paths but do not establish these cross-step guarantees.
