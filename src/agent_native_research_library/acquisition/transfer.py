"""Durable per-edition acquisition and independent reader/intake outboxes."""

import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx

from .. import native_text, survey_intake
from ..autonomy import digest, require
from ..errors import LibraryError
from ..identifiers import parse_identifier
from ..library import Library
from ..schemas import Namespace
from ..storage import _fsync_path, hash_file
from . import provider, sources
from .ledger import access, log, transaction
from .policy import root
from .service import STANDING, Stored, decide, dropped, exclude, resolve, settle

# Outcomes that waiting does not fix: the work stays unavailable.
PERMANENT = frozenset(
    {
        "withdrawn",
        "version_withdrawn",
        "outside_cutoff",
        "no_route",
        "not_open",
        "not_public",
        "login_required",
        "challenge",
        "not_found",
        "forbidden",
        "not_pdf",
        "corrupt",
        "too_large",
        "title_mismatch",
        "provider_denied",
        "redirect_denied",
        "redirect_deferred",
    }
)
# Of those, the ones an arXiv preprint of the same work may answer.
SUBSTITUTABLE = PERMANENT - {"withdrawn", "version_withdrawn", "outside_cutoff"}


def lookup(
    lib: Library, run: str, key: str, mode: str
) -> tuple[dict[str, Any], Stored, dict[str, Any]]:
    with transaction(lib) as c:
        r = access(lib, c, run, mode)
        row = c.execute("SELECT * FROM works WHERE run=? AND id=?", (run, key)).fetchone()
        require(row, "unknown_work")
        return r, Stored.model_validate_json(row["metadata"]), dict(row)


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


def holdings(lib: Library, w: Stored, cutoff: str) -> list[dict[str, Any]]:
    """The library's intact-looking PDF versions of the asked-for edition, newest first: from the
    same source, and for an arXiv request without a version none dated after the cutoff."""
    pid = resolve(lib, w)
    paper = lib.registry.get_paper(pid) if pid else None
    if not paper:
        return []
    ident = parse_identifier(w.edition or w.identifier)
    found = []
    for v in reversed(paper["versions"]):
        if not v["digest"] or v.get("media_type") != "application/pdf":
            continue
        if v["source"] != ident.namespace or (
            ident.version and v["version_label"] != ident.version
        ):
            continue
        dated = (v.get("version_date") or {}).get("date")
        if not ident.version and ident.namespace == Namespace.ARXIV and dated and dated > cutoff:
            continue
        found.append(v)
    return found


def archived(lib: Library, w: Stored, cutoff: str) -> dict[str, Any] | None:
    """The archived version that already is the asked-for edition, its bytes verified."""
    broken = False
    for v in holdings(lib, w, cutoff):
        path = lib.archive.artifact_path(v["digest"], "application/pdf")
        if v["integrity"] == "ok" and path.is_file() and hash_file(path) == v["digest"]:
            return v
        broken = True
    require(
        not (broken and parse_identifier(w.edition or w.identifier).version), "archive_conflict"
    )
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
    # Only a document the engine cannot open is broken; a missing engine, a resource limit or a
    # full cache leave it unchecked.
    if data.get("error") == "unreadable" or (data.get("ok") and not data.get("page_count")):
        raise LibraryError("corrupt", "The PDF cannot be opened")
    require(not code and data.get("ok"), "parser_failed")
    require(data["digest"] == hash_file(path), "corrupt")
    return dict(data)


def verify(lib: Library, path: Path, work: Stored, *, titled: bool) -> tuple[str, str | None]:
    """The hash of a whole PDF of this edition, and what could not be checked in it. ``titled``:
    its first pages must carry the work's title."""
    with path.open("rb") as f:
        require(f.read(5) == b"%PDF-", "not_pdf")
        f.seek(max(0, path.stat().st_size - 1024))
        tail = f.read().rstrip()
        require(tail.endswith(b"%%EOF") and b"startxref" in tail, "incomplete")
    with tempfile.TemporaryDirectory(dir=root(lib)) as folder:
        try:
            summary = extract(lib, path, Path(folder))
        except LibraryError as exc:
            if exc.code != "parser_failed":
                raise
            return hash_file(path), "title_unchecked" if titled else "unparsed_stamp_unchecked"
        pages = [
            page.read_text()
            for page in (Path(folder) / "p00001.txt", Path(folder) / "p00002.txt")
            if page.exists()
        ]
    gap = None
    ident = parse_identifier(work.edition or work.identifier)
    if ident.namespace == Namespace.ARXIV:
        stamps = re.findall(r"arXiv:\s*(\d{4}\.\d{4,5}v\d+)", pages[0] if pages else "")
        require(not stamps or ident.value + str(ident.version) in stamps, "edition_conflict")
        gap = None if stamps else "no_edition_stamp"
    if titled:
        found = sources.title_on(pages, work.title)
        require(found is not False, "title_mismatch")
        gap = "title_unchecked" if found is None else gap
    return str(summary["digest"]), gap


def titled(w: Stored) -> bool:
    """Files that carry no edition stamp of their own, and preprints the host chose."""
    ident = parse_identifier(w.identifier)
    return bool(w.substitute_for) or ident.namespace != Namespace.ARXIV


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


def fetch(
    lib: Library,
    run: str,
    key: str,
    w: Stored,
    cutoff: str,
    temp: Path,
    transport: httpx.BaseTransport | None,
) -> tuple[Stored, str, str | None]:
    """Resolve the edition and try its addresses until one delivers a file that checks out."""
    requests = sources.Requests(lib, run, key, transport, authorize(lib, run, key, attempt=True))
    plan = sources.plan(requests, parse_identifier(w.identifier), cutoff)
    w = w.model_copy(update={"edition": plan.edition, "edition_date": plan.date})
    # Recorded before any byte is staged, so a resumed attempt checks the same edition.
    update(lib, run, key, metadata=w.model_dump_json())
    first: LibraryError | None = None
    for attempt in plan.attempts:
        temp.unlink(missing_ok=True)
        try:
            attempt(temp)
            h, gap = verify(lib, temp, w, titled=titled(w))
            return w, h, gap
        except LibraryError as exc:
            if exc.code not in PERMANENT or exc.code == "challenge":
                raise  # a bot check ends the attempt
            first = first or exc
    raise first or LibraryError("not_open", "No address to fetch this edition from")


def authorize(
    lib: Library, run: str, key: str, *, attempt: bool
) -> Callable[[sqlite3.Connection], None]:
    """What every request made for a work checks as it is sent: no source has withdrawn the work
    and the task still wants it. An ``attempt`` at the work itself is counted."""

    def check(c: sqlite3.Connection) -> None:
        require(key not in settle(lib, c, run), "withdrawn")
        require(not dropped(c, run, key), "dropped")
        if attempt:
            c.execute(
                "UPDATE works SET attempt=attempt+(state!='active'),state='active' "
                "WHERE run=? AND id=?",
                (run, key),
            )

    return check


def withdraw(
    lib: Library, run: str, key: str, w: Stored, reason: str, *, paper: bool = True
) -> None:
    """A source says this work is withdrawn: out of the task. When the paper itself is withdrawn
    (not only this submission of it), the library lists its identifier, and ``settle`` takes the
    paper's other editions and preprints, in this task and every other."""
    if paper:
        ident = parse_identifier(w.identifier)
        lib.registry.mark_withdrawn(ident.namespace.value, ident.value, reason)
    with transaction(lib) as c:
        access(lib, c, run, "transfer")
        if key not in settle(lib, c, run):
            exclude(c, run, key, reason)
        _set(c, run, key, state="unavailable", error="withdrawn", retry=0)


def acquire(lib: Library, run: str, key: str, transport: httpx.BaseTransport | None = None) -> None:
    with provider.lock(lib, "edition:" + key):
        with transaction(lib) as c:
            access(lib, c, run, "transfer")
            if key in settle(lib, c, run):  # withdrawn since it was screened
                return
        r, w, row = lookup(lib, run, key, "transfer")
        if row["state"] not in ("pending", "active", "retry_wait") or row["retry"] > time.time():
            return
        path = stage(lib, run, key)
        temp = path.with_suffix(".part")
        temp.unlink(missing_ok=True)
        source = sources.source_of(parse_identifier(w.identifier))
        try:
            if v := archived(lib, w, r["scope"].cutoff):
                ident = parse_identifier(w.identifier)
                if ident.namespace == Namespace.ARXIV and re.fullmatch(
                    r"v[1-9]\d*", v["version_label"]
                ):
                    edition = f"arxiv:{ident.value}{v['version_label']}"
                    w = w.model_copy(update={"edition": edition})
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
                    metadata=w.model_dump_json(),
                )
                path.unlink(missing_ok=True)
                return
            require(source, "no_route")
            require(source in r["scope"].providers, "provider_denied")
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
                    "SELECT w.run,w.hash,w.metadata,json_extract(r.spec,'$.cutoff') FROM works w JOIN runs r ON w.run=r.id WHERE w.id=? AND w.run!=? AND w.state='verified' AND w.intake IN ('pending','accepted') AND r.account=? AND json_extract(r.spec,'$.project')=? AND json_extract(r.spec,'$.cohort')=?",
                    (key, run, r["account"], r["scope"].project, r["scope"].cohort),
                ).fetchone()
            # Another cutoff may resolve an unversioned identifier to another version.
            if joined and not (
                parse_identifier(w.identifier).version or joined[3] == r["scope"].cutoff
            ):
                joined = None
            if not path.exists():
                if joined and stage(lib, joined[0], key).is_file():
                    os.link(stage(lib, joined[0], key), temp)
                    require(hash_file(temp) == joined[1], "archive_conflict")
                    theirs = Stored.model_validate_json(joined[2])
                    w = w.model_copy(
                        update={"edition": theirs.edition, "edition_date": theirs.edition_date}
                    )
                    update(lib, run, key, metadata=w.model_dump_json())
                    h, gap = verify(lib, temp, w, titled=titled(w))
                else:
                    check_pressure(lib)
                    w, h, gap = fetch(lib, run, key, w, r["scope"].cutoff, temp, transport)
                quota(lib, temp, h)
                temp.chmod(0o400)
                _fsync_path(temp)
                lookup(lib, run, key, "transfer")
                temp.replace(path)
                _fsync_path(path.parent)
            else:
                h, gap = verify(lib, path, w, titled=titled(w))
                quota(lib, path, h)
            update(
                lib, run, key, state="verified", hash=h, error=None, retry=0, representation_gap=gap
            )
        except sources.Withdrawn as e:
            withdraw(lib, run, key, w, e.message, paper=e.paper)
        except (OSError, LibraryError) as e:
            code = e.code if isinstance(e, LibraryError) else "storage"
            if code in ("cancelled", "revoked", "absent", "not_running", "invalid_policy"):
                raise
            if code == "dropped":  # taken up again if the task takes the work back
                update(lib, run, key, state="pending", error=None, retry=0)
                return
            if code == "incomplete" and row["attempt"] >= 5:
                code = "corrupt"  # the same bytes keep arriving
            state = "conflict" if code.endswith("conflict") else "retry_wait"
            if code in PERMANENT:
                state = "unavailable"
            # One transaction: a delivery source added since this attempt read the scope keeps
            # the edition retryable instead of persisting a stale denial.
            with transaction(lib) as c:
                current = access(lib, c, run, "transfer")["scope"].providers
                if code == "provider_denied" and source in current:
                    state = "retry_wait"
                after = (
                    e.until
                    if isinstance(e, provider.Cooldown)
                    else time.time()
                    + (1 if code == "busy" else min(3600, 5 * 2 ** min(row["attempt"], 10)))
                )
                _set(
                    c,
                    run,
                    key,
                    state=state,
                    error=code,
                    retry=after if state != "unavailable" else 0,
                )
        finally:
            temp.unlink(missing_ok=True)


def substitute(
    lib: Library, run: str, key: str, transport: httpx.BaseTransport | None = None
) -> bool:
    """Once per undeliverable work: add its arXiv preprint as a work of its own, counted as one
    with the request, which stays listed as missing. True when the search was put off."""
    with provider.lock(lib, "edition:" + key):
        r, w, row = lookup(lib, run, key, "transfer")
        if row["state"] != "unavailable" or row["error"] not in SUBSTITUTABLE:
            return False
        ident = parse_identifier(w.identifier)
        requests = sources.Requests(
            lib, run, key, transport, authorize(lib, run, key, attempt=False)
        )
        base = stopped = None
        try:
            base, stopped = sources.preprint(
                requests, ident, w.title, w.author, r["scope"].providers
            )
        except sources.Withdrawn as e:
            withdraw(lib, run, key, w, e.message, paper=e.paper)
            return False
        except (OSError, LibraryError) as e:
            code = e.code if isinstance(e, LibraryError) else "storage"
            if code in ("cancelled", "revoked", "absent", "not_running", "invalid_policy"):
                raise
            if code == "dropped":  # searched if the task takes the work back
                return False
            # A refusal or a bot check is the search's answer; an outage is tried again.
            if code not in PERMANENT | {"budget_reached"}:
                after = e.until if isinstance(e, provider.Cooldown) else time.time() + 60
                update(lib, run, key, retry=after)
                return True
            stopped = code
        with transaction(lib) as c:
            access(lib, c, run, "transfer")
            found = _add_preprint(lib, c, run, key, w, base) if base else None
            log(c, run, "substitute_search", key=key, found=found, stopped=stopped)
        return False


def _add_preprint(
    lib: Library, c: sqlite3.Connection, run: str, key: str, w: Stored, base: str
) -> str | None:
    """The preprint as a work counted with the request. None when the request has been withdrawn
    or delivered while it was searched for, or the preprint itself is withdrawn."""
    gone = settle(lib, c, run)
    state, error = c.execute(
        "SELECT state,error FROM works WHERE run=? AND id=?", (run, key)
    ).fetchone()
    if key in gone or state != "unavailable" or dropped(c, run, key):
        return None
    if lib.registry.withdrawn_identifier("arxiv", base):
        return None
    copy = Stored(identifier=f"arxiv:{base}", title=w.title, author=w.author, substitute_for=key)
    pid = resolve(lib, copy)
    found = copy.key()
    for other, metadata in c.execute(
        "SELECT id,metadata FROM works WHERE run=?", (run,)
    ).fetchall():
        held_as = parse_identifier(Stored.model_validate_json(metadata).identifier)
        if held_as.namespace == Namespace.ARXIV and held_as.value == base:
            found = other  # already screened: only count the two as one
            break
    else:
        c.execute(
            "INSERT INTO works(run,id,metadata,reason,local,paper) VALUES(?,?,?,?,?,?)",
            (
                run,
                found,
                copy.model_dump_json(),
                f"Preprint of {w.identifier}, not deliverable: {error}",
                int(bool(pid)),
                pid,
            ),
        )
        log(c, run, "included", key=found, reason="preprint substitute")
    if not c.execute("SELECT 1 FROM decisions WHERE run=? AND id=?", (run, found)).fetchone():
        decide(c, run, found, key, False, "preprint of the requested work")
    return found


@contextmanager
def admission(lib: Library, run: str, key: str) -> Iterator[None]:
    with transaction(lib) as c:
        access(lib, c, run, "transfer")
        require(key not in settle(lib, c, run), "withdrawn")
        require(not dropped(c, run, key), "dropped")
        yield


def metadata(lib: Library, run: str, key: str) -> dict[str, Any]:
    r, w, row = lookup(lib, run, key, "transfer")
    require(row["state"] == "unavailable", "not_unavailable")
    ident = parse_identifier(w.identifier)
    require(sources.source_of(ident) in r["scope"].providers, "provider_denied")
    with transaction(lib) as c:
        require(key not in settle(lib, c, run), "withdrawn")
    item = survey_intake.SurveyItem(
        item_id=key,
        source_kind="paper",
        source_url=sources.landing(ident),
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
        ident = parse_identifier(w.edition or w.identifier)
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
            with transaction(lib) as c:
                gone = settle(lib, c, run)
            if key in gone:  # withdrawn since the download
                update(lib, run, key, state="unavailable", error="withdrawn", retry=0)
                path.unlink(missing_ok=True)
                return
            item = survey_intake.SurveyItem(
                item_id=key,
                source_kind="paper",
                source_url=sources.landing(ident),
                title=w.title,
                identifiers=[str(ident)],
                version_label=ident.version,
                updated_at=w.edition_date,  # the version's day, so later cutoffs can tell
                date_source=sources.history_url(ident.value) if w.edition_date else None,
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
        require(key not in settle(lib, c, run), "withdrawn")
        current = c.execute("SELECT * FROM works WHERE run=? AND id=?", (run, key)).fetchone()
        require(
            current["hash"] == row["hash"] and current["state"] != "conflict", "binding_conflict"
        )
        pin = dict(
            key=key,
            identifier=w.edition or w.identifier,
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
        settle(lib, c, run)
        keys = list(
            c.execute(
                "SELECT id,state,metadata FROM works WHERE run=? AND (intake='accepted' OR NOT EXISTS(SELECT 1 FROM decisions d WHERE d.run=works.run AND d.id=works.id AND withdrawn=1)) AND retry<=? AND (state IN ('active','pending','retry_wait') OR (state='verified' AND intake IN ('pending','accepted'))) ORDER BY state='verified' DESC,attempt,rowid",
                (run, time.time()),
            )
        )
    errors: dict[str, str] = {}
    blocked: set[str | None] = set()  # sources that asked for a pause; None: the whole host
    for key, state, stored in keys:
        try:
            if state != "verified":
                ident = parse_identifier(Stored.model_validate_json(stored).identifier)
                source = sources.source_of(ident)
                if blocked & {None, source}:
                    continue
                acquire(lib, run, key, transport)
                _, _, row = lookup(lib, run, key, "transfer")
                if row["error"] in ("pressure", "quota_exceeded"):
                    blocked.add(None)
                elif row["error"] in ("busy", "cooldown", "provider_outage"):
                    blocked.add(source)
            handoff(lib, run, key)
        except ValueError:
            update(lib, run, key, state="conflict", error="invalid_metadata")
        except (LibraryError, OSError) as e:
            errors[key] = e.code if isinstance(e, LibraryError) else "storage"
            if errors[key] not in ("busy", "storage", "receipt_conflict"):
                raise
    for key in unsearched(lib, run):
        try:
            if substitute(lib, run, key, transport):
                break  # paced or unreachable: the others would be too; the next pass goes on
        except LibraryError as e:
            if e.code != "busy":
                raise
            errors[key] = e.code
    return dict(eligible=len(keys), deferred=bool(blocked), errors=errors)


def unsearched(lib: Library, run: str) -> list[str]:
    """Undeliverable works whose preprint has not been looked for."""
    with transaction(lib) as c:
        r = access(lib, c, run, "transfer")
        if "arxiv" not in r["scope"].providers:
            return []
        settle(lib, c, run)
        rows = c.execute(
            "SELECT id,metadata,error FROM works w WHERE run=? AND state='unavailable' AND retry<=? "  # noqa: S608
            "AND " + STANDING + " "
            "AND NOT EXISTS (SELECT 1 FROM decisions d WHERE d.run=w.run AND d.id=w.id AND withdrawn=1) "
            "AND NOT EXISTS (SELECT 1 FROM events e WHERE e.run=w.run AND e.kind='substitute_search' "
            "AND json_extract(e.payload,'$.key')=w.id)",
            (run, time.time()),
        ).fetchall()
    return [
        key
        for key, stored, error in rows
        if error in SUBSTITUTABLE
        and parse_identifier(Stored.model_validate_json(stored).identifier).namespace
        not in (Namespace.ARXIV, Namespace.LOCAL)
    ]
