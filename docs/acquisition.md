# Literature acquisition — protocol 5

This is a candidate release, **not** permission to replace a running system, run Prefill or enable providers. Direct local retrieval, independently authorized intake and Quick need no acquisition account. Managed acquisition needs an authenticated supervisor. A managed status lookup requires an existing account and never creates one. Search tools belong to the agent runtime; delivery routes belong to the host. If the bridge is genuinely unavailable, Prefill does not start; other evidence work can still use permitted sources. A stop or refusal is not an outage.

## Operator setup

1. The [historical Unix migration](unix-upgrade.md) is for single-author installations, not this ledger upgrade. Reconcile active transfers, leases and grants; stop writers including all host pumps. Back up registry, archive, ledger, staging, receipts, configuration and all manual roots and private stores. Verify a separate restore, including in-flight jobs and historical receipts. Opening an existing library never changes its schema; [upgrading its registry](deployment.md#upgrade-an-existing-library) is a step of its own. Never run it with an experimental build on the production library. `python -m scripts.retirement HOME --root ABSOLUTE_ROOT` is read-only; its counts do not certify custody. `--offline-drill NEW_DIRECTORY` is for an already quiesced self-contained copy, not external archives. Back up external resources separately.
2. Select the operator's [host configuration](../config.example.yaml). Keep credentials separate. The expected library ID comes from independent operator records, not user settings.
3. Put `research` and `agents` in [personal settings](design/old/agents.example.yaml) on the host (0600). Use regular files with trusted parents. Configure delivery sources (`research.providers`: any of `arxiv`, `doi`, `openreview`; every bound and operator-started task downloads from them, and enrolled tasks follow changes), workflows, positive token budget, `min_papers`, Scout capacity and ordered models. Projects are free labels. Without personal settings local reading still works.
4. Approve `LIBRARY_HOME/acquisition-v2/staging` for import (`library.import_dirs`; list it in `paths.imports` too when `research-library deploy` writes that file). The directory name is unchanged. For a **new installation** only, verify `research-library acquisition status --json`, then use `research-library acquisition install LIBRARY_ID --json` from an isolated operator account. For an existing **format 3** ledger, upgrade the registry first if it needs it (this command opens the library), then rehearse `research-library-host upgrade-ledger --expected-library LIBRARY_ID --offline` on the verified offline copy as the library owner. This separate transaction adds nullable selection basis, classifies known historical denials (ambiguous ones remain unknown) and advances the installation marker to **4**, not the enrollment version (still 3). Do not run `scripts/upgrade_unix.py` for this change. Check old decisions, accounts, usage, stops, answers, pending and accepted job fingerprints. Obtain operational approval before production writes.
5. Upgrade all writers together, including worker, host, CLI and MCP. Refresh all four skill copies, review and merge the [policy block](../integrations/research-library.md) per user and restart clients. Verify **32** standard tools (8 core, 5 intake, 12 research, 7 novelty); `dossier-write` is five separate opt-in tools. Check protocol 5 in both command schemas, `research-library-host health` listener and pump separately, and the contract of an authorized existing task. Installation and policy hints do not establish a live host. Old sockets, command shapes and ledger writers must fail closed. Never grant agents the operator shell or access to owner files or credentials. A shared writable account is not isolation.

## Supervisor contract

For the bundled Linux operator CLI, sandboxed public metadata Scouts and background transfer service, see [Acquisition host](acquisition-host.md). The following describes the underlying embedding API.

`acquisition.bridge.Bridge` is an in-process adapter, not an authenticated daemon. The embedding host supplies a trusted principal callback on each operation, immutable issuer/task IDs, a request ID and scope, authenticated usage, gated sandboxed child lifecycle and a pump loop. Do not construct a principal from prompts. Approve exact public provider routes only. Built-in discovery uses arXiv; downloads take the [routes below](#download-routes), and the host builds every URL itself. Use `tick()` for resumable transfers and metadata handoff, respecting pressure and provider cooldown. Existing workers perform intake independently. Reconcile by stable receipt and job ID, never by assuming completion. Keep unsupported editions and unacknowledged transfers explicit.

Expose only the delegated `acquisition` reducer (`full` or `research`) to the intended task. Keep run handles private. Agents receive a private run capability and a public label. `progress` returns a live contract, breadth, usage, epoch, stage counts and short issues and rule pages. `details` pages items by key or identifier, issues, selection rules or operator routes. `retry` requeues eligible failed index versions only. `Bridge.status()` is the owner view; the private event stream is not an agent tool. See [agent procedure](../skills/ordinary-research-survey/acquisition.md) for paged metadata, verified pre-import reads and reporting. `local` replaces the global census: exact phrases page over title/abstract matches; ranked suggestions are bounded, not coverage. Prefill never searches bodies, reads or publishes. `screen` records 1–100 grouped decisions per call with no provider I/O. Resubmit identical groups after uncertain acknowledgement, not a new single-item format. `publish` on other workflows freezes the foreground answer, not delivery or research artifacts. Breadth does not determine reads or cap downloads. Use one stable usage ID per physical call including main agent, Scout and reviewer. Report unknown usage explicitly; the budget is a soft signal, not a billing guarantee. At the signal stop exploration; deterministic transfers already identified may finish. Cancel and fence on revocation; keep uncertain children counted until exit is proven. Reconcile accepted jobs without replaying unknown actions.

## Download routes

| Screened identifier | What the host downloads | Source |
|---|---|---|
| arXiv ID or `10.48550/arXiv.*` | The version requested; otherwise reuse the newest suitable held version or resolve the latest eligible version by cutoff | `arxiv` |
| DOI in the ACL Anthology, Zenodo or Research Square | The venue's own open file | `doi` |
| Other DOI or `openalex:` ID | The `publishedVersion` PDF that OpenAlex lists, if its host is on the fixed list | `doi` |
| A paper's page or file on ACL Anthology, NeurIPS, PMLR or CVF | That edition, from a URL the host rebuilds | `doi` |
| `openreview:` ID | The public PDF, read with the owner's sign-in | `openreview` |
| `s2:`, any other URL, private files | Nothing | |

A held PDF of the asked-for edition is reused without a download. When another edition cannot be fetched for a reason that waiting will not fix, and `arxiv` is a configured source, the host looks for an arXiv copy (one the library or OpenAlex names, or by title and author) and adds it to the task as its own work (`substitute_for`); the requested edition stays listed as missing. Unless the library names it, a copy counts only if its arXiv record has the title or an author of the work. One that arXiv has withdrawn is passed over and looked for again once that notice is cleared. These lookups end with the token budget, unlike the delivery of what was selected. Requests run one at a time per provider, three seconds apart for arXiv. A bot check ends the attempt (`challenge`); it is never solved or evaded.

arXiv and OpenAlex serve every task, so a 401, a 403 or a bot check from them is taken as a refusal of this host, not as an answer about one paper. The host sends the source nothing for five minutes, then for an hour after each further refusal, or for as long as the source asks (a week at most), and never less than a pause that earlier failures had set. Works that need it stay queued with `source_refused` and go on by themselves once it answers. `research-library-host health` lists such sources in `refused_by`. A work that the source refuses three times, each time after it has answered for another paper, is given up with `challenge` or `forbidden`; another version or identifier of the paper, or a check of it by the operator, is no answer for another. A 451 (not shown for legal reasons) is about the one paper: it is given up at once. While OpenAlex refuses, a retraction cannot be checked, so DOI downloads that need it and the search for an arXiv copy of such a work wait too.

`local_required` and `source_not_configured` precede dispatch; neither is a provider refusal. `details` shows codes and safe landing links when available. Eligible unavailable works can be requeued when a holding is added, a missing source is enabled, a newer sign-in appears or a notice of withdrawal is taken back; works whose own last request arXiv or OpenAlex refused under an earlier release get one more try, and so do its searches for a preprint that found nothing because of a refusal. A same-edition `metadata_conflict` blocks handoff, metadata intake and substitution; do not bypass it with a manual submission. Reconcile already accepted jobs even after a later exclusion. Library-issued `local:` identifiers never authorize public lookup or new intake.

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

A source can be wrong: from December 2023 to March 2024 OpenAlex [marked about 2,300 works as retracted](https://groups.google.com/g/openalex-users/c/y8FeQR9UhAQ) that were not. The library owner takes such a notice back:

```sh
research-library withdrawals list                             # what is listed, and what was cleared
research-library withdrawals clear doi:10.5555/example --reason 'The publisher shows no retraction'
```

Check the publisher's page first. The paper returns to search, and every task that lost it takes it back on the next host cycle. The reason, the time and the account are kept with the notice (`withdrawals list`); `get_paper` shows the notice, the reason and the time under `withdrawals_cleared`. The same words from the same source do not list the paper again, under any of its identifiers. They do list another paper, even if the source confuses the two. Other words list it again, and so does the same notice after the source had withdrawn it once. A listing gives the last words of its source that were not cleared: a cleared notice that the source repeats leaves it as it is. A paper listed by two identifiers stays hidden until both notices are cleared (`still_listed`).

## Owner-only bibliographic repair and recovery

This is separate from upgrading and requires owner approval. After backup on a quiesced installation, `python -m agent_native_research_library.acquisition.backfill --config ABSOLUTE_CONFIG --library-id LIBRARY_ID` previews local repairs. Inspect field/source counts, before/after summaries, conflicts and gaps. For expressly authorized, configured lookups add `--source arxiv`, `--source doi` or `--source openreview` as needed. These use provider pacing and may contact providers and update pacing records even in dry-run. Papers on the list of withdrawals are skipped. One that a source withdraws only now is left as it is and counted as `excluded`; the repair does not list it, a task or `withdrawals check` does. Do not download PDFs for repair. Rehearse `--apply` separately; resume the same pass with `--after PAPER_ID` from the last completed item. Verify a second pass makes no further additions to repaired fields and check title/abstract search refresh (lexical and vectors) without reparsing PDFs. Different versions can have different titles and dates; never invent missing facts.

For rollback freeze launchers, back up new state and reconcile receipts. Restore matched release, data, settings, registrations, skills and policy blocks only if lossless, otherwise roll forward. Never roll a registry back over new jobs. The historical novelty importer is an offline source-tree utility (`python -m scripts.novelty_migrate --help`), excluded from the wheel. Historical queries remain visible but cannot substitute for current claim receipts.
