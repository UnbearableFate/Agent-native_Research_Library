"""Durable job worker: lease -> run handler -> record outcome. Safe to kill at any point."""

from __future__ import annotations

import logging
import os
import socket
import time
from collections.abc import Callable
from typing import Any

from .ingest import Permanent, Reschedule, Retry, handle_fetch, handle_index
from .library import Library, LibraryError
from .schemas import JobState
from .security import redact

log = logging.getLogger("research_library.worker")

Handler = Callable[[Library, dict[str, Any]], dict[str, Any]]
HANDLERS: dict[str, Handler] = {"fetch": handle_fetch, "index": handle_index}
LEASE_SECONDS = 600.0  # long enough for a download; polling jobs reschedule instead of blocking


def backoff(attempt: int) -> float:
    return min(1800.0, 15.0 * (2 ** max(0, attempt - 1)))


class Worker:
    def __init__(
        self, lib: Library, owner: str | None = None, handlers: dict[str, Handler] | None = None
    ) -> None:
        self.lib = lib
        self.owner = owner or f"{socket.gethostname()}:{os.getpid()}"
        self.handlers = handlers or HANDLERS

    def run_once(self) -> bool:
        """Process at most one due job. Returns False when nothing was due."""
        reg = self.lib.registry
        job = reg.lease_job(self.owner, LEASE_SECONDS, types=list(self.handlers))
        if job is None:
            return False
        max_attempts = self.lib.cfg.library.max_attempts
        jid, attempts = job["job_id"], job["attempts"]
        try:
            result = self.handlers[job["type"]](self.lib, job)
        except Reschedule as r:
            reg.finish_job(
                jid, self.owner, JobState.RETRY_WAIT, delay_s=r.delay_s, refund_attempt=True
            )  # progress, not failure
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
        return True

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
            progressed = self.run_once()
            rows = {j: self.lib.registry.get_job(j) for j in watch}
            for row in list(rows.values()):  # follow follow-up jobs (fetch -> index)
                child = (row or {}).get("result") or {}
                if row and row["state"] == JobState.SUCCEEDED and child.get("index_job_id"):
                    watch.add(child["index_job_id"])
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
        log.info("worker %s started", self.owner)
        while True:
            try:
                if not self.run_once():
                    time.sleep(idle_sleep_s)
            except KeyboardInterrupt:
                log.info("worker stopping")
                return
