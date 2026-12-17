# Connect an agent to a trusted team's ANRL library

**Trusted team only; this guide does not announce a deployment.** Never point this release at an unmigrated library. See the [Unix design](design/doing/unix-user-service.md). Start only after the operator confirms the matching release and grants your Unix account access.

> Configure this agent under my own login using the operator's ANRL release and library ID. Preserve my other integrations. Verify a read without submitting material or starting a worker.

## Before registration

1. Log in to the library host as yourself, locally or by SSH. Run `id` and verify the expected account and group. Never use another person's login. Members can read all research and directly modify shared data. Do not submit confidential work. Even normal reads can record activity.
2. Obtain the absolute release commands, host configuration path, expected library ID and approved import roots from the operator. Use the published commands, not a checkout in another user's home. Do not initialize, migrate, start a worker, change group permissions or copy another user's credentials.
3. Use the host's existing credential provision for your account. If you need personal research settings, create `~/.config/research-library/user.yaml` on the host with mode `0600` in a private directory. Use `research` for workflows, providers, targets and budget, and `agents` for model, effort and concurrency choices. Do not copy a library ID, project list, authorization settings or secrets into this file. Skip it for basic reading.

No project registration is needed. Choose a `project` label when starting work or omit it for `default`. Your agent can append shared dossier drafts, use your working sets and use the acquisition query cache without separate approval. All members can extend the same dossier history, contribute reviews and link them to exact revisions. Saving a draft does not confirm it.

## Register and verify

On fern01, use the [guarded launcher](fern01-reliability.md#remote-clients) instead of the direct commands below. Register its absolute path from your own home, locally or on your workstation.

Generic example for Pi running on another library host. Replace the two example paths with the operator's absolute paths. Use an existing registration if identical; stop on a conflicting registration. Run the first command and check `library_id` **before** registering.

```sh
RESEARCH_LIBRARY_CONFIG=/etc/anrl/config.yaml /opt/anrl/current/venv/bin/research-library doctor --json
```

```sh
pi mcp add research-library -- /usr/bin/env RESEARCH_LIBRARY_CONFIG=/etc/anrl/config.yaml /opt/anrl/current/venv/bin/research-library-mcp
```

For Claude or Codex, register the same command and arguments after `--` as a user-scoped stdio integration named `research-library`. For a workstation agent, run the diagnostic on the host and use SSH as the client command instead. Example with a verified SSH alias `anrl-host` configured for your own account:

```sh
pi mcp add research-library -- /usr/bin/ssh -T -oBatchMode=yes -oStrictHostKeyChecking=yes -oForwardAgent=no anrl-host /usr/bin/env RESEARCH_LIBRARY_CONFIG=/etc/anrl/config.yaml /opt/anrl/current/venv/bin/research-library-mcp
```

Use the existing discovery policy and four skills from the same release on the machine running the agent. Follow the [client instructions](../README.md#agent-discovery-and-tool-profiles) for policy and skill placement only. Do not replace the registration with a local checkout. Preserve unrelated policy text, skill resources and client settings.

Restart the client. Verify the tool list, use `search_local` for a known shared paper and `read_paper` with its exact version. Check the recorded read belongs to your numeric UID, not the worker or another login. If only the CLI works, report setup as incomplete. Stop on a wrong library, identity or permissions; never fall back to a personal store.

All paths, including `pdf_path`, refer to the library host. Use ordinary host files and approved import roots. Keep sources until intake confirms acceptance. SSH does not copy files. To disconnect, remove only this registration and any unchanged links or policy text you installed. Removing a client does not revoke Unix access; the operator manages group membership.
