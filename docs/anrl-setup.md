# Connect one agent to the Research Library on @HOST@

Use the published **`@ROOT@/current/SETUP.pyz`**, not an agent interpreting a checklist. Run it as the user on the machine **where the agent runs**. No checkout, pip, sudo, worker, or local database. You need Linux, Python 3.8+ (3.11+ for Codex), the selected agent CLI and membership of `@GROUP@` on @HOST@. The library is shared; never submit private material.

## Get the installer

On @HOST@ set `setup=@ROOT@/current/SETUP.pyz`. Else copy it from the trusted host over SSH with a verified host key:

```sh
tmp=$(mktemp -d) && setup=$tmp/SETUP.pyz &&
  scp -oBatchMode=yes -oStrictHostKeyChecking=yes @HOST@:@ROOT@/current/SETUP.pyz "$setup"
```

Stop on failure. Configure login, port or jump host under `Host @HOST@` in `~/.ssh/config` if needed. Do not disable host key checking. This is executable code; use only the administrator's release.

## Preview, apply and verify

Choose **one** client: `pi`, `codex` or `claude`. Include `--policy` only if the user wants the global discovery instructions. Use the same choice for all three commands. Preview is the default. Run `--apply` only for an authorized installation.

```sh
/usr/bin/python3 -I "$setup" --agent pi --policy --dry-run
/usr/bin/python3 -I "$setup" --agent pi --policy --apply
/usr/bin/python3 -I "$setup" --agent pi --policy --check
```

Each command prints JSON on stdout. `changes_needed` lists proposed changes; `configured` means the files were written and verified; `current` means no changes are needed. Exit 1 (`blocked`) means stop and report the error, not permission to overwrite anything. `--check` exits 2 if changes are pending. Invalid arguments also exit 2 with usage on stderr. Preview and check contact the host and run `doctor` but do not change client settings. Report `doctor.status` and `doctor.issues` separately from configuration status. Missing personal keys can degrade semantic search. Obtain them privately from the operator and keep them in `~/.config/research-library/secrets.env` (0600) **on @HOST@**.

The installer checks the release, host login UID, guarded library identity and `@CONFIG@`. It uses `~/.local/bin/anrl` and `~/.local/bin/research-library-mcp` on all clients, including shared homes. It checks existing `~/.config/research-library/client.toml` or `/etc/anrl/client.toml` before creating missing personal settings. Site names must match exactly; use `Host @HOST@` in SSH configuration for a different address. It adds only a missing user-level MCP registration, preserves matching profile arguments and verifies the four skills. On @HOST@ it also accepts an existing registration of `@BIN@/research-library-mcp` when it matches this release. For a legacy `ssh` registration, verify its scope and destination and have the user remove just that old entry before retrying. Pi and Codex share `~/.agents/skills`; Pi-specific managed copies matching either the existing shared copy or the incoming skill files are moved to a private backup. Claude uses its own skill directory. Links, conflicting registrations, modified policies and other conflicts require manual review. Do not edit `.anrl-revision` copies: an upgrade replaces them. After a runtime error some steps may already have succeeded; resolve the reported issue and rerun. After each release, obtain a fresh installer.

**Connection:** `connection: not_tested` is intentional. Configuration is not proof of a live agent connection. Restart the client (or `/reload` in Pi), then check `research-library` inside it. Do not start other MCP servers or bind a research task to test setup. Project overrides can change the effective registration. Managed acquisition requires separate operator setup.

## Usage

| Goal | Example | Skill |
| --- | --- | --- |
| Find a paper | "Do we have the Muon optimizer paper?" | none needed |
| Short overview | "Survey recent work on speculative decoding." | `ordinary-research-survey` |
| Reusable domain knowledge | "Do deep research on LLM post-training optimizers." | `deep-research` |
| Check a proposal | "Check the novelty of this proposal: …" | `novelty-check` |
| Stock the library | "Run research prefill on sparse attention." | `research-prefill` |

Paths returned by the library are on @HOST@; remote agents use `read_paper`. CLI: `~/.local/bin/anrl doctor --json`, `anrl search "query"`, `anrl get ID`, `anrl status JOB_ID`.

## Disconnect

Remove the selected client's `research-library` registration and marked discovery policy. Remove managed skill copies only when no other client uses them. Keep `client.toml` and both launchers until no client needs them.
