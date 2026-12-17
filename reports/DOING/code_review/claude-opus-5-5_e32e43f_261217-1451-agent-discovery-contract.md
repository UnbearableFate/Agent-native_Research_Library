# Review: agent discovery contract (protocol 4)

- Document: `docs/design/doing/agent-discovery-contract.md` (untracked draft)
- Checked against: working tree at `e32e43f` (`feature/trusted-unix-collaboration`)
- Reviewer: Claude Opus 5.5
- Load assumed: a few trusted Unix users per library on fern01, one supervisor per user. Agents poll `progress` many times per task under a soft token budget.

**What this change does:** The design moves literature discovery to the main agent and keeps Research Library as task registry, progress tracker and original downloader. Binding and progress responses get a fixed `discovery`/`acquisition` contract, and the raw event log is replaced by a filtered, cursor-paged stream. The goal is that agents stop reading internal data, such as an empty operator query list, as a ban on searching.

The call chain in "Failure and current call chain" matches the code. `mcp_server.acquisition` calls `binding.request`. The listener checks the peer and calls `binding.bind`, which uses `attach()` or `enroll(lib, scope, [])`. `open_run` logs `owner_enrolled` with task, queries and protocol. `progress` returns raw rows with a JSON `payload`, and `page` only reads a stored route. `api.apply` is the shared MCP and delegated CLI boundary, and the supervisor `status` is the owner view. Event rows are never deleted, so the `rowid` cursor is monotonic.

Findings 1 to 7 are fixed in the document. Finding 8 is left as is. D1 to D6 need your decision.

## Must fix

1. **Long topics break binding** (`src/agent_native_research_library/acquisition/binding.py:53`) — fixed in the doc
   - **What this is:** The MCP server asks the host to bind over a local socket and reads the reply with `recv(4096)`.
   - **Problem:** The new bind reply repeats `scope.topic` (up to 4,000 characters) and the exclusions. On a sequenced-packet socket, the bytes after 4,096 are dropped, `json.loads` fails, and the agent gets `binding_unavailable`. By then the host has already enrolled the run. Reproduced: a 4,000-character topic gives a 4,132-byte reply, cut to 4,096. A 720-character Chinese topic is already 4,333 bytes, because `json.dumps` writes each such character as a 6-byte escape.
   - **Fix:** Rollout now says: size the client buffer to the largest valid reply and treat truncation as an error.
   - **If we skip it:** Every retry resumes the same run and fails the same way. The agent reports "host not reachable" while the host works.

2. **A plain version bump stops every existing run** (`src/agent_native_research_library/acquisition/supervisor.py:57-73`, `:99-106`) — fixed in the doc
   - **What this is:** `attach()` reads the stored `owner_enrolled` row and requires `protocol == PROTOCOL`. Resume and the daemon's delivery loop (`cycle()`) both call it.
   - **Problem:** Stored rows say 3. If `PROTOCOL` becomes 4 without the separation the doc asks for, every old run fails with `wrong_host`. The delivery loop only prints `delivery_error`, so pending downloads stop without notice. The acceptance table tested resume, but not delivery.
   - **Fix:** The historical-run row now also requires: background delivery of pending items continues.
   - **If we skip it:** An upgrade can pass the resume test and still freeze every running acquisition.

## Should fix

3. **The event allowlist names an event that does not exist, and misses real ones** (`src/agent_native_research_library/acquisition/ledger.py:229-249`, `:330-338`, `:351-364`) — fixed in the doc
   - **What this is:** The doc listed "budget stops and cancellation" as events to show.
   - **Problem:** A budget stop only sets `accounts.closed` and logs a `usage` row. There is no stop event to show. On the other hand, `pause`, `resume` and `extended` (owner CLI `acquisition control` and `extend`) are real events that change whether the agent may explore, and they were not listed.
   - **Fix:** The doc now lists run controls (pause, resume, cancellation, budget extension) and says that a budget stop appears only in `stop`.
   - **If we skip it:** Someone invents an event with no cursor, or hides a pause from the agent.

4. **Every item repeats the private run handle** (`src/agent_native_research_library/acquisition/service.py:194`) — fixed in the doc
   - **What this is:** `progress` returns `w.*` for each item, and that includes the 64-character `run` column.
   - **Problem:** The doc filtered event fields but let item rows through unchanged. So the handle that the doc wants kept out of reports appears once per item.
   - **Fix:** The doc now applies the field allowlist to items and omits raw run IDs in items.
   - **If we skip it:** A 103-work task puts 103 copies of the handle into every response and transcript.

5. **Rollout misses the copied policy block and names the wrong database** (`integrations/research-library.md:10`, `integrations/install-policy.sh:34`) — fixed in the doc
   - **What this is:** Skills are symlinks into `/opt/anrl/current`, but the policy block is copied into each user's `CLAUDE.md` or `AGENTS.md`.
   - **Problem:** The copy says "protocol 3". `install-policy.sh` stops on any existing block that differs, so an upgrade leaves every user with old instructions. Also, the state the doc wants kept (tasks, scope matching, grants, cursors, budgets) lives in `acquisition-v2/ledger.sqlite`, not in the registry.
   - **Fix:** The rollout list now includes per-user policy blocks and says they need a manual merge. "A copy of an existing registry" now reads "a copy of an existing acquisition ledger and its registry".
   - **If we skip it:** Agents keep asking for protocol 3 after the upgrade, and the migration check runs on the wrong file.

6. **Server instructions say "host tools" for discovery** (`src/agent_native_research_library/mcp_server.py:821`) — fixed in the doc
   - **What this is:** The MCP server `instructions` text, which is separate from the tool descriptions.
   - **Problem:** It says "Use host tools for discovery and downloads". After this change "host" means the acquisition host, so the line tells the agent that the host does discovery. That is the same misreading this design removes.
   - **Fix:** The doc now adds server instructions to the set of texts to update, and names this line.
   - **If we skip it:** Every client still receives the old message when it connects.

7. **"Submit missing editions" names a step that does not exist** (`src/agent_native_research_library/acquisition/transfer.py:156`, `:526-559`) — fixed in the doc
   - **What this is:** Skill guidance in the doc.
   - **Problem:** `screen` is the only agent action. The host's background pass marks intact local originals as `reused` and downloads eligible arXiv editions by itself. An agent told to "reuse" and "submit" will look for operations that are not there.
   - **Fix:** The text now says `screen` is the only submission step, and the host reuses and downloads in the background.
   - **If we skip it:** Agents call `submit_survey` by mistake or report a missing tool.

## Nice to have

8. **`acquisition schema` still shows the internal scope** (`src/agent_native_research_library/cli.py:1206-1215`) — not changed
   - **What this is:** A delegated CLI command that prints JSON schemas for agents.
   - **Problem:** It prints `Scope` with `question`, `cohort`, `parent` and `providers`, but the new wire contract uses `topic` and moves the providers.
   - **Fix:** Print the agent-facing contract there. It falls under "delegated CLI" in the rollout list.
   - **If we skip it:** CLI agents see two names for the same field.

## Decisions for you

Reply like "D1 A, D2 A, …". The recommended option is listed first.

**D1. Should public discovery consent be separate from arXiv delivery consent?** (doc, contract bullets on `public_scope` and `providers`; `binding.py:75`, `ledger.py:150-153`)
The only opt-in today is `public_arxiv`, stored as `scope.providers=["arxiv"]`. If `public_scope` comes from that, which is the only stored signal, two things follow. A user whose `user.yaml` allows no delivery provider (`providers: []` is valid) cannot bind a public task at all, because `open_run` returns `not_authorized`. So the delivery setting quietly blocks native search. That is the original failure by another route, and it goes against the doc's "neither authority overrides the other". Also, public discovery always turns on arXiv downloads.
- **A (recommended):** Add a separate stored opt-in (for example `public` in `Bind` and in `Scope`) and keep `public_arxiv` for delivery only. Migrate stored specs once (`public = providers not empty`), so that exact-JSON scope matching and budgets survive.
- **B:** Keep them coupled. Write in the doc that `public_scope == bool(scope.providers)` and that public discovery needs a delivery provider.

**D2. What should a host/client version mismatch look like?** (`binding.py:31-35`, `supervisor.py:113-120`, `:317-328`)
The socket name includes `PROTOCOL`, so a protocol-3 host and a protocol-4 client never meet. The agent gets `binding_unavailable`, not a mismatch error. `research-library-host health` still reports `pump_running: true`, because it checks a lock that has no version, and it prints its own protocol, not the daemon's. "Reject mismatched clients explicitly" cannot hold for the 3-to-4 step in any design, because protocol-3 clients use the old socket name.
- **A (recommended):** Keep the versioned socket. Make `health` try the socket for the current protocol. Reword the rule to "fail closed with an error the operator can diagnose".
- **B:** Use a socket name without the version and add `protocol` to the bind request, so later upgrades return `protocol_mismatch`.

**D3. In operator-started runs, does the agent also do discovery?** (doc: contract intro and skill rule; `docs/acquisition-host.md:24`)
The contract returns the same `discovery` object on every progress response, including operator runs whose handle is given to an agent. But the skill rule limits agent discovery to "automatically bound tasks", and `acquisition-host.md` gives the agent only reading, depth, synthesis and review in operator runs.
- **A (recommended):** Yes. One contract for all runs, which matches the doc's Decision paragraph and AGENTS.md "collect broadly". Drop "For automatically bound tasks" from the rule and update `acquisition-host.md`.
- **B:** No. Set `responsibility` by run kind (cohort `main` means an operator run).

**D4. Remove fields that never change or that read as a ban?** (doc, JSON example)
`scout_dispatch` is always `false` in a bind reply. Like `queries: []`, an agent can read it as "Scouts are not allowed", while Scout permission actually comes from `get_research_policy`. `host_connected` is always `true` whenever there is a reply. `background_delivery` has no defined value for local-only runs. The five role fields are constants sent on every poll.
- **A (recommended):** Remove `scout_dispatch`, `host_connected` and `background_delivery`. Keep `discovery` and `acquisition` with their role fields as the in-band signal.
- **B:** Keep everything as written, and define `background_delivery` for local-only runs.

**D5. Should `progress` keep returning every item on every call?** (`service.py:187-268`, existing behavior)
One item is about 820 bytes. The 103-work Prefill from the failure report makes about 85 KB (around 21,000 tokens) per poll, and the skills tell the agent to poll before continuing. This works against the soft token budget.
- **A (recommended):** Return only the items changed since the cursor, plus counts computed on the server. Page through the full list on request.
- **B:** Keep the full list on each call, as the doc says now.

**D6. What decides acceptance of agent behavior?** (doc, first regression row and the closing paragraph)
The behavior test needs a live model run, which costs money and gives different results between runs, and the doc covers three runtimes.
- **A (recommended):** Deterministic CI tests for schema, cursor and filtering, plus one opt-in live scenario per model family, in the style of `tests/scenarios/host_smoke.py`, with the model and result recorded.
- **B:** Live runs on Pi, Codex and Claude Code as a release gate.

Verdict: decide D1 to D3 before implementation. D4 to D6 can be settled during implementation.
Lean: 3 response fields can go (D4), and D5 removes most of each progress response.
Not checked: the incident numbers (6,100 records, 103 works; no logs in the repo), live Pi and Codex behavior, and production ledger contents.

## Owner decisions (2026-12-17)

Applied to the design document:

- **D1:** Public discovery is always allowed. Research Library never gates it; `public_arxiv` now controls arXiv delivery only, and `public_scope` is removed. An explicit no-sharing instruction from the user still blocks external queries, and queries still must not carry confidential text (reviewer's reading, to be confirmed). No stored-scope migration is needed.
- **D2:** A. Keep the versioned socket name; `research-library-host health` must try the socket of its own protocol.
- **D4:** A. `scout_dispatch`, `host_connected` and `background_delivery` are removed.
- **D5:** `progress` only reports readiness: `state`, `stop`, `ready` and counts of ready, waiting and unavailable originals. Agents get no event stream. Item facts, `epoch`, breadth, usage and Scout data move to a separate paged `details` request (reviewer's reading, to be confirmed).
- **D6:** A. Deterministic tests in the normal suite, plus one opt-in live scenario per model family.
- **D3:** A. The agent also runs its own discovery in operator-started tasks; operator queries only add to it. `details` returns the task contract so such an agent sees it. Here "operator" means whoever runs the owner-only command line (`research-library-host start/continue/cancel/usage` and `research-library acquisition control/extend`) under their own account, normally the library owner.

Follow-up after D1 (owner asked what `public_arxiv` is still for):

- `public_arxiv` is removed. After D1 it only switched arXiv downloads per task. No-sharing tasks must not bind at all, so the switch had no remaining use. New tasks store the delivery sources from the owner's `user.yaml`, operator-started tasks included. Scope matching ignores the stored sources. Migration sets the stored sources of every run that is not cancelled to the owner's settings.
- The `discovery` object and the constant `acquisition.responsibility` and `acquisition.submission` are removed, because after D1 and D3 they are the same for every task. Only `delivery` (formerly `acquisition.providers`) remains. This reverses the part of D4 that kept the two role objects.
- `progress` loses `cursor`, and the unused `assess` alias is removed (D5).
- The operator flag `--public-arxiv` becomes `--arxiv-query`.
- `explicit_prefill` is removed (owner decision). It repeated `workflow="research-prefill"` and could not verify the user's intent; the skill rule that Prefill starts only on an explicit request stays.
