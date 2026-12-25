# Client settings and installation — final review, 9d2b136

> Note (2026-12-25): before publication the reviewed commits were rewritten to replace one address in a test. `1481219` is now `2710925`, `9d2b136` is `f3dd70f` and its successor `3369be5` is `0cf7550`. No other content changed.

**Verdict: request changes.** Rollback can still erase unrelated data. Two interleaved installs can both succeed with a mixed set. A failed launcher update can break the still-current release, and the client can silently select another library.

Reviewed `0f86ef1..9d2b13696560ca7e95ca24b968e2f0bf45f5fea1` on `feature/client-settings`, including the installation subsystem and the nine findings at `1481219`. Locations are relative to `/home/yu/workspace/Agent-native_Research_Library`.

## Findings

### 1. High — Rollback deletes a foreign directory substituted for an already promoted skill

**Location:** `integrations/site_launcher.py:195–198,207–223`; `tests/unit/test_site_launcher.py:261–300`.

Forward moves check the displaced object. Reverse moves trust the pathname. In a temporary home I let the installer promote `deep-research`, moved that new copy aside, put an unmarked `deep-research/my-notes` in its place, then injected an `OSError` moving the next skill. Rollback moved the unrelated directory into `stage/new`, restored the original managed copy and recursively deleted the stage. The notes were gone, with no recovery directory. The race tests interfere with the current rename, not a previously completed one.

**Fix:** record the identity of each promoted object. On undo, quarantine and verify what was actually moved before treating it as disposable. On mismatch, preserve both the replacement and backups, report their paths and never recursively delete the unverified object. Add the above later-failure test. A lock between installers alone cannot protect against a manual replacement.

### 2. High — Failed launcher writes destroy the working executable and can block retry

**Location:** `scripts/release_site.sh:90–107`; `docs/anrl-setup.md:48–64`; compare `src/agent_native_research_library/deployment_stack.py:18–26`.

Moving the switch after the installs fixes the original pointer ordering, not the writes to live names. Both paths use `install` directly on each destination. I ran the rendered shared-home block with two existing launchers and imposed a zero file-size limit only on the second unprivileged `install`. It exited 1 after updating `anrl` and leaving a **zero-byte** `research-library-mcp`. With the limit removed, the next run stopped at `conflict`. The publisher's marker check also rejects an empty file. A separate unprivileged `install -D` probe left 0 and 500 bytes respectively at the old destination on write failure. Keeping `current` unchanged does not keep that release reachable. A partial first write of the default can similarly survive the existence-only check.

The rendered block now rejects a leading banner and a conflicting second name before writing. But a correct prefix followed by invalid trailing output still printed `installed` and replaced both files; compiling the downloaded text failed. Step 3 is too late to protect the prior pair.

**Fix:** stage and validate the default and both executables on their destination filesystems, including compiling the complete source with the client interpreter. Finish permissions before atomic renames; preserve the prior pair for recovery if the second rename fails. Test write failure, retry and malformed suffixes. This is a pre-switch failure, not a request to roll back a migrated registry.

### 3. High — A settings lookup error silently changes the selected library

**Location:** `integrations/site_launcher.py:52–61,79–101,267–273`; `tests/unit/test_site_launcher.py:123–163`.

`os.path.lexists()` returns false on lookup errors, not only absence. With a valid user file naming `requested`, a machine file naming `other-site` and the user file's parent temporarily unsearchable (mode 000), `settings()` returned `other-site`. This is different from an unreadable leaf whose metadata can still be read. All three routes consume this result; the other site's guard checks its own identity and cannot detect the misrouting. A permissions or shared-home lookup failure can therefore redirect searches, submissions and skill updates instead of stopping.

**Fix:** use `lstat` and advance only on `FileNotFoundError`; fail closed on other lookup or open errors, including a dangling link. Test an inaccessible parent and injected I/O errors with a valid machine default and assert no launch or fetch.

### 4. High — Local setup can certify a different machine default as the requested site

**Location:** `scripts/release_site.sh:28,96–102`; `docs/anrl-setup.md:29–39,70–81,138–140`; `scripts/site_guard.py:101–130`; `src/agent_native_research_library/service.py:526–540`.

Even with successful file access, the publisher intentionally keeps an existing `/etc/anrl/client.toml`. The local, non-shared-home instructions assume it contains the rendered values and compare only the user's file. With no user file and a machine default naming B, I verified that the launcher running on A constructs an SSH command to B. Both sites can use `/etc/anrl/config.yaml`, the same Unix UID and the same release. B passes its own guard, and every required comparison in step 3 passes: `library_id` is **recorded**, not compared to A. The new fetch check likewise expects B. The agent can register B and copy its skills while following A's guide.

**Fix:** inspect the effective machine file on the local path when no user file exists. Publish the expected library ID from the verified storage profile, or obtain it independently on A, and compare it with `doctor` and any live `get_research_policy` result. Stop on disagreement without overwriting the machine choice. Test two valid sites sharing a UID, config path and revision.

### 5. Medium — Two successful installs can leave mutually inconsistent skill revisions

**Location:** `integrations/site_launcher.py:174–191,207–224,244–257`; `docs/deployment.md:94`.

I paused install A after its first promotion, ran B to completion in the same destination, then resumed A before moving the second skill. Both `install()` calls returned `True`. The final `deep-research` was B's and `novelty-check` was A's, with corresponding different markers. No rename failed: B's second directory was a valid managed copy, so A accepted it. This can happen when two clients sharing a home fetch on opposite sides of a release switch. The later writer does not necessarily fail and restore.

**Fix:** serialize preflight through commit/rollback per physical destination using coordination supported by the shared filesystem, or detect generation changes and abort without undoing another writer's work. Add a deterministic interleaving test that checks every final marker and body, not just return codes.

### 6. Medium — Reusing a build reuses the wrong site instructions

**Location:** `scripts/release_site.sh:26–41,68–70,81–88,96–112`; `docs/anrl-setup.md:20–23,36–39,55–56,72–81`.

`SETUP.md` depends on the host, root, config, group and binary directory, but the reuse check only compares the commit and `.partial`. For example, prepare a build with `--no-switch` and the default bin, then select `ANRL_BIN=/srv/anrl/bin` for the switch at the same commit and root. The reuse branch skips rendering; the script installs into `/srv/anrl/bin` while both the local instructions and the remote download still use `/usr/local/bin`. On a fresh site the download fails; on an existing one it may fetch an obsolete launcher. Correcting a config path after the example-config stop has the same stale-guide problem.

**Fix:** compare a freshly rendered pinned template against the cached guide before reuse. Either reject mismatched site inputs with an explicit recovery path or publish the correct guide atomically with the site configuration. Test two invocations of one commit with changed bin and config.

### 7. Medium — Fish still changes or rejects quoted search arguments

**Location:** `integrations/site_launcher.py:79–100`; `tests/unit/test_site_launcher.py:62–116`.

Moving `HOME` expansion inside `/bin/sh` fixed the original startup failure. But the login shell still parses `shlex.join()` output first. With the real `START` command and a fake guard/interpreter, a query containing two consecutive backslashes arrived with one under fish; a query ending in one backslash exited 127 with unbalanced quotes. The identical commands preserved both inputs under sh, bash and zsh. The apostrophe case in the suite also passed. A successful invocation can silently search for different text.

**Fix:** encode arbitrary arguments for transport through the outer shell and decode them before executing the program, preserving stdin, or explicitly require and check a compatible login shell. Include consecutive and trailing backslashes in the shell matrix.

### 8. Medium — Offline inventory prints arbitrary marker targets

**Location:** `scripts/retirement.py:121–138,186–198`; compare `integrations/site_launcher.py:165–171`; `docs/acquisition.md:7`.

The new inventory follows `.anrl-revision` symlinks and includes the entire unvalidated file in its JSON. In a disposable home a marker linked to a synthetic environment file yielded `copy of DUMMY_KEY=synthetic`, while `copied()` correctly returned false. An operator sharing the inventory can inadvertently disclose unrelated file contents. A binary marker can also abort the inventory.

**Fix:** use the same bounded, non-link revision check in both paths. Emit only a validated revision or an `unknown`/`unmanaged` status, never diagnostic file contents. Test symlinks, invalid bytes and oversized markers.

## Round-one disposition and validation

- **#1, #3, #7, #8:** the original malformed/link marker and retirement cases, untracked skill publication, missing remote policy application instruction and IPv4 planning mismatch are addressed. The guide now conditions link replacement on reviewing every target. Local and simulated remote policy application each produced one block. No new policy link-count finding.
- **#2, #4, #5, #6, #9:** ordinary rename failures, `.partial` ordering, the named-host fetch check, installed-client doctor, leading-banner/conflict checks and basic fish startup improved. The remaining failure paths are detailed above.
- **Architecture:** the user/machine split, isolated standard-library launcher, copied skills and host-bearing MCP instructions fit the agreed design. `Config.runtime` rejected `client` in personal YAML. I found no old embedded site or environment fallback in the guarded launcher. Keep operator/guard inputs separate from client routing. Simplify by sharing marker fixtures and installer checks and sourcing launcher and unit templates from the same pinned commit as the release, rather than rereading the checkout after the build.
- **Checks:** 54 targeted tests passed (launcher and MCP profiles, guard fences, invalid deployment inputs). Scoped Ruff, shell syntax, `git diff --check` and Python 3.8 grammar parsing passed. No 3.8 runtime was available. CodeGraph's stale results were cross-checked against HEAD. Additional probes used temporary homes, synthetic files, simulated transports and deterministic failures. No production access, privileged operations, publishing, deployment or real-home installation. No full suite. The missing tests of highest value are the rollback substitution, two-writer schedule, effective-site comparison and a disposable two-pass publisher with write failures.
