"""Durable job worker: lease -> run handler -> record outcome. Safe to kill at any point."""

from __future__ import annotations

import logging
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from . import search_index
from .errors import LibraryMoved
from .ingest import LeaseLost, Outage, Permanent, Reschedule, Retry, handle_index
from .library import Library, LibraryError
from .native_text import JOB_TYPE as NATIVE
from .native_text import handle_native_extract
from .schemas import JobState
from .security import redact
from .survey_intake import handle_survey_import

log = logging.getLogger("research_library.worker")

Handler = Callable[[Library, dict[str, Any]], dict[str, Any]]
HANDLERS: dict[str, Handler] = {
    "index": handle_index,
    "survey_import": handle_survey_import,
    NATIVE: handle_native_extract,
}
# The local lane: binding a submitted file and extracting its native text. Neither contacts
# RAGFlow, the embedding service or a model, so a dedicated local worker (``worker --type
# survey_import --type native_extract``) is never held up by an upload, a probe or a parse.
LOCAL_TYPES = ("survey_import", NATIVE)
# A mixed worker prefers due imports, then native extraction, then everything else, but after this
# many imports in a row it prefers a due extraction, and after this many local jobs in a row it
# prefers any other due job once (bounded fairness: no type starves; no latency bound either).
IMPORT_RUN_CAP = 4
LOCAL_RUN_CAP = 16
# The search index is brought up to date when the queue is idle: at most this often, sooner while
# a bounded pass still leaves work, each pass doing at most this much of each kind.
INDEX_SYNC_S = 30.0
INDEX_SYNC_LIMIT = 64


def backoff(attempt: int) -> float:
    return min(1800.0, 15.0 * (2 ** max(0, attempt - 1)))


OUTAGE_MAX_DELAY_S = 600.0


class LeaseGuard:
    """Keeps a job's lease alive while its handler runs (heartbeat at lease/3).

    A live worker therefore never loses its job to another worker merely because a step (an
    upload, a slow download) outlasts the lease; only a dead worker's lease expires. If the
    lease is nevertheless lost (e.g. the registry was unreachable for longer than the lease),
    ``check()`` makes the handler stop before its next side effect.
    """

    def __init__(self, reg: Any, job_id: str, owner: str, lease_s: float) -> None:
        self._reg, self._job_id, self._owner, self._lease_s = reg, job_id, owner, lease_s
        self._stop = threading.Event()
        self.lost = False
        self._thread = threading.Thread(target=self._run, name=f"lease-{job_id[:8]}", daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(max(0.05, self._lease_s / 3)):
            try:
                if not self._reg.extend_lease(self._job_id, self._owner, self._lease_s):
                    self.lost = True
                    return
            except Exception:  # noqa: BLE001 - a transient registry error must not kill the job
                log.warning("lease heartbeat for %s failed; will retry", self._job_id)

    def check(self) -> None:
        if self.lost:
            raise LeaseLost(self._job_id)

    def __enter__(self) -> LeaseGuard:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


class Worker:
    def __init__(
        self,
        lib: Library,
        owner: str | None = None,
        handlers: dict[str, Handler] | None = None,
        types: list[str] | None = None,
    ) -> None:
        self.lib = lib
        # unique per instance: several Workers can live in one process (--wait, MCP) and must
        # not be able to impersonate each other when finishing a job
        self.owner = owner or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self.handlers = dict(handlers or HANDLERS)
        if not lib.cfg.ragflow.enabled:
            self.handlers.pop("index", None)
        if types is not None:
            unknown = sorted(set(types) - set(self.handlers))
            if unknown or not types:
                raise LibraryError(
                    "invalid_argument",
                    f"unknown job types {unknown}; known: {sorted(self.handlers)}",
                )
            self.handlers = {t: self.handlers[t] for t in types}
        self._imports_in_row = 0
        self._local_in_row = 0
        self.finished = 0  # jobs this worker completed, not those it only looked after

    def _priority(self) -> list[str]:
        """Lane order for the next lease (see ``IMPORT_RUN_CAP`` and ``LOCAL_RUN_CAP``)."""
        others = [t for t in self.handlers if t not in LOCAL_TYPES]
        # the import cap orders the local lane in every case, also when other types are owed a
        # turn but none is due (otherwise imports could run on and starve native work)
        local = (
            [NATIVE, "survey_import"]
            if self._imports_in_row >= IMPORT_RUN_CAP
            else ["survey_import", NATIVE]
        )
        if self._local_in_row >= LOCAL_RUN_CAP and others:
            return [*others, *local]
        return [*local, *others]

    def _count(self, job_type: str) -> None:
        if job_type == "survey_import":
            self._imports_in_row += 1
        else:
            self._imports_in_row = 0
        self._local_in_row = self._local_in_row + 1 if job_type in LOCAL_TYPES else 0

    def run_once(self, job_ids: list[str] | None = None) -> bool:
        """Process at most one due job (optionally only among ``job_ids``).

        Returns False when nothing was due.
        """
        reg = self.lib.registry
        lease_s = self.lib.cfg.library.lease_seconds
        job = reg.lease_job(
            self.owner,
            lease_s,
            types=list(self.handlers),
            job_ids=job_ids,
            priority=self._priority(),
            index_window=self.lib.cfg.ragflow.max_in_flight,
        )
        if job is None:
            return False
        self._count(job["type"])
        # The open connection spares each write of the job its checkpoint: SQLite makes one, with
        # an fsync, whenever the last connection to a WAL database closes.
        with reg.read(), LeaseGuard(reg, job["job_id"], self.owner, lease_s) as guard:
            job["_lease"] = guard
            self._run_job(job)
        return True

    def _run_job(self, job: dict[str, Any]) -> None:
        reg = self.lib.registry
        max_attempts = self.lib.cfg.library.max_attempts
        jid, attempts = job["job_id"], job["attempts"]
        try:
            result = self.handlers[job["type"]](self.lib, job)
        except LibraryMoved:
            raise  # nothing can be recorded here any more: the worker stops (run_forever)
        except LeaseLost:
            log.warning("job %s: lease lost to another worker; abandoning this attempt", jid)
        except Reschedule as r:
            reg.finish_job(
                jid, self.owner, JobState.RETRY_WAIT, delay_s=r.delay_s, refund_attempt=True
            )  # progress, not failure
        except Outage as o:
            # counted in `outages`, not `attempts`: a long outage never spends the budget of the
            # job's own failures (migration 0009)
            outages = job.get("outages", 0) + 1
            if outages >= self.lib.cfg.library.outage_max_attempts:
                reg.finish_job(
                    jid,
                    self.owner,
                    JobState.PERMANENT_FAILURE,
                    error_code=o.code,
                    error=redact(f"dependency still unavailable after {outages} outages: {o}"),
                    outage=True,
                )
            else:
                delay = min(OUTAGE_MAX_DELAY_S, o.delay_s * 2 ** min(outages - 1, 6))
                reg.finish_job(
                    jid,
                    self.owner,
                    JobState.RETRY_WAIT,
                    error_code=o.code,
                    error=redact(str(o)),
                    delay_s=delay,
                    outage=True,
                )
        except Retry as r:
            if attempts >= max_attempts:
                reg.finish_job(
                    jid,
                    self.owner,
                    JobState.PERMANENT_FAILURE,
                    error_code=r.code,
                    error=redact(f"gave up after {attempts} attempts: {r}"),
                )
            else:
                reg.finish_job(
                    jid,
                    self.owner,
                    JobState.RETRY_WAIT,
                    error_code=r.code,
                    error=redact(str(r)),
                    delay_s=max(r.delay_s, backoff(attempts)),
                )
        except Permanent as p:
            reg.finish_job(
                jid, self.owner, JobState.PERMANENT_FAILURE, error_code=p.code, error=redact(str(p))
            )
        except LibraryError as e:
            reg.finish_job(
                jid,
                self.owner,
                JobState.RETRY_WAIT if attempts < max_attempts else JobState.PERMANENT_FAILURE,
                error_code=e.code,
                error=redact(e.message),
                delay_s=backoff(attempts),
            )
        except Exception as e:  # unknown bug or environment issue: bounded retries, then stop
            log.exception("job %s (%s) crashed", jid, job["type"])
            state = JobState.RETRY_WAIT if attempts < max_attempts else JobState.PERMANENT_FAILURE
            reg.finish_job(
                jid,
                self.owner,
                state,
                error_code="internal_error",
                error=redact(f"{type(e).__name__}: {e}"),
                delay_s=backoff(attempts),
            )
        else:
            reg.finish_job(jid, self.owner, JobState.SUCCEEDED, result=result)
            self.finished += 1

    def sync_index(self) -> bool:
        """One bounded pass over the search index; True when it made progress and has more to
        do. Only a worker that runs index jobs calls RAGFlow or the embedding service. Never
        raises except ``LibraryMoved``."""
        remote = "index" in self.handlers
        try:
            report = search_index.sync(
                self.lib, limit=INDEX_SYNC_LIMIT, documents=remote, vectors=remote
            )
        except LibraryMoved:
            raise
        except Exception:  # noqa: BLE001 -- the index is derived: the worker keeps running jobs
            log.exception("search index sync failed")
            return False
        return search_index.pending(report)

    def run_until(
        self, job_ids: list[str], timeout_s: float, poll_s: float = 1.0
    ) -> dict[str, Any]:
        """Drive the queue until the given jobs (and their direct children) settle or time runs out.

        Used by ``--wait``. Returns the final job rows keyed by id. On timeout the pending
        receipts are returned as-is; nothing is faked.
        """
        deadline = time.monotonic() + timeout_s
        watch = set(job_ids)
        while time.monotonic() < deadline:
            progressed = self.run_once(job_ids=sorted(watch))
            rows = {j: self.lib.registry.get_job(j) for j in watch}
            for row in list(rows.values()):  # follow follow-up jobs (import -> native, index)
                child = (row or {}).get("result") or {}
                if row and row["state"] == JobState.SUCCEEDED:
                    for key in ("index_job_id", "native_job_id"):
                        if child.get(key):
                            watch.add(child[key])
            rows = {j: self.lib.registry.get_job(j) for j in watch}
            if all(
                r and r["state"] in (JobState.SUCCEEDED, JobState.PERMANENT_FAILURE)
                for r in rows.values()
            ):
                return rows
            if not progressed:
                time.sleep(poll_s)
        return {j: self.lib.registry.get_job(j) for j in watch}

    def run_forever(self, idle_sleep_s: float = 2.0) -> None:
        """Process jobs until interrupted. A library that ``relocate`` marked as moving or moved
        stops the worker (``library_moved``): start one with the new home's config."""
        log.info("worker %s started", self.owner)
        next_sync = 0.0
        while True:
            try:
                finished = self.finished
                if self.run_once():
                    if self.finished > finished:
                        next_sync = 0.0  # what it wrote is indexed as soon as the queue idles
                    continue
                if time.monotonic() >= next_sync and self.sync_index():
                    continue  # more to index; a due job still comes first
                if time.monotonic() >= next_sync:
                    next_sync = time.monotonic() + INDEX_SYNC_S
                time.sleep(idle_sleep_s)
            except KeyboardInterrupt:
                log.info("worker stopping")
                return
            except LibraryMoved as e:
                log.error("worker %s stopping: %s", self.owner, e.message)
                raise
