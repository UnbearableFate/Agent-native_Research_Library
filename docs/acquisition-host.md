# Linux acquisition supervisor

`research-library-host` is an **operator** command, not a tool for a model. It uses the invoking Linux identity and host machine ID, a fresh random task, a UID-scoped account in the library ledger and a fixed protocol. No HTTP server, socket for executing commands, permanent model token or auto-start from a chat message. Use an isolated owner identity. Anyone with shell access as this user can operate the host; Unix permissions do not isolate two programs with the same UID. Only delegate the reducer to agents, not the operator CLI or the library filesystem. Treat handles and command output as private.

## Direct skill binding

Run `serve` under each participating login. Its private `user.yaml` selects workflows, delivery sources (`research.providers`) and limits. Projects are labels, not permissions. This Linux-only service uses a local abstract Unix sequenced-packet socket scoped to the library and protocol, with same-owner peer checks in both directions and no network listener. **All same-UID programs and registered stdio clients are trusted together**. Do not expose this account to untrusted remote MCP clients. The server accepts only a bounded typed binding request, never arbitrary URLs, launcher arguments, grant edits or usage reports.

Claude Code, Codex and Pi use the same `acquisition` tool. See the [skill protocol](../skills/ordinary-research-survey/acquisition.md). The daemon assigns a random account on first bind, deduplicates exact public scopes across clients, and returns a private handle. Workflow, topic, project, cutoff (if omitted, resume the newest matching scope even after midnight, or use today's local date for a new one) and exclusions define the scope. For a continuation after midnight preserve the original date. Existing stopped, published or cancelled scopes do not silently start over. Every enrolled task, bound or operator-started, downloads from the owner's configured delivery sources: `serve` syncs them into each enrolled task that is not cancelled on every cycle, and binding and `continue` sync first. Editions refused only for a source that is now configured are retried. Until the next sync a removed source revokes the task. Changing the sources never splits a scope or mints a budget. Embedded runs opened with `acquisition open` keep their own grants. A task under a no-sharing instruction must not bind. The service does not authenticate human intent: explicit Prefill remains a skill responsibility. No remote query or Scout starts at binding. Research Library never restricts public discovery: the main agent searches with its permitted runtime tools and screens editions; the host asynchronously handles authorized delivery. Operator-driven provider pagination and Claude Scout dispatch are still separate. Do not combine independent private work under a public label. A stdio server isolated in another network namespace cannot reach the socket: report the binding gap rather than weakening sandbox settings.

## Lifecycle

Install the current wheel, [configure acquisition](acquisition.md) and run the normal library worker. On guarded installations use the rendered user unit from `ops/site/anrl-host.service` with the matching preflight. Elsewhere run `research-library-host serve` under a supervisor as the same non-root owner. One process per UID and library holds an exclusive pump lock. The pump needs no model credentials. `research-library-host health` checks the local pump lock, whether a listener of its own protocol accepts bindings (`listener`; false after an upgrade until `serve` restarts), current policy and **invoking shell's** credential presence, not remote connectivity. `research-library acquisition status --json` and an unbound MCP policy request intentionally do not claim a connected task.

```sh
umask 077
research-library-host health
research-library-host start --workflow research-prefill --topic 'graph clustering' \
  --arxiv-query 'ti:"graph clustering" AND submittedDate:[202601010000 TO 202601312359]' > private-run.jsonl
```

This is a real paid discovery and download example, not a dry run. Without `--arxiv-query` there is no host route and no model dispatch. Routes use the managed arXiv provider, so `start` refuses them (`arxiv_not_configured`) unless arXiv is among the owner's sources. `--project` defaults to `default`; workflow keys match the research settings. Use only public topics in argv. Adding a route authorizes that exact arXiv query and its subsequent pages and disclosure of the topic and public abstracts to Claude. Delivery of screened editions follows the owner's configured sources, as for bound tasks; `continue` stores the current ones. Repeat the flag for multiple routes. The topic goes into the scope; do not include secrets. Searches are generic survey attempts, not formal novelty claim evidence. The command does not itself write an assessment, review or dossier.

The first line is the private run handle as JSON. The foreground process drives local lookup, provider pagination and Scout work. A final status is a snapshot, not proof that all papers are downloaded. Deliver the handle privately to an authorized client using protocol 4 `acquisition(run, command)`. Use `progress`, `details`, `retry`, `holdings`, `local`, `screen`, `page` and (outside Prefill) `read` as appropriate. No automatic attachment to unrelated Claude, Codex or Pi sessions. The agent also runs its own discovery and screening; these routes add to it. Both may screen one edition. The first record stays; a contradiction from a route (title, year, date or an unrelated first author) is logged as `metadata_conflict` for the owner without stopping the batch. `status` is the owner view with raw rows and audit events, which agents never receive.

```sh
# Avoid putting a handle into argv. Use the same file after interruption.
handle() { head -1 private-run.jsonl | python3 -c 'import json,sys; print(json.load(sys.stdin)["run"])'; }
handle | research-library-host status -
handle | research-library-host continue -
# Trusted operator telemetry only; same event ID replaces lower cumulative totals.
handle | research-library-host usage - main physical-call-id 1234
handle | research-library-host cancel -
```

`list` recovers enrolled handles. `continue` uses the same task/account, resumes unscored work and reuses stored pages. Inspect failed or ambiguous attempts; a new start creates a separate budget. The daemon restarts delivery independently, not foreground exploration. It polls enrolled runs only. `cancel` fences new work and requests termination; already accepted import jobs stay with the worker. Do not clear unresolved slots on timeout. Reconcile against observed process identity and exit. Keep the ledger and staging together in a private backup; never run two copies of one host on a shared ledger.

## Limits

* Foreground Scouts require Linux, bubblewrap, the native Claude CLI at `~/.local/bin/claude` and `CLAUDE_CODE_OAUTH_TOKEN` inherited by the invoking shell. Do not put it in YAML or the daemon unit. The adapter selects the first supported Claude model in `agents.scout.models`. It does not impersonate or downgrade GPT models. No Pi/Codex launcher or autonomous reviewer is included. Model calls use a minimal environment, private filesystem and PID namespace, no MCP, tools, project settings or persistent sessions. Network is shared for Claude authentication/inference; this trusts the installed CLI, not arbitrary executables.
* Claude terminal usage is aggregated once per launch. Unreported calls are unknown, not free. External main and review totals require trusted operator reports; the service cannot see arbitrary chat traffic. A soft signal stops new exploration, not accepted delivery. `min_papers` never stops pagination. A local lookup is a first pass, not a coverage guarantee. Reuse is checked again by identifier and edition before download.
* An automatic affirmative relevance decision can only select entries in the public response; the model cannot supply a URL or an identifier. arXiv is the only bundled online source. DOI delivery remains a separate trusted integration. Incomplete pages, bad responses and provider failures are gaps. A stopped foreground process is not a completed survey. Do not claim intake success without a receipt.
