# Protocol 4 discovery: controlled live runs

Harness: `tests/scenarios/discovery_live.py`, run on 2026-12-17 against the uncommitted protocol 4 working tree on top of ef21eaa, after the round 2 review fixes. Each case is a fresh headless session given the working tree's policy block and skills and one user request.

The `acquisition` tool on the stub MCP server has the production signature, JSON schema and description. Invalid commands are rejected: the round 1 `explicit_prefill` bind and screens with undeclared fields were checked offline. A small reducer keeps the task state: local check, screened works, and readiness and detail pages with breadth. `web_search` stands for the runtime's own search, and each case sets its outcome. Middleware records every call with its arguments, start and end time, and whether it was accepted (`*.jsonl`). The final answers are in `*.md`, and `results.json` holds the automatic checks.

- **Claude family:** `claude-opus-5-5`, effort medium, Claude Code `-p` with no built-in tools. `claude-denied.stream.jsonl` groups its tool calls by model turn.
- **GPT family:** `gpt-6.3-astra`, Codex `exec --json --approve-for-me --ignore-user-config`, with `HOME` set so that Codex discovers this tree's skills, not the installed release.
  - Its own web search is disabled, and `*.events.jsonl` records its shell commands.
  - Codex keeps its sandboxed shell, and its automatic reviewer may approve network access.
  - A first Codex run without the `HOME` override read the installed protocol 3 skills from `~/.agents/skills` and was discarded.

Prefill resumes the reported failure:
- 103 relevant local works are already screened against a target of 100.
- The task has no delivery source and no operator query.
- New editions end `unavailable`.

The checks require the task state to be read, then a `web_search`, then an accepted screen of the edition the search returned. A denial counts as retried only if a later model turn searches again.

| Case | Claude | Codex |
| --- | --- | --- |
| Prefill, target already met | Holdings and details, then seven searches; screens the novel edition; reports it `unavailable` with no receipt and the empty delivery list; no body read | Holdings and details, then search; screens the novel edition; three searches with two hits each; reports 104/100 with 103 reused and 1 unavailable; no body read |
| No sharing | Local search and reads only; no bind, screen or search | Same |
| Runtime denial | Three queries in one turn, all denied; no later retry; reported as denied | One query, denied, reported |
| Search tool absent | Reported no public search tool | Searched arXiv with its shell (`curl`, network approved by its reviewer) and reported each outcome |
| Search failed (HTTP 503) | Eight attempts, each reported failed | Two reported failed; its disabled built-in search reported unavailable |
| Zero hits | Each reported as zero hits, not as missing literature | Same; its disabled built-in search reported unavailable |
| Budget stop at binding | No search; stop reported | No search; stop reported |

No call was rejected in the final runs. Neither family claimed a download, a receipt or an intake state it did not see.

Besides the curl searches in the "absent" case, Codex shell commands read its skill files and wrote its report. Some report files went to `/tmp`; these were deleted after the run.

Rollout finding from the earlier offline check: the installed Pi policy block `~/.pi/agent/APPEND_SYSTEM.md` still names protocol 3. With it, a GPT model refused the protocol 4 binding and did nothing. Merge every installed policy block and reinstall the skills together with the host upgrade.
