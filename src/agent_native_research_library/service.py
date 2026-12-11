"""Service methods shared by the CLI and the MCP server (one implementation, two front ends)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import tempfile
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from . import annotations as notes
from . import dossiers, novelty, retrieval
from .identifiers import InvalidIdentifier, parse_identifier
from .ledger import optional_task_label
from .library import Library, LibraryError, dataset_owner
from .registry import dates_of_record, filesystem_type
from .schemas import (
    Action,
    JobState,
    Namespace,
    PaperIdentifier,
    PaperRecord,
    ReadScope,
    VersionState,
    utcnow,
)
from .security import UnsafePath, contain_path, redact
from .storage import hash_file
from .worker import Worker

DEFAULT_WAIT_TIMEOUT_S = 300.0
# Longest a provider call made for an agent (one source of search_online, get_related_papers)
# waits for its turn: the shared queue, a 429's Retry-After, a back-off. A call that would wait
# longer fails at once and says why. Its requests have their own timeout
# (search.per_source_timeout_s, per httpx phase); `_bounded` cuts the call off after both.
SEARCH_WAIT_S = 60.0


def _agent_provider(lib: Library, name: str) -> Any | None:
    """The provider an agent-facing call uses (``None`` if this library has no such provider):
    the owner's contact where the provider takes one, and the configured request timeout."""
    from .search.arxiv import ArxivProvider
    from .search.crossref import CrossrefProvider
    from .search.openalex import OpenAlexProvider
    from .search.openreview import OpenReviewProvider
    from .search.semantic_scholar import SemanticScholarProvider

    contact = lib.cfg.library.contact
    timeout = lib.cfg.search.per_source_timeout_s
    build: dict[str, Callable[[], Any]] = {
        "arxiv": lambda: ArxivProvider(contact=contact, timeout=timeout),
        "openalex": lambda: OpenAlexProvider(contact=contact, timeout=timeout),
        "semantic_scholar": lambda: SemanticScholarProvider(timeout=timeout),
        "crossref": lambda: CrossrefProvider(contact=contact, timeout=timeout),
        "openreview": lambda: OpenReviewProvider(timeout=timeout),
    }
    return build[name]() if name in build else None


async def _bounded[T](lib: Library, name: str, call: Callable[[], Awaitable[T]]) -> T:
    """Run one provider call for an agent: no wait past ``SEARCH_WAIT_S`` (ADR 0011 D10), and a
    backstop that reports a call still running after the waits and its request timeout. The
    worker and CLI lookups do not use this: they wait as long as the provider asks."""
    from .search.base import ProviderError, wait_deadline

    cap = lib.cfg.search.per_source_timeout_s + SEARCH_WAIT_S
    with wait_deadline(SEARCH_WAIT_S):
        try:
            return await asyncio.wait_for(call(), timeout=cap)
        except TimeoutError:
            raise ProviderError(
                name, "timeout", f"no answer within {cap:g} s", retryable=True
            ) from None


# index-job failures caused by a dependency being unavailable, not by the document itself
TRANSIENT_INDEX_ERRORS = frozenset(
    {
        "embedding_unavailable",
        "embedding_drift",
        "ragflow_error",
        "ragflow_unavailable",
        "remote_document_missing",
        "index_row_missing",
        "probe_no_chunks",
        "probe_empty",
        "internal_error",
        # verdicts about the queue, not about the document: the parser was idle, or a task was lost
        "parse_queue_stalled",
        "parse_never_started",
    }
)

# verdicts of the parser about one document. A first one may still be the parser being down, so
# `reindex` retries it once (index_documents.parse_failures) before sidelining the document.
PARSE_VERDICT_ERRORS = frozenset({"parse_failed", "empty_parse", "parse_timeout"})


def _receipt(lib: Library, job: dict[str, Any]) -> dict[str, Any]:
    res = job.get("result") or {}
    out: dict[str, Any] = {
        "job_id": job["job_id"],
        "state": job["state"],
        "attempts": job["attempts"],
        "error_code": job.get("error_code"),
        "error": job.get("error"),
        "paper_id": res.get("paper_id"),
        "version_id": res.get("version_id"),
        "index_job_id": res.get("index_job_id"),
    }
    idx = lib.registry.get_job(res["index_job_id"]) if res.get("index_job_id") else None
    if idx:
        out.update(
            index_state=idx["state"],
            index_error_code=idx.get("error_code"),
            index_error=idx["error"],
        )
    vid = res.get("version_id")
    if vid:
        v = lib.registry.get_version(vid)
        if v:
            out.update(
                version_state=v["state"],
                access_state=v["access_state"],
                local_path=v["path"],
                integrity=v["integrity"],
            )
        if out.get("paper_id"):
            hint = notes.note_request(lib, out["paper_id"], vid)
            if hint is not None:
                out["note_request"] = hint
    return out


def _parse(ident: str) -> PaperIdentifier:
    try:
        return parse_identifier(ident)
    except InvalidIdentifier as e:
        raise LibraryError("invalid_identifier", str(e)) from e


def fetch_many(
    lib: Library,
    identifiers: list[str],
    *,
    project: str | None = None,
    task_id: str | None = None,
    agent: str | None = None,
) -> dict[str, Any]:
    """Queue many papers without waiting; one bad identifier never aborts the batch.

    Each entry gets its own durable receipt or its own error. Over-quota entries fail fast and
    individually: a paper that already has a job costs no quota and still records this request's
    attribution, so nothing after a ``quota_exceeded`` is skipped. Repeating the call is safe.
    """
    receipts: list[dict[str, Any]] = []
    for ident in identifiers:
        try:
            r = fetch_paper(lib, ident, project=project, task_id=task_id, agent=agent)
            receipts.append(
                {
                    "identifier": ident,
                    "status": "queued",
                    "job_id": r["job_id"],
                    "state": r["state"],
                }
            )
        except LibraryError as e:
            receipts.append(
                {"identifier": ident, "status": "error", "code": e.code, "message": e.message}
            )
    tally: dict[str, int] = {}
    for r in receipts:
        tally[r["status"]] = tally.get(r["status"], 0) + 1
    return {"count": len(receipts), "tally": tally, "receipts": receipts}


def fetch_paper(
    lib: Library,
    identifier_or_url: str | PaperIdentifier,
    *,
    project: str | None = None,
    task_id: str | None = None,
    agent: str | None = None,
    wait: bool = False,
    wait_timeout_s: float = DEFAULT_WAIT_TIMEOUT_S,
    refresh: bool = False,
) -> dict[str, Any]:
    """Queue (idempotently) an archive+index of a paper and return a durable receipt.

    Requesting the same paper/version again — even concurrently — maps to the same job. With
    ``wait`` the call drives the queue in-process until the job settles or the timeout passes;
    on timeout the pending receipt is returned (never a fake success).
    """
    task_id = optional_task_label(task_id)
    ident = (
        identifier_or_url
        if isinstance(identifier_or_url, PaperIdentifier)
        else _parse(identifier_or_url)
    )
    wait_timeout_s = max(0.0, min(wait_timeout_s, lib.cfg.library.max_wait_seconds))
    key = f"fetch:{ident.namespace.value}:{ident.value}@{ident.version or 'latest'}"
    if refresh:
        # one refresh per paper per 10 minutes: repeated calls are deduplicated, not stacked
        key += f":refresh:{int(time.time() // 600)}"
    cfgl = lib.cfg.library
    if cfgl.max_new_fetches_per_hour and lib.registry.find_job_by_key(key) is None:
        since = (datetime.now(UTC) - timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        recent = lib.registry.fetch_jobs_created_since(since)
        if recent >= cfgl.max_new_fetches_per_hour:
            raise LibraryError(
                "quota_exceeded",
                f"{recent} new fetches were queued in the last hour (limit "
                f"{cfgl.max_new_fetches_per_hour}); wait, or raise library.max_new_fetches_per_hour",
            )
    job, created = lib.registry.enqueue_job(
        "fetch",
        key,
        {
            "identifier": ident.model_dump(mode="json"),
            "url": str(identifier_or_url),
            "task_id": task_id,
            "agent": agent,
            "refresh": refresh,
        },
        project=project,
    )
    if not created and (agent or project or task_id):
        first = job["payload"]
        if (first.get("agent"), job.get("project"), first.get("task_id")) != (
            agent,
            project,
            task_id,
        ):
            # the archive job already exists (another agent/project asked first): this request is
            # still a durable, attributable "fetched" receipt, not a silent no-op
            res = job.get("result") or {}
            lib.registry.record_observation(
                f"fetched:{job['job_id']}:{agent or ''}:{project or ''}:{task_id or ''}",
                action="fetched",
                paper_id=res.get("paper_id")
                or lib.registry.resolve_paper(ident.namespace.value, ident.value),
                version_id=res.get("version_id"),
                identifier=str(ident),
                project=project,
                agent=agent,
                task_id=task_id,
            )
    requeued = False
    if not created and not refresh:
        cfg = lib.cfg.library
        if job["state"] == "permanent_failure":
            requeued = lib.registry.requeue_job(job["job_id"], min_age_s=cfg.refetch_failed_after_s)
        elif job["state"] == "succeeded" and (job.get("result") or {}).get("access") == (
            "metadata_only"
        ):
            requeued = lib.registry.requeue_job(
                job["job_id"], min_age_s=cfg.refetch_metadata_only_after_s, states=("succeeded",)
            )
        # a fetch that succeeded but whose *index* job was parked by a transient failure (an
        # embedding/RAGFlow outage longer than its budget) is revived by asking again
        idx_id = (job.get("result") or {}).get("index_job_id")
        idx = lib.registry.get_job(idx_id) if idx_id else None
        if (
            idx is not None
            and idx_id is not None
            and idx["state"] == "permanent_failure"
            and idx.get("error_code") in TRANSIENT_INDEX_ERRORS
            and lib.registry.requeue_job(idx_id, min_age_s=cfg.refetch_failed_after_s)
        ):
            requeued = True
        if requeued:
            job = lib.registry.get_job(job["job_id"]) or job
    if wait:
        rows = Worker(lib).run_until([job["job_id"]], wait_timeout_s)
        job = rows[job["job_id"]] or job
        receipt = _receipt(lib, job)
        idx = rows.get(receipt.get("index_job_id") or "")
        if idx:
            receipt["index_state"] = idx["state"]
            receipt["index_result"] = idx.get("result")
            receipt["index_error"] = idx.get("error")
    else:
        receipt = _receipt(lib, job)
    receipt["deduplicated"] = not created
    receipt["requeued"] = requeued
    receipt["identifier"] = str(ident)
    return receipt


def import_pdf(
    lib: Library,
    path: str,
    *,
    project: str | None = None,
    agent: str | None = None,
    task_id: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Archive a local PDF from an approved directory. Identity is the content digest."""
    dirs = lib.cfg.library.import_dirs
    if not dirs:
        raise LibraryError(
            "import_not_allowed", "no import_dirs configured; local imports are disabled"
        )
    resolved: Path | None = None
    for base in dirs:
        try:
            resolved = contain_path(base.expanduser(), path)
            break
        except (UnsafePath, FileNotFoundError):
            continue
    if resolved is None or not resolved.is_file():
        raise LibraryError("path_not_allowed", "file is outside the approved import directories")
    size = resolved.stat().st_size
    if size == 0 or size > lib.cfg.library.max_pdf_bytes:
        raise LibraryError("invalid_file", "empty or larger than max_pdf_bytes")
    with resolved.open("rb") as f:
        if b"%PDF-" not in f.read(1024)[:1024]:
            raise LibraryError("not_pdf", "file does not start with a PDF header")
    fd, tmp_name = tempfile.mkstemp(dir=lib.tmp_dir(), prefix="import-", suffix=".part")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out, resolved.open("rb") as src:
            shutil.copyfileobj(src, out)
        digest = hash_file(tmp)
        archived, _ = lib.archive.adopt(tmp, digest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    reg = lib.registry
    rec = PaperRecord(
        identifiers=[PaperIdentifier(namespace=Namespace.LOCAL, value=digest)],
        title=title,
        source="local",
    )
    out_id = reg.upsert_paper(rec, "import")
    vid = reg.ensure_pending_version(out_id.paper_id, "local", "unversioned", None, {})
    vid, integrity = reg.attach_artifact(
        vid,
        digest=digest,
        path=str(archived),
        size=size,
        final_url="",
        retrieved_at=utcnow(),
        warnings=[],
        license_=None,
    )
    reg.record_observation(
        f"fetched:import:{digest}:{project or ''}",
        action=Action.FETCHED.value,
        paper_id=out_id.paper_id,
        version_id=vid,
        project=project,
        agent=agent,
        task_id=task_id,
    )
    ds = lib.cfg.ragflow.primary_dataset
    job, _ = reg.enqueue_job(
        "index", f"index:{vid}:{ds}", {"version_id": vid, "dataset": ds}, project=project
    )
    return {
        "paper_id": out_id.paper_id,
        "version_id": vid,
        "digest": digest,
        "local_path": str(archived),
        "index_job_id": job["job_id"],
        "integrity": integrity,
    }


def get_paper(lib: Library, id_or_alias: str) -> dict[str, Any]:
    paper_id = _resolve_paper_id(lib, id_or_alias)
    paper = lib.registry.get_paper(paper_id)
    if paper is None:
        raise LibraryError("not_found", f"unknown paper {id_or_alias}")
    for v in paper["versions"]:
        v["index"] = [
            {
                "dataset": d["dataset_name"],
                "state": d["state"],
                "chunk_count": d["chunk_count"],
                "error": d["error"],
            }
            for d in lib.registry.index_documents_for_version(v["version_id"])
        ]
        v.pop("metadata", None)
    paper["annotations"] = notes.notes_for_paper(lib, paper_id)
    paper["dossiers"] = dossiers.dossiers_citing(lib, paper_id)  # references, never evidence
    obs = lib.registry.observations_for(paper_id)
    paper["observations"] = [
        {k: o[k] for k in ("action", "read_scope", "project", "agent", "locator", "observed_at")}
        for o in obs
    ][-20:]
    return paper


def _resolve_paper_id(lib: Library, id_or_alias: str) -> str:
    return lib.resolve_paper_id(id_or_alias)


def status(lib: Library, job_or_version_id: str) -> dict[str, Any]:
    job = lib.registry.get_job(job_or_version_id)
    if job is not None:
        out = _receipt(lib, job)
        res = job.get("result") or {}
        if res.get("index_job_id"):
            idx = lib.registry.get_job(res["index_job_id"])
            if idx:
                out["index"] = {
                    "job_id": idx["job_id"],
                    "state": idx["state"],
                    "attempts": idx["attempts"],
                    "error_code": idx["error_code"],
                    "error": idx["error"],
                    "next_run": idx["next_run"],
                }
        out["next_run"] = job["next_run"]
        return out
    v = lib.registry.get_version(job_or_version_id)
    if v is None:
        raise LibraryError("not_found", f"unknown job or version {job_or_version_id}")
    return {
        "version_id": v["version_id"],
        "state": v["state"],
        "access_state": v["access_state"],
        "integrity": v["integrity"],
        "index": [
            {
                "dataset": d["dataset_name"],
                "state": d["state"],
                "error": d["error"],
                "chunk_count": d["chunk_count"],
                "ragflow_doc_id": d["ragflow_doc_id"],
            }
            for d in lib.registry.index_documents_for_version(v["version_id"])
        ],
    }


def retry_job(lib: Library, job_id: str, *, force: bool = False) -> dict[str, Any]:
    """Manual retry of a permanently failed job (also resets a failed index document).

    ``force`` also takes an index job that is still *waiting* (``retry_wait``) and restarts it from
    the upload step with a fresh clock. For a document RAGFlow shows as UNSTART, FAILED or STOPPED
    that restarts the parse. It cannot restart a task RAGFlow itself holds as SCHEDULED, CREATED or
    STOPPING (v1.1.0 refuses a parse for those): remove the document in RAGFlow first, and the
    retry re-uploads it. A job a worker holds right now is never touched."""
    job = lib.registry.get_job(job_id)
    if job is None:
        raise LibraryError("not_found", f"unknown job {job_id}")
    waiting_too = force and job["type"] == "index"
    states = ("permanent_failure", "retry_wait") if waiting_too else ("permanent_failure",)
    if job["state"] == JobState.LEASED.value:
        raise LibraryError("not_retryable", "a worker holds this job right now")
    if job["state"] not in states:  # refuse before touching any index row
        raise LibraryError(
            "not_retryable",
            f"job is {job['state']}; only permanent failures retry"
            + (
                " (use --force for an index job that is stuck waiting)"
                if job["type"] == "index"
                else ""
            ),
        )
    if job["type"] == "index":
        vid, dataset = job["payload"]["version_id"], job["payload"].get("dataset")
        for d in lib.registry.index_documents_for_version(vid):
            if dataset is not None and d["dataset_name"] != dataset:
                continue  # another dataset's in-flight parse is not this job's
            if d["state"] == "parse_failed" or (force and d["state"] == "parsing"):
                lib.registry.update_index_document(
                    d["id"], state="uploaded", error=None, parse_started_at=None, running_since=None
                )
                lib.registry.set_version_state(vid, VersionState.UPLOADED)
    if not lib.registry.requeue_job(job_id, states=states):
        raise LibraryError("not_retryable", "the job changed state while retrying; look again")
    return {"job_id": job_id, "state": JobState.QUEUED.value}


def record_access(
    lib: Library,
    *,
    event_id: str,
    identifier: str,
    action: str,
    scope: str = "unknown",
    locator: str | None = None,
    project: str | None = None,
    task_id: str | None = None,
    agent: str | None = None,
    source_url: str | None = None,
) -> dict[str, Any]:
    """Idempotent receipt for 'an agent discovered/fetched/read/cited this paper'."""
    try:
        act = Action(action)
        sc = ReadScope(scope)
    except ValueError as e:
        raise LibraryError("invalid_argument", str(e)) from e
    if not event_id.strip():
        raise LibraryError("invalid_argument", "event_id is required for idempotency")
    task_id = optional_task_label(task_id)
    for field, value, cap in (
        ("event_id", event_id, 300),
        ("identifier", identifier, 600),
        ("locator", locator, 500),
        ("project", project, 200),
        ("agent", agent, 200),
        ("source_url", source_url, 1000),
    ):
        if value is not None and len(value) > cap:
            raise LibraryError("invalid_argument", f"{field} is longer than {cap} characters")
    paper_id = version_id = None
    try:
        ident = parse_identifier(identifier)
        paper_id = lib.registry.resolve_paper(ident.namespace.value, ident.value)
    except InvalidIdentifier:
        pass
    if act is Action.READ and sc is ReadScope.UNKNOWN and locator is None:
        pass  # allowed: caller says "read" but cannot say how much; stays 'unknown'
    new = lib.registry.record_observation(
        event_id,
        action=act.value,
        read_scope=sc.value,
        paper_id=paper_id,
        version_id=version_id,
        identifier=redact(identifier)[:500],
        project=project,
        agent=agent,
        task_id=task_id,
        source_url=redact(source_url)[:1000] if source_url else None,
        locator=locator,
    )
    return {
        "event_id": event_id,
        "recorded": new,
        "duplicate": not new,
        "paper_id": paper_id,
        "resolved": paper_id is not None,
    }


def doctor(lib: Library) -> dict[str, Any]:
    cfg = lib.cfg
    checks: list[dict[str, Any]] = []

    def add(name: str, level: str, detail: str, **extra: Any) -> None:
        checks.append({"check": name, "level": level, "detail": detail, **extra})

    # which library this is (ADR 0011 D9)
    reg = lib.registry
    add(
        "library",
        "ok",
        f"config={cfg.config_file or '(built-in defaults)'} home={cfg.home} "
        f"dataset={cfg.ragflow.primary_dataset} library_id={reg.library_id()}",
        config_file=str(cfg.config_file) if cfg.config_file else None,
        home=str(cfg.home),
        dataset=cfg.ragflow.primary_dataset,
        library_id=reg.library_id(),
    )
    moved = reg.relocation()
    if moved is not None:
        add(
            "relocation",
            "fail",
            f"this library was moved to {moved['target']}: use a config whose library.home is "
            "that directory"
            if moved["state"] == "moved"
            else f"a move to {moved['target']} is in progress or was interrupted (writes are "
            "refused): finish it with relocate, or relocate --cancel",
        )
    # registry + filesystem
    fs = filesystem_type(cfg.registry_file.parent)
    mode = lib.registry.journal_mode
    add(
        "registry",
        "warn" if fs in ("nfs", "nfs4", "cifs") else "ok",
        f"{cfg.registry_file} (fs={fs}, journal={mode}, counts={lib.registry.counts()})",
    )
    try:
        with tempfile.NamedTemporaryFile(dir=cfg.archive_dir, prefix=".doctor-") as f:
            f.write(b"x")
        add("archive_writable", "ok", str(cfg.archive_dir))
    except OSError as e:
        add("archive_writable", "fail", f"{cfg.archive_dir}: {e}")
    used = lib.registry.archive_bytes()
    if cfg.library.max_archive_bytes:
        pct = 100 * used / cfg.library.max_archive_bytes
        add(
            "archive_quota",
            "fail" if pct >= 100 else "warn" if pct >= 80 else "ok",
            f"{used / 2**30:.2f} GiB of {cfg.library.max_archive_bytes / 2**30:.0f} GiB ({pct:.0f} %)",
        )
    free = shutil.disk_usage(cfg.home).free / 2**30
    add("disk_free", "fail" if free < 2 else "warn" if free < 10 else "ok", f"{free:.1f} GiB free")
    # secrets (names only, never values)
    for env in (cfg.ragflow.api_key_env,):
        add(
            f"secret:{env}",
            "ok" if cfg.secret(env) else "fail",
            "set" if cfg.secret(env) else "not set",
        )
    # embedding service + fingerprint
    try:
        fp = lib.current_fingerprint()
        add(
            "embedding",
            "ok",
            f"{fp['embedding']['model_id']}@{fp['embedding']['revision'][:8]} "
            f"dim={fp['embedding']['dimension']} dtype={fp['embedding']['dtype']}",
        )
    except LibraryError as e:
        add("embedding", "fail", f"{e.code}: {e.message}")
    try:  # same vectors as when the index was built? (golden probes, re-run on demand)
        h = lib.embedding_health(deep=True)
        g = h.get("golden") or {}
        rt = h.get("runtime") or {}
        detail = (
            f"golden={g.get('status')} min_cosine={g.get('min_cosine')} "
            f"torch={rt.get('torch')} transformers={rt.get('transformers')} "
            f"src={rt.get('source_digest')}"
        )
        gs = g.get("status")
        add(
            "embedding_runtime",
            "ok" if gs == "ok" else "fail" if gs in ("drift", "mismatch_config") else "warn",
            detail,
        )
    except LibraryError:
        pass  # already reported by the "embedding" check above
    # RAGFlow
    try:
        h = lib.ragflow().health()
        bad = {k: v for k, v in h.items() if k != "message" and v != "ok"}
        add("ragflow", "fail" if bad else "ok", f"{h}")
        ds = lib.registry.get_dataset(cfg.ragflow.primary_dataset)
        if ds is None:
            add(
                "primary_dataset",
                "warn",
                f"{cfg.ragflow.primary_dataset} not created yet (created on first index job)",
            )
        else:
            try:
                remote = lib.ragflow().get_dataset(ds["ragflow_id"])
                add(
                    "primary_dataset",
                    "ok",
                    f"{ds['name']} chunks={remote.get('chunk_count')} "
                    f"docs={remote.get('document_count')} fp={ds['fingerprint_id']}",
                )
                owner = dataset_owner(remote)
                me = reg.library_id()
                add(
                    "dataset_owner",
                    "ok" if owner == me else "warn" if owner is None else "fail",
                    "marked as this library's"
                    if owner == me
                    else "no library marker yet (set on this library's first use)"
                    if owner is None
                    else f"marked as library {owner}'s index; this library is {me}",
                )
                try:
                    cur = lib.ensure_dataset(cfg.ragflow.primary_dataset, claim=False)
                    add(
                        "fingerprint", "ok", f"stored fingerprint matches ({cur['fingerprint_id']})"
                    )
                except LibraryError as e:
                    add("fingerprint", "fail", f"{e.code}: {e.message}")
            except Exception as e:  # noqa: BLE001
                add("primary_dataset", "fail", redact(str(e)))
    except Exception as e:  # noqa: BLE001
        add("ragflow", "fail", redact(f"{type(e).__name__}: {e}"))
    add(
        "parser",
        "warn",
        f"{cfg.parser.primary} ({cfg.parser.mineru_tier}) is reachable only from inside the "
        "compose network; validated by indexing, not probed from the host",
    )
    # queue
    js = lib.registry.jobs_summary()
    failed = js["by_state"].get("permanent_failure", 0)
    add("queue", "warn" if failed else "ok", f"{js['by_state']} oldest_open={js['oldest_open']}")
    worst = (
        "fail"
        if any(c["level"] == "fail" for c in checks)
        else "warn"
        if any(c["level"] == "warn" for c in checks)
        else "ok"
    )
    return {"status": worst, "checks": checks}


__all__ = [
    "doctor",
    "fetch_paper",
    "get_paper",
    "import_pdf",
    "record_access",
    "retry_job",
    "status",
]


# -- online search -----------------------------------------------------------------------------
async def search_online(
    lib: Library,
    query: str,
    *,
    sources: list[str] | None = None,
    limit: int = 20,
    filters: dict[str, Any] | None = None,
    cursor: str | None = None,
    project: str | None = None,
    claim_id: str | None = None,
    purpose: str | None = None,
    cutoff_date: str | None = None,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Federated literature search. A source that fails is reported as failed, never as searched.

    With ``project`` the query joins that project's search ledger (see ``ledger``), attributed to
    a novelty claim (``claim_id``) and/or a task such as a survey perspective (``task_id``,
    e.g. ``R261210/survey-b/critics``): the query, its purpose (window | unbounded | rephrase |
    citation), the year window, the cut-off date and the per-source status are recorded so a later
    run knows what was already searched."""
    from .schemas import SearchFilters
    from .search.base import ProviderError

    if not query.strip():
        raise LibraryError("invalid_query", "query is empty")
    flt = SearchFilters.model_validate(filters or {})
    ledger = novelty.ledger_fields(
        lib,
        project=project,
        claim_id=claim_id,
        purpose=purpose,
        cutoff_date=cutoff_date,
        year_from=flt.year_from,
        year_to=flt.year_to,
        task_id=task_id,
    )
    cfg = lib.cfg.search
    names = sources or cfg.default_sources
    limit = max(1, min(limit, cfg.max_results_per_source))
    cursors = _source_cursors(cursor, names)
    status: list[dict[str, Any]] = []
    rankings: dict[str, list[str]] = {}
    by_key: dict[str, dict[str, Any]] = {}
    next_cursors: dict[str, str | None] = {}

    async def one(name: str) -> None:
        prov = _agent_provider(lib, name)
        if prov is None:
            status.append(
                {
                    "source": name,
                    "status": "unavailable",
                    "error": "provider not implemented",
                    "count": 0,
                }
            )
            return
        try:
            page = await _bounded(
                lib, name, lambda: prov.search(query, flt, limit, cursors.get(name))
            )
        except ProviderError as e:
            status.append(
                {
                    "source": name,
                    "status": "failed",
                    "error": redact(str(e)),
                    "count": 0,
                    "retryable": e.retryable,
                }
            )
            return
        except Exception as e:  # noqa: BLE001 - malformed 200 / schema drift in ONE source
            # must not abort the other sources (partial results are the contract)
            status.append(
                {
                    "source": name,
                    "status": "failed",
                    "error": f"bad_response: {type(e).__name__}",
                    "count": 0,
                    "retryable": True,
                }
            )
            return
        finally:
            await prov.aclose()
        keys: list[str] = []
        for rec in page.records:
            key = _record_key(rec)
            keys.append(key)
            if key in by_key:  # same strong identifier from another source: merge attribution
                by_key[key]["sources"].append(name)
                continue
            by_key[key] = {**rec.model_dump(mode="json"), "sources": [name]}
        rankings[name] = keys
        next_cursors[name] = page.next_cursor
        status.append(
            {
                "source": name,
                "status": "ok",
                "count": len(page.records),
                "total": page.total,
                "unsupported_filters": page.unsupported_filters,
                "skipped_records": page.skipped_records,
                "query_params": {"limit": limit, "cursor": cursors.get(name)},
            }
        )

    await asyncio.gather(*(one(n) for n in names))
    fused = retrieval.rrf(rankings)
    results = []
    for key, score in sorted(fused.items(), key=lambda kv: -kv[1]):
        r = by_key[key]
        r["score"] = round(score, 5)
        results.append(r)

    def persist() -> tuple[str, int]:
        rid = lib.registry.record_search_run(
            query,
            "online",
            status,
            window_from=flt.year_from if ledger else None,
            window_to=flt.year_to if ledger else None,
            top_hits=[_hit_brief(r) for r in results[:10]] if ledger else None,
            **ledger,
        )
        known = _annotate_and_cache(lib, results, rid)
        if ledger.get("project"):
            lib.registry.record_search_papers(
                rid, [r["paper_id"] for r in results if r["paper_id"]]
            )
        return rid, known

    run_id, local_known = await asyncio.to_thread(persist)
    return {
        "run_id": run_id,
        "query": query,
        "results": results,
        "sources": status,
        "next_cursors": next_cursors,
        "already_in_library": local_known,
        "searched_at": utcnow(),
        "note": "RRF fusion across sources; scores are not comparable across providers. "
        "Only sources with status 'ok' were searched.",
    }


def get_search_ledger(
    lib: Library,
    project: str,
    *,
    task_prefix: str | None = None,
    claim_id: str | None = None,
    summary: bool = False,
) -> dict[str, Any]:
    """What was searched under ``project`` (ADR 0011 D2): one entry per (claim, task, query text,
    window) with ``last_full_run`` and ``sources_failed``; ``task_prefix`` keeps the tasks whose id
    starts with it (``R261210/survey-b/``), ``claim_id`` one claim. ``summary`` gives counts per task
    and per source (entries answered/failed, runs answered/failed) instead of the entries."""
    from .ledger import query_ledger, summarise, task_label

    proj = novelty.project_label(project)
    prefix = task_label(task_prefix, name="task_prefix") if task_prefix else None
    cid = novelty.check_claim_id(claim_id) if claim_id else None
    with lib.registry.read() as c:
        entries = query_ledger(c, proj, claim_id=cid, task_prefix=prefix)
    out: dict[str, Any] = {
        "project": proj,
        "task_prefix": prefix,
        "claim_id": cid,
        "entries_total": len(entries),
    }
    if summary:
        out["summary"] = summarise(entries)
    else:
        out["entries"] = entries
    out["note"] = (
        "To continue an entry, search the same query with the same window (same year filters) "
        "and the same task or claim; last_full_run is the date from which every source asked in "
        "that window has an answered search (null = redo it); sources_failed were NOT searched in "
        "that window. Add at least one unseen phrasing per task."
    )
    return out


def _hit_brief(r: dict[str, Any]) -> dict[str, Any]:
    ident = r["identifiers"][0] if r.get("identifiers") else {}
    return {
        "id": f"{ident.get('namespace')}:{ident.get('value')}" if ident else None,
        "title": (r.get("title") or "")[:160],
        "year": r.get("year"),
    }


def _source_cursors(cursor: str | None, names: list[str]) -> dict[str, str | None]:
    """``cursor`` is either a JSON object ``{"source": "cursor"}`` (what ``next_cursors``
    returns) or a plain string, accepted only when exactly one source is searched: providers
    use different cursor spaces, so one string cannot be meaningful for several."""
    if not cursor:
        return {}
    text = cursor.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError as e:
            raise LibraryError("invalid_argument", "cursor is not valid JSON") from e
        if not isinstance(data, dict):
            raise LibraryError("invalid_argument", "cursor must be a JSON object")
        return {str(k): (str(v) if v is not None else None) for k, v in data.items()}
    if len(names) != 1:
        raise LibraryError(
            "invalid_argument",
            'with several sources pass cursor as JSON {"source": "cursor"} (see next_cursors)',
        )
    return {names[0]: text}


def _record_key(rec: PaperRecord) -> str:
    for i in rec.identifiers:
        if i.namespace in (Namespace.ARXIV, Namespace.DOI):
            return f"{i.namespace.value}:{i.value}"
    i = rec.identifiers[0]
    return f"{i.namespace.value}:{i.value}"


def _annotate_and_cache(lib: Library, results: list[dict[str, Any]], run_id: str) -> int:
    """Mark results already in the library; optionally cache discovery metadata (capped)."""
    known = 0
    for r in results:
        rec = PaperRecord.model_validate(
            {k: v for k, v in r.items() if k in PaperRecord.model_fields}
        )
        pid = None
        for i in rec.identifiers:
            pid = lib.registry.resolve_paper(i.namespace.value, i.value)
            if pid:
                break
        if pid is None and lib.cfg.search.cache_discoveries and rec.identifiers:
            pid = lib.registry.upsert_paper(rec, f"search:{rec.source}").paper_id
            lib.registry.record_observation(
                f"discovered:{run_id}:{_record_key(rec)}",
                action=Action.DISCOVERED.value,
                paper_id=pid,
                source_url=rec.source_url,
            )
        else:
            known += 1 if pid else 0
            if pid and (dates := dates_of_record(rec)):
                lib.registry.record_dates(
                    pid, rec.source, dates
                )  # a known paper still learns dates
        r["paper_id"] = pid
        paper = (lib.registry.get_paper(pid) if pid else None) or {}
        r["in_library"] = any(v.get("digest") for v in paper.get("versions", []))
        r["first_public_date"] = paper.get("first_public_date")
        r["first_public_precision"] = paper.get("first_public_precision")
    return sum(1 for r in results if r["in_library"])


async def get_related_papers(
    lib: Library,
    id_or_alias: str,
    relation: str = "references",
    limit: int = 20,
    provider: str = "openalex",
) -> dict[str, Any]:
    """Depth-1 citation neighbours. ``references`` = what the paper cites; ``citations`` = who
    cites it. Results are provider metadata with provenance, not archived papers."""
    from .search.base import ProviderError

    if relation not in ("references", "citations"):
        raise LibraryError("invalid_argument", "relation must be 'references' or 'citations'")
    if provider not in ("openalex", "semantic_scholar"):
        raise LibraryError("invalid_argument", "provider must be openalex or semantic_scholar")
    limit = max(1, min(limit, lib.cfg.search.max_results_per_source))
    try:
        paper_id = _resolve_paper_id(lib, id_or_alias)
        paper = lib.registry.get_paper(paper_id) or {}
        ns, values = next(iter(paper["identifiers"].items()))
        ident = PaperIdentifier(namespace=Namespace(ns), value=values[0])
        # prefer a strong, provider-friendly identifier when the paper has several
        for pref in ("doi", "arxiv", "openalex", "s2"):
            if pref in paper["identifiers"]:
                ident = PaperIdentifier(
                    namespace=Namespace(pref), value=paper["identifiers"][pref][0]
                )
                break
    except LibraryError:
        ident = _parse(id_or_alias)  # not in the library yet: ask the provider directly
    prov = _agent_provider(lib, provider)
    assert prov is not None  # the name was checked above
    try:
        page = await _bounded(lib, provider, lambda: prov.related(ident, relation, limit))
    except ProviderError as e:
        raise LibraryError("provider_error", redact(str(e))) from e
    finally:
        await prov.aclose()
    results = []
    for r in page.records:
        d = r.model_dump(mode="json")
        d["paper_id"] = next(
            (
                pid
                for i in d["identifiers"]
                if (pid := lib.registry.resolve_paper(i["namespace"], i["value"]))
            ),
            None,
        )
        results.append(d)
    return {
        "relation": relation,
        "of": str(ident),
        "provider": provider,
        "results": results,
        "note": "depth-1 neighbours reported by the provider; not archived until fetched",
    }
