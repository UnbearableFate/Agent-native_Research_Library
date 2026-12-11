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
against one registry: right after the upgrade, restart the worker and every agent session (each
runs its own MCP server on the code it started with). An old MCP server loads some modules only on
first use, so after the files change it can fail with an `ImportError` (seen with
`search_online` after the M3 upgrade); it also does not honour the relocation marks (D9), so run
no `relocate` while any pre-upgrade process is alive.

## Choosing and moving a library

A library *is* its config file (ADR 0011 D9): `library.home` holds the registry, the archive, the
metadata and the logs, and `ragflow.primary_dataset` names its RAGFlow index. Production reads
`~/.config/research-library/config.yaml` when that file exists, else the built-in defaults (home
`~/.local/share/research-library`, dataset `papers-passages-specter3-v1`); moving a defaults-only
library means creating that file. There is no other way to move the home (the old
`RESEARCH_LIBRARY_HOME` variable is gone).

**A second library** (a test library, a live gate, a pilot) gets its own config file with its own
home **and a dataset name never used before**, e.g. `papers-m3-pilot-261210`. Pass the file to every
process of that library: `research-library --config FILE …` (or `RESEARCH_LIBRARY_CONFIG=FILE`) for
the CLI and the worker, and the same variable in the `env` of the MCP server entry for agent
sessions (`claude --mcp-config … --strict-mcp-config`). `research-library doctor` prints the config
file, the home, the dataset and the library id (check `library`); start there when in doubt.

**A home and its dataset belong together.** Every registry has a `library_id`: a random one for a
registry created with migration 0008 in place; a registry that already knew datasets when 0008 ran
derives it from them, so every copy and backup of it taken before the upgrade gets the same id (a
restored pre-upgrade backup, upgraded again, still owns the dataset the first upgrade marked). That
holds only while the backup's `datasets` rows are those of the registry that upgraded first: do not
reindex into a new dataset while rolled back. The library writes it into the RAGFlow dataset's
description (`research-library library_id=…`): a new dataset right after creation, a dataset the
registry already knows on its first use by a process. A dataset marked by another library is
refused, and so is a dataset of the configured name that the registry does not know unless its
marker names this library (`dataset_not_ours`; index jobs fail for good with that code). `doctor`
only reports the marker (`dataset_owner`); it never writes one. The fix is
always a new dataset name in that library's config, never editing the marker. A restored copy of a
home keeps its library id (restore serves rollbacks and moves): run a copy next to its original
only with its own dataset name.

**Moving a library** to a new home:

1. Stop the worker (`relocate` refuses while a worker holds a job lease: `worker_busy`).
2. `research-library relocate NEW_HOME` (NEW_HOME absent or empty, outside the current home). From
   the first step on, every process that still uses the old home, the MCP servers of running agent
   sessions included, can read but every write fails with `library_moved` (`read_paper` still
   returns the text, with `read_not_recorded`). The command copies the
   registry (SQLite backup API), the archive (each PDF checked against its digest) and the metadata
   into a temporary sibling, rewrites the stored PDF paths, renames it into place and marks the old
   registry as moved. `backups/`, `exports/`, `logs/` and `tmp/` stay in the old home.
3. Set `library.home: NEW_HOME` in the config file (and remove `library.registry_path` if set), then
   start the worker and new agent sessions. The RAGFlow dataset stays as it is: its marker names the
   library id, which moved with the registry.
4. `research-library doctor` on the new home. Once it works, delete the old home's `archive/` and
   `metadata/` yourself, but keep its `registry.sqlite3` and `MOVED_TO`: they make every process
   still configured for the old home (a stale `--config`, a cron job, or any process when a
   defaults-only library forgot to create the config file) fail with `library_moved` instead of
   starting an empty library there.

A move that was interrupted (the process was killed) leaves the old registry marked as moving;
`doctor` says so. Run `relocate NEW_HOME` again with the same target, or `relocate --cancel`.

## Provider rate limits

Requests to each literature provider are spaced by one limiter shared by every library process of
the user (ADR 0011 D10): the MCP servers of all sessions, the worker, CLI commands and gates. The
state is one small file per provider under `~/.cache/research-library/rate-limits/` (on the NFS
home, so processes on other machines that mount it take part). Defaults: Semantic Scholar one
request start per 1.1 s (its limit is 1 request/s per key, every endpoint and retry included),
arXiv 3 s, OpenAlex 0.25 s, Crossref and Unpaywall 0.2 s, OpenReview 0.3 s; `search.min_interval_s`
in the config changes them per provider. A 429 moves the shared next slot by the wait the process
is about to make, so the other processes wait too. Deleting the files only resets the schedule.
A call made for an agent (each source of `search_online`, `get_related_papers`) waits at most 60 s
for its turn, a `Retry-After` or a back-off; one that would wait longer fails at once with the
reason (for example `rate_limited: not sent: the shared queue for this source is 412 s long`),
and a call still running after that and its request timeout (`search.per_source_timeout_s`) is
cut off as `timeout: no answer within N s`. The worker treats a paused OpenAlex as an outage: a
DOI fetch waits at most 60 s, then goes back in the queue with the outage back-off, rather than
being archived from Crossref as metadata only; a 402 ("budget exhausted") is treated the same
way. Outages are counted apart from a job's attempts (`library.outage_max_attempts`, about 6 h
at the 600 s cap), so a long pause does not spend the retries of the job's own failures. So an
OpenAlex without a key that has spent its daily budget makes searches answer without OpenAlex
and delays DOI fetches until it answers again (set `OPENALEX_API_KEY` to avoid both). The
worker's arXiv calls and Unpaywall lookup, and the `audit` and `maintenance` lookups, wait out a
pause already stored (a refusal pauses every process for at most 600 s).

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
