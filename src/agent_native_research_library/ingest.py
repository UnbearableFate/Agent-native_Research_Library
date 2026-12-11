"""Job handlers: ``fetch`` (resolve -> download -> archive) and ``index`` (RAGFlow ingest).

Handlers are idempotent and crash-safe: every external side effect is recorded in the
registry *before* the next step depends on it, and remote documents carry a deterministic
name so an ambiguous upload can be reconciled by lookup instead of re-uploaded.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from . import novelty
from .download import DownloadError, download_pdf
from .errors import DatasetNotOurs, LibraryMoved
from .identifiers import safe_filename_component
from .library import FingerprintMismatch, Library, LibraryError, fingerprint_digest
from .ragflow import RagflowError, RemoteDoc
from .schemas import (
    Namespace,
    PaperIdentifier,
    PaperRecord,
    VersionState,
    utcnow,
)
from .search.arxiv import ArxivProvider
from .search.base import ProviderError, wait_deadline
from .search.crossref import CrossrefProvider
from .search.openalex import OpenAlexProvider
from .search.semantic_scholar import SemanticScholarProvider
from .search.unpaywall import best_oa_pdf

log = logging.getLogger("research_library.ingest")


# -- handler outcomes ---------------------------------------------------------------
class Retry(Exception):
    """Transient failure: try again later (counts against ``max_attempts``)."""

    def __init__(self, code: str, message: str, delay_s: float = 30.0) -> None:
        super().__init__(message)
        self.code = code
        self.delay_s = delay_s


class Outage(Exception):
    """A dependency (embedding service, RAGFlow, a paused metadata provider) is down or restarting:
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


@dataclass(frozen=True)
class Resolved:
    record: PaperRecord
    source: str  # versions.source
    label: str  # versions.version_label
    pdf_url: str | None  # None => no legal PDF known: metadata only
    trusted_url: bool = False  # pdf_url was reported by a metadata provider, not typed by a caller
    alt_urls: tuple[str, ...] = ()  # further legal OA locations tried if pdf_url cannot be read


def remote_filename(version_id: str) -> str:
    """Deterministic RAGFlow document name for a version (used for crash reconciliation)."""
    return f"v-{safe_filename_component(version_id)}.pdf"


# -- fetch -------------------------------------------------------------------------------
def resolve_for_fetch(lib: Library, ident: PaperIdentifier, url: str | None) -> Resolved:
    if ident.namespace is Namespace.ARXIV:
        provider = ArxivProvider(contact=lib.cfg.library.contact)
        try:
            rec = lib.run(_resolve_and_close(provider, ident))
        except ProviderError as e:
            if e.code == "not_found":
                raise Permanent("not_found", str(e)) from e
            raise Retry(e.code, str(e), e.retry_after or 60.0) from e
        label = rec.version or ident.version or "unversioned"
        pdf = f"https://arxiv.org/pdf/{ident.value}{label if label != 'unversioned' else ''}"
        return Resolved(rec, "arxiv", label, pdf)
    if ident.namespace is Namespace.OPENREVIEW:
        rec = PaperRecord(
            identifiers=[PaperIdentifier(namespace=Namespace.OPENREVIEW, value=ident.value)],
            source="openreview",
            source_url=f"https://openreview.net/forum?id={ident.value}",
            version=ident.version,
        )
        return Resolved(
            rec,
            "openreview",
            "unversioned",  # the URL below serves the current revision, whatever was requested
            f"https://openreview.net/pdf?id={ident.value}",
        )
    if ident.namespace is Namespace.URL:
        rec = PaperRecord(identifiers=[ident], source="url", source_url=ident.value)
        return Resolved(rec, "url", "unversioned", ident.value)
    if ident.namespace in (Namespace.DOI, Namespace.OPENALEX, Namespace.S2):
        return _resolve_via_metadata(lib, ident)
    raise Permanent(
        "unsupported_identifier", f"{ident.namespace.value} identifiers cannot be fetched yet"
    )


# Longest the worker waits for a paused metadata provider (the shared queue, a Retry-After)
# before it puts the fetch back in the queue (ADR 0011 D10).
RESOLVE_WAIT_S = 60.0
# Back-off for an OpenAlex that says its budget is spent (HTTP 402): it answers again only when
# the budget renews, so the fetch waits at the outage back-off's cap.
BUDGET_WAIT_S = 600.0


def _resolve_via_metadata(lib: Library, ident: PaperIdentifier) -> Resolved:
    """DOI / OpenAlex / S2 identifiers: resolve metadata, then look for a *legal* PDF location.

    Order: an arXiv alias in the metadata (canonical + versioned), the provider's own open-access
    link, then Unpaywall (only if a contact is configured). Otherwise metadata only: we never
    guess a location and never touch paywalls. A paused OpenAlex (refused, still paused by an
    earlier refusal, or out of budget) is waited for as an outage, at most ``RESOLVE_WAIT_S`` at
    a time: falling over to Crossref would archive metadata only, without OpenAlex's arXiv alias
    and open-access link, and holding the worker for the whole pause would stall every job
    behind this one.
    """
    contact = lib.cfg.library.contact
    if ident.namespace is Namespace.S2:
        providers: list[Any] = [SemanticScholarProvider()]
    else:
        providers = [OpenAlexProvider(contact=contact), CrossrefProvider(contact=contact)]
    rec: PaperRecord | None = None
    errors: list[ProviderError] = []
    for prov in providers:
        try:
            with wait_deadline(RESOLVE_WAIT_S):
                rec = lib.run(_resolve_and_close(prov, ident))
            break
        except ProviderError as e:
            if prov.name == "openalex" and e.code == "rate_limited":
                raise Outage("rate_limited", str(e), max(e.retry_after or 0.0, 60.0)) from e
            if prov.name == "openalex" and e.code == "budget_exhausted":
                raise Outage("budget_exhausted", str(e), BUDGET_WAIT_S) from e
            errors.append(e)
    if rec is None:
        # "unsupported" means *this provider cannot answer*; only a 404 from a provider that can
        # is a verdict. Any other failure (429/402/timeout/5xx/bad body) is transient: retry,
        # never freeze the fetch as permanently failed because one provider was throttled.
        transient = [e for e in errors if e.code not in ("not_found", "unsupported_identifier")]
        if transient:
            worst = max(transient, key=lambda e: e.retry_after or 0.0)
            raise Retry(worst.code, str(worst), worst.retry_after or 60.0) from worst
        if any(e.code == "not_found" for e in errors):
            raise Permanent("not_found", str(errors[0]))
        raise Permanent("unsupported_identifier", str(errors[0]) if errors else "no provider")
    arxiv = next((i for i in rec.identifiers if i.namespace is Namespace.ARXIV), None)
    if arxiv is not None:
        return resolve_for_fetch(lib, arxiv, None)
    pdf, lic = rec.pdf_url, rec.license
    alts: list[str] = []
    if ident.namespace is Namespace.DOI and contact:
        try:
            up_pdf, up_lic = lib.run(best_oa_pdf(ident.value, contact))
            if up_pdf and up_pdf != pdf:
                if pdf is None:
                    pdf, lic = up_pdf, lic or up_lic
                else:
                    alts.append(up_pdf)
        except ProviderError as e:
            log.info("unpaywall lookup failed for %s: %s", ident.value, e.code)
    if lic and not rec.license:
        rec = rec.model_copy(update={"license": lic})
    label = str((rec.extra or {}).get("version") or "unversioned")
    source = "doi" if ident.namespace is Namespace.DOI else rec.source
    return Resolved(rec, source, label, pdf, trusted_url=pdf is not None, alt_urls=tuple(alts))


async def _resolve_and_close(provider: Any, ident: PaperIdentifier) -> PaperRecord:
    try:
        return await provider.resolve(ident)
    finally:
        await provider.aclose()


def _record_arxiv_version_dates(lib: Library, paper_id: str, resolved: Resolved) -> None:
    """Dates of every arXiv version (OAI-PMH). A failure only leaves the dates unknown."""
    if resolved.source != "arxiv" or not lib.cfg.library.arxiv_version_dates:
        return
    arxiv = next((i for i in resolved.record.identifiers if i.namespace is Namespace.ARXIV), None)
    if arxiv is None:
        return
    provider = ArxivProvider(contact=lib.cfg.library.contact)
    try:
        dates = lib.run(_version_dates_and_close(provider, arxiv))
    except ProviderError as e:
        log.info("arXiv version dates unavailable for %s: %s", arxiv.value, e.code)
        return
    lib.registry.record_dates(paper_id, "arxiv", dates)


async def _version_dates_and_close(provider: ArxivProvider, ident: PaperIdentifier) -> Any:
    try:
        return await provider.version_dates(ident)
    finally:
        await provider.aclose()


def handle_fetch(lib: Library, job: dict[str, Any]) -> dict[str, Any]:
    p = job["payload"]
    ident = PaperIdentifier.model_validate(p["identifier"])
    reg = lib.registry
    resolved = resolve_for_fetch(lib, ident, p.get("url"))
    out = reg.upsert_paper(resolved.record, provenance=f"fetch:{resolved.source}")
    paper_id = out.paper_id
    _record_arxiv_version_dates(lib, paper_id, resolved)
    result: dict[str, Any] = {"paper_id": paper_id, "identity_conflicts": out.conflicts}

    existing = reg.find_version(paper_id, resolved.source, resolved.label)
    if existing and existing["digest"] and not p.get("refresh"):
        vid = existing["version_id"]  # already archived: reuse the cached bytes
        result.update(version_id=vid, cached=True)
    elif resolved.pdf_url is None:
        vid = reg.ensure_pending_version(
            paper_id,
            resolved.source,
            resolved.label,
            resolved.record.source_url,
            {"record": resolved.record.model_dump(mode="json")},
        )
        reg.mark_access_unavailable(vid, "no_legal_pdf_location_known")
        reg.record_observation(
            f"fetched:{job['job_id']}",
            action="fetched",
            paper_id=paper_id,
            version_id=vid,
            project=job.get("project"),
            agent=p.get("agent"),
            task_id=p.get("task_id"),
            source_url=resolved.record.source_url,
        )
        result.update(version_id=vid, access="metadata_only")
        return result
    else:
        vid = reg.ensure_pending_version(
            paper_id,
            resolved.source,
            resolved.label,
            resolved.record.source_url,
            {"record": resolved.record.model_dump(mode="json")},
        )
        _check_lease(job)
        quota = lib.cfg.library.max_archive_bytes
        if quota and reg.archive_bytes() >= quota:
            raise Permanent(
                "quota_exceeded",
                f"the archive holds {reg.archive_bytes()} bytes (limit {quota}); the owner must "
                "raise library.max_archive_bytes or prune before more papers are stored",
            )
        dl = None
        failure: DownloadError | None = None
        locations = [resolved.pdf_url, *resolved.alt_urls]
        for n, location in enumerate(locations):
            try:
                dl = download_pdf(
                    location,
                    tmp_dir=lib.tmp_dir(),
                    policy=lib.url_policy(trusted_source=resolved.trusted_url or n > 0),
                    max_bytes=lib.cfg.library.max_pdf_bytes,
                )
                break
            except DownloadError as e:
                if e.retryable:
                    raise Retry(e.code, str(e), e.retry_after or 30.0) from e
                failure = e  # try the next legal location, if any
        if dl is None:
            assert failure is not None
            if failure.code in ("http_error", "not_pdf", "unsafe_url", "too_large", "empty"):
                reg.mark_access_unavailable(vid, f"{failure.code}:{failure.status or ''}")
            raise Permanent(failure.code, str(failure)) from failure
        _check_lease(job)
        if quota and reg.archive_bytes() + dl.size > quota and not lib.archive.exists(dl.digest):
            dl.path.unlink(missing_ok=True)
            raise Permanent(
                "quota_exceeded",
                f"storing this {dl.size}-byte PDF would exceed the archive limit of {quota} bytes",
            )
        path, _created = lib.archive.adopt(dl.path, dl.digest)
        vid, integrity = reg.attach_artifact(
            vid,
            digest=dl.digest,
            path=str(path),
            size=dl.size,
            final_url=dl.final_url,
            retrieved_at=dl.retrieved_at,
            warnings=dl.warnings,
            license_=resolved.record.license,
        )
        lib.archive.write_metadata(
            paper_id,
            vid,
            {
                "record": resolved.record.model_dump(mode="json"),
                "source": resolved.source,
                "version_label": resolved.label,
                "source_url": dl.source_url,
                "final_url": dl.final_url,
                "retrieved_at": dl.retrieved_at,
                "digest": dl.digest,
                "hash": "blake2b-256",
                "integrity": integrity,
                "warnings": dl.warnings,
            },
        )
        result.update(version_id=vid, integrity=integrity, size=dl.size, cached=False)

    reg.record_observation(
        f"fetched:{job['job_id']}",
        action="fetched",
        paper_id=paper_id,
        version_id=vid,
        project=job.get("project"),
        agent=p.get("agent"),
        task_id=p.get("task_id"),
        source_url=resolved.record.source_url,
    )
    # Queue indexing. The semantic index may lag; the archive is already durable.
    dataset = lib.cfg.ragflow.primary_dataset
    idx, _ = reg.enqueue_job(
        "index",
        f"index:{vid}:{dataset}",
        {"version_id": vid, "dataset": dataset},
        project=job.get("project"),
    )
    result["index_job_id"] = idx["job_id"]
    return result


# -- index -----------------------------------------------------------------------------------
def _upd(reg: Any, row_id: int, **fields: Any) -> None:
    try:
        reg.update_index_document(row_id, **fields)
    except LookupError as e:  # reindex dropped the row while this job ran: start over cleanly
        raise Retry("index_row_missing", str(e), 5.0) from e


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
                remote = rf.upload_document(
                    ds["ragflow_id"], lib.archive.pdf_path(version["digest"]), row["doc_filename"]
                )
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
        later attempt (``fetch_paper`` after the cool-down, ``reindex``, ``retry``) polls it again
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
                "(RAGFlow may have lost the task; see docs/operations.md, retry --force)",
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
    "handle_fetch",
    "handle_index",
]
