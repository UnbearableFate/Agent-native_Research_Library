"""Index archived PDFs through the RAGFlow ingest pipeline.

Handlers are idempotent and crash-safe: every external side effect is recorded in the
registry *before* the next step depends on it, and remote documents carry a deterministic
name so an ambiguous upload can be reconciled by lookup instead of re-uploaded.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any, BinaryIO

from . import novelty, search_index
from .errors import DatasetNotOurs, LibraryMoved
from .identifiers import safe_filename_component
from .library import FingerprintMismatch, Library, LibraryError, fingerprint_digest
from .ragflow import RagflowError, RemoteDoc
from .schemas import (
    VersionState,
    utcnow,
)
from .storage import hash_stream

log = logging.getLogger("research_library.ingest")


# -- handler outcomes ---------------------------------------------------------------
class Retry(Exception):
    """Transient failure: try again later (counts against ``max_attempts``)."""

    def __init__(self, code: str, message: str, delay_s: float = 30.0) -> None:
        super().__init__(message)
        self.code = code
        self.delay_s = delay_s


class Outage(Exception):
    """A local dependency (embedding service or RAGFlow) is down or restarting:
    not the paper's fault.

    Retried with capped exponential backoff and a much larger budget than ``Retry``
    (``library.outage_max_attempts``), counted apart from the job's attempts (an outage refunds
    its attempt), so a restart or a long outage never parks a job or spends its ``Retry``
    budget.
    """

    def __init__(self, code: str, message: str, delay_s: float = 30.0) -> None:
        super().__init__(message)
        self.code = code
        self.delay_s = delay_s


class Permanent(Exception):
    """Do not retry until an operator fixes something and requeues manually."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class LeaseLost(Exception):
    """This attempt no longer owns the job (another worker took it over): stop, change nothing."""


def _check_lease(job: dict[str, Any]) -> None:
    guard = job.get("_lease")
    if guard is not None:
        guard.check()


class Reschedule(Exception):
    """Not an error: the work is in progress elsewhere (e.g. RAGFlow is parsing)."""

    def __init__(self, delay_s: float, note: str = "") -> None:
        super().__init__(note)
        self.delay_s = delay_s


def remote_filename(version_id: str) -> str:
    """Deterministic RAGFlow document name for a version (used for crash reconciliation)."""
    return f"v-{safe_filename_component(version_id)}.pdf"


# -- fetch -------------------------------------------------------------------------------
def _upd(reg: Any, row_id: int, **fields: Any) -> None:
    try:
        reg.update_index_document(row_id, **fields)
    except LookupError as e:  # reindex dropped the row while this job ran: start over cleanly
        raise Retry("index_row_missing", str(e), 5.0) from e


def _archived_pdf(lib: Library, version: dict[str, Any]) -> BinaryIO:
    """The archived PDF, open at its start and checked against the version's digest: the bytes
    hashed are the bytes uploaded, so a retry never indexes other bytes under a pinned version."""
    try:
        f = lib.archive.pdf_path(version["digest"]).open("rb")
    except OSError as e:
        raise Permanent("artifact_missing", "the archived PDF is missing") from e
    if hash_stream(f) != version["digest"]:
        f.close()
        raise Permanent("artifact_corrupt", "the archived PDF no longer matches its digest")
    f.seek(0)
    return f


def handle_index(lib: Library, job: dict[str, Any]) -> dict[str, Any]:
    p = job["payload"]
    reg = lib.registry
    version = reg.get_version(p["version_id"])
    if version is None or not version.get("path"):
        raise Permanent("no_archived_pdf", f"version {p['version_id']} has no archived PDF")
    dataset_name = p["dataset"]
    # While a parse is in flight we only poll RAGFlow: the (embedding) fingerprint was checked at
    # upload/parse-start and is checked again before the document is marked indexed. Re-checking
    # the embedding service on every poll would turn a restart mid-parse into job failures.
    ds = reg.get_dataset(dataset_name)
    polling = ds is not None and any(
        d["dataset_name"] == dataset_name and d["state"] == "parsing"
        for d in reg.index_documents_for_version(version["version_id"])
    )
    if not polling or ds is None:
        try:
            ds = lib.ensure_dataset(dataset_name)
        except LibraryMoved:
            raise
        except (FingerprintMismatch, DatasetNotOurs) as e:
            raise Permanent(e.code, e.message) from e
        except LibraryError as e:
            raise Outage(e.code, e.message, 60.0) from e
        except RagflowError as e:
            if e.retryable:
                raise Outage("ragflow_error", str(e), 30.0) from e
            raise Permanent("ragflow_rejected", str(e)) from e
    rf = lib.ragflow()
    row = reg.ensure_index_document(
        version["version_id"],
        dataset_name,
        ds["fingerprint_id"],
        remote_filename(version["version_id"]),
    )
    if row["state"] == "indexed":
        return {"state": "indexed", "ragflow_doc_id": row["ragflow_doc_id"]}
    if row["state"] == "parse_failed":
        raise Permanent(
            "parse_failed", row.get("error") or "parse failed earlier; requeue to retry"
        )

    primary = dataset_name == lib.cfg.ragflow.primary_dataset

    def vstate(state: VersionState) -> None:
        # versions.state describes the primary index; building a secondary dataset must not
        # regress an already-indexed version
        if primary:
            reg.set_version_state(version["version_id"], state)

    try:
        # 1. upload (or adopt a document uploaded before a crash)
        if not row["ragflow_doc_id"]:
            _check_lease(job)
            remote = rf.find_document_by_name(ds["ragflow_id"], row["doc_filename"])
            if remote is None:
                with _archived_pdf(lib, version) as f:
                    remote = rf.upload_document(ds["ragflow_id"], f, row["doc_filename"])
            _upd(reg, row["id"], ragflow_doc_id=remote.id, state="uploaded")
            vstate(VersionState.UPLOADED)
            row = {**row, "ragflow_doc_id": remote.id, "state": "uploaded"}
            _set_remote_metadata(lib, ds["ragflow_id"], remote.id, version)

        remote = rf.get_document(ds["ragflow_id"], row["ragflow_doc_id"])
        if remote is None:
            # Remote document vanished (manual deletion?): forget it and start over.
            _upd(reg, row["id"], ragflow_doc_id=None, state="uploading")
            raise Retry("remote_document_missing", "document missing in RAGFlow; re-uploading", 5.0)

        # 2. start parsing exactly once. UNSTART (fresh upload) and FAILED/STOPPED (operator
        #    retry) need a start; anything already queued/running/done just gets polled, so a
        #    crash between "start" and our DB write can never start a second parse.
        if row["state"] == "uploaded":
            _check_lease(job)
            empty_done = remote.done and remote.chunk_count <= 0  # operator retry of empty_parse
            if remote.ingestion_status in ("UNSTART", "FAILED", "STOPPED") or empty_done:
                rf.start_parse(ds["ragflow_id"], remote.id)
            _upd(reg, row["id"], state="parsing", parse_started_at=utcnow(), running_since=None)
            vstate(VersionState.PARSING)
            raise Reschedule(lib.cfg.ragflow.poll_interval_s, "parse started")

        # 3. poll
        return _poll(lib, row, remote, version, ds, primary)
    except RagflowError as e:
        if e.retryable:
            raise Outage("ragflow_error", str(e), 30.0) from e
        raise Permanent("ragflow_rejected", str(e)) from e


def _set_remote_metadata(lib: Library, ds_id: str, doc_id: str, version: dict[str, Any]) -> None:
    paper = lib.registry.get_paper(version["paper_id"]) or {}
    meta = {
        "paper_id": version["paper_id"],
        "version_id": version["version_id"],
        "source": version["source"],
        "version_label": version["version_label"],
    }
    for ns, vals in (paper.get("identifiers") or {}).items():
        meta[f"id_{ns}"] = vals[0]
    if paper.get("title"):
        meta["title"] = paper["title"]
    if paper.get("year"):
        meta["year"] = str(paper["year"])
    try:
        lib.ragflow().set_meta_fields(ds_id, doc_id, meta)
    except RagflowError as e:  # metadata is an index convenience; the registry stays authoritative
        log.warning("could not set remote metadata for %s: %s", doc_id, e)


def _poll(
    lib: Library,
    row: dict[str, Any],
    remote: RemoteDoc,
    version: dict[str, Any],
    ds: dict[str, Any],
    primary: bool = True,
) -> dict[str, Any]:
    reg = lib.registry
    cfg = lib.cfg.ragflow

    def vstate(state: VersionState) -> None:
        if primary:
            reg.set_version_state(version["version_id"], state)

    if remote.failed:
        msg = remote.progress_msg or remote.ingestion_status
        _upd(
            reg,
            row["id"],
            state="parse_failed",
            error=msg,
            parse_finished_at=utcnow(),
            parse_failures=(row.get("parse_failures") or 0) + 1,
        )
        vstate(VersionState.PARSE_FAILED)
        raise Permanent("parse_failed", msg)
    if remote.done:
        if remote.chunk_count <= 0:
            _upd(
                reg,
                row["id"],
                state="parse_failed",
                error="parser produced no chunks",
                chunk_count=0,
                parse_finished_at=utcnow(),
                parse_failures=(row.get("parse_failures") or 0) + 1,
            )
            vstate(VersionState.PARSE_FAILED)
            raise Permanent("empty_parse", "parsing completed with zero chunks")
        try:
            lib.ensure_dataset(row["dataset_name"])  # fingerprint + drift check, once, at the end
        except LibraryMoved:
            raise
        except (FingerprintMismatch, DatasetNotOurs) as e:
            raise Permanent(e.code, e.message) from e
        except LibraryError as e:
            raise Outage(e.code, e.message, 60.0) from e
        _probe(lib, ds, remote)
        _upd(
            reg,
            row["id"],
            state="indexed",
            chunk_count=remote.chunk_count,
            error=None,
            parse_finished_at=utcnow(),
        )
        vstate(VersionState.INDEXED)
        search_index.add_document(lib, remote.id)  # never raises
        novelty.verify_pending_for_version(lib, row["version_id"])  # never raises
        return {
            "state": "indexed",
            "ragflow_doc_id": remote.id,
            "chunk_count": remote.chunk_count,
            "tokens": remote.token_count,
        }

    def age(ts: str) -> float:
        return (
            datetime.now(UTC) - datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        ).total_seconds()

    running = row.get("running_since")
    if remote.ingestion_status == "RUNNING" and not running:
        running = utcnow()  # the parse clock starts when the parser actually takes the document
        _upd(reg, row["id"], running_since=running)
    elif running and remote.ingestion_status != "RUNNING":
        # back in line (RAGFlow restarted the task): the active-parse clock starts over
        running = None
        _upd(reg, row["id"], running_since=None)

    def fail_queue(code: str, error: str, detail: str) -> None:
        """A verdict about the queue, not the document: the row goes back to ``uploaded`` so that a
        later attempt (reindex or manual retry) polls it again
        with a fresh clock and starts the parse if RAGFlow lost it. Not a strike against it."""
        _upd(
            reg, row["id"], state="uploaded", error=error, parse_started_at=None, running_since=None
        )
        vstate(VersionState.UPLOADED)
        raise Permanent(code, detail)

    if running:
        if age(running) > cfg.max_parse_seconds:
            _upd(
                reg,
                row["id"],
                state="parse_failed",
                error=f"parse exceeded {cfg.max_parse_seconds}s",
                parse_failures=(row.get("parse_failures") or 0) + 1,
            )
            vstate(VersionState.PARSE_FAILED)
            raise Permanent(
                "parse_timeout", f"still {remote.ingestion_status} after {int(age(running))}s"
            )
    else:
        waited = age(row["parse_started_at"]) if row.get("parse_started_at") else 0.0
        if waited > cfg.max_queue_wait_seconds:
            # absolute per-document bound: a task lost by RAGFlow never starts, however busy the
            # rest of the queue is (and a document may also be waiting behind other homes' work)
            fail_queue(
                "parse_never_started",
                f"waited {int(waited)}s without the parser taking the document",
                f"{remote.ingestion_status}: never started within {cfg.max_queue_wait_seconds}s "
                "(a retry waits again, starts the parse if RAGFlow has dropped it and takes the "
                "result if it has finished since; delete the document in RAGFlow only if it still "
                "waits there after that)",
            )
        elif waited > cfg.max_queue_stall_seconds and _parser_idle(lib, reg, row, cfg, age):
            fail_queue(
                "parse_queue_stalled",
                f"parse queue made no progress for {cfg.max_queue_stall_seconds}s",
                f"{remote.ingestion_status}: the parser started and finished nothing for "
                f"{int(waited)}s",
            )
    raise Reschedule(cfg.poll_interval_s, f"{remote.ingestion_status} {remote.progress:.0%}")


def _parser_idle(
    lib: Library,
    reg: Any,
    row: dict[str, Any],
    cfg: Any,
    age: Any,
) -> bool:
    """True when nothing suggests the parser is working: no parser event of this library within the
    stall window *and* RAGFlow's own record of its parser shows no activity in that window either
    (another dataset or another library home may be using the shared parser; the registry cannot
    see that). RAGFlow's side is a timestamp of the latest finished or running task, not a snapshot,
    so the instant between two tasks of a busy parser does not look idle."""
    marks = [m for m in (row.get("parse_started_at"), reg.parse_activity_since()) if m]
    if marks and age(max(marks)) <= cfg.max_queue_stall_seconds:
        return False
    try:
        last = lib.ragflow().latest_parser_activity(reg.timed_out_remote_ids())
    except RagflowError:
        return False  # cannot tell: do not fail a document on a guess
    return last is None or time.time() - last > cfg.max_queue_stall_seconds


def _probe(lib: Library, ds: dict[str, Any], remote: RemoteDoc) -> None:
    """Mark a document indexed only after a real retrieval restricted to it returns evidence."""
    rf = lib.ragflow()
    chunks, _ = rf.list_chunks(ds["ragflow_id"], remote.id, page_size=1)
    if not chunks:
        raise Outage("probe_no_chunks", "no chunks listed yet", 10.0)
    text = (chunks[0].get("content") or "")[:300].strip()
    if not text:
        return
    from .retrieval import dense_question  # local import: retrieval depends on this layer

    data = rf.retrieve(
        dense_question(text),
        [ds["ragflow_id"]],
        page_size=1,
        keywords_similarity_weight=0.0,
        document_ids=[remote.id],
    )
    if not data.get("chunks"):
        raise Outage("probe_empty", "retrieval probe returned no results yet", 15.0)


__all__ = [
    "Outage",
    "Permanent",
    "Reschedule",
    "Retry",
    "fingerprint_digest",
    "handle_index",
]
