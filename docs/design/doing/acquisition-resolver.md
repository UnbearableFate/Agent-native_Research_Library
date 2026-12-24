# Acquisition resolver: editions, open routes, withdrawn papers

Status: in implementation on `feature/acquisition-resolver`. Not deployed.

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
An unversioned arXiv request reuses a held version unless that version is known to be dated after
the cutoff. A version the host downloads is archived with arXiv's date for it, so later cutoffs
can tell.

## Preprint substitute

When a DOI, venue or OpenReview edition cannot be fetched for a reason that waiting will not
fix (no route, not open, not public, login needed, bot check, not found, not a PDF, title
mismatch), the host looks for an arXiv copy: the library's own arXiv identifier for the paper,
then OpenAlex locations, then an arXiv title search (same normalised title and, when authors are
known, a shared author name). A copy is added to the task as a work of its own, grouped with the
requested one, so breadth counts them once. The requested work stays unavailable with its own
reason. Withdrawing the requested work also withdraws the copy. No substitute without the
`arxiv` source.

The first two steps look up the identified work. The title search is discovery: it is not made
once the task's budget is reached or the task is finished. A refusal or bot check answers the
search; only outages are tried again.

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
kept apart from relevance decisions: `adjudicate` cannot undo it.

A withdrawn paper also takes the task's other editions of it (same identifier or library record,
and preprints taken for it) and marks the library record (`papers.withdrawn`). Marked records are
left out of `search_local`, `find_similar_papers` and task holdings, `get_paper` shows the reason,
`screen` refuses them and `submit_survey` refuses a new file for them. A mark set later, also by
the operator's check, reaches running tasks. Nothing is deleted.

A withdrawn OpenReview submission (authors often withdraw one and publish elsewhere) removes that
work only; the library record is not marked, and an arXiv or published edition is judged by its
own source.

Existing records are checked by the operator with `research-library withdrawals check`: one
arXiv request every three seconds, resumable, so a first pass takes about an hour per 1,200
arXiv records. A record arXiv does not return leaves a mark as it is.

## OpenReview

Anonymous API and PDF requests get a bot check. The owner signs in once with
`research-library openreview login`, which asks for the password (and the MFA code if the
account has one) on the terminal and stores only the token in
`~/.config/research-library/openreview-token.json` (0600). OpenReview tokens last at most one
week. With no valid token the work is `login_required` and is retried after the next login.

The account is only a way past the bot check. Nothing of a note is used unless everyone may read
it, and a file is fetched only when its PDF is readable by `everyone`, so a submission the owner
can see as a reviewer or chair is never copied into the shared library. The text of restricted
fields is never stored. Each user's host uses that user's own token for that user's tasks.

## Safety

- The host builds every URL from an identifier or a recognised venue address, or takes it from
  OpenAlex. No other URL typed by a model is fetched.
- HTTPS only, a fixed host list per route, redirects followed by hand, and the configured size
  limit. Each redirect hop is authorized and paced like a new request, and waits any
  `Retry-After` it was given.
- A bot check (`cf-mitigated`, `x-amzn-waf-action`, `ChallengeRequiredError`) ends the attempt
  with `challenge`, without trying further addresses. It is never solved or evaded. An
  OpenReview one is tried once more after the next sign-in.
- A file the PDF engine cannot open is `corrupt`; a parser failure or timeout keeps it with
  `unparsed_stamp_unchecked` or `title_unchecked`.
- Every non-arXiv file and every substitute must carry the work's title on its first two pages.
  Without a text layer the file is kept with the gap `title_unchecked`.
- One request at a time per provider, paced (arXiv: three seconds), honoring `Retry-After`.

## Missing originals by hand

`details` gives each missing work a `link`. A person downloads in their own browser and has the
file submitted (`submit_survey` with the listed identifier). The host then finds the edition in
the library and marks the work `reused`.

## Status codes

`withdrawn`, `version_withdrawn`, `no_route`, `not_open`, `not_public`, `login_required`,
`challenge`, `not_found`, `forbidden`, `not_pdf`, `corrupt`, `too_large`, `title_mismatch`,
`outside_cutoff`, `provider_denied` and `redirect_denied` leave the work unavailable.
`provider_outage`, `cooldown`, `busy`, `pressure`, `quota_exceeded` and `storage` are retried.

On every host cycle an unavailable work that is not withdrawn is queued again, once per cause:
its delivery source is now configured, an OpenReview login appeared, the library now holds the
edition, or it was refused as `edition_required` by an earlier release (that code is gone).

## Upgrade

Registry migration 0018 adds `papers.withdrawn`; it applies when the new release opens the
library, so back up the registry first. Owners add `openreview` to `research.providers` next to
`doi` to use these routes.

## Removed

`transfer.deliver` (bytes from an external DOI resolver that was never written) and the
`trusted_delivery` field of the policy report.

## Not included

OpenAlex cached PDFs (needs a key, and the cached copy's version is not stated), headless
browsing, Semantic Scholar identifiers.
