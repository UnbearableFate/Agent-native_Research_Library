# Paper search and download: fix the download routes first, leave the headless browser out

The loss is on the download side. The host can fetch one thing only: an arXiv paper whose identifier carries a version number. In production, 85 of the 88 entries reported as unavailable were refused by that rule before any request was sent. An identifier resolver and a few open-access routes would recover 30 of the 56 works that have no original, without credentials or a browser.

Main limit: the data comes from 12 managed tasks, mostly on machine-learning training topics, so venues common in HPC (ACM, IEEE) barely appear. Route availability was probed with single requests; no new downloader was run.

## What changes?

Three cases from production:

| Screened as | Today | Proposed |
|---|---|---|
| `arxiv:2605.08560` (no version) | `edition_required`, nothing sent | Pick the newest version dated on or before the task cutoff, download it, record the version |
| `doi:10.5281/zenodo.24543999` | Same refusal, although `doi` is a configured delivery source | Ask Zenodo for the file list, download `paper.pdf` |
| `openreview:0BXKsjKlFJ` | Same refusal | No open copy found: download with the member's own OpenReview login, or list it for manual download |

```mermaid
flowchart TD
    S["Screened work: identifier and title"] --> H{"Held under any identifier or title?"}
    H -- yes --> R["Reuse it"]
    H -- no --> A{"arXiv copy?"}
    A -- yes --> V["Choose version by cutoff, check withdrawal"]
    A -- no --> O{"Open-access route?"}
    O -- yes --> F["Fetch from an allowed host"]
    O -- no --> C{"Member credential for this source?"}
    C -- yes --> F
    C -- no --> M["Manual list: a person downloads and imports"]
    V --> F
    F --> K["Verify file and title, record the edition delivered"]
```

Only the last branch needs a browser, and it is the member's own.

### Phase 1: resolver and open routes (no credentials, no new dependency)

1. **arXiv without a version.** Resolve it from the version history (arXiv's OAI-PMH `arXivRaw` record lists every version with its date). Code: `acquisition/transfer.py` (`acquire`), `acquisition/provider.py` (`download`).
2. **Withdrawn and removed papers.** A 404 is now just `unavailable`. Report `withdrawn` or `removed` with arXiv's comment, and never fetch a removed paper.
3. **Other identifiers**, in this order: local holdings, an arXiv copy, an open location listed by OpenAlex, venue rules (ACL Anthology, PMLR, NeurIPS proceedings, Zenodo, Research Square).
4. **Wrong-file check.** Require the title on page 1 of every non-arXiv file. arXiv files already get a version-stamp check.
5. **Honest status.** Replace the catch-all `edition_required` with codes that say what happened. Re-check unavailable entries when holdings or routes change: 29 of the 85 distinct "missing" titles are already held.
6. **One delivery path.** The DOI path (`transfer.deliver`) waits for an external resolver that does not exist; only tests call it, yet `doi` is accepted as a source. Replace it and the `implemented_delivery` / `trusted_delivery` split.
7. **Unchanged safety rule.** The host never fetches a URL typed by a model. URLs come from an identifier or a metadata service and must be on a host allowlist. Pace each provider (arXiv: one request every three seconds, one connection).

Acceptance: run the resolver on a copy of the ledger and registry; 30 of the 56 should become verified originals. Then update tests, `docs/acquisition*.md` and the survey skill. Deployment to fern01 needs your approval.

### Phase 2: routes that need your credentials

- **OpenReview.** Anonymous PDF and API requests now get a 403; the API names it `ChallengeRequiredError`. The official docs say to log in even for public data. Use each member's own account, because the terms forbid letting a third party use yours. Honor `429` and `Retry-After`. Test one signed-in PDF request before building anything: I have not. 20 works depend on it.
- **OpenAlex key (free).** $1 of usage a day, about 100 cached PDFs at $0.01 each. Without a key the $0.10 daily budget is shared by everyone on the network. Cached PDFs keep their original copyright.

### Phase 3: manual downloads

The library lists what is still missing, with links. A member downloads in their own browser with their institutional access and drops the file into their import folder; the library attaches it to the waiting entry and verifies it. This covers SSRN, ACM and IEEE without automating against their bot checks.

### Search

The problem is smaller here. The agreed design (protocol 4) has agents search with their own tools; keep that.

- Show what the resolver found (version chosen, withdrawn, removed, title mismatch) in `details`, so an agent can drop or replace a bad hit within the same task.
- Add working routes to `search-strategy.md`: arXiv API, OpenAlex title search and citation traversal (`filter=cites:…`), Semantic Scholar with a key, OpenReview after login.
- Semantic Scholar appears 12 times in the search receipts and never succeeded (8 HTTP 429, 4 with no recorded reason). Check whether agent sessions receive your key.
- Use one name per source in receipts (today `OpenAlex`, `openalex`, `openalex-api`, …).

## Why the result follows

A headless browser helps when a PDF link exists only after a page has run JavaScript. None of the 56 gaps is that case. The causes are a missing version number, a missing route, a login requirement or a bot check.

The sites that refused plain requests (OpenReview, SSRN, ACM, IEEE) used bot checks. Passing them means making automation look like a person. That risks a banned account or a blocked university address range, and it breaks the project rule never to bypass safety controls.

Reconsider if, after phases 1 and 2, open-access works remain whose link appears only after JavaScript and without a bot check. The narrow form would be Playwright with a domain allowlist, no stealth plug-ins, a stop at any challenge, a sandbox with no access to the library, and the same file checks.

## What the evidence can decide

### Where downloads fail (production, 2026-12-24)

| Measure | Value |
|---|---|
| Screened entries in 12 managed tasks | 829 |
| Original obtained (621 downloaded, 120 reused) | 741 (89%) |
| Unavailable entries | 88: 85 `edition_required`, 3 `unavailable` |
| Archived files that came from arXiv | 1,337 of 1,337 |
| Distinct screened titles with no original anywhere | 56 of 719 |

The 56, by what would fetch them:

| Group | Works | Route | Phase |
|---|---:|---|---|
| arXiv ID without a version | 19 | Version resolution | 1 |
| Requested version withdrawn, v1 still serves a PDF | 2 | v1, marked withdrawn | 1 |
| OpenReview with an arXiv copy | 5 | arXiv | 1 |
| Zenodo, Research Square, NeurIPS DOI | 3 | Venue rule or OpenAlex | 1 |
| NeurIPS proceedings URL | 1 | Venue rule | 1 |
| OpenReview only | 20 | Member login (untested) | 2 |
| SSRN; a PDF on a personal page | 2 | Download and import by hand | 3 |
| GitHub pages, not papers | 3 | Capture as repository documents | Skill wording |
| Removed by arXiv administrators | 1 | Nothing to fetch; flag it | 1 |

Coverage of distinct screened works is 663 of 719 (92%) today. It would be 693 (96%) after phase 1 and 713 (99%) if the OpenReview login works. Both later figures are projections from probes.

### What plain requests returned

| Request | Result |
|---|---|
| arXiv PDF without a version | 200, PDF |
| NeurIPS proceedings, ACL Anthology and personal-page PDFs | 200, PDF |
| Research Square PDF; Zenodo file list | 200, PDF; open file listed |
| OpenReview PDF and API, anonymous | 403 |
| SSRN page; ACM Digital Library PDF | 403 with a Cloudflare challenge header |
| IEEE Xplore page | 202 with `x-amzn-waf-action: challenge` |

For one ACM paper (SC21) and one IEEE paper (SC20), OpenAlex listed an arXiv copy and a cached PDF. Two examples say nothing about the rate.

Not covered: the library also holds 5,311 records with no file, about 4,400 of them with an arXiv ID, mostly from the 11 December import. Their relevance was not checked, and this plan does not backfill them.

## Needs attention whatever you decide

- The library holds arXiv 2601.11659, "The Llama 4 Herd…", with its abstract and no warning. arXiv administrators removed that paper for incorrect authorship. An agent searching the library meets it as an ordinary record. Two other screened papers (2611.16219, 2410.10456) are withdrawn and unmarked. I changed nothing in production.
- arXiv's API terms allow research use, but list storing and serving e-prints from your servers without permission as not allowed. The shared library serves stored PDFs to members. Whether that is acceptable is your call.

## Decisions for you

| # | Question | Recommendation |
|---|---|---|
| D1 | The requested version is withdrawn. Deliver the last full version, or only record the withdrawal? | Deliver it, marked withdrawn |
| D2 | A published edition was requested but only a preprint is open. Deliver the preprint? | Yes, as its own edition; keep the published one listed as missing |
| D3 | OpenReview by member login, or manual? | Try one download with your account, then give each member their own setting |
| D4 | Headless browser now? | No |

## Sources and checks

- **Production data:** fern01 registry and acquisition ledger, opened read-only. No code from this checkout ran against them.
- **Code:** `develop` at 2fafedc.
- **Probes:** plain GET requests with a generic user agent and no credentials, from fern01 (Zenodo and Research Square from llm2). arXiv API queries were spaced 3.5 s. OpenAlex was queried without a key and used about $0.03 of the shared daily budget.
- **Matching limit:** arXiv copies were matched by exact title, plus one looser pass over OpenReview titles, so "OpenReview only" may overcount.
- **Quotes checked directly:** [OpenReview terms](https://openreview.net/legal/terms), [OpenReview API client](https://docs.openreview.net/getting-started/using-the-api/installing-and-instantiating-the-python-client), [OpenAlex costs](https://help.openalex.org/access/example-costs/), [arXiv API terms](https://info.arxiv.org/help/api/tou.html).
- **Not done:** no downloader code, no OpenReview login, no OpenAlex PDF download. ACM's policy page refused automated fetching, so publisher terms were not checked. The Mermaid diagram was not rendered.
