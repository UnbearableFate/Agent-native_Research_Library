# Configure this agent to use shared ANRL

**Template, not deployed.** Publish this guide as `/opt/anrl/current/SETUP.md` only with the tested matching setup script and client instructions. At release replace this status with the supported clients, prerequisites and expected library ID. Until then, report that the installer is unavailable. Do not use the personal `anrl` launcher instead.

## Ask your agent

On the service host, including an SSH login:

> Read `/opt/anrl/current/SETUP.md` and configure this agent to access ANRL. Verify that it works.

On a workstation:

> Read `/opt/anrl/current/SETUP.md` over SSH using my trusted alias `anrl-host`. Configure this local agent to access ANRL through that alias and verify it.

**Shared environment:** all authorized users can read submitted research, including drafts, saved queries and proposals. Do not submit confidential material. Setup configures tools, discovery guidance and compatible skills, not research tasks, billing or administrator rights.

## One command

On the service host, run:

```sh
/usr/local/bin/anrl-shared setup
```

On a fresh Linux workstation with Bash, GNU coreutils, OpenSSH and noninteractive access to a trusted release host, use this one line. Replace both instances of `anrl-host` with the same verified simple SSH alias. The script runs on the workstation, not inside a remote shell:

```sh
( set -eu; d=$(mktemp -d); trap 'rm -f "$d/setup.sh"; rmdir "$d"' EXIT; scp -q -oBatchMode=yes -oStrictHostKeyChecking=yes -oForwardAgent=no anrl-host:/opt/anrl/current/setup.sh "$d/setup.sh"; bash "$d/setup.sh" --remote anrl-host )
```

Only execute a script from a host and publisher you already trust to supply software. Never accept an unknown host key automatically. If a prerequisite is missing, report it; do not edit SSH settings, use another person's account or request sudo.

By default setup targets detected supported clients. Append `--pi`, `--claude` or `--codex` to the setup invocation to select one, `--dry-run` to preview or `--mcp-only` to omit discovery instructions and skills. In the workstation command insert options **before** the closing `)`. No permanent workstation CLI is installed.

## Instructions for the configuring agent

1. Identify the current client and where it actually runs. Use only its selector unless asked otherwise. Preview with `--dry-run`. Explain the shared-data notice and planned user-scope changes. Preserve existing registrations, instructions, skills and preferences. If the plan reports a conflicting client, missing Unix permission, incompatible release or untrusted endpoint, report the blocker rather than overwriting anything.
2. Apply the same command without `--dry-run` within the user's authorization. The installer probes the service, registers `research-library-shared`, adds the marked discovery block and enables supported workflows. No registration with the legacy owner `research-library`, raw database or owner CLI.
3. Check the installer result for the configured MCP argv, expected library ID, `sharing_mode: all_research` and available tools. Never use `anrl doctor` as proof: it may inspect a personal library. If supported, reload the integration and call `shared_capabilities` through the actual agent. Compare the ID and sharing mode. Otherwise report **configured, restart required** with the exact reload instruction, not **ready**. Report missing or skipped workflows. Do not launch research, paid providers or admin operations as a test.

## Staging submissions

Once intake is enabled, stage only files intended for sharing in your private `~/.local/share/anrl/uploads/` directory on the service host (mode `0700`). From a workstation use SFTP through the same verified alias. Do not use symlinks or stage unrelated personal files. Keep originals until you have durable acceptance receipts.

## Maintenance

Rerun setup to repair missing items. To remove or replace stale items use the client's user-scope MCP removal command for `research-library-shared`, remove only the unchanged `anrl-shared:begin/end` policy block and unlink only confirmed ANRL skill links or copies. Preserve edited files and unrelated content. Optional personal preferences live in `~/.config/research-library/user.yaml` on the service host and survive removal. Without preferences, reading works and managed exploration stays off.
