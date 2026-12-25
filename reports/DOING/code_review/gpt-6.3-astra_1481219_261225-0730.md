# Client settings and guarded installation review — 1481219

> Note (2026-12-25): before publication the reviewed commits were rewritten to replace one address in a test. `1481219` is now `2710925`, `9d2b136` is `f3dd70f` and its successor `3369be5` is `0cf7550`. No other content changed.

**Verdict: request changes.** The configuration split is sound, but an update can delete unrelated skills, ship files outside the commit, or expose a release before its launchers work. The setup guide can verify a different library from the one the agent actually uses.

Reviewed `0f86ef1..1481219fdec513023c20a381699e4d1c92e2a1c4` on `feature/client-settings`, including the existing installation, guard, service, documentation and test paths. Locations below are relative to `/home/yu/workspace/Agent-native_Research_Library`. Findings cover the subsystem, including inherited issues where noted.

## Findings

### 1. High — The installer can delete an unrelated directory or replace an unrelated link

**Location:** `integrations/site_launcher.py:154–173,184–191,206–217`; `docs/anrl-setup.md:93–96`; `tests/unit/test_site_launcher.py:205–245`.

`copied()` excludes a symlink at the skill root but follows a symlink at `.anrl-revision` and never checks its contents. Every matching directory, **even one not named in the incoming release**, becomes eligible for silent retirement. In disposable homes I put `my_notes` in `mine/`, with either an invalid marker or a marker symlink to `my_notes`. Installing just `survey` returned success and removed `mine/` in both cases. Dry-run does not list these retirements. This is distinct from the intentional replacement of edits inside a genuine managed copy tested at lines 205–215.

The guide also authorizes replacing an old ANRL link but not a foreign one. In a mixed set `--replace-links` replaced both the release link and `../myrepo/other`. The targets survived; the user's link did not. The flag cannot express the guide's selective approval.

**Fix:** require a real, non-symlink marker with a valid revision and ownership bound to the skill name (e.g. installer inventory); fail closed on ambiguous ownership. Show deletions in dry-run. Scope link replacement to reviewed names and targets, or refuse the whole mixed set and document manual reconciliation. Test malformed and symlink markers, a renamed backup and mixed links.

### 2. High — A failed or racing skill update destroys the recovery copy

**Location:** `integrations/site_launcher.py:160–175,183–191`; `docs/deployment.md:94`.

The initial listing is the only ownership check. The commit loop moves whatever now occupies that name into `stage/old`, promotes one directory at a time and unconditionally deletes the stage in `finally`. Staging protects against a write failure **before** the loop, not a rename failure during it. Injecting an `OSError` on promotion after moving an approved link left neither the link nor a replacement. In a second test, substituting an unmarked directory between preflight and the first rename caused a successful run to delete the unmarked directory and its notes. A shared home allows another installer or a user to change that path during staging.

**Fix:** serialize per destination across shared-home writers, verify the identity and ownership of the object actually moved before deleting anything, and journal or roll back completed renames on failure. Preserve and report recoverable backups if restoration fails. Delete backups only after the whole set commits. Test failure after each rename and a changed destination after preflight.

### 3. High — A release identified by a commit distributes untracked and ignored files

**Location:** `scripts/release_site.sh:33–45,62–73,101–108`; `integrations/site_launcher.py:43–45,135–150,177–182`.

The wheel comes from `git archive`, but the inherited `cp -r skills` reads the working tree. The cleanliness check explicitly excludes untracked files. The release makes the copied files world-readable and the new client transports every nested regular file, not just tracked skill assets. In a temporary Git fixture with the repository ignore rules, an ignored `skills/novelty-check/.env` and an untracked `scratch.md` passed the exact clean check, were absent from the archive and both ended up mode 0644 under the copied tree. No actual secret or live release was used. An untracked directory can also become a supposed skill: `fetch()` accepted a release containing only `skills/demo/README` plus a valid revision. That can trigger removal of the previous set.

**Fix:** use the pinned archive for skills, guard, guide, policy, launchers and unit templates, including on a reused build. Check the release layout before publication and require `skills/<name>/SKILL.md` for each incoming skill before any local retirement. Test ignored/untracked files and a nonempty but invalid archive.

### 4. High — The release becomes visible before launcher installation can succeed; a retry can trust an unfinished build

**Location:** `scripts/release_site.sh:38–45,69–76,86–114`; `ops/site/anrl-worker.service:7–11`, `ops/site/anrl-host.service:7–13`; `integrations/site_launcher.py:33–40`.

The guard and existing-name checks precede `mv -T`, but the machine default, both executable installs, unit rendering, reload and restart follow it. For example, with an existing valid site config and a nonexistent group, the preflight does not resolve the group. The first `install -g` fails **after** `current` has changed. `set -e` stops the script; it does not undo the switch. New invocations resolve the new release while launchers may be old or missing and services remain stopped under the offline procedure (or unrestarted on an update). The second executable can also fail after the first was replaced. This is a control-flow finding, not a production failure claim.

The inherited build path also writes `REVISION` and removes `.partial` before ownership/mode finalization. If `chown` or `chmod` fails, the trap no longer removes that tree and the next run accepts it solely by `REVISION`. A kill after writing `REVISION` can even leave `.partial` present; the reuse branch ignores it.

**Fix:** validate the group and destinations, stage the default if absent, both launchers and rendered units before switching, then publish with atomic replacements and a recoverable commit sequence. Check final ownership/modes and a completion marker before reuse. Keep the previous pointer and files for pre-start rollback; after a potentially incompatible migration, fail closed with explicit recovery state rather than automatically running old code. Add an isolated release harness for invalid group, partial build, second-install failure, reload/restart failure and retry. No release-script tests currently cover this ordering.

### 5. High — Setup verifies the wrong endpoint, and skill fetch does not check the host

**Location:** `docs/anrl-setup.md:25–38,57–69,79–95,117–123`; `integrations/site_launcher.py:20–24,33–46,49–73,92–108,126–132`; `scripts/site_guard.py:101–130`; `src/agent_native_research_library/service.py:526–540,674–683`.

Step 2 runs the shared launcher on the named host. That launcher first reads **that login's** `client.toml` and may itself SSH to a different library. Matching Unix UIDs are common on NFS and do not establish library identity. Local setup never inspects this override. Conversely, on a remote client the guide checks the host before preserving the client's existing file. A file naming the same host but a different user, release root or config does not trigger the different-host warning. The guide never reruns `doctor` through the installed client. A valid second library passes its *own* storage guard; MCP listing and a matching Git revision do not distinguish libraries.

Separately, `FETCH` only changes directory and runs tar. Unlike `START` it ignores `ANRL_HOST`. In a simulated SSH transport executing the actual command on a differently named machine with a valid revision, `fetch()` succeeded. A mistaken SSH mapping can therefore replace skills even when the MCP guard would reject that machine. `docs/deployment.md:74` even puts skill installation before the client identity check.

**Fix:** establish the intended site identity independently of user routing, inspect the effective settings on both paths, and run the exact client launcher before registration or skill changes. Compare the `library` entry in `checks[]` (UID, config and library ID) against the intended site/login; stop on disagreement. Check host identity in the pinned fetch directory before emitting the archive. Separate “use portable paths for a shared home” from “SSH to yourself”; line 32 otherwise requires self-login unnecessarily. Test two libraries with the same UID/revision and different roots, plus misdirected SSH.

### 6. Medium — The remote bootstrap reports success with unusable or conflicting executables

**Location:** `docs/anrl-setup.md:42–69,77–80`; `src/agent_native_research_library/deployment.py:169–201` for comparison.

The downloaded launcher is recognized by a marker **anywhere** in stdout, unlike the checkout installer's prefix check. Running the rendered step with a stub SSH command that prepended `Welcome` produced exit 0 and two executables starting with `Welcome`, not the required shebang. In a second run a pre-existing unrelated `research-library-mcp` was correctly left untouched, but `anrl` and settings were installed and the block still exited 0. The final `cat` masks earlier failures; step 4 can now register an unrelated command. The separate fern01 runbook warns about noisy stdout, but the published standalone guide does not enforce it.

**Fix:** preflight both destinations and the settings path, require clean SSH stdout and the exact launcher prefix, validate the staged Python source, and abort before modifying either executable on conflict or failure. Use checked atomic replacements and gate registration on a successful client check. Test a banner and a conflict at the second path.

### 7. Medium — The remote policy step only previews; local application can write through a link

**Location:** `docs/anrl-setup.md:100–113`; `integrations/install-policy.sh:26–40`; `tests/unit/test_mcp_profiles.py:70–105`.

The remote block ends with `--dry-run`. Unlike the local instruction, it never says to apply the clean append. Running the literal block in a fresh temporary home returned 0, printed `DRY: append`, and left Pi's `AGENTS.md` absent. This is an inherited gap. The guide also says to stop on unexpected symlinks/shared files, but the installer checks neither before recommending or performing an append. In an isolated local test with `AGENTS.md` linked to an unrelated file, preview proposed the append and application changed that file.

**Fix:** check destination type and link count before preview and again before writing; reject unexpected links or shared files. Explicitly apply after a clean remote preview, verify the block once, then remove the temporary directory. Test the rendered instructions in a fresh home and with linked destinations.

### 8. Medium — Deployment emits a host value its own launcher rejects

**Location:** `src/agent_native_research_library/deployment_config.py:23,106–112,246–251`; `src/agent_native_research_library/deployment.py:204–209,294–295,336–337`; `integrations/site_launcher.py:23–25,64–69`; `tests/unit/test_deployment.py:81–101,169–207`.

`plan()` accepts a dotted IPv4 address as `remote.hostname`. I passed `192.0.2.1` through `plan()` and `client_settings()` and fed the resulting file to `settings()`: it rejected line 1. No connection was attempted. An actual first install writes that unusable file; correcting the deployment YAML and rerunning will keep it by design. The test suite checks IP rejection only at launch.

**Fix:** reject address-shaped remote hosts during planning, with the SSH-config remedy, before writing or deriving a publish short name. Exercise the producer and Python 3.8 consumer against the same accepted/rejected cases, including FQDNs. Preserve user-owned existing files and diagnose invalid ones explicitly.

### 9. Medium — The outer SSH command assumes a POSIX login shell

**Location:** `integrations/site_launcher.py:76–108`; `tests/unit/test_site_launcher.py:60–113`; `docs/anrl-setup.md:29–42`.

OpenSSH passes the command to the account's login shell **before** the explicit `/bin/sh` starts. The inherited `HOME="${HOME:?}"` fails there under fish. With the same generated command and an argument containing an apostrophe, command-substitution text, newline and glob, sh, bash and zsh preserved the argument exactly; fish exited 127 (`${ is not a valid variable in fish`). The route tests always reparse the remote command with `/bin/sh`. Simple SSH login and `cat` can work while MCP, CLI and the new fetch all fail. I found no argument expansion in the POSIX path.

**Fix:** either explicitly require and probe a compatible login shell in both guides before installation, or use a login-shell-neutral bootstrap and transport arbitrary arguments without relying on the outer shell's quoting dialect. Test the supported shell matrix with the real command string.

## Architecture, simplification and validation

- The standalone standard-library launcher is an appropriate boundary. User settings replace the machine file, old embedded `SITE` and launcher environment fallbacks are gone, and the guard and server use one resolved release. `Config.runtime` (`src/agent_native_research_library/config.py:186–191,296–309`) rejects a `client` section in `user.yaml` as required; I confirmed rejection directly. `create_server` (`src/agent_native_research_library/mcp_server.py:844–867`) advertises the executing short host for all profiles. Operator `ANRL_*` values used for publication and internal guard inputs are not launcher fallbacks.
- Reduce the three competing installer contracts (checkout, publisher, rendered shell). Share validation fixtures and one release inventory rather than duplicating host grammar, ownership and executable recognition. The separate checkout-only linker in `integrations/install.sh:20–47` is not called by guarded setup. The local shell-wrapper exception in `deployment.py:189–199` and WSL shim are separate from the removed site settings; do not reintroduce the old site path. One adjacent stale consumer remains: the documented offline inventory (`scripts/retirement.py:121–139`, `docs/acquisition.md:7`) still calls every non-link `unmanaged`. I verified this with a marked skill. Teach it to distinguish verified copies, missing entries and foreign directories using the same ownership rules.
- **Checks:** 44 targeted tests passed (launcher and MCP profile suites, guard fences, guarded client and invalid deployment cases). Ruff passed on the scoped Python files; `bash -n` passed on the installation and release shells; `git diff --check` passed. CodeGraph caller results were cross-checked against HEAD because its index was stale. Additional probes above used disposable homes, synthetic releases, simulated SSH, and isolated failure injection. The launcher parsed with the Python 3.8 grammar; no 3.8 interpreter was available for runtime validation. Add a real 3.8 smoke run, rendered local/remote guide tests and a fault-injected publisher harness. No full suite, production operations, privileged commands, real client installation or publication were performed.
