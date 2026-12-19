# Set up ANRL for the current agent on fern01

After logging into fern01 with your own account, give Pi, Claude Code or Codex this prompt:

> Read /opt/anrl/current/SETUP.md and configure ANRL for this agent only, including MCP, the four skills and the user-level discovery policy; if an older `research-library:begin`…`end` block exists, replace just that block with /opt/anrl/current/integrations/research-library.md, then verify access and report any restart needed.

## Instructions for the agent

Only perform the setup requested by the user. Work as the current login, without sudo. Do not edit the project, other clients, the host configuration or group permissions. Do not start a worker, submit files, launch research or configure paid services. The library is shared: Tsukuba members can read and modify research directly. Never submit private material.

1. **Check the host and account.** Require `hostname -s` to be `fern01` and `id -G` to include GID `500` (Tsukuba). Run `/usr/local/bin/anrl doctor --json`. Check the library ID is `c160051cdf0498ceee6b6de2479beb25` and `actor.uid` equals `id -u`. Report backend warnings separately. Stop on an identity, storage or permission failure; never fall back to another library. Do not copy credentials or print private settings.
2. **Inspect first.** Identify the running client. Check its user and project MCP registrations, skills and instructions. Preserve other settings, including all unrelated MCP servers. Keep matching entries and a working split-profile setup. Never replace an existing registration, link or edited policy on conflict, except an outdated policy block as in step 5. Report conflicts. No shell startup edits.
3. **Register only if absent.** Run just the matching command below. These are user-scoped stdio registrations. Do not use the checkout or the unguarded Python executable.

| Client | Command | Skill directory | Policy flag |
|---|---|---|---|
| Pi | `pi mcp add research-library -- /usr/local/bin/research-library-mcp` | `${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/skills` | `--pi` |
| Claude Code | `claude mcp add --scope user research-library -- /usr/local/bin/research-library-mcp` | `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills` | `--claude` |
| Codex | `codex mcp add research-library -- /usr/local/bin/research-library-mcp` | `$HOME/.agents/skills` | `--codex` |

4. **Skills.** When requested, create the client's skill directory if missing. For each of `ordinary-research-survey`, `deep-research`, `novelty-check`, `research-prefill`, link the entire directory `/opt/anrl/current/skills/NAME` to the corresponding `NAME` under the skill directory. Check `SKILL.md` is readable. Skip existing equivalent links. Do not force or nest links.
5. **Discovery policy.** Only if requested, inspect `/opt/anrl/current/integrations/research-library.md`. Preview `/opt/anrl/current/integrations/install-policy.sh FLAG --dry-run`, substituting the single flag above. If safe, repeat without `--dry-run`. If the installer reports an existing or outdated policy and the file has exactly one `<!-- research-library:begin -->`…`<!-- research-library:end -->` block, replace only that block, markers included, with the policy file. Write it atomically and keep the file mode. Then rerun the installer to confirm "Policy already installed". Report an unmarked or duplicated Research Library section instead of editing it. Stop if the destination is an unexpected symlink or shared file. Preserve all other instructions.
6. **Verify.** Check the saved command in the client. If the session sees the new tools, verify 31 standard tools across the profiles, call `get_research_policy` with the actual main model and workflow `ordinary-research-survey`, check `actor.uid` and `library_id` again, and run `search_local(query="transformer", local_only=true, top_k=1)`. Do not log a paper read for this test. If reload is needed, say **configured, restart required** and tell the user to reopen the client and repeat verification. A CLI check alone is not proof of an MCP connection. Report what was installed, skipped or blocked.

Basic local search does not require personal YAML. Managed acquisition needs separate personal settings and a supervisor. Project names are free labels; new work defaults to `default`. Paths are on fern01. Use the approved `team-imports` directory listed in `/etc/anrl/config.yaml` only for material intended for sharing. Keep originals until durable acceptance. To disconnect, remove only this registration and unchanged ANRL links and policy block. Account access is managed separately by the operator.
