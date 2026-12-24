# Literature acquisition — protocol 4

This is a candidate release, **not** permission to replace a running system. Direct local retrieval, authorized intake, status and Quick need no acquisition account. Managed acquisition, including explicit Prefill, needs an authenticated supervisor. Agents discover with their own permitted runtime tools in every case; Research Library never restricts that. With no bridge, report the managed-acquisition gap; do not substitute a script that trusts an agent's claimed task or usage.

## Operator setup

1. Follow the [offline upgrade](unix-upgrade.md) before opening an old registry. Quiesce writers, account for all manual roots and private stores, snapshot and verify a separate restore. Never migrate by opening the production library in an experimental build. `python -m scripts.retirement HOME --root ABSOLUTE_ROOT` is read-only; its counts do not certify custody. `--offline-drill NEW_DIRECTORY` is for an already quiesced self-contained copy, not external archives. Back up external resources separately.
2. Select the operator's [host configuration](../config.example.yaml). Keep credentials separate. The expected library ID comes from independent operator records, not user settings.
3. Put `research` and `agents` in [personal settings](design/doing/agents.example.yaml) on the host (0600). Use regular files with trusted parents. Configure delivery sources (`research.providers`: any of `arxiv`, `doi`, `openreview`; every bound and operator-started task downloads from them, and enrolled tasks follow changes), workflows, positive token budget, `min_papers`, Scout capacity and ordered models. Projects are free labels. Without personal settings local reading still works.
4. Approve `LIBRARY_HOME/acquisition-v2/staging` for import. The directory name is unchanged; the installation format is 3. From an isolated operator account use `research-library acquisition status --json`, then `research-library acquisition install LIBRARY_ID --json` only after backup. Installation and configured status are not a live host. Restart all long-lived clients and worker. Verify 31 standard tools (Pi 7/5/12/7), protocol 4, live task and `Bridge.status()` separately. Merge the protocol 4 [policy block](../integrations/research-library.md) into each client's instructions by hand; `install-policy.sh` does not replace an existing block. After upgrading an existing ledger, rerun the same `install` command once to add its protocol 4 indexes; it changes no data. Keep owner CLI, filesystem, config and process credentials inaccessible to agents. Never grant an agent the operator shell. A shared writable account is not isolation.

## Supervisor contract

For the bundled Linux operator CLI, sandboxed public metadata Scouts and background transfer service, see [Acquisition host](acquisition-host.md). The following describes the underlying embedding API.

`acquisition.bridge.Bridge` is an in-process adapter, not an authenticated daemon. The embedding host supplies a trusted principal callback on each operation, immutable issuer/task IDs, a request ID and scope, authenticated usage, gated sandboxed child lifecycle and a pump loop. Do not construct a principal from prompts. Approve exact public provider routes only. Built-in discovery uses arXiv; downloads take the [routes below](#download-routes), and the host builds every URL itself. Use `tick()` for resumable transfers and metadata handoff, respecting pressure and provider cooldown. Existing workers perform intake independently. Reconcile by stable receipt and job ID, never by assuming completion. Keep unsupported editions and unacknowledged transfers explicit.

Expose only the delegated `acquisition` reducer (`full` or `research`) to the intended task. Keep run handles private. Agents receive the task contract, readiness and stage counts (`progress`), allowlisted, paged item `details` and a `retry` of the task's failed index jobs, never the audit event stream; `Bridge.status()` is the owner view. See [agent procedure](../skills/ordinary-research-survey/acquisition.md) for paged metadata, verified pre-import reads and reporting. Prefill never reads bodies. Breadth does not determine reads or cap downloads. Use one stable usage ID per physical call including main agent, Scout and reviewer. Report unknown usage explicitly; the budget is a soft signal, not a billing guarantee. At the signal stop exploration; deterministic transfers already identified may finish. Cancel and fence on revocation; keep uncertain children counted until exit is proven. Reconcile accepted jobs without replaying unknown actions.

## Download routes

| Screened identifier | What the host downloads | Source |
|---|---|---|
| arXiv ID or `10.48550/arXiv.*` | The version asked for; without one, the newest version dated on or before the task cutoff | `arxiv` |
| DOI in the ACL Anthology, Zenodo or Research Square | The venue's own open file | `doi` |
| Other DOI or `openalex:` ID | The `publishedVersion` PDF that OpenAlex lists, if its host is on the fixed list | `doi` |
| A paper's page or file on ACL Anthology, NeurIPS, PMLR or CVF | That edition, from a URL the host rebuilds | `doi` |
| `openreview:` ID | The public PDF, read with the owner's sign-in | `openreview` |
| `s2:`, any other URL, private files | Nothing | |

A held PDF of the asked-for edition is reused without a download. When another edition cannot be fetched for a reason that waiting will not fix, and `arxiv` is a configured source, the host looks for an arXiv copy by title and author and adds it to the task as its own work (`substitute_for`); the requested edition stays listed as missing. Requests run one at a time per provider, three seconds apart for arXiv. A bot check ends the attempt (`challenge`); it is never solved or evaded.

Refusals keep their reason in `details`, with a `link`. A person can download such a file in their own browser and submit it with the listed identifier; the host then marks the work `reused`. Unavailable works are queued again when the library gains the edition, a source is added or a newer sign-in appears.

## OpenReview sign-in

OpenReview answers anonymous requests with a bot check. Each owner who configures `openreview` signs in once a week at most, in their own terminal:

```sh
research-library openreview login          # asks for the password; stores only the token
research-library openreview check FORUM_ID # one read; stores nothing
```

The token is kept in `~/.config/research-library/openreview-token.json` (0600) and serves only that user's tasks. Only PDFs readable by `everyone` are downloaded, so a submission the account can see as a reviewer never enters the shared library. Do not use another person's account.

## Withdrawn papers

The host downloads no version of a paper that arXiv reports as withdrawn or OpenAlex as retracted. It lists the paper's identifier in the registry: any paper holding it, also one imported later, leaves search, similar papers, task holdings and running tasks, `screen` and `submit_survey` refuse it, and `get_paper` shows the reason. Nothing is deleted. A withdrawn OpenReview submission is not downloaded either, but it lists nothing, since the paper may stand elsewhere. Check records that were stored earlier with

```sh
research-library withdrawals check [--limit N]
```

It asks arXiv one record every three seconds, about an hour per 1,200 records, and continues where it stopped.

## Upgrading to these routes

Back up the registry, then install: registry migration 0018 (the `withdrawals` table) applies when the library is next opened. Add `openreview` to `research.providers` where wanted and restart the worker, the host and long-lived clients.

For rollback freeze launchers, back up new state, restore matched release, settings, registrations, skill links and policy blocks, and verify restarts. Never roll a registry back over new jobs. The historical novelty importer is an offline source-tree utility (`python -m scripts.novelty_migrate --help`), excluded from the wheel. Historical queries remain visible but cannot substitute for current claim receipts.
