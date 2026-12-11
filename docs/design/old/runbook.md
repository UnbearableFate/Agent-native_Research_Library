# Operator runbook

## Services
`scripts/stack.sh up|down|ps|logs [svc]`. Containers: ragflow-cpu, es01, mysql, minio, kvrocks,
nats, **embedding** (SPECTER3 adapter, GPU), **mineru** (parser, GPU). Only RAGFlow's API/admin/web
ports are published, on `127.0.0.1` (19380/19381/18080) plus the embedding adapter on 127.0.0.1:8610.

Worker (single process, resumable): `research-library worker`. systemd user unit:

```ini
# ~/.config/systemd/user/research-library-worker.service
[Service]
ExecStart=%h/workspace/Agent-native_Research_Library/.venv/bin/research-library worker
Restart=always
RestartSec=5
[Install]
WantedBy=default.target
```

## Health
`research-library doctor` → registry (journal mode, counts), archive, disk, secrets, embedding
(model@revision, dtype), RAGFlow components, dataset fingerprint, queue. `status <job|version>`
shows a job's state; `retry <job>` requeues a permanently failed job after the cause is fixed.

## Failure modes
| Symptom | Meaning / action |
| --- | --- |
| job `retry_wait` | transient (arXiv/RAGFlow throttling, parse still running); backoff, attempts bounded |
| `permanent_failure` + `parse_failed` | MinerU/RAGFlow could not parse; original PDF is preserved; fix, then `retry` |
| `FingerprintMismatch` | embedding model/instruction/parser changed; create a new dataset, do not mix vectors |
| worker killed | lease expires (`library.lease_seconds`), another worker resumes; remote docs are reconciled by deterministic name `v-<version_id>.pdf` |
| index job `retry_wait` with `embedding_unavailable`/`ragflow_error` | a dependency is down or restarting; the job backs off (max 10 min) for ~6 h without spending its retry budget and resumes by itself. After that it is `permanent_failure`; `fetch_paper` on the same paper revives it (cool-down `library.refetch_failed_after_s`), or `research-library retry <job>` |
| `reindex` | `research-library reindex` verifies the registry against RAGFlow (dataset, documents, doc-store chunks) and rebuilds what is missing from the archive; jobs a worker currently holds are skipped and reported |
| `embedding` unhealthy | `scripts/stack.sh logs embedding`; GPU memory/driver |
| `embedding_drift` / doctor `embedding_runtime` fail | the embedding runtime no longer reproduces the recorded golden vectors (cosine < 0.999); the adapter itself answers 503 until fixed, so RAGFlow parses fail (retry them afterwards). Restore the pinned `services/embedding/uv.lock` venv and the frozen source (`scripts/stack.sh freeze-embedding` only after reviewing a deliberate adapter change), or accept a new vector space and rebuild the index (ADR 0005) |

## Backups
The archive is content-addressed and immutable: back up `~/.local/share/research-library/{archive,metadata}`
with any file-level tool, and the registry with `research-library backup` (SQLite online backup).
The RAGFlow index is derived data and is rebuildable from the archive.

## Security notes
Registration is closed after bootstrap (`LIB_ENABLE_REGISTER=0`). Secrets live only in
`~/.config/research-library/secrets.env` (0600). Containers cannot reach host ports (ufw INPUT DROP),
so the embedding and MinerU services run inside the compose network (ADR 0002).
