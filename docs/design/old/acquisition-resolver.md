# Acquisition resolver: editions, open routes, withdrawn papers

Status: implemented, reviewed, merged into `develop` and deployed to fern01 on 2026-12-24 (85daceb). The OpenReview route has not run with a real sign-in.

## Why

The host could only fetch an arXiv identifier that carried a version. It refused everything else
before sending a request, although owners could configure `doi` as a delivery source: no
downloader for it existed.

## Owner decisions (2026-12-24)

1. No withdrawn papers. Neither the withdrawn version nor an earlier one is downloaded.
2. When a published edition was asked for and only a preprint is open, take the preprint as its
   own edition and keep the published one listed as missing.
3. OpenReview is read with the owner's own account.
4. No headless browser.

## Routes

The host resolves each screened work to an edition and fetches it from a fixed set of routes.
Each route belongs to one delivery source in `research.providers`.

| Screened identifier | Route | Source |
|---|---|---|
| arXiv ID with or without version, or DOI `10.48550/arXiv.*` | Version history from arXiv (OAI-PMH `arXivRaw`), then `arxiv.org/pdf/<id>v<n>` | `arxiv` |
| DOI in the ACL Anthology, Zenodo or Research Square | The venue's own URL rule or record API | `doi` |
| Other DOI, or `openalex:` ID | OpenAlex record, then its `publishedVersion` PDF on an allowed host | `doi` |
| A paper's page or file on ACL Anthology, NeurIPS, PMLR or CVF | The address must match the venue's pattern; the host rebuilds it | `doi` |
| `openreview:` ID | OpenReview API with the owner's token | `openreview` |
| `s2:`, any other URL, private files | None (`no_route`) | |

A download for an unversioned arXiv ID takes the newest version dated on or before the task
cutoff. The chosen version is stored with the work as its `edition` and is what intake, reading
and citations use.

The library is checked first: a held PDF of the asked-for edition from the same source is reused.
An unversioned arXiv request reuses the newest held version, by number, that is not known to be dated
after the cutoff. A version the host downloads is archived with arXiv's date for it, so later cutoffs
can tell.

## Preprint substitute

When a DOI, venue or OpenReview edition cannot be fetched for a reason that waiting will not fix (no
route, not open, not public, login needed, bot check, not found, not a PDF, title mismatch), the
host looks for an arXiv copy: the library's own arXiv identifier for the paper, then OpenAlex
locations, then an arXiv title search (same normalised title and, when authors are known, a shared
author name). Names are compared word by word in their order, where the family name may stand first
and given names may be initials or left out: "Ada Kim Lovelace" can be "Lovelace, A. K.", but not
"Kim Ada Lovelace". A copy is added to the task as a work of its own, grouped with the requested
one, so breadth counts them once. The requested work stays unavailable with its own reason.
Withdrawing the requested work also withdraws the copy. No substitute without the `arxiv` source.

The first two steps look up the identified work. The title search is discovery: it is not made
once the task's budget is reached or the task is finished. An outage, and a source that refuses
this host (`source_refused`), put the search off: without OpenAlex a retraction would go unnoticed.
Only when OpenAlex has refused this one work three times, each time after it had answered for
another paper, is it left out and the title search made without it.

An arXiv copy that arXiv has withdrawn is passed over for the next candidate; the requested work is
not withdrawn by that. If nothing else is found, the search notes every number that it passed over
(`passed`) and is made again once one of them is off the list.

A version of the same paper from another source never satisfies a request: an arXiv file held in
the library does not make a DOI request `reused`.

## Withdrawn papers

| Source | Withdrawn when | Reach |
|---|---|---|
| arXiv | The latest version is an empty withdrawal stub (size 0, source type `I`), or arXiv's admin note says it removed or withdrew the paper | The paper |
| DOI | Any OpenAlex lookup marks the work retracted | The paper |
| OpenReview | The submission's venue or invitation says withdrawn | That submission |

A withdrawn work leaves the task's counts, reads, publication and deliveries, gets no substitute
and no metadata record, and shows `withdrawn` with the source's reason. This is a source fact,
kept apart from relevance decisions: `adjudicate` cannot undo it, only the library owner can (below).
(A work the task drops as not relevant is not requested further, and taking it back resumes its
download.)

A withdrawn paper is listed in the registry by the identifier the source answered for (table
`withdrawals`). Any paper that holds a listed identifier is withdrawn, including one imported
later: it is left out of `search_local`, `find_similar_papers` and task holdings, `get_paper`
shows the reason, `screen` refuses it, `submit_survey` refuses a new file for it (receipts already
given stay), and each task excludes every edition of it (same identifier or library record) and
the preprints taken for those. A listing made later, also by the operator's check, reaches running
tasks. Nothing is deleted.

A withdrawn OpenReview submission (authors often withdraw one and publish elsewhere) removes that
work only; nothing is listed, and a preprint taken for it or a published edition is judged by its
own source.

Existing records are checked by the operator with `research-library withdrawals check`: one
arXiv request every three seconds, resumable, so a first pass takes about an hour per 1,200
arXiv records. It covers held and listed papers, lists withdrawn ones and takes a restored one off
the list. A record arXiv does not return leaves a listing as it is.

A notice can be wrong. `research-library withdrawals clear IDENTIFIER --reason TEXT` (library owner
only) takes it off the list and records the reason, the time and the account with it (registry key
`withdrawal_cleared:<identifier>`). Tasks take their works back on the next host cycle
(`source_restored`); a withdrawn OpenReview submission stays out, as it was never listed, also when
a notice against its paper is cleared. The same words from the source are ignored from then on, for
any identifier of the same paper: those that the library holds for it, and those in the source's
record that no other paper holds. A record that mixes up two papers does not carry a clearance from
one to the other. Other words are news. Once the source itself no longer says it, under any
identifier its record gives, the clearance has served its purpose and ends, so that a later notice
counts again.

Answers count in the order in which the source gave them: each is kept, or found to be cleared,
before the next request to that source goes out. A clearance that the operator makes while the source
is answering is not ended by that answer. A request that such a notice had stopped, or a file that it
had thrown away, is taken up again as soon as the notice is off the list.

## OpenReview

Anonymous API and PDF requests get a bot check. The owner signs in once with
`research-library openreview login`, which asks for the password (and the MFA code if the
account has one) on the terminal and stores only the token in
`~/.config/research-library/openreview-token.json` (0600). OpenReview tokens last at most one
week. With no valid token the work is `login_required`. Each sign-in is tried once for a work:
after a refusal or a bot check the work waits for a newer one.

The account is only a way past the bot check. Nothing of a note is used unless everyone may read
it, and a file is fetched only when its PDF is readable by `everyone`, so a submission the owner
can see as a reviewer or chair is never copied into the shared library. The text of restricted
fields is never stored. Each user's host uses that user's own token for that user's tasks.

## Safety

- The host builds every URL from an identifier or a recognised venue address, or takes it from
  OpenAlex. No other URL typed by a model is fetched.
- HTTPS only, a fixed host list per route, redirects followed by hand, and the configured size
  limit. Each redirect hop is authorized and paced like a new request. A `Retry-After` on a
  redirect is waited for up to a minute; a longer one ends the attempt (`redirect_deferred`).
- Every request, a preprint lookup included, is first checked against withdrawals and the task's
  relevance decisions.
- A bot check (`cf-mitigated`, `x-amzn-waf-action`, `ChallengeRequiredError`) is recognised on any
  response, a redirect included, and ends the attempt with `challenge`, without trying further
  addresses. It is never solved or evaded. An OpenReview one is tried once more after a newer
  sign-in.
- arXiv and OpenAlex answer for every work, so a 401, a 403 or a bot check there is a refusal of
  this host: nothing is sent to the source for five minutes, then for an hour after each further
  refusal, or as long as it asks (at most a week), and not before a pause ends that earlier outages
  had set. The works that need it wait with `source_refused`, and only one request is made at the
  end of each pause. A work that the source refuses three times, each time after it has answered for
  another paper, is given up. Its own metadata, another version or identifier of it, a redirect on
  the way to it, or a request about no particular paper (a search) is no evidence about others,
  whoever made it: a task, the operator's check or a metadata repair. A 451 is about the one paper
  and final. A publisher's refusal is about the one file, as before.
- A file the PDF engine cannot open is `corrupt`; a parser failure or timeout keeps it with
  `unparsed_stamp_unchecked` or `title_unchecked`.
- Every non-arXiv file and every substitute must carry the work's title on its first two pages.
  Without a text layer the file is kept with the gap `title_unchecked`.
- One request at a time per provider, paced (arXiv: three seconds), honoring `Retry-After`. A
  `Retry-After` sent while quota is left is not a pause: Zenodo's limiter adds one to every
  answer.

## Missing originals by hand

`details` gives each missing work a `link`. A person downloads in their own browser and has the
file submitted (`submit_survey` with the listed identifier). The host then finds the edition in
the library and marks the work `reused`.

## Status codes

`withdrawn`, `version_withdrawn`, `no_route`, `not_open`, `not_public`, `login_required`,
`challenge`, `not_found`, `forbidden`, `not_pdf`, `corrupt`, `too_large`, `title_mismatch`,
`outside_cutoff`, `provider_denied`, `redirect_denied` and `redirect_deferred` leave the work
unavailable.
`provider_outage`, `source_refused`, `cooldown`, `busy`, `pressure`, `quota_exceeded` and `storage`
are retried.

On every host cycle an unavailable work that is not withdrawn is queued again, once per cause: the
library now holds the edition (preferred, as it needs no request), its delivery source is now
configured, a newer OpenReview sign-in appeared, or an earlier release gave it up: as
`edition_required` (that code is gone), or after a refusal by arXiv or OpenAlex. The latter is
looked at once, when the host first meets a task of an earlier release, also a paused one
(`refusals_reviewed`). It is judged for each work by its own last request: what a publisher refused
stays, as does what this release has given up itself (`refused`), and a work that the task has
dropped gets its try when the task takes it back (`host_refused`). Preprint searches that found
nothing and either ended at such a refusal or went on without OpenAlex are made again then
(`search_reopened`).

## Upgrade

Registry migration 0018 adds the `withdrawals` table. The library owner applies it with
`research-library upgrade-registry` (see `docs/deployment.md`); opening the library does not.
Owners add `openreview` to `research.providers` next to `doi` to use these routes.

## Removed

`transfer.deliver` (bytes from an external DOI resolver that was never written) and the
`trusted_delivery` field of the policy report.

## Not included

OpenAlex cached PDFs (needs a key, and the cached copy's version is not stated), headless
browsing, Semantic Scholar identifiers.
