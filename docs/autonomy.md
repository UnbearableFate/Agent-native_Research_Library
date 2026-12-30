# Working knowledge and cache permissions

Direct answers, local reads and confirmed-only refresh require no dispatch grants. See [acquisition](acquisition.md) for the separate supervisor contract. A capability is not authorization.

Before a registry change quiesce clients and workers and back up the registry with SQLite backup plus archive and configuration. Verify a restored copy separately. The library owner [upgrades the registry](deployment.md#upgrade-an-existing-library) in a step of its own; opening it never does. Migration 0016 creates the working receipt table and preserves any receipts already present. Upgrade the supervisor and other writers together. Do not transfer validation clearance or operational state. Revalidate locally after transfer.

Drafts, personal working sets and the managed public query cache need no YAML permission switches. A draft is not a confirmation. Working receipts are scoped to the submitting UID, not the project name alone.

`research` provides audit and planning. Only explicitly register `--profile dossier-write` on a trusted client; it is excluded even from `full`. Give the host a private stateful stdio session. Stage the survey first; use the returned digest for the inventory. Check both heads, retain the operation ID, request the receipt before restaging after reconnect, and compare exact pins. Handles expire after 15 minutes. Never send local paths or private drafts to a remote service. No MCP command confirms a pair.

`dossier working ACTION REQUEST.json` accepts `select`, `plan`, `freeze`, `validate` with the corresponding MCP request schema. Use the same project and canonical scope throughout. Select a working parent or explicitly rebuild from a compatible seed. Freeze the brief before searching; save the drafts, then validate exact heads with card links, gaps and receipts. `commit` defaults to false. Inspect the selector again after a retry: a receipt records historical success, not present usability. Confirmation, independent review and mechanical validation are different facts.

The optional `acquisition.cache.Coordinator` is for explicitly reusable public material only. Keep independent cohorts isolated. Dispatch only a fresh granted owner after host admission. Use the original attempt on acknowledgement loss. A hit is not a new attempt, read, permission or receipt. Recover only after verified exit and accounting. Keep unresolved work protected. Do not transfer the private store or grant Scouts direct access.
