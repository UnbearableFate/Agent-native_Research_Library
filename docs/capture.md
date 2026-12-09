# Agent capture: what is observed, what is not

**Primary path (guaranteed):** the library gateway. `fetch_paper` / `research-library fetch`
archive and index inside the service, and `read_paper` records an honest `read` observation.

**Supplemental paths (best effort):**

| Path | Mechanism | Evidence |
| --- | --- | --- |
| Claude Code `WebFetch` of a paper URL | `PostToolUse` hook → `research-library capture` → `fetched` observation + queued archive job | real session, 2026-12-09: 1 event → 1 observation, 1 job |
| Claude Code `WebSearch` results | same hook → `discovered` observations only (never bulk download) | real session: 1 event → 1 observation |
| Task report / bibliography (any agent) | `research-library reconcile REPORT.md --agent codex --task-id T` → `cited`, scope `unknown` | unit tests |
| Codex | MCP gateway + task-end reconcile | fresh-session MCP discovery verified |

**Unobservable (stated, not hidden):** Codex hosted web search (hosted tools do not run
`PostToolUse`), browser/manual downloads, papers recalled without a tool call, shell `curl`/`wget`
(not parsed), agents without the hook. `research-library capture-report` prints observed /
queued / deduplicated / failed counts and this list. No claim of universal interception.

**Coverage monitoring.** `research-library capture-report` lists the hook events by agent and tool
with their outcomes, the counts of papers discovered, archive jobs enqueued and duplicates collapsed,
the latest failures, and the unobservable list above. Run it after a research task: an agent that
read papers but has no events there was not covered by a hook. Over the hourly fetch quota
(`library.max_new_fetches_per_hour`) a hook event still records its observation and reports
`not_queued_quota_exceeded`, but queues no download: the paper is known to have been used and can be
fetched later.

## Hook payloads (observed with Claude Code 2.1.340)

- `WebFetch`: `tool_input {url, prompt}`; `tool_response {bytes, code, codeText, result, durationMs, url}`
- `WebSearch`: `tool_input {query, mode}`; `tool_response {query, results:[{tool_use_id, content:[…]}], durationSeconds, searchCount}`
- common: `session_id, tool_use_id, tool_name, cwd, transcript_path, hook_event_name, …`

## Properties

Idempotent (event id = BLAKE2b of agent+session+tool_use_id; replays record nothing), enqueue-only,
fail-open (exit 1 = non-blocking warning), executes nothing from payloads, ignores the library's own
MCP tools, stores ids/counts/outcomes only (no prompts, tool output or non-paper URLs).

## Installing the hook

Merge `integrations/claude/hooks.example.json` into your Claude Code settings (it is never
edited automatically). If a hard guarantee is needed, restrict research tools separately with
owner consent; this project does not disable general web tools.
