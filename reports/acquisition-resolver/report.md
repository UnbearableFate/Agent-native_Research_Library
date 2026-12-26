# Paper download: deployed to fern01, and 53 of the 87 stuck entries now have their original

Until now the host (the process that downloads papers for a research task) could fetch only an arXiv ID that carried a version number. It can now also resolve arXiv IDs without a version, fetch open copies by DOI or proceedings page and, with your sign-in, read OpenReview PDFs. It is merged into `develop` and running on fern01 as release `85daceb`. Production retried the 87 entries refused for a missing version: 28 were downloaded and 25 turned out to be already in the library. Withdrawn and retracted papers are not downloaded, as you decided.

The main limit: OpenReview is not switched on. 25 entries wait for it, and the signed-in route has never run with a real account.

## What happened on fern01

| Retried entries | Count |
|---|---:|
| Downloaded and verified | 28 |
| Already held, so reused | 25 |
| OpenReview, not yet a configured source | 25 |
| No route (GitHub pages and the like) | 7 |
| No open copy | 2 |

For finished tasks the host does not look for an arXiv preprint in place of a missing edition, because a finished task takes no new material. 33 of 34 lookups ended that way. A new task that lists the same paper will look for it.

A background job on fern01 (`anrl-withdrawals-check`, started 16:47 UTC on 24 December) is asking arXiv about every held record, about 5,700 at one every three seconds, so it should end around 21:30 UTC. After 4 minutes it had checked 80 and listed 2. It slows other arXiv downloads while it runs, and it restarts itself after an error. See it with `journalctl --user -u anrl-withdrawals-check`.

Before the deployment I copied the registry and the download ledger to `/mnt/sdb/shared/yu/research-library/acquisition-85daceb/before/`; both passed SQLite's integrity check. Agent sessions started before the switch can no longer write to the library until you restart them, because migration 0018 changed the registry. Nothing was pushed to GitHub and `main` was not updated.

## What changes for a paper

| Screened as | Before | Now (run on 24 December) |
|---|---|---|
| `arxiv:2605.08560`, no version | Refused, nothing sent | Newest version by the task's cutoff date (v1) downloaded and verified |
| `doi:10.5281/zenodo.24543999` | Refused | Zenodo's `paper.pdf` verified |
| `doi:10.1145/3458817.3476209`, published at SC21 | Refused | Published PDF is not open. arXiv 2104.04473v5 is added as a separate preprint, and the published edition stays listed as missing |
| `doi:10.1016/S0140-6736(97)11096-0`, retracted | Refused | `withdrawn`, nothing fetched |
| `openreview:0BXKsjKlFJ` | Refused | `login_required` |

For each paper the host first reuses an intact PDF the library already holds. Otherwise it takes the fixed route for that kind of identifier, builds every URL itself, and checks the file (the arXiv version stamp, or the title on the first two pages). When waiting will not make the requested edition available, it looks for an arXiv preprint by title and author.

A paper that is still missing keeps an error code and a link. You can download it in your own browser and submit the file under the listed identifier, which completes the entry.

## The replay of production's missing papers

Before deploying, I screened the 56 papers that production had no file for, exported read-only from fern01 on 24 December, into an empty throwaway library and ran the new host against the real providers with no sign-in.

| Outcome | Papers |
|---|---:|
| The requested edition (19 arXiv, 3 DOI, 1 NeurIPS page) | 23 |
| An arXiv preprint of an OpenReview submission | 5 |
| Waiting for an OpenReview sign-in | 20 |
| GitHub or personal pages, which have no route | 4 |
| Withdrawn or removed on arXiv, left out on purpose | 3 |
| SSRN, no open copy | 1 |

This matches the proposal. It predicted 30 without credentials, two of them withdrawn papers that your decision 1 now excludes. One difference from real use: the export had no author names, so preprints were matched on title alone. All five passed the title check on their first pages. The per-paper results are in [replay-outcomes.tsv](replay-outcomes.tsv).

Running against real providers exposed three faults that the tests had missed. All three are fixed.

- Zenodo sends `Retry-After` on every answer, even with quota left. The host obeyed it between its own requests, and the download stalled.
- arXiv returns nothing when a title search asks for a word such as "with" or "not". A preprint was missed whenever such a word got into the query, which happened once in the replay.
- Each pass logged a postponement for every paper waiting for an arXiv search (405 of the replay's first 665 ledger entries).

## Withdrawn and retracted papers

When arXiv reports a paper's latest version as withdrawn or removed, or OpenAlex marks a DOI as retracted, the host downloads no version of it and adds its identifier to a list in the library database (migration 0018, new table `withdrawals`). A paper with a listed identifier, even one imported later, drops out of search and of running tasks, and new submissions of it are refused. Nothing is deleted.

Please confirm one choice. A withdrawn OpenReview submission is not downloaded, but the paper is not added to the list, and its arXiv preprint is still taken, because withdrawing a submission does not withdraw the paper. Excluding these too is a small change.

## What needs you

1. Sign in to OpenReview and try one paper. llm2 and fern01 share your home directory, so doing it once on llm2 covers production. In your own terminal:

   ```sh
   cd /home/yu/workspace/Agent-native_Research_Library
   uv run research-library openreview login
   uv run research-library openreview check 0BXKsjKlFJ
   ```

2. If that works, add `openreview` to `research.providers` in `~/.config/research-library/user.yaml`. The host then retries the 25 waiting entries by itself.
3. Restart your agent clients.

## Limits

- The replay's 5 preprints were found in a running task. In production's finished tasks they are not fetched, as explained above.
- ACM, IEEE and SSRN papers with no open copy stay manual.
- For an arXiv ID without a version, a held PDF with no recorded version date is reused even if the task's cutoff is earlier.
- On the search side, `details` now shows what the host found and the survey skill names the routes to use. OpenAlex's cached PDFs and Semantic Scholar need keys and are not set up.
- The fixes for the three faults above came after the second review, so no reviewer has seen them.

## Review and checks

- Two review rounds with pi (gpt-6.3-astra, high). The first found 8 high and 2 medium problems, the second 4 high and 3 medium. All were fixed with tests. The two review reports are in `reports/DOING/code_review/`.
- Final commit `85daceb`: ruff, format and mypy clean; 1249 tests passed, 4 skipped; the installed-package scenario passed for Claude, Codex and Pi.
- Test runs before deployment used public identifiers in throwaway libraries with no credentials.
- After deployment: worker and host active, `anrl doctor` warns only about the unprobed parser and jobs still in the queue.
- Not checked: any signed-in OpenReview request, the end of the withdrawal check, and publisher terms.
- Noticed, not changed: `docs/acquisition.md` links to `design/doing/agents.example.yaml`, but the file is in `docs/design/old/`.
