# Bug: a second, per-user library config survives beside the service config

- Reported: 2026-12-18, on fern01
- Deployed release: `/opt/anrl/current` → `releases/6febec6`. Source references below are from repo `cd0c0d0`.
- Severity: medium. Acquisition is wrongly reported as unusable, legacy units can start a second worker set, and anyone who copies the file to make the error go away ends up with two configs that drift apart.

## Expected

fern01 has a single service-level library config, `/etc/anrl/config.yaml`. Every entry point selects it: the PATH launchers `~/.local/bin/{research-library,research-library-host,research-library-mcp,anrl}`, `anrl-worker.service` and `anrl-host.service` all export `RESEARCH_LIBRARY_CONFIG=/etc/anrl/config.yaml`. No per-user `config.yaml` should exist or be needed.

## Observed

1. `~/.config/research-library/config.yaml` existed as a symlink to `/etc/anrl/config.yaml`, created 2026-12-17 13:34 (no script in this repo creates it).
2. Running the release binary directly (`/opt/anrl/current/venv/bin/research-library acquisition status`, or `doctor`) without `RESEARCH_LIBRARY_CONFIG` reported acquisition `state: invalid_policy`.
   - Cause: `find_config_file()` fell back to `~/.config/research-library/config.yaml`. `authority._read()` opens it with `O_NOFOLLOW` and fails with `ELOOP` ("Too many levels of symbolic links"). `snapshot()` maps the `OSError` to `invalid_policy` ("Cannot validate settings"), which hides the real cause.
   - The same call through the PATH launcher returns `state: configured`.
3. Replacing the symlink with a real copy made the error go away, but left two configs. A later edit to `/etc/anrl/config.yaml` would not reach the copy, and `snapshot()` would then report `restart_required` or apply stale settings, depending on which entry point is used.
4. Three legacy user units were still **enabled** although inactive: `research-library-index.service` and `research-library-local.service` (both with `Environment=RESEARCH_LIBRARY_CONFIG=/home/yu/.config/research-library/config.yaml`) and `research-library-tunnel.service` (an SSH tunnel from fern01 to fern01). `anrl-worker.service` superseded them. On the next login or boot they would have started a second set of workers.

## Remediation applied on fern01 (2026-12-18)

- Removed `~/.config/research-library/config.yaml`. Only `/etc/anrl/config.yaml` remains, and `user.yaml` and `secrets.env` stay as they are.
- Disabled and removed the three legacy units. Backup: `/home/yu/.local/share/anrl/backup-before-single-config-20261218/`.
- Verified through the PATH launchers that `doctor` passes (overall `warn`, parser probe only), acquisition `state: configured`, `anrl-worker` and `anrl-host` are active, and MCP calls work.

## Defect in the code

Before the fix, the code treated a per-user config as a valid default, so the second copy could reappear:

| Location | Problem |
|---|---|
| `src/agent_native_research_library/config.py` (`find_config_file`) | Fell back to `~/.config/research-library/config.yaml` when `RESEARCH_LIBRARY_CONFIG` was unset, and to built-in defaults (another library home) when that file was missing. |
| `src/agent_native_research_library/acquisition/supervisor.py` | Same per-user default, hard-coded separately. |
| `src/agent_native_research_library/maintenance.py` | `relocate` told the operator to *create* `~/.config/research-library/config.yaml`. |
| `integrations/install.sh` | Defaulted to `$HOME/.config/research-library/config.yaml`, and registered MCP without a config when it was missing. |
| `README.md` | Setup step said to create `~/.config/research-library/config.yaml`. |
| (deployment) | No release script: `/opt/anrl/<rev>` and `/etc/anrl/config.yaml` were assembled by hand. |

## Resolution

- `/etc/anrl/config.yaml` (`config.DEFAULT_CONFIG`) is the one default. `--config` or `RESEARCH_LIBRARY_CONFIG` still select another library explicitly. If none is selected and the service file is missing, loading fails with `config_missing`. It never falls back to a per-user file or to built-in defaults. The supervisor uses the same lookup.
- `scripts/release_fern01.sh` publishes the committed HEAD as `/opt/anrl/<rev>`, installs the unit files, switches `/opt/anrl/current` and restarts `anrl-worker` and `anrl-host`. When `/etc/anrl/config.yaml` is absent, it installs it from `config.example.yaml` (root-owned, 0640) and stops before switching. It never overwrites an existing file.
- `install.sh`, `README.md`, `docs/fern01-reliability.md` and the `relocate` hint now name only the service file or an explicit selection.
- Tests: the per-user file and the working-directory file are never loaded. The service file is the default, and an explicit selection wins. A test-wide guard keeps tests and their subprocesses away from the host's `/etc/anrl/config.yaml`.
- Not changed: an `invalid_policy` or `unsafe_policy` result still reports no path or errno.
- Deployed on fern01 on 2026-12-18 with `scripts/release_fern01.sh` as `/opt/anrl/8cddca3`. `/etc/anrl/config.yaml` already existed and was left unchanged. `anrl-worker` and `anrl-host` restarted on the new release. `doctor` reports `config=/etc/anrl/config.yaml` and the same library ID. The release binary run directly without `RESEARCH_LIBRARY_CONFIG` reports acquisition `configured`. `/opt/anrl/6febec6` is kept for rollback, and agent clients use the new MCP code once restarted.
