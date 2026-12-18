"""Durable per-edition acquisition and independent reader/intake outboxes."""

import json
import os
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from .. import native_text, survey_intake
from ..autonomy import digest, require
from ..errors import LibraryError
from ..identifiers import parse_identifier
from ..library import Library
from ..storage import _fsync_path, hash_file
from . import provider
from .ledger import access, log, transaction
from .policy import root
from .service import Work, resolve


def lookup(
    lib: Library, run: str, key: str, mode: str
) -> tuple[dict[str, Any], Work, dict[str, Any]]:
    with transaction(lib) as c:
        r = access(lib, c, run, mode)
        row = c.execute("SELECT * FROM works WHERE run=? AND id=?", (run, key)).fetchone()
        require(row, "unknown_work")
        return r, Work.model_validate_json(row["metadata"]), dict(row)


def stage(lib: Library, run: str, key: str) -> Path:
    return root(lib) / "staging" / digest([run, key])


def update(lib: Library, run: str, key: str, *, reconcile: bool = False, **fields: Any) -> None:
    with transaction(lib) as c:
        access(lib, c, run, "reconcile" if reconcile else "transfer")
        _set(c, run, key, **fields)


def _set(c: sqlite3.Connection, run: str, key: str, **fields: Any) -> None:
    names = ",".join(f"{k}=?" for k in fields)
    c.execute(f"UPDATE works SET {names} WHERE run=? AND id=?", (*fields.values(), run, key))  # noqa: S608 - internal field names
    if fields.get("state") == "conflict":
        c.execute("UPDATE runs SET epoch=epoch+1 WHERE id=?", (run,))
    log(c, run, "changed", key=key, **fields)


def archived(lib: Library, w: Work) -> dict[str, Any] | None:
    pid = resolve(lib, w)
    if not pid:
        return None
    ident = parse_identifier(w.identifier)
    broken = False
    for v in lib.registry.versions_of(pid):
        if not v["digest"] or v.get("media_type") != "application/pdf":
            continue
        if ident.version and (
            v["source"] != ident.namespace or v["version_label"] != ident.version
        ):
            continue
        path = lib.archive.artifact_path(v["digest"], "application/pdf")
        if v["integrity"] == "ok" and path.is_file() and hash_file(path) == v["digest"]:
            return v
        broken = True
    require(not (broken and ident.version), "archive_conflict")
    return None


def extract(lib: Library, path: Path, out: Path) -> dict[str, Any]:
    opts = native_text.settings(lib) | dict(
        timeout_s=lib.cfg.native.timeout_s, memory_mb=lib.cfg.native.memory_mb
    )
    try:
        code, raw, _ = native_text._run_child(
            native_text.child_argv(path, out, opts), lib.cfg.native.timeout_s
        )
        data = json.loads(raw)
    except (ValueError, native_text.ExtractionFailed) as exc:
        raise LibraryError("parser_failed", "No usable parser result") from exc
    require(
        not code
        and data.get("ok")
        and data["page_count"] > 0
        and data["digest"] == hash_file(path),
        "corrupt",
    )
    return dict(data)


def verify(lib: Library, path: Path, work: Work) -> tuple[str, str | None]:
    with path.open("rb") as f:
        require(f.read(5) == b"%PDF-", "not_pdf")
        f.seek(max(0, path.stat().st_size - 1024))
        tail = f.read().rstrip()
        require(tail.endswith(b"%%EOF") and b"startxref" in tail, "incomplete")
    with tempfile.TemporaryDirectory(dir=root(lib)) as folder:
        try:
            summary = extract(lib, path, Path(folder))
        except LibraryError as exc:
            if exc.code not in ("parser_failed", "corrupt"):
                raise
            return hash_file(path), "unparsed_stamp_unchecked"
        stamps = []
        first = Path(folder) / "p00001.txt"
        if first.exists():
            import re

            text = first.read_text()
            stamps = re.findall(r"arXiv:\s*(\d{4}\.\d{4,5}v\d+)", text)
            ident = parse_identifier(work.identifier)
            if ident.namespace == "arxiv":
                require(
                    not stamps or ident.value + str(ident.version) in stamps, "edition_conflict"
                )
    return str(summary["digest"]), None if stamps else "no_edition_stamp"


def quota(lib: Library, path: Path, h: str) -> None:
    limit = lib.cfg.library.max_archive_bytes
    if limit:
        with lib.registry.read() as c:
            used, known = c.execute(
                "SELECT COALESCE(SUM(bytes),0),COALESCE(MAX(digest=?),0) FROM (SELECT digest,MAX(size_bytes) AS bytes FROM (SELECT digest,size_bytes FROM versions WHERE digest IS NOT NULL UNION ALL SELECT digest,size_bytes FROM survey_items WHERE digest IS NOT NULL) GROUP BY digest)",
                (h,),
            ).fetchone()
        require(known or used + path.stat().st_size <= limit, "quota_exceeded")


def check_pressure(lib: Library) -> None:
    jobs = lib.registry.jobs_summary()["by_state"]
    backlog = sum(jobs.get(k, 0) for k in ("queued", "leased", "retry_wait"))
    with transaction(lib) as c:
        prior = c.execute("SELECT blocked FROM pressure WHERE id=1").fetchone()
        blocked = backlog >= 512 or bool(prior and prior[0] and backlog >= 256)
        c.execute("INSERT OR REPLACE INTO pressure VALUES(1,?)", (blocked,))
    require(not blocked, "pressure")


def acquire(lib: Library, run: str, key: str, transport: httpx.BaseTransport | None = None) -> None:
    with provider.lock(lib, "edition:" + key):
        r, w, row = lookup(lib, run, key, "transfer")
        if row["state"] not in ("pending", "active", "retry_wait") or row["retry"] > time.time():
            return
        path = stage(lib, run, key)
        temp = path.with_suffix(".part")
        temp.unlink(missing_ok=True)
        try:
            if v := archived(lib, w):
                update(
                    lib,
                    run,
                    key,
                    state="reused",
                    paper=v["paper_id"],
                    version=v["version_id"],
                    hash=v["digest"],
                    intake="not_needed",
                    error=None,
                )
                path.unlink(missing_ok=True)
                return
            ident = parse_identifier(w.identifier)
            require(ident.namespace == "arxiv" and ident.version, "edition_required")
            require("arxiv" in r["scope"].providers, "provider_denied")
            require(
                any(
                    path.is_relative_to(d.expanduser().resolve())
                    for d in lib.cfg.library.import_dirs
                ),
                "import_not_allowed",
            )
            require(
                shutil.disk_usage(path.parent).free > lib.cfg.library.max_pdf_bytes * 2, "pressure"
            )
            with transaction(lib) as c:
                joined = c.execute(
                    "SELECT w.run,w.hash FROM works w JOIN runs r ON w.run=r.id WHERE w.id=? AND w.run!=? AND w.state='verified' AND w.intake IN ('pending','accepted') AND r.account=? AND json_extract(r.spec,'$.project')=? AND json_extract(r.spec,'$.cohort')=?",
                    (key, run, r["account"], r["scope"].project, r["scope"].cohort),
                ).fetchone()
            if not path.exists():
                if joined and stage(lib, joined[0], key).is_file():
                    os.link(stage(lib, joined[0], key), temp)
                    require(hash_file(temp) == joined[1], "archive_conflict")
                else:
                    check_pressure(lib)
                    provider.download(lib, run, w.identifier, temp, transport)
                h, gap = verify(lib, temp, w)
                quota(lib, temp, h)
                temp.chmod(0o400)
                _fsync_path(temp)
                lookup(lib, run, key, "transfer")
                temp.replace(path)
                _fsync_path(path.parent)
            else:
                h, gap = verify(lib, path, w)
                quota(lib, path, h)
            update(
                lib, run, key, state="verified", hash=h, error=None, retry=0, representation_gap=gap
            )
        except (OSError, LibraryError) as e:
            code = e.code if isinstance(e, LibraryError) else "storage"
            if code in ("cancelled", "revoked", "absent", "not_running", "invalid_policy"):
                raise
            state = "conflict" if code.endswith("conflict") else "retry_wait"
            if code in (
                "unavailable",
                "too_large",
                "edition_required",
                "provider_denied",
                "redirect_denied",
                "not_pdf",
                "corrupt",
            ):
                state = "unavailable"
            # One transaction: a delivery source added since this attempt read the scope keeps
            # the edition retryable instead of persisting a stale denial.
            with transaction(lib) as c:
                current = access(lib, c, run, "transfer")["scope"].providers
                if code == "provider_denied" and "arxiv" in current:
                    state = "retry_wait"
                pace = c.execute("SELECT until FROM pacing WHERE provider='arxiv'").fetchone()
                after = (
                    pace[0]
                    if pace and code == "cooldown"
                    else time.time()
                    + (1 if code == "busy" else min(3600, 5 * 2 ** min(row["attempt"], 10)))
                )
                _set(c, run, key, state=state, error=code, retry=after)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def admission(lib: Library, run: str, key: str) -> Iterator[None]:
    with transaction(lib) as c:
        access(lib, c, run, "transfer")
        require(
            not c.execute(
                "SELECT 1 FROM decisions WHERE run=? AND id=? AND withdrawn=1", (run, key)
            ).fetchone(),
            "withdrawn",
        )
        yield


def source(work: Work) -> str:
    ident = parse_identifier(work.identifier)
    if ident.namespace == "doi":
        from urllib.parse import quote

        return "https://doi.org/" + quote(ident.value, safe="/")
    require(ident.namespace == "arxiv", "unsupported_source")
    return f"https://arxiv.org/abs/{ident.value}{ident.version or ''}"


def deliver(lib: Library, run: str, key: str, doi: str, body: bytes, expected_digest: str) -> None:
    """Trusted adapter only: authenticated DOI resolver delivery, not a model-supplied URL."""
    with provider.lock(lib, "edition:" + key):
        r, w, row = lookup(lib, run, key, "transfer")
        ident = parse_identifier(w.identifier)
        require(
            ident.namespace == "doi"
            and ident == parse_identifier(doi)
            and "doi" in r["scope"].providers,
            "provider_denied",
        )
        path = stage(lib, run, key)
        require(
            any(path.is_relative_to(d.expanduser().resolve()) for d in lib.cfg.library.import_dirs),
            "import_not_allowed",
        )
        require(0 < len(body) <= lib.cfg.library.max_pdf_bytes, "too_large")
        if row["hash"]:
            require(row["hash"] == expected_digest, "edition_conflict")
            return
        check_pressure(lib)
        temp = path.with_suffix(".part")
        temp.unlink(missing_ok=True)
        try:
            with temp.open("xb") as f:
                f.write(body)
            h, gap = verify(lib, temp, w)
            require(
                h == expected_digest and not (path.exists() and hash_file(path) != h),
                "edition_conflict",
            )
            quota(lib, temp, h)
            temp.chmod(0o400)
            _fsync_path(temp)
            with admission(lib, run, key):
                temp.replace(path)
                _fsync_path(path.parent)
            update(
                lib,
                run,
                key,
                state="verified",
                intake="pending",
                hash=h,
                retry=0,
                error=None,
                representation_gap=gap,
            )
        finally:
            temp.unlink(missing_ok=True)
    handoff(lib, run, key)


def metadata(lib: Library, run: str, key: str) -> dict[str, Any]:
    r, w, row = lookup(lib, run, key, "transfer")
    require(row["state"] == "unavailable", "not_unavailable")
    ident = parse_identifier(w.identifier)
    require(ident.namespace in r["scope"].providers, "provider_denied")
    item = survey_intake.SurveyItem(
        item_id=key,
        source_kind="paper",
        source_url=source(w),
        identifiers=[str(ident)],
        version_label=ident.version,
        title=w.title,
        published_at=w.published,
    )
    submission = "meta-" + digest([run, key])[:48]
    ack = survey_intake._accept(
        lib, submission, r["scope"].project, item, admission=admission(lib, run, key)
    )
    with transaction(lib) as c:
        log(c, run, "metadata_accepted", key=key, job=ack["job_id"], submission=submission)
    return dict(ack, submission_id=submission)


def handoff(lib: Library, run: str, key: str, *, existing_only: bool = False) -> None:
    with provider.lock(lib, "handoff:" + digest([run, key])):
        r, w, row = lookup(lib, run, key, "reconcile")
        if row["state"] != "verified" or row["intake"] in ("archived", "failed"):
            return
        ident = parse_identifier(w.identifier)
        path = stage(lib, run, key)
        submission = (
            "aq-"
            + digest([r["account"], r["scope"].project, r["scope"].cohort, key, row["hash"]])[:48]
        )
        items = survey_intake.get_survey_status(lib, submission)["items"]
        if not items:
            if existing_only:
                return
            lookup(lib, run, key, "transfer")
            item = survey_intake.SurveyItem(
                item_id=key,
                source_kind="paper",
                source_url=source(w),
                title=w.title,
                identifiers=[str(ident)],
                version_label=ident.version,
                path=str(path),
                media_type="application/pdf",
            )
            try:
                ack = survey_intake._accept(
                    lib,
                    submission,
                    r["scope"].project,
                    item,
                    expected_digest=row["hash"],
                    admission=admission(lib, run, key),
                )
            except LibraryError as e:
                if e.code == "changed_file":
                    update(lib, run, key, state="conflict", intake="failed", error=e.code)
                else:
                    update(lib, run, key, error=e.code, retry=time.time() + 60)
                return
            update(lib, run, key, reconcile=True, intake="accepted", job=ack["job_id"], error=None)
            return
        item = items[0]
        job = lib.registry.get_job(item["job_id"])
        require(
            job and job["payload"]["digest"] == row["hash"] and item["item_id"] == key,
            "receipt_conflict",
        )
        if item["import_state"] == "permanent_failure":
            update(
                lib,
                run,
                key,
                reconcile=True,
                intake="failed",
                error=item["error_code"],
                job=item["job_id"],
            )
            path.unlink(missing_ok=True)
        elif item["import_state"] == "succeeded":
            v = lib.registry.get_version(item["version_id"])
            if (
                not v
                or v["digest"] != row["hash"]
                or v["paper_id"] != resolve(lib, w)
                or v["version_label"] != (ident.version or "unversioned")
                or v["integrity"] != "ok"
            ):
                update(
                    lib,
                    run,
                    key,
                    reconcile=True,
                    state="conflict",
                    intake="failed",
                    error="binding_conflict",
                )
                path.unlink(missing_ok=True)
                return
            update(
                lib,
                run,
                key,
                reconcile=True,
                intake="archived",
                version=v["version_id"],
                paper=v["paper_id"],
                job=item["job_id"],
                error=None,
            )
            path.unlink(missing_ok=True)
        elif row["intake"] != "accepted":
            update(lib, run, key, reconcile=True, intake="accepted", job=item["job_id"], error=None)


def read(
    lib: Library, run: str, key: str, page: int = 1, offset: int = 0, limit: int = 8000
) -> dict[str, Any]:
    r, w, row = lookup(lib, run, key, "read")
    require(r["scope"].workflow != "research-prefill", "preparation_only")
    require(
        row["state"] in ("reused", "verified") and page >= 1 and offset >= 0 and 0 < limit <= 50000,
        "not_readable",
    )
    path = stage(lib, run, key)
    if row["version"] or not path.exists():
        path = lib.archive.artifact_path(row["hash"], "application/pdf")
    with tempfile.TemporaryDirectory(dir=root(lib)) as folder:
        pinned = Path(folder) / "pinned.pdf"
        try:
            os.link(path, pinned)
        except FileNotFoundError:
            os.link(lib.archive.artifact_path(row["hash"], "application/pdf"), pinned)
        quota(lib, pinned, row["hash"])
        summary = extract(lib, pinned, Path(folder))
        require(
            summary["digest"] == row["hash"] and page <= summary["page_count"], "stale_or_invalid"
        )
        file = Path(folder) / f"p{page:05d}.txt"
        text = file.read_text()[offset : offset + limit] if file.is_file() else ""
    with transaction(lib) as c:
        access(lib, c, run, "read")
        current = c.execute("SELECT * FROM works WHERE run=? AND id=?", (run, key)).fetchone()
        require(
            current["hash"] == row["hash"] and current["state"] != "conflict", "binding_conflict"
        )
        pin = dict(
            key=key,
            identifier=w.identifier,
            hash=row["hash"],
            actor=r["scope"].cohort,
            representation="native",
            page=page,
            offset=offset,
            chars=len(text),
            scope="sections",
            gap=summary["pages"][page - 1]["gap"],
        )
        ref = digest([run, pin, text]) if text.strip() else None
        if ref:
            log(c, run, "read", ref=ref, **pin)
        return pin | dict(
            ref=ref,
            text=text or None,
            paper_id=current["paper"],
            version_id=current["version"],
            pages=summary["page_count"],
        )


def reconcile(lib: Library, run: str) -> dict[str, Any]:
    """Owner-only rollback/status path. No fresh request, submission or body access."""
    with transaction(lib) as c:
        r = access(lib, c, run, "reconcile")
        keys = [x[0] for x in c.execute("SELECT id FROM works WHERE run=?", (run,))]
        routes = [
            x[0]
            for x in c.execute(
                "SELECT id FROM routes WHERE run=? AND state IN ('active','ready')", (run,)
            )
        ]
    errors = {}
    for key in keys:
        try:
            with provider.lock(lib, "edition:" + key):
                handoff(lib, run, key, existing_only=True)
                _, _, row = lookup(lib, run, key, "reconcile")
                path = stage(lib, run, key)
                path.with_suffix(".part").unlink(missing_ok=True)
                if (
                    r["state"] == "cancelled"
                    or row["state"] == "conflict"
                    or row["intake"] in ("failed", "archived", "not_needed")
                ):
                    path.unlink(missing_ok=True)
        except (LibraryError, OSError) as exc:
            errors[key] = exc.code if isinstance(exc, LibraryError) else "storage"
    for key in routes:
        try:
            provider.execute(lib, run, key)
        except LibraryError as exc:
            errors[key] = exc.code
    with transaction(lib) as c:
        return dict(
            state=r["state"],
            errors=errors,
            items=[
                dict(x)
                for x in c.execute(
                    "SELECT id,state,intake,job,version,error FROM works WHERE run=?", (run,)
                )
            ],
        )


def pump(lib: Library, run: str, transport: httpx.BaseTransport | None = None) -> dict[str, Any]:
    """One resumable pass, not a polling loop. Import is always the normal worker's job."""
    with transaction(lib) as c:
        access(lib, c, run, "transfer")
        keys = list(
            c.execute(
                "SELECT id,state,intake FROM works WHERE run=? AND (intake='accepted' OR NOT EXISTS(SELECT 1 FROM decisions d WHERE d.run=works.run AND d.id=works.id AND withdrawn=1)) AND retry<=? AND (state IN ('active','pending','retry_wait') OR (state='verified' AND intake IN ('pending','accepted'))) ORDER BY state='verified' DESC,attempt,rowid",
                (run, time.time()),
            )
        )
    errors = {}
    blocked = False
    for key, state, _intake in keys:
        try:
            if state != "verified":
                if blocked:
                    continue
                acquire(lib, run, key, transport)
                _, _, row = lookup(lib, run, key, "transfer")
                blocked = row["error"] in (
                    "busy",
                    "cooldown",
                    "pressure",
                    "provider_outage",
                    "quota_exceeded",
                )
            handoff(lib, run, key)
        except ValueError:
            update(lib, run, key, state="conflict", error="invalid_metadata")
        except (LibraryError, OSError) as e:
            errors[key] = e.code if isinstance(e, LibraryError) else "storage"
            if errors[key] not in ("busy", "storage", "receipt_conflict"):
                raise
    return dict(eligible=len(keys), deferred=blocked, errors=errors)
