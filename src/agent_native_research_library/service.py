"""Service methods shared by the CLI and the MCP server (one implementation, two front ends)."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Iterable
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from . import annotations as notes
from . import dossiers, native_text, search_index
from .labels import optional_task_label
from .library import Library, LibraryError, dataset_owner
from .registry import filesystem_type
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


def known_failure(code: str | None, strikes: int) -> bool:
    """Is a permanently failed index job one that retrying will not fix?

    Not for a transient cause (dependency outage, a parser queue verdict). A parse verdict
    (``parse_failed``, ``empty_parse``, ``parse_timeout``) counts only once it has happened twice:
    the first may have been the parser being down, and one retry is cheap. Every verdict leaves a
    strike on its document, so a verdict with none lost its document, and the count with it, to a
    lost index: it is not taken for a first failure. Anything else that is permanent stays out
    until known failures are retried on purpose."""
    if code in TRANSIENT_INDEX_ERRORS:
        return False
    if code in PARSE_VERDICT_ERRORS:
        return strikes != 1
    return True


def index_facts(
    lib: Library, version_ids: Iterable[str], conn: sqlite3.Connection | None = None
) -> dict[str, dict[str, Any]]:
    """Per known version, in one read (of the caller's snapshot ``conn``, if given): its ``state``
    and ``digest``, the job of its primary index (``job_id``, ``job_state``, ``error_code``,
    ``error``) and its parse ``strikes``.

    ``stage`` says where the primary index of an archived PDF stands: ``indexed`` (an indexed
    document exists; ``versions.state`` alone outlives a lost index), ``failed`` (the job failed
    for good), ``in_progress`` (a job is on its way) or ``not_queued`` (no job will index it: an
    operator ``reindex``). Anything else is ``not_applicable``. ``retryable`` marks a failure
    that ``retry_index`` takes without ``known_failures``. A snapshot for reporting: the retry
    itself decides again when it writes."""
    with lib.registry.read() if conn is None else nullcontext(conn) as c:
        rows = c.execute(
            "SELECT v.version_id, v.state, v.digest, v.media_type, j.job_id, "
            "j.state AS job_state, j.error_code, j.error, COALESCE((SELECT MAX(d.parse_failures) "
            "FROM index_documents d WHERE d.version_id=v.version_id AND d.dataset_name=?1),0) "
            "AS strikes, EXISTS(SELECT 1 FROM index_documents d WHERE d.version_id=v.version_id "
            "AND d.dataset_name=?1 AND d.state='indexed') AS indexed FROM versions v "
            # shared jobs only, through the job_retry index
            "LEFT JOIN jobs j ON ifnull(j.owner_uid,-1)=-1 AND j.idempotency_key="
            "'index:'||v.version_id||':'||?1 WHERE v.version_id IN (SELECT value FROM json_each(?2))",
            (lib.cfg.ragflow.primary_dataset, json.dumps(list(version_ids))),
        ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        f = dict(r)
        f["stage"] = (
            "not_applicable"
            if not lib.cfg.ragflow.enabled
            or not f["digest"]
            or f["media_type"] != "application/pdf"
            else "indexed"
            if f["indexed"]
            else "failed"
            if f["job_state"] == JobState.PERMANENT_FAILURE.value
            else "in_progress"
            if f["job_state"]
            in (JobState.QUEUED.value, JobState.LEASED.value, JobState.RETRY_WAIT.value)
            else "not_queued"
        )
        f["retryable"] = f["stage"] == "failed" and not known_failure(f["error_code"], f["strikes"])
        out[f["version_id"]] = f
    return out


def scoped_event_id(
    lib: Library, base: str, project: str | None, agent: str | None, task_id: str | None
) -> str:
    """Preserve published event IDs while distinguishing further tasks on the same source."""
    scope = (project, agent, task_id)
    with lib.registry.read() as c:
        if c.execute(
            "SELECT 1 FROM observations WHERE owner_uid=anrl_uid() AND event_id=? AND project IS ? AND agent IS ? AND task_id IS ?",
            (base, *scope),
        ).fetchone():
            return base
    suffix = hashlib.blake2b(json.dumps([base, *scope]).encode(), digest_size=12).hexdigest()
    # Keep the source prefix, but fit record_access's 300-character limit even for long DOIs.
    return f"{base[:275]}:{suffix}"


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
        scoped_event_id(lib, f"fetched:import:{digest}:{project or ''}", project, agent, task_id),
        action=Action.FETCHED.value,
        paper_id=out_id.paper_id,
        version_id=vid,
        project=project,
        agent=agent,
        task_id=task_id,
    )
    native, _ = native_text.enqueue(lib, vid, project=project)
    ds = lib.cfg.ragflow.primary_dataset
    job = None
    if lib.cfg.ragflow.enabled:
        job, _ = reg.enqueue_job(
            "index", f"index:{vid}:{ds}", {"version_id": vid, "dataset": ds}, project=project
        )
    return {
        "paper_id": out_id.paper_id,
        "version_id": vid,
        "digest": digest,
        "local_path": str(archived),
        "native_job_id": native["job_id"],
        "index_job_id": job["job_id"] if job else None,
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
        meta = v.pop("metadata", {})
        if "source_kind" in meta:
            v["source_urls"] = list(
                dict.fromkeys(url for url in [v["source_url"], *meta.get("source_urls", [])] if url)
            )
            for field, public in (
                ("published_at", "published_at"),
                ("updated_at", "source_updated_at"),
            ):
                if field in meta:
                    v[public] = meta[field]
                    v[public + "_source"] = (
                        meta.get(field + "_source") or meta.get("date_source") or v["source_url"]
                    )
    paper["annotations"] = notes.notes_for_paper(lib, paper_id)
    paper["dossiers"] = dossiers.dossiers_citing(lib, paper_id)  # references, never evidence
    obs = lib.registry.observations_for(paper_id)
    paper["observations"] = [
        {
            k: o[k]
            for k in (
                "owner_uid",
                "action",
                "read_scope",
                "project",
                "agent",
                "locator",
                "observed_at",
            )
        }
        for o in obs
    ][-20:]
    return paper


def _resolve_paper_id(lib: Library, id_or_alias: str) -> str:
    return lib.resolve_paper_id(id_or_alias)


def status(lib: Library, job_or_version_id: str) -> dict[str, Any]:
    job = lib.registry.get_job(job_or_version_id)
    if job is None:
        v = lib.registry.get_version(job_or_version_id)
        if v is None:
            raise LibraryError("not_found", f"unknown job or version {job_or_version_id}")
        return _version_status(lib, v)
    out = {
        key: job[key]
        for key in (
            "job_id",
            "owner_uid",
            "type",
            "state",
            "attempts",
            "outages",
            "next_run",
            "error_code",
            "error",
            "result",
        )
    }
    if job["state"] not in (JobState.QUEUED.value, JobState.RETRY_WAIT.value):
        out["next_run"] = None  # only a waiting job runs again by itself
    vid = (job["result"] or {}).get("version_id") or job["payload"].get("version_id")
    v = lib.registry.get_version(vid) if vid else None
    if v is not None:
        # ``result`` is this job's receipt as it finished; this is its version as it is now
        out["version"] = _version_status(lib, v)
    return out


def _version_status(lib: Library, v: dict[str, Any]) -> dict[str, Any]:
    vid = v["version_id"]
    out = {
        "version_id": vid,
        "state": v["state"],
        "access_state": v["access_state"],
        "integrity": v["integrity"],
        "native": native_text.status(lib, v),
        "index": [
            {
                "dataset": d["dataset_name"],
                "state": d["state"],
                "error": d["error"],
                "chunk_count": d["chunk_count"],
                "ragflow_doc_id": d["ragflow_doc_id"],
            }
            for d in lib.registry.index_documents_for_version(vid)
        ],
    }
    f = index_facts(lib, [vid])[vid]
    if f["stage"] != "not_applicable":
        keys = ("stage", "job_id", "job_state", "error_code", "error", "strikes")
        job = {k: f[k] for k in keys}
        if f["error_code"] == "parse_never_started" and f["stage"] == "failed":
            job["next_action"] = (
                f'retry_index(["{vid}"]) waits again, starts the parse if RAGFlow has dropped it and '
                "takes the result if it has finished since. If that fails the same way and RAGFlow "
                "still shows the document as waiting, an operator deletes it there (its "
                f"ragflow_doc_id in {lib.cfg.ragflow.primary_dataset} is above) before the next "
                "retry, which then uploads it again"
            )
        elif f["retryable"]:
            job["next_action"] = f'retry_index(["{vid}"]) requeues it'
        elif f["stage"] == "failed":
            job["next_action"] = (
                "it failed twice, or for a cause a retry does not fix: "
                f'retry_index(["{vid}"], known_failures=true) only after the cause is fixed'
            )
        elif f["stage"] == "not_queued":
            job["next_action"] = "`research-library reindex` (an operator step)"
        out["index_job"] = job
    return out


def retry_job(
    lib: Library, job_id: str, *, force: bool = False, known_failures: bool = True
) -> dict[str, Any]:
    """Manual retry of a permanently failed job (also resets a failed index document), in one
    registry transaction: the job as it is at that moment decides, and a refusal changes nothing.

    ``force`` also takes an index job that is still *waiting* (``retry_wait``) and restarts it from
    the upload step with a fresh clock. For a document RAGFlow shows as UNSTART, FAILED or STOPPED
    that restarts the parse. It cannot restart a task RAGFlow itself holds as SCHEDULED, CREATED or
    STOPPING (v1.1.0 refuses a parse for those): remove the document in RAGFlow first, and the
    retry re-uploads it. A job a worker holds right now is never touched. Without
    ``known_failures`` (the rule for agents) an index job that ``known_failure`` names is refused
    as ``known_failure``."""
    now = utcnow()
    with lib.registry.write() as c:
        job = c.execute(
            "SELECT owner_uid, type, state, error_code, payload_json FROM jobs WHERE job_id=?",
            (job_id,),
        ).fetchone()
        if job is None:
            raise LibraryError("not_found", f"unknown job {job_id}")
        if job["owner_uid"] not in (None, lib.actor_uid):
            raise LibraryError("not_retryable", "Only the submitter can retry this import")
        if job["type"] == "fetch":
            raise LibraryError(
                "not_retryable", "remote fetching has been retired; submit archived material"
            )
        if job["type"] == "index" and not lib.cfg.ragflow.enabled:
            raise LibraryError("not_retryable", "RAGFlow disabled by configuration")
        waiting_too = force and job["type"] == "index"
        states = ("permanent_failure", "retry_wait") if waiting_too else ("permanent_failure",)
        if job["state"] == JobState.LEASED.value:
            raise LibraryError("not_retryable", "a worker holds this job right now")
        if job["state"] not in states:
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
            payload = json.loads(job["payload_json"])
            vid, dataset = payload["version_id"], payload.get("dataset")
            docs = c.execute(  # another dataset's in-flight parse is not this job's
                "SELECT id, state, parse_failures FROM index_documents WHERE version_id=?1 "
                "AND (?2 IS NULL OR dataset_name=?2)",
                (vid, dataset),
            ).fetchall()
            strikes = max((d["parse_failures"] for d in docs), default=0)
            if not known_failures and known_failure(job["error_code"], strikes):
                raise LibraryError(
                    "known_failure", "it failed twice, or for a cause a retry does not fix"
                )
            stale = ("parse_failed", "parsing") if force else ("parse_failed",)
            for d in docs:
                if d["state"] in stale:
                    c.execute(
                        "UPDATE index_documents SET state='uploaded', error=NULL, "
                        "parse_started_at=NULL, running_since=NULL, updated_at=? WHERE id=?",
                        (now, d["id"]),
                    )
                    c.execute(
                        "UPDATE versions SET state=?, updated_at=? WHERE version_id=?",
                        (VersionState.UPLOADED.value, now, vid),
                    )
        c.execute(
            "UPDATE jobs SET state='queued', attempts=0, outages=0, error_code=NULL, error=NULL, "
            "next_run=?, updated_at=? WHERE job_id=?",
            (now, now, job_id),
        )
    return {"job_id": job_id, "state": JobState.QUEUED.value}


def retry_index(
    lib: Library, version_ids: Iterable[str], *, known_failures: bool = False
) -> dict[str, Any]:
    """Requeue the failed index job of each version, as ``retry`` does for one job.

    One outcome per version, never an error for one of them: ``requeued``, or why it was left
    alone: its stage when the job did not fail (``indexed``, ``in_progress``, ``not_queued``,
    ``not_applicable``: see ``index_facts``), ``unknown_version``, or what ``retry_job`` found
    as it wrote: ``known_failure`` (it failed twice, or for a cause a retry does not fix: taken
    only with ``known_failures``, after the cause is fixed) or ``not_retryable`` (the job is no
    longer a failure: another caller or a worker has it)."""
    ids = list(dict.fromkeys(version_ids))
    facts = index_facts(lib, ids)
    items = []
    for vid in ids:
        f = facts.get(vid)
        if f is None:
            outcome = "unknown_version"
        elif f["stage"] != "failed":
            outcome = f["stage"]
        else:
            try:
                retry_job(lib, f["job_id"], known_failures=known_failures)
                outcome = "requeued"
            except LibraryError as e:
                if e.code not in ("known_failure", "not_retryable"):
                    raise
                outcome = e.code
        items.append({"version_id": vid, "job_id": f["job_id"] if f else None, "outcome": outcome})
    counts = Counter(i["outcome"] for i in items)
    return {"requeued": counts.pop("requeued", 0), "skipped": dict(counts), "items": items}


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
        raise LibraryError(
            "invalid_argument",
            f"{e}; actions: {', '.join(Action)}; scopes: {', '.join(ReadScope)}",
        ) from e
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
    try:
        paper_id = lib.resolve_paper_id(identifier)
    except LibraryError:  # not in the library, or no identifier: kept as the caller wrote it
        paper_id = None
    if act is Action.READ and sc is ReadScope.UNKNOWN and locator is None:
        pass  # allowed: caller says "read" but cannot say how much; stays 'unknown'
    new = lib.registry.record_observation(
        event_id,
        action=act.value,
        read_scope=sc.value,
        paper_id=paper_id,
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

    from .acquisition.policy import capabilities

    managed = capabilities(lib)
    add(
        "acquisition",
        "ok" if managed["state"] in ("configured", "absent") else "warn",
        json.dumps(managed),
    )
    # which library this is (ADR 0011 D9)
    reg = lib.registry
    add(
        "library",
        "ok",
        f"config={cfg.config_file or '(built-in defaults)'} home={cfg.home} "
        f"dataset={cfg.ragflow.primary_dataset} library_id={reg.library_id()} uid={lib.actor_uid}",
        config_file=str(cfg.config_file) if cfg.config_file else None,
        home=str(cfg.home),
        dataset=cfg.ragflow.primary_dataset,
        library_id=reg.library_id(),
        actor=lib.actor(),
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
    if not cfg.ragflow.enabled:
        add("ragflow", "ok", "disabled; local PDF search only")
        if cfg.native.directml_python:
            add(
                "parser",
                "ok" if cfg.native.directml_python.is_file() else "fail",
                "PDFium + DirectML OCR configured (verify with a scanned PDF)",
            )
        else:
            add("parser", "ok", "PDFium")
    else:
        # secrets (names only, never values)
        env = cfg.ragflow.api_key_env
        add(
            f"secret:{env}",
            "ok" if cfg.secret(env) else "fail",
            "set" if cfg.secret(env) else "not set",
        )
        env = cfg.embedding.api_key_env
        try:
            lib.check_embedding_key()
            add(f"secret:{env}", "ok", "set" if cfg.secret(env) else "not set, and not needed")
        except LibraryError as e:
            add(f"secret:{env}", "fail" if e.code == "missing_secret" else "warn", e.message)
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
                            "fingerprint",
                            "ok",
                            f"stored fingerprint matches ({cur['fingerprint_id']})",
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
    add("search_index", *_search_index_check(lib))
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


def _search_index_check(lib: Library) -> tuple[str, str]:
    """How far the local search index is behind the library."""
    s = search_index.status(lib)
    if s["status"] != "ok":
        return "warn", f"{s['reason']}: a worker builds it, or run `search-index sync`"
    behind = s["papers"] - s["papers_indexed"] or s["documents"] - s["documents_indexed"]
    if lib.cfg.ragflow.enabled:
        behind = behind or s["papers"] - s["paper_vectors"]
    return "warn" if behind else "ok", (
        f"papers {s['papers_indexed']}/{s['papers']} (vectors {s['paper_vectors']}), "
        f"parsed documents {s['documents_indexed']}/{s['documents']}, "
        f"native-only PDFs {s['native_only_pdfs']}"
    )


__all__ = [
    "doctor",
    "get_paper",
    "import_pdf",
    "index_facts",
    "known_failure",
    "record_access",
    "retry_index",
    "retry_job",
    "status",
]
