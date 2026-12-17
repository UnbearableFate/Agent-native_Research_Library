# Configure this agent to use shared ANRL

**Release guide template — not deployed yet.** This checkout describes a planned installer. Do not run the examples against the legacy owner CLI. The operator must publish this guide with a tested matching release as `/opt/anrl/current/SETUP.md` and replace this status with the supported version, host and client matrix. If the trusted release is missing, report that setup is unavailable; do not invent an alternative installation.

## What to ask your agent

On the service host, including a shell reached over SSH:

> Read `/opt/anrl/current/SETUP.md` and configure this agent to access ANRL. Verify that it works.

On a workstation:

> Read `/opt/anrl/current/SETUP.md` over SSH using my trusted alias `fern01-anrl`. Configure this local agent to access ANRL through that alias and verify it.

**Shared environment:** other authorized users can read research submitted to this library, including drafts and proposals. Never submit confidential material. Setup registers tools and installs user-level discovery guidance and compatible skills. It does not authorize a research task or external spending.

## One-command installation

On the service host, use the release command `anrl setup` (absolute path `/usr/local/bin/anrl setup` if another launcher shadows it). This targets detected supported clients. To configure only one client, append `--pi`, `--claude` or `--codex`.

On a workstation with the lightweight ANRL launcher already installed, use `anrl setup --remote fern01-anrl`. With no launcher, use the following bootstrap only if you trust the release publisher, have Python 3 and OpenSSH on a POSIX workstation, and have already verified the host key and noninteractive access for your own account:

```sh
( set -eu; d=$(mktemp -d); trap 'rm -f "$d/setup.pyz"; rmdir "$d"' EXIT; scp -q -oBatchMode=yes -oStrictHostKeyChecking=yes -oForwardAgent=no fern01-anrl:/opt/anrl/current/setup.pyz "$d/setup.pyz"; python3 -I "$d/setup.pyz" setup --remote fern01-anrl )
```

`fern01-anrl` is an example SSH alias. Use the same trusted alias throughout. Never disable host-key verification, request someone else's login, or run the workstation installation inside the remote shell.

## Instructions for the configuring agent

1. Determine where the **agent client** runs and which client requested setup. Target only that client unless asked otherwise. Use the administrator-published installer, not a checkout, owner launcher or arbitrary download. Do not use sudo or modify server policy, SSH keys, other accounts or project files.
2. Use the appropriate command above with the client selector and `--dry-run --json`. For a fresh workstation, append these options to the `setup` invocation inside the bootstrap. Explain the shared-data notice and scope of changes. If the plan reports a collision, missing grant, untrusted host, incompatible client or absent release, preserve the existing setup and report the exact blocker.
3. Apply the same plan without `--dry-run` within the user's request and host permissions. Keep unrelated registrations, instructions, skills and preferences intact. Do not install private owner tools. Never display secrets or paste full user configuration into the conversation.
4. Run the installed shared client's `anrl doctor --json`. Check the expected service and library identity, MCP initialization, tool list, `shared_capabilities`, sharing mode and available skills. Do not upload documents, start research, run paid providers or invoke administrative tools as a test.
5. Reload the integration if supported. If the session can see the registration, call `shared_capabilities` through the actual client. Otherwise report **configured, restart required**, not **ready**. Give the specific reload instruction and what to verify in the next session. Report the target, enabled features and any skipped items. Do not claim unsupported workflows work.

## Maintenance

`anrl setup --dry-run` previews changes. `anrl update` refreshes compatible managed components. `anrl uninstall` removes unchanged managed components only. Personal research preferences live in `~/.config/research-library/user.yaml` on the service host and survive uninstall. Use `--mcp-only` at setup to omit global discovery instructions and skills.
