# RAGFlow storage migration — final review of `44a1d00`

**Cutover: HOLD. Deletion: HOLD.** With a complete, internally consistent site file and all five data markers present, one inherited variable still selects a different, empty storage volume. The wrapper also accepts the live pre-copy before the stopped comparison has taken place. **Do not remove the five originals, the old stack or its env file on the strength of the current gate alone.**

- **Before cutover:** fence production writers and competing deployments, pin the rendered service and mount map, and verify the stopped source and destination identities before `--delete` and before startup. Disallow new-stack initialization for this project. See 1–3, 5 and 6.
- **Before deletion:** additionally establish retained-object parity with the stopped original, verify the second start and independently restored point, and match the deletion list to the original mounts. See 4. This is an evidence requirement, not an additional retention period.
- **Before using the weekly restore procedure:** separate index recovery from recovery of the acquisition ledger. See 7. The recorder issue in 8 does not by itself block migration if no reference is re-recorded.

Mode: **open-code-review-delegate**, second and final round. Commit `44a1d00b59898f3c97dbcf4c106e7be153321227` against `f806daa81a636163a3ae52739c4713a5b483d23d`. *Procedure* means `docs/design/doing/ragflow-storage-migration.md` at the reviewed commit. Findings below are new or residual risks, not nine repetitions of the first report.

## Disposition of every first-round finding

| Prior finding | Result at `44a1d00` |
|---|---|
| H1 — second project | **Partial.** Changing only the inherited project now exits 2. Switching site files can still alias all five devices and both writable MinerU paths. See 5. |
| H2 — empty/missing data key | **Fixed for a selected regular site file.** Both `LIB_DATA_DIR=` and a missing key now exit 2. Missing site file / plain-mode fallback is a different case; see 3. |
| H3 — empty/wrong generation | **Partial.** Missing markers normally stop `up`; neither the generation nor the device actually opened is established. See 1–2. |
| H4 — silent rsync differences | **Resolved in the procedure**, lines 77, 87, 101. Checksum correction followed by itemized dry run, success **and zero records**. Carry `-aHAX --numeric-ids` and the identical exclusions through both stopped passes. Not an attestation that they ran. |
| H5 — independent recovery point | **Substantially addressed.** Lines 101–104 now require UUIDs, physical sources, comparison and an isolated three-store restore before deletion. Remaining proof gap: 4. |
| M1 — premature baseline | **Timing fixed, retained inventory incomplete.** Lines 84–85 move the baseline after draining; see 4. |
| M2 — rollback fence | **Partial.** Disable and delayed enable are improvements; other writers and explicit restarts remain possible. See 6. |
| M3 — profile collision | **Partial.** Plain `up` now stops if the project’s MySQL directory volume is successfully inspected. The site project itself is not reserved. See 3. |
| M4 — alternate golden site | **File selection fixed, conflict handling still differs.** See 8. Line 94 requires `golden=ok` on the first start only; see 4. |

## High

### 1. A valid site can still select a fresh database — new reproduction

**High · bug · `scripts/stack.sh:81–84,111–126`; `scripts/site.sh:5–16`; `compose/docker-compose.data-dir.yml:5–20`**

With the same five site settings, `scripts/stack.sh config --format json` produced these results on Compose v5.8.0:

| Inherited setting | Rendered search service | Storage |
|---|---|---|
| None | `es01` | `research-library-ragflow_es_dir` → intended XFS directory |
| `DOC_ENGINE=opensearch` | `opensearch39` **instead of** `es01` | `research-library-ragflow_osdata39`, no bind device |
| `DOC_ENGINE=infinity` | `infinity` **instead of** `es01` | `research-library-ragflow_infinity_data`, no bind device |

Neither alternative volume existed on this daemon. In the OpenSearch case the application’s rendered engine changed too, and the new service had a published port without the loopback restriction. `COMPOSE_PROFILES` alone can also replace the selected services. The guard checks the **unused** ES directory in every case. This is a configuration reproduction, not a claim that either alternate service was started or became healthy.

For the migrated project, reject conflicting profile/backend selectors and verify the **effective** Compose service set, application backend, five service destinations, volume names and devices before any start. Fail on an extra plain storage volume. Use a controlled environment for both starts, shutdown and subsequent maintenance. Checking mounts only after starting is too late to prevent initialization.

### 2. Marker existence is not proof of the stopped copy; bootstrap bypasses even that check

**High · bug · `scripts/stack.sh:111–126`; procedure `:75–88,101,129–130`**

All five markers were already visible on the staged disk while all five production containers were still running on the old volumes. The isolated `guard_data` function returned 0 for that live pre-copy. It returned 2 on a path with no markers, then **0 on the same path with `LIB_DATA_NEW=1`**. Nothing rejects this inherited flag for the production site. Existing empty service directories can therefore reach initialization. A MinIO format file alone also says nothing about the presence of the buckets.

No check ties the tested paths to the expected disk, the verified generation or an existing named volume’s actual driver options. The first UUID check is after acceptance. Docker’s observed `unless-stopped` restarts do not run the shell guard at all. An absent bind source normally fails as documented; an existing empty or stale replacement is different.

Before the destructive sync, record the old service → volume → source map, confirm the sources are stopped and the destinations distinct and on the expected UUID. Before each start, require evidence of the completed stopped comparison for those exact paths, check any existing volume’s actual options, and forbid bootstrap on the site. Preserve a durable site/generation identity for later starts and enforce the mount prerequisite on automatic restart, or keep automatic restart disabled until checked. Repeat mount verification on running containers.

### 3. Plain mode treats a missing sentinel or failed Docker query as authorization

**High · bug · `scripts/site.sh:7–8`; `scripts/stack.sh:112–117`; `src/agent_native_research_library/deployment_stack.py:93–100,116–154,183–185`; procedure `:109`**

A missing site file silently means no site. Local semantic deployment deliberately selects `/dev/null`, strips `LIB_*`, and defaults to this project (`config/default.yaml:39`). The only plain-mode veto is successful inspection of `${project}_mysql_dir`. In isolation, a successful inspection stopped the guard; a simulated inspection error (125) returned success from the guard. No check considers the four other volumes.

For example, after `down`, removing just the MySQL bind-volume descriptor leaves its data on disk but removes the veto. A local refresh with usable settings, key and golden file can then request all five old volumes, or fresh plain ones after cleanup. A transient inspection error has the same consequence if Compose subsequently succeeds. This is **not** the normal remote publish path. Nor does losing the site file alone suffice when the fallback checkout/env are absent.

Reserve the site project independently of disposable Docker metadata, including before profile initialization or refresh. Require explicit plain-install/rollback intent, fail closed on inspection errors, and verify **all five** old volumes and the original checkout/env before removing the directory-layout guards for rollback. Never let rollback create a missing original.

### 4. The deletion test can compare two copies of the same omission

**High · documentation · `docs/design/doing/ragflow-storage-migration.md:74,84–87,92–104`**

The image census at the freeze is not a retained-object manifest. The original object list is taken while writes are allowed. The stopped dry run deliberately ignores the same exclusions as the copy. Acceptance downloads one PDF; the scratch restore compares counts. If an exclusion also hides a retained key, both physical comparisons can pass, the primary and restore can agree, and a different sampled PDF can download. Counts alone cannot identify a substitution or an unreadable object. Correctly scoped checksum comparison is strong evidence for **included** bytes; it cannot validate what the filter omitted.

At the freeze, capture the original bucket/key, size and payload integrity for every retained object, plus the exact approved exclusions. Check the retained manifest through the new and independently restored object stores, including the nonstandard PDF. Require a clean itemized comparison of the physical backup, actual expected mounts and explicit `embedding_runtime: golden=ok` on the **second** start as well. `doctor` can warn or omit that check and still exit successfully (`src/agent_native_research_library/service.py:615–630`, `cli.py:173–179`). Delete only the five names recorded from the original containers, after checking no users or aliases remain.

### 5. Changing the selected site can still put a rehearsal on production storage

**High · bug · `scripts/site.sh:3–16`; `scripts/stack.sh:12–16,81–84`; procedure `:78–80,103,123`**

I selected a second complete in-memory site file differing only in `LIB_COMPOSE_PROJECT`. Configuration succeeded with five `review-alt_*` names but the **same five production devices** and writable MinerU home/work paths. The normal single-variable override now fails as intended. Independently, a valid site still accepts inherited `LIB_MINERU_HOME` and `LIB_MODELS_DIR` pointing elsewhere. These can keep the old tree in use even though cleanup removes it.

For rehearsals, validate a disjoint physical copy and independent writable binds, not merely a different project, no ports or no network. Compare canonical paths and filesystem identities against the production roots and existing volumes before starting scratch services. Verify no live bind depends on the old stack before deleting that tree.

### 6. Disabling the worker does not establish the last production write

**High · documentation · `docs/design/doing/ragflow-storage-migration.md:84–88,101–109`; `scripts/release_site.sh:140`; `src/agent_native_research_library/cli.py:799–820`**

`disable` prevents normal enablement-based startup, not an explicit restart by publish or a standalone CLI worker. A queued submission can therefore be indexed during acceptance. A rollback would switch RAGFlow back but leave the registry reporting `indexed`; the normal handler trusts that row (`ingest.py:139–140,255–267`). A write after the independent copy also makes that point older than the deletion decision.

Keep a maintenance fence against explicit starts, releases, other workers and direct production writes through the decision. Permit only the disposable probe. Verify no intervening production writes before rollback or deletion; if any occurred, stop and reconcile. Simple rollback ends at the **earlier** of the first such write and removal of any required original, not necessarily at the planned worker start.

### 7. Restoring the whole weekly point can overwrite newer authoritative state

**High · documentation · `docs/design/doing/ragflow-storage-migration.md:115–125` — restore-specific**

The point includes the acquisition ledger, configuration and credentials. “`rsync` a point back” after stopping only worker and stack does not exclude those files. The separate host continues running and transacting with the ledger (`ops/site/anrl-host.service:5,13–16`; `src/agent_native_research_library/acquisition/supervisor.py:222–280,314–318`). Replacing it can discard newer receipts, decisions and pending work. A RAGFlow failure does not justify rolling these back.

Restore only the required stopped RAGFlow stores into clean, verified destinations; preserve the failed generation and current authoritative state. Recover a lost ledger separately with all its writers stopped and reconcile it with the registry and staging. For missing indexed papers, use the existing remote reconciliation in `maintenance.py:727–732,760–799,842–858`, not just “submit them again”: `survey_intake.py:742–749` uses a stable index job key and `registry.py:1190–1198` returns an existing job even if it already succeeded.

## Medium

### 8. The recorder selects the same file but not the same settings

**Medium · bug · `scripts/embedding_golden.py:28–39,72–74`; `scripts/site.sh:13–16`; `src/agent_native_research_library/config.py:256–270`**

With a scratch `ANRL_STACK_ENV` and inherited production `RAGFLOW_STACK_DIR`, the shell rejected the conflict (2); the recorder’s isolated path-selection code selected production. `load_env_file` does not replace existing variables. A deliberate scratch recording with `--force` can still overwrite the production reference. Reject contradictions consistently or require an explicit isolated output for an alternate service. No recording was made.

## Evidence and coverage

The intended site rendered eight services and five correct directory volumes. Read-only Docker metadata confirmed the original five named mounts and restart policies. Checks used filtered `stack.sh config` output with in-memory site files, filesystem metadata, isolated function/path-selection checks, Bash syntax, Python AST parsing and Git diff checks. No stack lifecycle command, Docker mutation, sync, restore, live fault injection, credential output or change to the reviewed tree. No actual cutover, data parity or restore is certified.

OCR delegation: `total_files: 3`, `reviewed_files: 3`, `skipped_files: 0`, `coverage_rate: 100%` of reviewable files. Five changed paths; OCR excluded the procedure (`unsupported_ext`, reviewed separately at request) and `tests/unit/test_stack_site.py` (`default_path`, not counted or executed).

| Path | Status | Result |
|---|---|---|
| `scripts/embedding_golden.py` | modified | reviewed |
| `scripts/site.sh` | modified | reviewed |
| `scripts/stack.sh` | modified | reviewed |
