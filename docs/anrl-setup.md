# Connect your agent to ANRL, the shared Research Library on @HOST@

A user only has to tell their agent:

> ssh to @HOST@, read @ROOT@/current/SETUP.md and setup the connection to the ANRL library on @HOST@, check the status of the library and skills, and show the usage.

Everything below is for the agent. That request covers the MCP registration, the four skills and the discovery policy.

## Rules

- Configure **the agent you are running in, on the machine it runs on**. If that is not @HOST@, do not install anything into the agent settings on @HOST@.
- Change only this agent's user-level settings. No sudo, no shell startup files, no worker, no submissions, no paid services, no host configuration or group permissions.
- Keep unrelated MCP servers, skills and instructions. Report a conflicting entry instead of replacing it, except as the steps below allow.
- The library is shared: members of group `@GROUP@` can read and change it. Never submit private material. Never print, copy or look for another user's credentials.

## Site values

| Name | Value |
| --- | --- |
| Host (`hostname -s`) | `@HOST@` |
| Group | `@GROUP@` |
| Release | `@ROOT@/current` (revision in `@ROOT@/current/REVISION`) |
| Launchers | `@BIN@/anrl`, `@BIN@/research-library-mcp` |

## 1. Choose local or remote

Run `hostname -s` where you are.

- **Local** (it prints `@HOST@`): run the host commands below directly.
- **Remote** (anything else): prefix host commands with `ssh -T -oBatchMode=yes DEST`, where `DEST` is the SSH destination that works for this user (`@HOST@`, an alias or `user@address`). It must log in without a prompt. If it does not, stop and ask the user to set up key login and accept the host key. Do not disable host key checking.

## 2. Check access

Run `@BIN@/anrl doctor --json` on @HOST@. Require that `actor.uid` equals `id -u` on @HOST@. Record `library_id`. The launcher itself refuses a wrong host, disk or library. On a permission error, tell the user to ask the operator for membership of group `@GROUP@`. Never fall back to another library.

If the check `secret:RAGFLOW_API_KEY` is not ok, continue the setup, and tell the user that semantic search is degraded until they get the key from the operator and put `RAGFLOW_API_KEY=...` into `~/.config/research-library/secrets.env` (mode 0600) in their home **on @HOST@**.

## 3. Register the MCP server

Identify your client and inspect its existing registrations. Keep a matching `research-library` entry. If none exists, run the matching command on the machine where you run.

| Client | Command | User skill directory | Policy flag |
| --- | --- | --- | --- |
| Claude Code | `claude mcp add --scope user research-library -- COMMAND` | `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills` | `--claude` |
| Codex | `codex mcp add research-library -- COMMAND` | `$HOME/.agents/skills` | `--codex` |
| Pi | `pi mcp add research-library -- COMMAND` | `${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/skills` | `--pi` |

`COMMAND` is:

- local: `@BIN@/research-library-mcp`
- remote: `ssh -T -oBatchMode=yes DEST @BIN@/research-library-mcp`

For another client, register the same command as a user-scoped stdio server.

## 4. Install the skills

The skills are the directories `ordinary-research-survey`, `deep-research`, `novelty-check` and `research-prefill`. They refer to each other, so install them side by side in the user skill directory, under the same names.

**Local:** link each one to `@ROOT@/current/skills/NAME`. Links follow new releases. Skip an existing equivalent link. Do not force or nest links.

**Remote:** copy them, and record the release they came from. Set `SKILLS` to the user skill directory and `DEST` as above:

```sh
rev=$(ssh -T -oBatchMode=yes DEST cat @ROOT@/current/REVISION)
for name in ordinary-research-survey deep-research novelty-check research-prefill; do
  mkdir -p "$SKILLS"
  # A directory without the revision marker was not installed by this guide: leave it.
  if [ -e "$SKILLS/$name" ] && [ ! -f "$SKILLS/$name/.anrl-revision" ]; then
    echo "conflict: $SKILLS/$name"; continue
  fi
  tmp=$(mktemp -d)
  if ssh -T -oBatchMode=yes DEST "tar -C @ROOT@/current/skills -cf - $name" | tar -xf - -C "$tmp" &&
    [ -f "$tmp/$name/SKILL.md" ]; then
    echo "$rev" > "$tmp/$name/.anrl-revision"
    rm -rf "$SKILLS/$name" && mv "$tmp/$name" "$SKILLS/$name"
  else
    echo "failed: $name"
  fi
  rm -rf "$tmp"
done
```

## 5. Install the discovery policy

The policy is `@ROOT@/current/integrations/research-library.md`. Its installer is `install-policy.sh` beside it, and takes the policy flag from the table.

- **Local:** run `@ROOT@/current/integrations/install-policy.sh FLAG --dry-run`, then without `--dry-run`.
- **Remote:** fetch both files into a new temporary directory, then run it locally with `bash`:

  ```sh
  tmp=$(mktemp -d)
  ssh -T -oBatchMode=yes DEST "tar -C @ROOT@/current/integrations -cf - install-policy.sh research-library.md" | tar -xf - -C "$tmp"
  bash "$tmp/install-policy.sh" FLAG --dry-run
  ```

If the installer reports an existing or outdated policy and the file has exactly one `<!-- research-library:begin -->`…`<!-- research-library:end -->` block, replace only that block, markers included, with the policy file, keeping the file mode. Report an unmarked or duplicated Research Library section instead of editing it. Stop if the destination is an unexpected symlink or shared file.

## 6. Report status and usage

A newly registered MCP server and new skills usually load only after the client restarts. Do not claim an MCP connection from a CLI check. Report to the user, in their language:

1. **Library:** the `doctor` status, `library_id`, their uid, paper counts from the `registry` check, and every check that is not ok. A `parser` warning that MinerU is only reachable inside its network is normal.
2. **MCP:** the registered command and the client's own connection check (`claude mcp list`, `codex mcp list` or `pi mcp list`). If this session already sees the tools, also call `get_research_policy` (your main model, workflow `ordinary-research-survey`) and `search_local(query="transformer", local_only=true, top_k=1)`.
3. **Skills:** for each of the four: linked or copied, the revision, whether it matches `@ROOT@/current/REVISION`, or why it was skipped.
4. **Policy:** installed, already installed, updated or blocked.
5. **Restart:** if needed, say **configured, restart required**, and that after restarting they can ask "check the ANRL connection".
6. **Usage:** the section below.

To check or update later, run this guide again. It updates remote skill copies that carry `.anrl-revision`.

## Usage

Ask the agent in plain language:

| Goal | Example request | Skill |
| --- | --- | --- |
| Find or read a paper | "Do we have the Muon optimizer paper? Summarize its method." | none needed |
| Short overview | "Survey recent work on speculative decoding." | `ordinary-research-survey` |
| Reusable domain knowledge | "Do deep research on LLM post-training optimizers." | `deep-research` |
| Check an idea against prior work | "Check the novelty of this proposal: …" | `novelty-check` |
| Stock the library on a topic | "Run research prefill on sparse attention." | `research-prefill` |

Without an agent, on @HOST@: `anrl search "query"`, `anrl get ID`, `anrl status JOB_ID`, `anrl doctor`.

- Paths returned by the library are on @HOST@. A remote agent reads papers with `read_paper`, not by opening the path.
- To add a PDF from another machine, first copy it with `scp` into a shared directory listed under `library.import_dirs` in `@CONFIG@`, then submit that @HOST@ path. Keep the original until the library accepts it.
- Managed acquisition (automatic downloading under a task budget) is not part of this setup. It needs personal settings and a supervisor; skills still search and report what they could not do.

## Disconnect

Remove the `research-library` MCP registration, the four links or marked copies, and the policy block.
