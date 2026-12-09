# Operations: upgrade, rollback, quotas, batch ingestion, Mac reading

Everything here is for the single-owner, single-host deployment described in the runbook
(`docs/runbook.md`). Nothing below requires elevated privileges.

## Before any upgrade
1. `research-library doctor` is green (embedding golden check, dataset fingerprint, queue empty).
2. `research-library backup ~/library-backups --include-archive --keep 3`. The backup is the only
   rollback path that is *tested* (restore drill, `reports/P3.md` gate 6). `--keep N` deletes only
   timestamped backups this tool made (it needs the manifest and the registry snapshot to count a
   directory as one). Full backups (`--include-archive`) and registry-only backups rotate
   separately, so small nightly backups never push out the only copy of the PDFs. Each full backup
   is a complete copy of the PDFs: size the disk for N copies, or back up the immutable archive with
   `rsync` and drop `--include-archive`.
3. Note `git rev-parse HEAD`, `uv.lock` and `services/embedding/uv.lock` hashes.

## Upgrading the library (this repository)
`git pull && uv sync && uv run pytest -q && research-library doctor`. The registry migrates itself
on first open: numbered SQL files in `src/agent_native_research_library/migrations/`, applied once,
**forward only** (no down-migrations). Migrations 0001–0003 are additive, so older code still runs
against a newer registry, but that is not guaranteed for future ones: **rollback means restoring
the pre-upgrade backup into an empty home** (`research-library restore BACKUP --home NEW_HOME`),
checking out the previous commit, and pointing `library.home` at it. Never run two versions
against one registry.

## Upgrading RAGFlow, MinerU or the embedding stack
These change what a vector or a chunk *is*, so an upgrade is a rebuild, not an in-place edit
(ADR 0005):
1. Pin the candidate (tag and commit in `scripts/stack.sh`, image digests are deliberately not
   used because this project avoids SHA-256) and bring it up as a separate compose project.
2. Create a **new dataset name** in `config.yaml` (`ragflow.primary_dataset`). The fingerprint check
   refuses to write into a dataset built by a different model/parser stack.
3. `research-library reindex --limit 25` repeatedly (staged; see below) until everything from the
   archive is indexed in the new dataset. The archive and registry are untouched by this.
4. Re-run the benchmark (`scripts/bench_e2e.py`, `reports/P3.md` method) and compare. Switch
   `primary_dataset` only if the owner approves the numbers.
5. **Rollback is changing `primary_dataset` back.** The old dataset is not deleted until the owner
   decides; restoring the previous compose checkout is only needed if its services are gone.
The embedding adapter is frozen outside the repository (`scripts/stack.sh freeze-embedding`); a
change to it must be reviewed, re-frozen and checked by the golden-vector drift test (doctor).

## Quotas
In `config.yaml` under `library:` (0 disables a limit):
- Quotas are *soft*: the checks are check-then-act, so concurrent workers or MCP servers can
  overshoot slightly. They protect against a runaway agent, not against exact accounting.
- `max_archive_bytes` (default 20 GiB). Once the archive (distinct files) reaches it, new fetches
  end as `permanent_failure` with code `quota_exceeded`; nothing partial is stored. `doctor` reports
  `archive_quota` (warn from 80 %, fail at 100 %). Raise the limit or prune, then `retry <job>` or
  ask again after `refetch_failed_after_s`.
- `max_new_fetches_per_hour` (default 200). Counts *new* fetch jobs in a rolling hour; asking again
  for a paper that already has a job is free. Over the limit the call fails at once with
  `quota_exceeded` and creates nothing.
- `max_pdf_bytes` (default 64 MiB) bounds one download; `max_wait_seconds` bounds any waiting call.
Not limited by this software: GPU time and RAGFlow/Elasticsearch disk (watch `doctor`'s `disk_free`
and the Elasticsearch volume).

## Batch and staged ingestion
- `research-library fetch-many ids.txt --project P` queues every identifier in the file (one per
  line; `#` starts a comment at the beginning of a line or after a space) without waiting and
  prints a receipt per line. A bad line or an over-quota line is reported individually; papers that
  already have a job still succeed (they cost no quota and record your project's attribution);
  repeating the command is safe (same idempotency keys).
- Parsing is the bottleneck: MinerU handles one document at a time (about 45–50 s per paper on the
  L4 in `reports/P3.md`; 1,000 papers is therefore roughly 12–14 hours of GPU time, unverified at
  that size). `research-library reindex --limit N` keeps a *window* of the oldest N archived papers
  that are not yet indexed (papers already queued or running count toward N, so calling it again
  while a stage is in flight adds only as many as have finished). Papers whose artifact is missing
  or corrupt stay out of the window, and so do papers MinerU failed to parse *twice* (a PDF it
  cannot read): a first failure is retried once, because the parser may have been down, and
  `--retry-failed` puts the sidelined ones back. A stalled or never-started parse is never a strike:
  it is retried by the next stage. Index 100 a night with a cron job running `reindex --limit 100`
  and a running worker.
- Queue state: `research-library doctor` (`queue:` line) and `status <job>`. A document waiting its
  turn is not "slow" (ADR 0007): the parse clock starts when MinerU takes it, and a waiting document
  fails (`parse_queue_stalled`) only if the parser has been idle (nothing started or finished, in
  this library or in RAGFlow, which may serve other homes) for `ragflow.max_queue_stall_seconds`, or
  (`parse_never_started`) after the hard `ragflow.max_queue_wait_seconds` (24 h). Both are retried
  by `fetch_paper`, `reindex` and `retry`. `research-library retry JOB --force` restarts a waiting
  index job with a fresh clock (and the parse, if RAGFlow shows the document as UNSTART, FAILED or
  STOPPED); a task RAGFlow itself holds as SCHEDULED/CREATED/STOPPING cannot be restarted from
  here: remove that document in RAGFlow, then the retry re-uploads it.

## Reading on a Mac (read-only, no Zotero, no server)
`research-library export pdfs ~/library-mac --project P` (or `--question`, `--paper`, `--paper-file`,
year filters) writes the selected papers' verified PDFs with readable names
(`Vaswani-2017-Attention-Is-All-You-Need--e3118c03-v7.pdf`), `INDEX.md`, `INDEX.json` (identifiers,
BLAKE2b digests, source URLs) and mode-0444 files. It refuses a directory it did not create, copies
incrementally and verifies each copy against the archive digest. `--prune` removes only files an
earlier export of that directory made. On the Mac pull it one way:
`rsync -a --delete linuxhost:library-mac/ ~/Papers/` over SSH. A paper dropped from a later
selection stays in the folder and in `INDEX.*` (marked as an earlier export) until you run with
`--prune`, so the index always lists every file the export owns. Nothing is ever written back and no
port is opened. **Mac reading is NOT RUN** in this project (no Mac available); the export was
tested on Linux only.

## Dependency and exposure checks (repeat before releases)
- `uv export --no-hashes --no-emit-project > req.txt && uvx pip-audit -r req.txt --no-deps
  --disable-pip` for the main environment, and the same inside `services/embedding`.
- Listening sockets: only `127.0.0.1:{18080,19380,19381,8610}` (`ss -ltn`, `docker ps`).
- Secrets: `~/.config/research-library/secrets.env` and the registry are mode 0600, the library
  home and archive 0700; `git ls-files | grep -E 'secrets|\.env$'` must stay empty.
