# fern01: move the RAGFlow stack to `/mnt/sda` and back it up weekly

Status: migration executed and old data deleted 2027-01-01 UTC ([record](#execution-record-2027-01-01)). The sections above it describe the plan; "Current state" is the state before the move.

## Owner decisions (2027-01-01)

- The migration may interrupt search and ingestion immediately.
- A short weekly interruption for backup is acceptable.
- `/mnt/sda` permissions stay unchanged.
- No retention period: once acceptance passes, delete the pre-migration data.
- Chunk preview images are not migrated, and newly generated ones are removed weekly.

## Current state

The primary library (registry, archive, search index) is already under `/mnt/sda/yu/research-library/library`. The 2026-12-16 move deliberately left the RAGFlow data and stack in place ([record](../../fern01-storage-migration.md)).

| Item | Location now | Size |
|---|---|---|
| RAGFlow volumes: MinIO, Elasticsearch, MySQL, Kvrocks, NATS | `/var/lib/docker/volumes` (system disk) | 74 G, 4.4 G, 1.5 G, 0.5 G, ~0 |
| Stack directory (vendor checkout, models, MinerU home, golden vectors) | `/home/yu/research-library-stack` (NFS) | 2.2 G |
| `ragflow.env` | `compose/ragflow.env` in the development checkout | small |
| Embedding and MinerU environments | `services/{embedding,mineru}/.venv` in the development checkout | 5.5 G, 5.9 G |

System disk: 393 G, 19 G free. Data disk `/mnt/sda`: 3.5 T, 3.3 T free.

## Target

```text
/mnt/sda/yu/research-library/
  library/                          unchanged
  ragflow/{es,mysql,minio,kvrocks,nats}
  stack/                            former ~/research-library-stack, plus ragflow.env
  model-env/{embedding,mineru}      rebuilt from the lock files
```

Stays where it is:

- `/opt/anrl`, `/etc/anrl`: programs and configuration, some run by root. Members of the disk's group can rename directories on `/mnt/sda`, so these stay on the system disk.
- Docker images and the Docker data root: the daemon is shared with other users.
- User units and `~/.config/research-library`: small, on NFS.
- Backups: on `/mnt/sdb` and NFS.
- Development environments in the checkout: production stops mounting them.

## Chunk preview images

RAGFlow renders a PNG of the page region of each text, table and figure chunk and stores it in MinIO next to the PDFs. Census of the MinIO volume:

| Object | Count | Size | Action |
|---|---|---|---|
| name is 16 hex digits, content is an image | 171,793 | 61 GiB | drop |
| `v-<hex>.pdf` | 2,676 | 10.6 GiB | keep |
| any other name | 1 (a PDF) | 0.3 MiB | keep |

- Readers: RAGFlow's image endpoints, used by its web UI for chunk and citation previews. No code in this repository reads them; retrieval returns only the image id.
- Cost of dropping: previews are missing in the RAGFlow web UI. Re-parsing is the only supported way to get them back.
- New parses keep producing them. A search of the vendor source found no setting to disable this, and we do not patch the vendor. The weekly job removes them.
- Removal rule: the name is exactly 16 hex digits **and** the content starts with a PNG or JPEG signature. Everything else is kept.

Data to move: about 17 G instead of 80 G.

## Repository changes

1. `compose/docker-compose.data-dir.yml`: the five volumes under new names, each a `local` driver bind of `${LIB_DATA_DIR}/<service>`. New names keep Compose from touching the old volumes. A missing directory makes the mount, and so the container start, fail.
2. `scripts/stack.sh` and `scripts/download_models.sh`: read `/etc/anrl/stack.env` (root-owned) when present. It names one Compose project and all its paths (`LIB_COMPOSE_PROJECT`, `RAGFLOW_STACK_DIR`, `LIB_MODEL_ENV`, `LIB_DATA_DIR`, `LIB_COMPOSE_ENV`); the environment may not contradict it. `stack.sh up` refuses a data directory without each service's data or without a place for every volume in use, and refuses plain volumes for a project that keeps its data in directories.
3. Weekly backup script, system service and timer, installed by `deploy --publish`, with tests.
4. Update `docs/fern01-reliability.md` and record the execution here.

A reviewer of the other model family (pi, per `AGENTS.md`) reviews changes 1–2 before cutover and change 3 before it is published.

## Migration

### Preparation (service running)

1. Record the baseline: document and chunk counts (Elasticsearch, MySQL), MinIO object list with sizes, `doctor` output, results and latency of a fixed set of queries, queue state.
2. Create the target directories. Build both environments in `model-env` with `uv sync --frozen`.
3. Copy the stack directory without `embedding-src.bak-*`, and `compose/ragflow.env`.
4. Pre-copy the five volumes with `rsync -aHAX --numeric-ids`; for MinIO, exclude the images by the removal rule.
5. Rehearse, without touching production:
   - a volume bound to a missing directory must stop its container from starting;
   - a temporary MinIO of the same version, on a scratch copy of one bucket without images, must list and serve its PDFs.

### Cutover (search and ingestion stopped)

1. Stop **and disable** `anrl-worker.service`. Wait until no job is leased and no parse is running. Submissions from other clients only queue.
2. Take the authoritative baseline now: counts, queue, query results, the newest registry job and index update, and the five mounts of the running containers (volume names and sources). Re-run the image census; every 16-hex object must be an image. Write the manifest of retained objects (bucket, key, size) from the object classification, not from the copy filter.
3. `scripts/stack.sh down`. **Never pass `-v`: it deletes volumes.**
4. Final `rsync --checksum --delete`. Then `rsync --checksum --dry-run --itemize-changes --delete` with the same options and exclusions: it must exit 0 **and print nothing**, for all five. A silent dry run without itemizing is not a comparison.
5. Install `/etc/anrl/stack.env`; `scripts/stack.sh up`. Check each container's volume name, its device and the filesystem it is on. Keep the worker stopped.

### Acceptance (all must pass)

- Containers are healthy and their mounts are under `/mnt/sda`.
- Document and chunk counts equal the baseline; the retained objects equal the manifest.
- `doctor` passes with `embedding_runtime` reporting `golden=ok`.
- The fixed queries return the same top results; median latency at most 1.5 times the baseline (proposed threshold).
- One PDF downloads through the RAGFlow API.
- One throwaway PDF parses in a temporary dataset, which is then deleted.

### First copy, deletion gate and cleanup

1. Check both disks by UUID. `stack.sh down`; copy the five directories under `ragflow/` (not Docker's mountpoints), the stack directory, `/etc/anrl`, `secrets.env` and an SQLite online backup of the acquisition ledger to a dated directory under `/mnt/sdb/shared/yu/research-library/ragflow/` (mode 0700). Compare with the itemized checksum dry run before restarting.
2. `stack.sh up`; run `doctor`, require `embedding_runtime` `golden=ok` again, and check the mounts again. This also tests a restart from the new paths.
3. Prove the copy restores: from a scratch copy of that point, start MySQL, Elasticsearch and MinIO alone with `docker run`, without network. Compare document and chunk counts, compare the MinIO listing with the manifest and read the start of every retained object. Remove them.
4. **Irreversible, only after 1–3 pass:** confirm the registry shows no job or index update since the baseline, that no container uses the five old volumes (the names recorded in the baseline) or mounts anything below the old stack directory, `docker volume rm` them by name (never `prune`), and delete `/home/yu/research-library-stack` and `compose/ragflow.env`.
5. Enable and start the worker. Check `df`: the system disk should have about 99 G free.

### Rollback

Simple rollback ends with the first production write after cutover, that is when the worker starts, and needs the old volumes. `stack.sh down`; remove `/etc/anrl/stack.env`; `docker volume rm` the five `*_dir` volumes (their directories keep their files); `stack.sh up`.

## Weekly backup

`scripts/ragflow_backup.py`, run by a root system timer (`ops/system/`), Saturday 19:00 UTC (Sunday 04:00 JST), persistent. Root is needed to read files owned by the container users.

1. Before anything stops: both disks by UUID (`/etc/anrl/storage.json`), the data markers, that the acquisition ledger is this library's, free space, every expected service of the project in state `running`, each store's volume on its directory and in use, and a settled worker state. Any doubt ends the run with nothing changed.
2. Durably note what is about to stop, stop the worker, wait for running parses, stop the stack.
3. Remove preview images: a 16-hex object whose own content is a PNG or JPEG, in either on-disk layout of the server (inline in `xl.meta`, or `part.1` after its checksum). Anything else is kept.
4. Copy with `rsync --checksum --link-dest` to `.pending`: RAGFlow data, stack directory (passwords, golden vectors), `/etc/anrl`, `secrets.env`, an SQLite online backup of the acquisition ledger. Compare with the sources (itemized checksum dry run).
5. Start the stack and worker, also after any failure. The note stays until all are seen running; `anrl-ragflow-recover.service` runs at boot and after a failed run, and retries every 3 minutes; after 10 starts within an hour it gives up until the next run or boot.
6. Publish the point by rename only when `doctor` (this release's own program and configuration) passes with `golden=ok`, then keep the newest 4. A run that fails leaves every older point.

Not copied to NFS: the index can be rebuilt from the archive, which the existing tiers do protect. The existing registry and archive tiers are unchanged.

Restore: stop worker and stack, keep the failed directories, and `rsync` only the five store directories of one point into empty ones; start and run `doctor`. Do not put the point's acquisition ledger, configuration or credentials over current ones: the host service keeps writing the ledger. A lost ledger is recovered separately, with all its writers stopped, and reconciled with the registry and staging. Papers indexed after the point are `indexed` in the registry but absent from the index; `research-library reindex` checks the registry against RAGFlow and queues them again; submitting them again does not (a finished index job is not repeated).

## Execution record (2027-01-01)

- Preparation: both environments rebuilt under `model-env/`, identical package by package and file by file to the running ones. Rehearsals passed (a volume with a missing directory does not start; MinIO lists and serves the PDFs of a copy without images; removing a bind volume keeps its files).
- Cutover: stack down 09:56 UTC, up about a minute later. Itemized checksum dry runs empty; 2,677 retained objects equal to the manifest; 171,793 images left behind.
- Acceptance: Elasticsearch and MySQL counts equal; five fixed queries return the same hits at 0.99-1.11 of the old latency; `doctor` unchanged (15 ok, 2 warnings that predate the move), `golden=ok`, min cosine 1.0; a PDF downloaded byte-identical; a throwaway parse completed and was removed.
- First copy `ragflow/20270101T095929Z` on `/mnt/sdb` (17 G), restored into isolated containers: 50 MySQL tables and the Elasticsearch counts equal, all 2,677 objects readable.
- Deleted: the five old volumes, `/home/yu/research-library-stack`, `compose/ragflow.env`. The development environments under `services/` were kept. System disk: 19 G free before, 101 G after.
- Weekly backup: released as c3c94fe and run once by hand at 10:28 UTC (52 s including stop and restart). Point `ragflow/20270101T102934Z` is 19 G, 1.3 G more than the first copy it links to (marked verified so that it rotates). Restored with isolated containers, not a second Compose project: MySQL and Elasticsearch counts and all 2,677 objects as in the first proof, apart from one operation-log row from a test parse. First scheduled run: 2027-01-02 19:00 UTC.
- Review: pi gpt-6.3-astra, two passes per change. The fixes that followed each second pass (a402035, c3c94fe) were not reviewed again.

## Restart

- Boot: fstab mounts both disks by UUID (`nofail`), Docker restarts the containers (`unless-stopped`), and lingering starts the user worker, host and timers.
- If `/mnt/sda` fails to mount, the data volumes fail to start and no empty database appears. Docker may still create empty placeholder directories for the other bind mounts. Fix the mount, then `stack.sh up`.
- Manual stop: worker, then stack. Manual start: stack, then worker, then `doctor`. Run `stack.sh` from a clean checkout of the released commit.
- A host reboot is not part of this migration. One is pending (kernel 6.8.0-163; DKMS reports the NVIDIA module installed for it). It affects all users, so arrange it separately and use it to verify automatic recovery, which has not been tested.

## Risks

- Group members can rename directories on `/mnt/sda` (accepted).
- Library and index now share one disk. `/mnt/sdb` holds the copies, but both disks are in one host.
- After cleanup there is no way back to the old layout or the old preview images.
- The index can be up to one week behind the registry after a restore.
