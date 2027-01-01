# Deploy from a trusted checkout

Run as the library owner. Use Linux or WSL2 with Git, uv, systemd user services, Docker Engine and Compose v2 supporting `!override`. Model setup needs network access on first use. The NVIDIA profile requires the NVIDIA container runtime. AMD needs compatible ROCm wheels, libnuma and GPU device access. AMD on WSL also uses curl and dpkg-deb. See [Windows integration](wsl.md) for DirectML prerequisites. The command runs from the uv checkout where the scripts and Compose overlays are available.

```sh
uv run research-library deploy --dry-run
uv run research-library deploy
research-library doctor
research-library index-progress
```

Use the installed launchers under `paths.bin` for subsequent commands. Keep the checkout and its uv environment in place. A raw `uv run research-library` outside the deploy command still requires the chosen runtime config via `--config` or `RESEARCH_LIBRARY_CONFIG` unless using the system service file. Workers and clients never discover library settings in the current working directory.

## Local overrides

The installer merges [defaults](../config/default.yaml), a [GPU profile](../config/profiles) and an optional ignored `config/deployment.local.yaml`, in that order. Start from [the example](../config/deployment.example.yaml). Use `deploy --deployment-config /absolute/site.yaml` to select a different overrides file in place of the ignored file. Lists replace earlier lists. The installer rejects unknown keys, duplicate keys, cyclic path references, relative paths and conflicting ports. Paths support `~`, `${repo}`, `${backend}`, `${deployment.username}`, `${deployment.hostname}` and other scalar paths such as `${paths.stack}`. Keep credentials out of YAML. The dry run prints resolved machine information, performs hardware and client discovery, and writes no deployment files.

```yaml
paths:
  stack: ~/library-services
  models: ${paths.stack}/weights
  imports: [~/inbox, ~/downloads/papers]
  backup: ~/snapshots
gpu:
  vendor: auto
  device: auto
services:
  ragflow: {port: 19380, max_in_flight: 3}
  embedding: {port: 8610}
clients: {codex: true, claude: false}
```

| Settings | Effect |
|---|---|
| `deployment.mode`, `distribution`, `hostname`, `username` | Auto-detect WSL or Linux, the distribution and the real user and machine. Explicit local account and hostname values act as identity checks. |
| `deployment.docker` | Default `user` uses the caller's Docker access. Select `sudo` or `wsl-root` explicitly for a privileged local daemon. This elevates Docker operations only. Use trusted configuration, images, mounts and scripts. |
| `deployment.worker`, `unit`, `paths.units` | Install and enable the named systemd user worker. Set worker to false for manual supervision. Use a unique unit for each library. |
| `paths.library`, `registry`, `imports`, `backup` | Choose the data home, optional separate SQLite path, allowed import directories and default for `research-library backup`. Explicit backup arguments still work. This does not schedule snapshots. `imports` must name every directory that `library.import_dirs` of the installed config approves, also those added by hand such as `acquisition-v2/staging`: a deployment that would drop one is refused. |
| `paths.stack`, `models`, `mineru`, `model_env`, `compose_env` | Keep the vendor checkout, SPECTER3 files, MinerU model cache, service Python environments and administrator settings outside the code checkout. Host Python package locations are discovered at deployment. |
| `paths.config`, `secrets`, `personal` | Select the generated runtime YAML, private service credentials and optional per-user research settings. Protect private files with mode 0600. Additional host options from [config.example.yaml](../config.example.yaml) are preserved. |
| `gpu.vendor`, `device`, `directml`, `directml_device` | Select auto, nvidia, amd or cpu. Auto prefers CUDA, then ROCm, then CPU. The backend device defaults to the first visible GPU. DirectML uses a separate DXGI index and defaults to the largest supported dedicated video memory on WSL GPU installations. |
| `services` | Configure the Compose project, startup timeout, API, admin, web and embedding ports, registration email, memory, dataset, queue window, embedding precision and batch size, and MinerU processing window. Set `semantic: false` for local extraction and FTS only. |
| `clients`, `paths.bin`, `paths.codex_config`, `paths.claude` | Auto-detect clients or use booleans to select registrations. WSL targets Windows Codex. Linux uses the installed MCP launcher. An explicit Claude binary also configures the sandboxed Scout. No acquisition task, credentials or grants are created. |

## First install and changes

The first deployment prepares pinned services and models, generates service secrets, records golden vectors, registers the service user and providers, closes registration and verifies the runtime. Docker publishes only loopback endpoints. Container mount targets, service DNS names and internal ports are internal interfaces. Host locations and published ports can vary. The CPU profile uses float32. Verify hardware support and golden vectors before moving an index between profiles.

Rerun after moving a checkout or changing configuration. Recognized WSL registrations are updated in place. Restart long-running MCP clients. Existing runtime and Codex files have a first-change sibling backup ending in `.before-deploy`. Unmanaged launchers, conflicting client commands and mismatched library identities need operator reconciliation. Settings for disabled clients or workers skip installation and leave existing registrations and services alone.

Existing healthy services are checked without replacing containers. Use `deploy --refresh-stack` during a maintenance window after changing stack paths, model settings or ports. Preserve the vendor checkout's private environment, service secrets, Docker volumes and golden vectors. An existing project must retain matching credentials. A new independent stack needs a distinct project, ports, data locations, configuration, secrets and dataset. Protect and migrate the data separately. Deployment never restores a snapshot, resets a dataset, requeues all PDFs or replaces a frozen adapter automatically. For restored holdings check archive integrity and ownership before starting workers. Choose a fresh dataset when rebuilding independently, then use `research-library reindex` once.

## Upgrade an existing library

A release may change the schema of the registry. No program does so by opening it: every command, worker and server refuses an older registry with `migration_required` and leaves its schema as it was. A new library starts with the current schema. A database of something else under the path of the registry is refused with `not_a_registry`. The library owner upgrades an existing registry:

1. Stop every program that uses it: the worker, snapshot timers, the acquisition host of each user and the MCP servers of running agents. Programs of the previous release that still run cannot write afterwards (`schema_mismatch`).
2. Run the command of the **new** release:

   ```sh
   research-library upgrade-registry LIBRARY_ID --backup DIRECTORY
   ```

   The ID comes from your own records, not from the file. The command checks the registry, copies it as it was to `DIRECTORY/<UTC time>/`, checks the copy, waits until it is on the disk and changes the registry in one transaction. A failure, also one of that disk, changes nothing. If anything writes to the registry while it is copied, the command stops with `registry_in_use`: find that program, then start again. If the path leads to another file meanwhile, such as over a link that is switched, it stops with `registry_moved`. `--backup` defaults to `library.backup_dir`. Routine backups never rotate this copy away.
3. If the release also needs a newer acquisition ledger, upgrade it now ([operator setup](acquisition.md#operator-setup), step 4).
4. Start the new release and check `research-library doctor`.

A registry from before Unix accounts (schema 16 or older) takes the [offline Unix upgrade](unix-upgrade.md) instead.

A registry outside the library home (`library.registry_path`) follows the directory that holds it: private (0600), or shared if that directory is a [team home](unix-upgrade.md#provision-and-verify) itself (mode 2770 with the default ACL). One that its group can write to, in a directory that is open to a group but is no team home, is refused and left as it is. Name the directory itself, not a link to it.

To go back before the new release has written anything: stop everything again, move `registry.sqlite3` with its `-wal` and `-shm` files aside, copy the saved file to its place with the same owner, group and mode, and start the previous release. The copy holds the registry only. After new writes do not put it back over them; reconcile first.

## Search index

The worker builds `<library.home>/search/index.sqlite3` while idle and keeps it current: a lexical row and a SPECTER3 vector per paper, the parsed chunks of indexed documents and the native text of the other PDFs. It is derived data, not backed up, and no registry migration is involved. After switching a library to this release the index does not exist yet; search then ranks PDF chunks by vector only until the worker has built it. To build it at once, run `research-library search-index sync` as the library owner (on 6,535 papers and 1,233 parsed documents: about 8 minutes, mostly embedding and chunk listing; 0.5 GiB), and check `research-library search-index status`. It exits 1 and names the part when something could not be indexed, such as a dataset marked by another library, one RAGFlow no longer has, or a damaged native text page. Releases before it kept a native-text index in `<library.home>/native/search.sqlite3*`; delete those files once the switch is verified.

## Guarded Unix site

A guarded installation uses a separate identity check on the host. Explicitly enable it in the overrides on each participating machine.

```yaml
remote:
  enabled: true
  hostname: archive.example.org
  root: /srv/library-releases
  config: /etc/library/config.yaml
  # username: reader  # SSH login of this client
  # group: library
  # backups_env: /etc/library/backups.env
```

1. On the designated host prepare the shared runtime YAML and a root-owned `storage.json` beside it using [the storage template](../ops/storage.example.json). Supply actual disk identities, mount targets, network source, library ID and dataset. There is no bundled site fallback. Apply the [offline upgrade procedure](unix-upgrade.md) first. Never guess storage identities.
2. From the clean committed checkout run `uv run research-library deploy --publish --dry-run --json` as the operator on that host. This checks the host, checkout and standalone installer build, not live storage or services. Then run `uv run research-library deploy --publish --json`. The release script uses sudo to publish, validates the guarded registry before switching and renders the [service templates](../ops/site). If the registry or the ledger is of an older release, it builds the new one but does not switch: [upgrade the library](#upgrade-an-existing-library) with `ROOT/REVISION/venv/bin/research-library`, as the script prints it, and run it again. A newly installed example config must be filled in before switching. Configure backup destinations and timers separately. Before the switch the script installs the shared launchers `anrl` and `research-library-mcp` for the group in `/usr/local/bin` (`ANRL_BIN` selects another directory) and, when absent, their default settings `/etc/anrl/client.toml`. The release publishes [the agent setup guide](anrl-setup.md) as `SETUP.md` and builds a standalone `SETUP.pyz` from the same commit. The JSON report names the installer path; in preflight this is the target, not evidence that the new release is live. A missing configuration that needs editing now results in a nonzero exit, not a successful switch.
3. For a single client follow [the installer commands](anrl-setup.md#preview-apply-and-verify) on the agent machine. Copy `<root>/current/SETUP.pyz` from the trusted host with verified SSH, then run `/usr/bin/python3 -I SETUP.pyz --agent pi --dry-run` and replace `--dry-run` with `--apply` and then `--check`. Select `pi`, `codex` or `claude`. Add `--policy` throughout to opt into global instructions. The installer validates the guarded library and revision before writing. Keep `doctor` health, configuration and live MCP connection status separate.

For custom launcher paths or a fleet using checkout configuration, `uv run research-library deploy` in remote mode installs guarded stdio launchers and missing `client.toml` from `remote`, without starting local services. This lower-level path does not install skills or policy. Check `anrl doctor --json` against the authorized library and account, then run `anrl install-skills`.

### Choose the library host on a client

The launchers connect to the host named in `~/.config/research-library/client.toml`, or in `/etc/anrl/client.toml` for a user without that file. Edit the file to use the library of another host, then restart the agents.

```toml
host = "archive"
# Optional, with these defaults except user:
# user = "reader"
# root = "/opt/anrl"
# config = "/etc/anrl/config.yaml"
```

`host` is the name that `hostname` prints on the library host, and also the SSH destination. Put its address, port or jump host under that name in `~/.ssh/config`. The guard on the host refuses another name, so an IP address is rejected. Without `user`, OpenSSH selects the login, and on the library host itself the launcher runs the server directly. The file accepts only these `key = "value"` lines. Machines that share a home directory share this choice. Another host is another library: records, notes and dossiers stay where they were saved. `deploy` never changes an existing file, and `remote` in `deployment.local.yaml` then only selects where `--publish` releases.

The MCP server states its host in its instructions, so an agent knows that returned file paths are on that machine.

### Install the skills

`anrl install-skills` reads `<root>/current/skills` on the library host. Claude Code uses `${CLAUDE_CONFIG_DIR:-$HOME/.claude}/skills`. **Pi and Codex share `~/.agents/skills`**. Pi discovers this directory even without Codex. `PI_CODING_AGENT_DIR` affects Pi detection, not the skill destination. `--claude`, `--codex` and `--pi` select agents; each destination is written once. `--dry-run` only reports.

**Upgrading Pi:** Prefer a fresh [client installer](anrl-setup.md#preview-apply-and-verify). With the lower-level path, refresh the launcher first (`deploy` in remote mode). Check that `anrl install-skills --pi --dry-run` lists `~/.agents/skills`. Move only verified identical ANRL copies out of `${PI_CODING_AGENT_DIR:-$HOME/.pi/agent}/skills` to a private backup outside skill directories; review differences manually. Run `/reload` in Pi.

The skills refer to each other, so each directory gets all of them or none: a conflict or a failure leaves its directory as it was. An interrupted run leaves `.anrl-install` there with the previous copies in `old/`; the next run stops until you restore what is missing and delete it. Each copy records its release in `.anrl-revision`. Do not edit a copy: the next run replaces it. A directory without a valid marker is a conflict and stays. A link is a conflict too, unless `--replace-links` replaces it with a copy; the command prints the target of every link, and the flag applies to all of them. A copy of a skill that the release no longer has is reported, not deleted. Copies do not follow a release. Rerun the command on every client after publishing. For managed work follow the [offline acquisition cutover](acquisition.md#operator-setup), including the ledger format upgrade, matching listener and pump, protocol 5 MCP/CLI schemas, all four skills and reviewed merges of per-user policy blocks. Restart clients; updating the host alone does not update active sessions.
