# Connect your agent to ANRL, the shared Research Library on @HOST@

A user only has to tell their agent:

> ssh to @HOST@, read @ROOT@/current/SETUP.md and setup the connection to the ANRL library on @HOST@, check the status of the library and skills, and show the usage.

Everything below is for the agent. That request covers the launcher and its settings, the MCP registration, the skills and the discovery policy.

## Rules

- Configure **the agent you are running in, on the machine it runs on**. If that is not @HOST@, do not install anything into the agent settings on @HOST@.
- Change only this agent's user-level settings and, with the remote paths of step 1, the files of steps 2 and 3. No sudo, no shell startup files, no worker, no submissions, no paid services, no host configuration or group permissions.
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
- **Remote** (anything else): prefix host commands with `ssh -T -oBatchMode=yes @HOST@`. It must log in under that name without a prompt and print nothing of its own: `ssh -T -oBatchMode=yes @HOST@ hostname -s` prints `@HOST@` and nothing else. If it does not, stop and ask the user to set up key login, accept the host key, silence the login shell or, when the name does not resolve or needs another login, port or jump host, add a `Host @HOST@` entry to `~/.ssh/config`. Do not disable host key checking.

Below, `ANRL` is the command line launcher and `MCP` the server launcher, as absolute paths:

| | `ANRL` | `MCP` |
| --- | --- | --- |
| Local | `@BIN@/anrl` | `@BIN@/research-library-mcp` |
| Remote | `$HOME/.local/bin/anrl` | `$HOME/.local/bin/research-library-mcp` |

If you are on @HOST@ but its home directory is shared with other machines where the user runs agents, use the remote paths, which work on all of them, and install them with step 2 without the `ssh` prefix.

## 2. Install the launchers (remote paths only)

They need `/usr/bin/python3` (3.8 or later) and `/usr/bin/ssh`. The block changes nothing if a file under one of the two names is not an ANRL launcher. If it fails, stop and report its output.

```sh
(
set -eu
ours() {
  [ ! -L "$1" ] && [ "$(sed -n 1p "$1")" = '#!/usr/bin/python3 -I' ] &&
    sed -n 2p "$1" | grep -q '^"""ANRL site launcher\.'
}
bin=$HOME/.local/bin
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
ssh -T -oBatchMode=yes @HOST@ cat @BIN@/anrl > "$tmp/anrl"
ours "$tmp/anrl" && /usr/bin/python3 -I -c 'import sys; compile(open(sys.argv[1]).read(), "anrl", "exec")' "$tmp/anrl" ||
  { echo "unexpected launcher from @HOST@"; exit 1; }
for name in anrl research-library-mcp; do
  if [ -e "$bin/$name" ] || [ -L "$bin/$name" ]; then
    ours "$bin/$name" || { echo "conflict: $bin/$name"; exit 1; }
  fi
done
mkdir -p "$bin"
for name in anrl research-library-mcp; do install -m 700 "$tmp/anrl" "$bin/.$name.new"; done
for name in anrl research-library-mcp; do mv -f "$bin/.$name.new" "$bin/$name"; done
echo installed
)
```

## 3. Select the library host and check access

`~/.config/research-library/client.toml` selects the library host for every agent of this user, on the machine where the agent runs. Without this file, `/etc/anrl/client.toml` on that machine applies. The file that applies must select this library:

```toml
host = "@HOST@"
root = "@ROOT@"
config = "@CONFIG@"
```

- If neither file exists, or you use the remote paths and the user has no file, create the user's file with these three lines.
- Otherwise compare the file that applies. A missing `root` or `config` means `/opt/anrl` or `/etc/anrl/config.yaml`, and `user` is the SSH login. If it selects anything else than the values above, ask the user which library they want before changing it, and stop this setup if they keep the other one.

Now run `ANRL doctor --json`, the same route that the MCP server will take. In the check `library`, require `config_file` `@CONFIG@` and an `actor.uid` equal to `id -u` on @HOST@, and record `library_id`. The launcher itself refuses a wrong host, disk or library. On a permission error, tell the user to ask the operator for membership of group `@GROUP@`. Never fall back to another library.

If the check `secret:RAGFLOW_API_KEY` is not ok, continue the setup, and tell the user that semantic search is degraded until they get the key from the operator and put `RAGFLOW_API_KEY=...` into `~/.config/research-library/secrets.env` (mode 0600) in their home **on @HOST@**. The same holds for `secret:EMBED_API_KEY`, the key of the vector search over titles and abstracts.

To move to another library host later, the user edits `host` (the host's name, never an address) and restarts the agents.

## 4. Register the MCP server

Identify your client and inspect its existing registrations. Keep a matching `research-library` entry. Replace one that an earlier version of this guide made as `ssh … @BIN@/research-library-mcp`, because it ignores `client.toml`. If none exists, run the matching command on the machine where you run.

| Client | Command | Flag |
| --- | --- | --- |
| Claude Code | `claude mcp add --scope user research-library -- MCP` | `--claude` |
| Codex | `codex mcp add research-library -- MCP` | `--codex` |
| Pi | `pi mcp add research-library -- MCP` | `--pi` |

`MCP` is the path from step 1.

For another client, register the same command as a user-scoped stdio server.

## 5. Install the skills

Run this on the machine where you run, with the flag from the table. **Pi and Codex share `~/.agents/skills`**. Either flag updates the same copies, even when only Pi is installed. If the Pi dry run lists a different destination, stop and refresh the launcher before installing.

```sh
ANRL install-skills FLAG --dry-run
ANRL install-skills FLAG
```

It copies every skill of the current release on @HOST@ side by side into the client's user skill directory and records the release in `.anrl-revision` inside each copy. On a conflict it changes nothing:

- A **link** to the same skill in an ANRL release or checkout is left from an earlier installation: if that is true of **every** reported link, rerun with `--replace-links`, which replaces them all. Otherwise report them and leave them.
- A **directory** that is not a copy made by this command: report it and leave it.

**Upgrading Pi:** Pi also scans `${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/skills`. Never install a second set there. After verifying the shared installation, check that directory for the four ANRL skills listed under Usage. Move only old, non-symlink ANRL copies with a valid `.anrl-revision` and contents identical to the shared copies into a fresh backup directory outside all skill paths. Leave links, differing or unmarked copies in place and report them for manual review. Run `/reload` in Pi and check for collisions.

For another client, ask the user where its skills belong.

## 6. Install the discovery policy

The policy is `@ROOT@/current/integrations/research-library.md`. Its installer is `install-policy.sh` beside it, and takes the same flag.

First look at the file it would change, which `--dry-run` prints. Stop if that is an unexpected symlink or a file shared with others.

- **Local:** run `@ROOT@/current/integrations/install-policy.sh FLAG --dry-run`, then without `--dry-run`.
- **Remote:** fetch both files into a new temporary directory and run it there with `bash`, first with `--dry-run`, then without. Remove the directory afterwards.

  ```sh
  tmp=$(mktemp -d)
  ssh -T -oBatchMode=yes @HOST@ "tar -C @ROOT@/current/integrations -cf - install-policy.sh research-library.md" | tar -xf - -C "$tmp"
  bash "$tmp/install-policy.sh" FLAG --dry-run
  ```

If the installer reports an existing or outdated policy, compare the single `<!-- research-library:begin -->`…`<!-- research-library:end -->` block with the release file. Do not overwrite local edits. Require a reviewed merge preserving local restrictions, surrounding text and file mode. Report an unmarked or duplicated Research Library section instead of editing it.

## 7. Report status and usage

A newly registered MCP server and new skills usually load only after the client restarts. Do not claim an MCP connection from a CLI check. Report to the user, in their language:

1. **Library:** the `doctor` status, `library_id`, their uid, paper counts from the `registry` check, and every check that is not ok. A `parser` warning that MinerU is only reachable inside its network is normal.
2. **MCP:** the registered command and the client's own connection check (`claude mcp list`, `codex mcp list` or `pi mcp list`). If this session already sees the tools, also call `get_research_policy` (your main model, workflow `ordinary-research-survey`) and `search_local(query="transformer", local_only=true, top_k=1)`.
3. **Skills:** all four copied skills, their revision, whether it matches `@ROOT@/current/REVISION`, and any conflict. Verify the Ordinary skill's three shared guides and Deep's `save-pair.md` are present. Check the refreshed MCP schema requires protocol 5 for acquisition binding; never bind just to test setup.
4. **Policy:** installed, already installed, updated or blocked.
5. **Restart:** if needed, say **configured, restart required**, and that after restarting they can ask "check the ANRL connection".
6. **Usage:** the section below.

Skill copies do not follow a new release. To check or update later, run this guide again, or only `ANRL install-skills FLAG`.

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
- Managed acquisition (automatic downloading under a task budget) is not part of this setup. It needs personal settings and a supervisor. If the bridge is unavailable, ordinary evidence work can still use permitted sources; Prefill reports not started.

## Disconnect

Remove the `research-library` MCP registration and the policy block. Remove skill copies marked with `.anrl-revision` only when no other client uses them (Pi and Codex share one set). Once no agent of the user needs them, also remove `client.toml` and the two launchers in `~/.local/bin`.
