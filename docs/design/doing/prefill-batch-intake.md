# Prefill at scale: batch screening, host-supplied metadata, no census

Status: proposed on 2026-12-26, nothing implemented. Baseline: `develop` at 016932d. Extends the
[agent discovery contract](../old/agent-discovery-contract.md) and the
[acquisition resolver](../old/acquisition-resolver.md); where they differ, this document wins once
it is accepted.

## Why

The first large Prefill under protocol 4 (topic "Joint-Embedding Predictive Architecture (JEPA)",
2026-12-25) reached its goal: 1,025 works screened, 1,009 originals held and indexed. It got there
by working around the interface. Every figure below is from that run.

| # | What happened | Cause in the design |
|---|---|---|
| 1 | The agent paged through the whole library, about 6,600 records in 72 calls. The 61 pages saved to disk hold 12.5 MB, roughly 3 million tokens if read as instructed, against a task budget of 900,000. One default page (about 200 KB) is already more than the client shows a model, so the pages were filtered with a script. | `research-prefill/SKILL.md` and `acquisition.md` require `holdings` with an empty query until `next_after` is null. |
| 2 | 1,025 works needed 1,025 `screen` calls. The agent wrote a script that started the MCP launcher itself and looped over the tool, with the private run handle in a file. | `screen` takes one work, with title, author and date typed by the model. |
| 3 | Papers the host downloaded have no abstract, authors, year or publication date in the library. All four sampled records show this. The agent had submitted the first author and date, and held the abstracts. | `transfer.handoff` passes only the title, identifier and version date to intake. `screen` has no abstract field. |
| 4 | The published answer says "29 ready, 990 waiting" and will say so for good. Downloads ended about 4.5 hours later, indexing about 8 hours later. | Prefill must `publish`, and publishing finishes the run. A finished run refuses `screen` and `local`, and skips the arXiv title search for papers with no open copy. |
| 5 | The user was told that OpenReview had refused two papers. No request was sent: `openreview` is not among the owner's delivery sources. | The error code for a source that is not configured is `provider_denied`. |
| 6 | Finding the 16 works without an original meant paging all 1,025 items, 872,000 characters. Seven were withdrawn on arXiv, which `progress` does not mention. | `details` has no filter; `progress` leaves withdrawn works out without a count. |
| 7 | Queries, outcomes and abstracts ended up in untracked files under `reports/` in the user's checkout. | The Prefill skill asks to preserve them and names no place. |
| 8 | Seven library records that mention JEPA were neither screened nor reported, although the census had returned them. | The census delivers bulk, not a question the agent has to answer. |
| 9 | 724 of the 1,025 works were selected by a text match on title or abstract alone. The final report said only that relevance was judged from titles and abstracts. | The skill does not ask for the selection rule. |

Rows 1 to 3 matter most. Row 3 damages the library itself: paper-level search ranks by title and
abstract, so these papers are found by title and body text only.

The census also bought nothing that the host does not do anyway. `screen` resolves each identifier
against the registry, and the host checks for a held original again before every download.

## Principles

1. **The model decides, the host copies.** The model says which papers belong. It does not type
   metadata that a public source can state for the identifier.
2. **Cost follows the topic, not the library.** No step may grow with the number of records held.
3. **One decision, one call.** A group of works accepted for the same reason is one command.
4. **Status is computed, never stored.** Prefill has no answer to freeze.

## The new flow

| Step | Today | Proposed |
|---|---|---|
| Bind | `bind` | unchanged |
| What do we hold? | 67 or more `holdings` pages | one or a few `local` queries |
| Discover | agent's own tools | unchanged |
| Submit | one `screen` per work | one `screen` per group of up to 100 works |
| Check problems | all `details` pages | `details` with a filter |
| End | `publish` a snapshot | report `progress`; the task stays open |

For the JEPA run this is about 11 `screen` calls instead of 1,025. At roughly ten tokens per arXiv
identifier the model would write about 10,000 tokens for them (an estimate, not measured).

## 1. `local` replaces the census

The `holdings` command is removed. `local` is the only way to ask what the library holds.

In Prefill, `local` ranks **titles and abstracts only**, over every paper: BM25 plus the
title-and-abstract vectors that `search_index` already keeps. No body text is searched or returned,
and RAGFlow is not contacted. If the embedding service is down the lexical ranking is returned with
a note. Today's Prefill `local` matches the whole query as one substring, so a topic sentence finds
almost nothing.

```json
{"op":"local","query":"joint embedding predictive architecture JEPA","top_k":100}
```

```json
{"results":[{"identifier":"arxiv:2301.08243","title":"…","year":2023,"original":true}],
 "matched":39,"note":null}
```

(The values in this and the following examples are illustrative.)

- One row per paper: the identifier to screen it by (arXiv, else DOI, else another public one),
  title, year, and whether an original is held. No abstract. `top_k` is at most 200.
- `matched` counts the papers that contain every query term, so the agent sees when a page is short.
- The year filter by cutoff and the exclusion of withdrawn papers stay.
- The agent screens relevant rows whether or not an original is held. That is how a record without a
  file gets one, and it closes row 8.

`local` keeps setting the run's `local` flag, which `screen` requires. The project rule "search local
holdings first" then costs one call. Other workflows keep their current `local` (paper-level search
with passages).

## 2. `screen` takes a batch

`work` is replaced by `works`, 1 to 100 entries that share one `reason`. There is no single-work form
beside it.

```json
{"op":"screen","reason":"JEPA or a named variant is in the title",
 "works":[{"identifier":"arxiv:2301.08243"},
          {"identifier":"arxiv:2404.08471"},
          {"identifier":"openreview:BZ5a1r-kVsf","title":"A Path Towards Autonomous Machine Intelligence"}]}
```

An arXiv identifier is enough. Any other identifier needs a `title`, as today. `author`, `year` and
`published` stay optional.

```json
{"counts":{"new":1,"record_only":0,"held":1,"repeat":0,"rejected":1},
 "works":[{"identifier":"arxiv:2301.08243","outcome":"held","title":"Self-Supervised Learning from Images with a Joint-Embedding Predictive Architecture"},
          {"identifier":"arxiv:2404.08471","outcome":"new","title":"…"},
          {"identifier":"arxiv:2606.13856","outcome":"rejected","error":"withdrawn"}]}
```

| Outcome | Meaning |
|---|---|
| `new` | Not in the library. Added to the task. |
| `record_only` | The library has the record but no original. Added to the task. |
| `held` | The asked-for edition is archived. Added to the task, no download. |
| `repeat` | Already in this task, or earlier in this batch. |
| `rejected` | Not added; `error` says why: `invalid_identifier`, `title_required`, `title_mismatch`, `metadata_conflict`, `outside_cutoff`, `not_found`, `withdrawn`, `lookup_deferred`. |

**The titles in the answer are a check.** With bare identifiers a mistyped digit names a real but
unrelated paper. The agent reads the returned titles and takes a wrong one out with `adjudicate`.
When it does supply a title, the host compares it with the source and rejects a difference as
`title_mismatch`. Today a wrong pair is stored under the title the agent typed.

**Rejections are per work.** One bad entry never fails the batch, and repeating a batch is safe.
Accepted works enter the ledger in one transaction, in the order given. The host already downloads in
that order, so an agent that sends its most central group first gets those papers first.

`supervisor.classify` (operator discovery) calls the same batch function.

## 3. The host supplies the metadata

**arXiv.** For works the library holds no complete record of, the host makes one arXiv API request for
the whole batch (`id_list`, up to 100 identifiers). A probe with 100 identifiers of this run returned
all 100 records with abstracts, 234 KB, in 0.5 seconds. This looks up named works; it is not a search.

- It uses the provider's shared pacing and single connection. Downloads use the same connection, so the
  lookup retries `busy` and `cooldown` for up to 30 seconds. After that, works sent without a title are
  rejected as `lookup_deferred` and the agent repeats the call; works sent with one are accepted, and
  the version history the host reads before each download supplies the rest. That record
  (`arXivRaw`) already carries title, authors and abstract, which `parse_history` discards today.
- The version to download is still chosen from the version history, which is also what detects a
  withdrawal.

**DOI and OpenAlex.** The host already reads one OpenAlex record per work before downloading. Its
`select` gains title, authors, publication date and abstract. No extra request. Some publishers do not
allow OpenAlex to carry abstracts, so gaps will remain.

**OpenReview.** With a sign-in, the submission's public title, authors and abstract come from the note
that the host reads anyway.

`Stored` gains `authors` and `abstract`. `transfer.handoff` and `transfer.metadata` pass title, authors,
abstract and publication date to `SurveyItem`, which has all four fields. The registry fills unknown
fields only and never overwrites, so a better existing record is safe. `search_index` notices the
changed title-and-abstract stamp and embeds the paper again by itself.

## 4. Prefill does not publish

`publish` is refused for `research-prefill` (`preparation_only`, as for `read`). The task stays
`running`. Binding the same topic later resumes it, `progress` gives the current state, and more works
can be added. A task with nothing waiting costs the host nothing: `supervisor.pending` skips it.

Other workflows publish as before.

## 5. Status that can be reported as it is

- `progress` adds `withdrawn` (a count) next to `ready`, `waiting` and `unavailable`.
- `provider_denied` becomes `source_not_configured`. `next_action` names the source: "2 works need the
  delivery source `openreview`: the owner adds it to `research.providers`".
- `details` takes `only`: `waiting`, `unavailable`, `withdrawn`, `intake_failed` or `index_failed`. The
  JEPA run would have needed two short pages (9 unavailable, 7 withdrawn) instead of 1,025 items.

No finishing time is given. The first half of the arXiv downloads took 67 minutes and the second half
3.5 hours, so an estimate from pacing would have been wrong by hours. The likely reason is the pause
the host makes while 512 or more jobs are queued (`check_pressure`); this was not confirmed in the logs.

## 6. Search records go into the library

`record_search_receipts` exists and takes 100 receipts per call. Prefill uses it for every query, with
its outcome and count. `bind` returns a `label` (a short public name for the task, not the handle) to use
as `task_id`, so a later session can replay the queries with `get_search_receipts`.

Receipts keep at most 50 hits. That is enough: the selected works are in the task, and `count` keeps the
size of the result. Candidates that were looked at and left out are not stored. The Prefill skill says
that nothing is written into the user's checkout.

## 7. Skill changes

`research-prefill/SKILL.md`:

- Replace the census by `local` queries for the topic and its main synonyms.
- **State the selection rule before screening.** Group candidates by how central the topic is, send the
  most central group first, and use the rule as the group's `reason`. A text match may select papers,
  but the report says so and gives the size of each group.
- Send bare arXiv identifiers. Read the returned titles.
- Never drive the MCP launcher from a script and never write the run handle to a file.
- End with `progress` and `details` for the exceptions. No `publish`.

`ordinary-research-survey/acquisition.md`: drop `holdings`, show the batch form, update the error codes.
`search-strategy.md`: "paged holdings" under prior leads becomes the earlier task's `details`.
Semantic Scholar is tried only with a key, as the text already says; this run tried without one and got
HTTP 429. None of the 12 attempts in the earlier search receipts had succeeded either.

## Migration

This changes the command contract, so `PROTOCOL` becomes 5 and host, MCP, skills and each member's policy
block change together. `ENROLLMENT` stays 3.

1. Back up the registry and the acquisition ledger.
2. In the ledger, rename the stored error `provider_denied` to `source_not_configured`.
3. Reopen finished Prefill tasks: write the stored answer to the audit log, clear it, set the state to
   `running`. Cancelled and budget-stopped tasks stay as they are.
4. Fill in missing metadata once: a script reads arXiv in batches of 100 for held records that have an
   arXiv identifier and no abstract. This covers the roughly 970 papers this run added and earlier downloads. A
   thousand records are ten requests. It only fills unknown fields.
5. Restart the worker, the host and long-lived clients; run `anrl install-skills` on each client.

No registry schema change. Steps 2 to 4 touch production and need the owner's approval; rehearse them on a
copy first.

## Removed

`holdings` with `service.holdings` and `service._metadata`, the single-work form of `screen`, `publish` for
Prefill, the code `provider_denied`, and the skill text for each.

## Order of work

| Phase | Content | Why in this order |
|---|---|---|
| A | Section 3 for downloads (`handoff`, `metadata`, `parse_history`, OpenAlex fields) and migration step 4 | Every managed download until then adds another record without an abstract. Needs no contract change and can ship alone. |
| B | Sections 1, 2, 4, 5 and 7, protocol 5 | One contract change instead of several. |
| C | Section 6 | Small; needs the `label` from phase B. |

## Acceptance

| Case | Required result |
|---|---|
| Prefill in a library of 10,000 records | No call or answer grows with the library. `local` returns at most 200 rows and no body text. |
| 1,000 arXiv works submitted by identifier | 10 calls, 10 metadata requests. Every accepted work has title, authors, abstract and publication date in the ledger and, after intake, in the registry. |
| A batch with a withdrawn, an unknown, a repeated and a malformed identifier among good ones | Good works are added; each other one has its own outcome. Repeating the batch adds nothing. |
| An identifier sent with another paper's title | `title_mismatch`, not added. |
| arXiv unreachable or busy with a download | Works with a title are accepted, those without are `lookup_deferred`. A repeat completes them. |
| A held record with its own abstract and authors | Unchanged after the download. |
| Embedding service down | Prefill `local` answers with the lexical ranking and a note. |
| Prefill resumed the next day | Same task, current counts, further `screen` accepted, `publish` refused. |
| A work whose source is not configured | `source_not_configured`; `next_action` names the source. No request is sent. |
| An old skill copy, or an MCP process started before the upgrade | Stops at binding (the protocol differs, or `binding_unavailable`), not with a validation error in the middle of a task. |
| Live run of the skill on a topic with 300 or more papers | No census, no loop script, no file in the checkout; the report states the selection rule and group sizes. |

## Decided against

- **A larger page or a script for the census.** It makes a useless step faster.
- **Importing a file of candidates.** File paths are on the library host, which many clients do not share.
  Identifiers cost about ten tokens each and work from every client.
- **A host search command for agents** (host runs the query, the agent selects from the stored result).
  The operator path already does this for arXiv, so it is feasible. But it covers one source, and
  protocol 4 keeps discovery with the agent because an agent once took an empty host query list for a ban
  on searching. Batches by identifier remove the retyping that made it attractive. Reconsider if agents
  still write large harvesting scripts in the next two or three Prefills.
- **Storing excluded candidates.** No reader exists for them, and screening them again is cheap.

## Owner decisions

| # | Question | Recommendation |
|---|---|---|
| D1 | May Prefill tasks stay open instead of being published? | Yes. A frozen status is wrong within minutes. |
| D2 | May the migration fill in missing abstracts, authors and dates in production? | Yes, after a rehearsal on a copy. |
| D3 | OpenAlex refused most queries of this run (HTTP 429), so no citations were followed. Get a free OpenAlex key for the agents' environment? | Yes. It is the cheapest way to better coverage and needs no code. Until then the skill reports citation search as not done. |
| D4 | Add `openreview` to your delivery sources? It needs your sign-in, which has not been tried yet. | Yes, if you want LeCun's 2022 position paper and similar ones. |

## What the evidence does not show

One run, on a topic that lives mostly on arXiv. Token figures are estimated at four characters per token.
Missing abstracts were seen in all four records sampled and follow from the code; the full set was not
counted. Interactive lookups while downloads hold the arXiv connection were not tried.
