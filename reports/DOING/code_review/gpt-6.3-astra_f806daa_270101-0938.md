# RAGFlow storage migration — f806daa

**Recommendation: hold cutover and irreversible cleanup.** The intended configuration resolves correctly. But changing only the project gives a second stack the same five production directories, and one empty environment variable switches all five services back to the old volume names. Both cases reproduced with the actual wrapper’s read-only `config` command. The proposed copy checks also permit silent differences before the originals are deleted.

Review mode: **open-code-review-delegate**, commit `f806daa81a636163a3ae52739c4713a5b483d23d` vs parent `78e330a44bb2cbd10a506786644759b0317ecf46`, plus **Migration** and **Risks** in `docs/design/doing/ragflow-storage-migration.md` (referred to as *the procedure* below). Severity: **5 high, 4 medium**. No changes to the reviewed tree.

## High

### H1 — A second project still opens production data

**High · bug · `scripts/site.sh:4–9`, `scripts/stack.sh:80–83`, `compose/docker-compose.data-dir.yml:5–20`**

`LIB_COMPOSE_PROJECT` changes the volume **names**, not the local driver’s **devices**. With only the project changed to `anrl-review-alt`, the rendered names were distinct but all five devices were still `/mnt/sda/yu/research-library/ragflow/{es,mysql,minio,kvrocks,nats}`. Even overriding `LIB_DATA_DIR` separately left writable binds into the site stack, including MinerU’s home and work directories.

A rehearsal operator can select another project and scratch checkout, yet inherit the live data root. None of the five storage services publishes a host port. A later port collision or a database’s own lock is not a fence: another service can already have opened the same files. With production down, the rehearsal can modify production unopposed.

**Required:** Scope the site paths to the production project. Refuse a different project unless its writable roots are explicitly isolated; compare resolved paths and filesystem identities, not just names. Check the rendered map and any existing volumes’ actual driver options before starting either stack. Use a fresh project **and** an independent copy for a restore test.

### H2 — An empty or missing data setting silently selects the old layout

**High · bug · `scripts/site.sh:5–9`, `scripts/stack.sh:78–83`; procedure `:87,102–104`**

An exported `LIB_DATA_DIR=` counts as set for `[[ -v ... ]]`, so the valid site value is ignored. The subsequent nonempty check omits the override entirely, bypassing `${LIB_DATA_DIR:?}`. `stack.sh config` succeeded with **all five old names** both for an empty inherited value and for a site file missing only this key. All direct stack/model binds still pointed to the new disk.

After `down`, this can bring up the frozen pre-cutover databases while they still exist. After deletion, Compose can create fresh empty named volumes under the Docker root. This does **not** require losing the vendor checkout or credentials. A healthy container is not evidence that it opened the right generation.

**Required:** Make the migrated site layout explicit and reject missing, empty or conflicting settings before `up`. Permit plain volumes only for an explicitly selected plain installation/rollback. Check the five expected names and devices again after the **second** start, before releasing writers.

### H3 — Existing but empty or wrong directories pass the missing-directory safeguard

**High · bug · `scripts/stack.sh:83,105–111`; procedure `:75–80,85–91,132–134`**

The procedure creates all five directories before copying. The wrapper checks Python installations, not whether the data directories contain the stopped production generation. A local bind rejects an absent source, not an existing, writable, empty one. For example, if the MySQL directory is recreated empty between verification and startup, MySQL can initialize a new database. A stale copy elsewhere under `/mnt/sda` also passes the path-prefix test. Changing only the data root rendered the same five `_dir` names, so desired Compose output alone does not establish what an existing volume actually mounts.

**Required:** Before the destructive sync and each start, verify the primary mount UUID, canonical source/destination mapping and expected service-specific data or migration identity. Reject empty, redirected, mismatched or unverified targets before **any** container starts. Verify actual container volume names → driver devices → mounted filesystem, not just path prefixes. Keep that identity check effective for restarts that bypass the wrapper. The accepted directory-rename risk makes this distinction important.

### H4 — A checksum dry run can be silent and successful despite different bytes

**High · documentation · `docs/design/doing/ragflow-storage-migration.md:77,86`**

A live pre-copy can catch a database file mid-write. A normal final rsync may skip a changed file with the same size and modification time. On this host I compared two different 2,174-byte files with the same whole-second mtime. With the documented archive/ownership options and `--delete`, the ordinary itemized dry run showed nothing; the `--checksum --dry-run` check also printed **nothing and exited 0**. Adding `--itemize-changes` to the checksum check reported `>fc........` and **still exited 0**. Silence without itemization or success status alone is not a parity test. A stale page need not affect counts or the sampled queries.

**Required:** Use checksums for the stopped corrective pass. Repeat with `--checksum --dry-run --itemize-changes --delete`, the same roots, metadata options and exact exclusion set. Require both successful execution and **zero change records**, including deletions, for every service. Any error or difference blocks startup. Use the same explicit check for the first backup.

### H5 — Cleanup does not depend on a verified independent recovery copy

**High · documentation · `docs/design/doing/ragflow-storage-migration.md:100–104,132–135`**

The post-copy `doctor` checks the restarted **primary**, not the dated copy. For example, copying the new local-driver volumes from Docker’s `_data` mountpoints after `down` can copy empty underlying mountpoints once the binds are unmounted. The primary can then restart perfectly from the real directories. Similarly, a destination path on an unmounted `/mnt/sdb` is not an independent disk. Deleting the old volumes in either case leaves no verified second copy if `/mnt/sda` fails.

**Required:** Verify both disks by expected UUID. Copy the five physical source directories, stack and required configuration/credentials while stopped. Compare the complete result, including hidden files, ownership and retained object inventory, **before** restarting. Prove recovery from an isolated copy of that point, not from the primary, before authorizing deletion. Freeze the five old names from the pre-cutover mounts and confirm none is an active source. This is a deletion gate, not a request for an additional retention period.

## Medium

### M1 — The baseline is collected before the last legitimate writes

**Medium · documentation · `docs/design/doing/ragflow-storage-migration.md:72–86,91–96`**

A parse can finish during environment builds or pre-copy and leave no active lease at cutover. A correct migration then fails the earlier counts; conversely, the earlier inventory cannot prove that the last PDF made it. Replacing a missing object with another of equal size can also evade aggregate checks and a single download.

**Required:** Keep early measurements for planning, then fence writers, drain work and refresh the authoritative counts, queue, query references and bucket/key/size inventory before stopping the source. Freeze the exact approved image exclusions against that inventory and apply them consistently. Compare every retained key and verify payload integrity, not just the fixed number 2,677.

### M2 — Stopping one unit is not a durable rollback fence

**Medium · documentation · `docs/design/doing/ragflow-storage-migration.md:84,98,102–104`**

The guarantee at line 98 depends on no real writes reaching the new stack. A one-time unit stop does not prevent another CLI worker (`src/agent_native_research_library/cli.py:799–820`), an enabled worker after reboot, or a release restart (`scripts/release_site.sh:140`). The procedure also starts the worker before deletion. If a job completes and the operator then switches back, the unchanged registry can say `indexed` for a document absent from the old stack; `ingest.py:139–140,255–267` records and trusts that state.

**Required:** Fence all writers and automatic starts through the final go/no-go decision, allowing only the disposable acceptance probe. Define the **first resumed production write**, not volume deletion, as the end of simple rollback. If writes occurred, stop and reconcile before switching generations. Retain the original checkout-specific env and Python paths for rollback until the decision.

### M3 — Profile isolation does not reserve the production Compose project

**Medium · bug · `src/agent_native_research_library/deployment_stack.py:93–100,116–153,183–185`**

A local semantic deployment strips `LIB_*` and suppresses the site file, but `config/default.yaml:39` still defaults to the production project. A local profile using that project with a valid key and copied golden file can pass the existing-volume guard, which only runs when **both** are absent. A refresh or unready stack then runs plain-layout `up` against the production project, potentially substituting old or newly created volumes. This is a local deployment collision, **not** the remote `deploy --publish` path.

**Required:** Reject a profile that targets a site-owned project or an incompatible existing volume layout before any reconciliation, including refresh. Keep genuinely independent projects isolated from the host settings.

### M4 — The golden recorder ignores the shell’s alternate site selection

**Medium · bug · `scripts/embedding_golden.py:28–40,71–72`**

The shell honors `ANRL_STACK_ENV`, but the recorder always reads `/etc/anrl/stack.env`. An operator using a scratch site file and scratch `--url` without exporting `RAGFLOW_STACK_DIR` separately will target the production golden file. The default overwrite guard helps, but a deliberate scratch re-record with `--force` replaces the production reference, potentially blocking the next production start or invalidating the comparison.

**Required:** Resolve the same site selection and precedence in both entry points, or require an explicit output for an alternate service. Require a positive `embedding_runtime` / `golden=ok` result on both starts: a missing reference can be a warning rather than a failing `doctor` exit (`service.py:615–630`, `cli.py:173–179`).

## Verified behavior and coverage

- **Intended change:** On the supplied four-path site configuration, the pinned vendor checkout (`43ee1ef65c11b15f6979c7a487fed7cc47a3da98`) and Compose v5.8.0 resolved all eight expected services. The five data mounts changed from project-prefixed `esdata01`, `mysql_data`, `minio_data`, `kvrocks_data`, `nats_data` to `es_dir`, `mysql_dir`, `minio_dir`, `kvrocks_dir`, `nats_dir`, with their respective bind devices. The old names matched the pre-cutover container mounts observed read-only. The vendor include did not defeat the override. Model downloads now also use the site paths.
- **Evidence limits:** Read-only Docker metadata, offline Compose rendering via `stack.sh config` with in-memory site settings and filtered output, shell/Python syntax checks and rsync dry runs. No start, stop, initialization, destructive sync, live failure injection, restore or credential output. Rendering proves desired configuration, not successful mounting or recovery. No migration or deletion was performed.
- **OCR coverage:** `total_files: 7` (reviewable), `reviewed_files: 7`, `skipped_files: 0`, `coverage_rate: 100%`. Preview: 8 changed paths, 1 excluded by OCR’s `default_path` rule (`tests/unit/test_stack_site.py`); not counted as reviewed. The requested procedure was reviewed separately.

| Path | Status | Result |
|---|---|---|
| `compose/docker-compose.data-dir.yml` | added | reviewed |
| `scripts/docker.sh` | modified | reviewed |
| `scripts/download_models.sh` | modified | reviewed |
| `scripts/embedding_golden.py` | modified | reviewed |
| `scripts/site.sh` | added | reviewed |
| `scripts/stack.sh` | modified | reviewed |
| `src/agent_native_research_library/deployment_stack.py` | modified | reviewed |
