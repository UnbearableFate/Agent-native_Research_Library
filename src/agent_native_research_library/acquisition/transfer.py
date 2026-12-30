"""Durable per-edition acquisition and independent reader/intake outboxes."""

import json
import mmap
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
from ..dates import normalise_date
from ..errors import LibraryError
from ..identifiers import edition_order, parse_identifier
from ..library import Library
from ..schemas import Namespace
from ..storage import _fsync_path, hash_file
from . import provider, sources
from .ledger import access, log, transaction
from .policy import root
from .service import STANDING, Stored, decide, dropped, exclude, resolve, settle, stop

# Outcomes that waiting does not fix: the work stays unavailable.
PERMANENT = frozenset(
    {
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
        "source_not_configured",
        "local_required",
        "redirect_denied",
        "redirect_deferred",
    }
)
# One address does not work now; another one of the same edition may.
BROKEN_ADDRESS = frozenset({"provider_outage", "invalid_page", "unknown_extent", "incomplete"})
# Of the permanent ones, those an arXiv preprint of the same work may answer.
SUBSTITUTABLE = PERMANENT - {"version_withdrawn", "outside_cutoff", "local_required"}

CUT_FILES = 5  # so often a file may arrive cut before it counts as cut at its source


# An unresolvable ID or a login error is not evidence that the record exists. The
# metadata outbox and the supervisor use the same predicate (works alias w).
METADATA_ELIGIBLE = """w.state='unavailable' AND json_type(w.metadata,'$.facts')='object'
    AND (json_extract(w.metadata,'$.facts.title') IS NOT NULL
      OR json_extract(w.metadata,'$.facts.published') IS NOT NULL
      OR json_extract(w.metadata,'$.facts.abstract') IS NOT NULL
      OR json_array_length(w.metadata,'$.facts.authors')>0)"""


def searches(runs: str) -> str:
    """SQL: the last search for a preprint of each work of these runs (SQL as well), unless it is to
    be made again: ``run``, ``work`` and the withdrawn papers that it ``passed`` over (JSON). One
    pass over the events, however many works there are."""
    return (
        "(SELECT run,work,passed FROM (SELECT run,kind,json_extract(payload,'$.key') AS work,"  # noqa: S608
        "json_extract(payload,'$.passed') AS passed,max(rowid) FROM events "
        f"WHERE run IN ({runs}) AND kind IN ('substitute_search','search_reopened') "
        "GROUP BY run,work) WHERE kind='substitute_search')"
    )


def accepted(runs: str) -> str:
    """SQL: run and work of each metadata-only record of these runs that the intake has taken.
    One pass over the events as well."""
    return (
        "(SELECT run,json_extract(payload,'$.key') FROM events "  # noqa: S608
        f"WHERE run IN ({runs}) AND kind='metadata_accepted')"
    )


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
    if fields.get("state") in ("conflict", "ineligible"):
        c.execute("UPDATE runs SET epoch=epoch+1 WHERE id=?", (run,))
    fields.pop("metadata", None)  # facts live in works, never copy the abstract into audit events
    log(c, run, "changed", key=key, **fields)


def holdings(lib: Library, w: Stored, cutoff: str) -> list[dict[str, Any]]:
    """Same-source PDF candidates, newest edition first. Missing dates remain unknown, never proof
    of timeliness."""
    pid = resolve(lib, w)
    paper = lib.registry.get_paper(pid) if pid else None
    if not paper or paper["withdrawn"]:
        return []
    ident = parse_identifier(w.edition or w.identifier)
    found = []
    for v in reversed(edition_order(paper["versions"])):
        if not v["digest"] or v.get("media_type") != "application/pdf":
            continue
        if v["source"] != ident.namespace or (
            ident.version and v["version_label"] != ident.version
        ):
            continue
        dated = (v.get("version_date") or {}).get("date")
        if ident.namespace == Namespace.LOCAL and v["digest"] != ident.value:
            continue
        public = (v.get("metadata") or {}).get("published_at") or paper.get("first_public_date")
        public_date = normalise_date(public)
        if (dated and dated > cutoff) or (public_date and public_date[0] > cutoff):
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


_REVISION_END = re.compile(rb"(?<![^\s>])startxref\s+(\d+)\s+%%EOF")
# Behind the last such mark, one of these shows that the file was cut short: the end of an object
# that the mark was in; or, comments and padding aside, another revision, or an end that breaks off
# in the first word of one or in "12 0 obj", which may be written on several lines.
_OBJECT_END = re.compile(rb"\bend(?:obj|stream)\b")
_WORDS = (b"xref", b"startxref", b"trailer", b"endobj", b"endstream")
_BEGUN = b"|".join(w[:n] for w in _WORDS for n in range(1, len(w)))
_GOES_ON = re.compile(
    rb"(?<!\w)(?:\d+\s+\d+\s+obj|(?:start)?xref\s*(?:\d|\Z)|trailer\s*(?:<<|\Z))"
    rb"|(?:(?:\A|[\r\n])[ \t]*|>)(?:0*[1-9]\d*(?:\s+(?:\d+(?:\s+(?:ob?)?)?)?)?|" + _BEGUN + rb")\Z"
)
_COMMENT = re.compile(rb"(?:\A|(?<=[\r\n]))[ \t]*%[^\r\n]*")
_TABLE = re.compile(rb"\s*(?:xref\b|\d+\s+\d+\s+obj\b.{0,4096}?/XRef\b)", re.DOTALL)
_ATTACHED = re.compile(rb"\bstream\s*(?=%PDF-)")
_ATTACHED_END = re.compile(rb"%%EOF\s*endstream\b")


def _of_attached(path: Path, end: re.Match[bytes], start: int) -> bool:
    """Whether this end mark, found in the bytes from ``start`` on, is that of a PDF attached to
    this one, which was cut short behind it: the place that it gives for the table of objects is
    counted from the header of the file that it ends."""
    with path.open("rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as data:
        table, until = min(int(end[1]), len(data)), start + end.start()
        # A copy of the original gives the same place as that one: it may be there in full.
        own = any(_TABLE.match(data, x + table) for x in (0, data.find(b"%PDF-")))
        return any(
            _TABLE.match(data, m.end() + table)
            and not (own and _ATTACHED_END.search(data, m.end(), until))
            for m in _ATTACHED.finditer(data, 0, until)
        )


def verify(lib: Library, path: Path, work: Stored, *, titled: bool) -> tuple[str, str | None]:
    """The hash of a whole PDF of this edition, and what could not be checked in it. ``titled``:
    its first pages must carry the work's title."""
    with path.open("rb") as f:
        require(b"%PDF-" in f.read(1024), "not_pdf")
        start = f.seek(max(0, path.stat().st_size - 2048))
        tail = f.read()
    ends = list(_REVISION_END.finditer(tail))
    require(ends, "incomplete")
    # Some publishers' files go on after the end mark, but not with a revision cut short.
    rest = _COMMENT.sub(b" ", tail[ends[-1].end() :].replace(b"\0", b" "))
    more = _OBJECT_END.search(rest) or _GOES_ON.search(re.sub(rb"%[^\r\n]*", b" ", rest))
    require(not more and not _of_attached(path, ends[-1], start), "incomplete")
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
        found = sources.title_on(pages, _title(work))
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


def _title(w: Stored) -> str:
    return (w.facts.title if w.facts else None) or w.title or (w.known.title if w.known else "")


def _eligible(w: Stored, cutoff: str) -> None:
    """Check the selected version, not only the paper's first public date."""
    ident = parse_identifier(w.identifier)
    resolved = parse_identifier(w.edition or w.identifier)
    require(
        (ident.namespace, ident.value) == (resolved.namespace, resolved.value)
        and (not ident.version or ident.version == resolved.version),
        "edition_conflict",
    )
    facts = w.facts
    for value in (w.edition_date, facts.published if facts else None):
        require(not value or value <= cutoff, "outside_cutoff")
    if not facts or facts.edition != w.edition:
        return  # the current arXiv header may describe a later title
    # An unpinned arXiv hint can describe a different revision. A publisher's
    # preprint substitute likewise has its own identity and source metadata.
    if w.substitute_for or (
        ident.namespace == Namespace.ARXIV and not ident.version and resolved.version != "v1"
    ):
        return
    expected = w.title or (w.known.title if w.known and ident.namespace != Namespace.ARXIV else "")
    if facts.title and expected:
        require(sources._plain(facts.title) == sources._plain(expected), "metadata_conflict")
    # Dates are checked against the cutoff, not each other. Online-first, issue,
    # preprint and revision dates can all legitimately differ for a single work.
    if facts.authors and w.author:
        require(
            sources._words(facts.authors[0]) & sources._words(w.author)
            or sources._plain(facts.authors[0]) == sources._plain(w.author),
            "metadata_conflict",
        )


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
    guard = authorize(lib, run, key, attempt=True)
    requests = sources.Requests(lib, run, key, w.identifier, transport, guard)
    plan = sources.plan(requests, parse_identifier(w.edition or w.identifier), cutoff)
    w = w.model_copy(
        update={
            "edition": plan.edition,
            "edition_date": plan.date or w.edition_date,
            "facts": plan.facts.supplement(w.facts) if plan.facts else w.facts,
        }
    )
    # Keep the observation even if a mismatch or a closed publisher ends the attempt.
    update(lib, run, key, metadata=w.model_dump_json())
    _eligible(w, cutoff)
    failed: LibraryError | None = None
    for attempt in plan.attempts:
        temp.unlink(missing_ok=True)
        try:
            attempt(temp)
            h, gap = verify(lib, temp, w, titled=titled(w))
            return w, h, gap
        except LibraryError as exc:
            if exc.code not in PERMANENT | BROKEN_ADDRESS or exc.code == "challenge":
                raise  # a bot check ends the attempt
            # The other addresses hold the same edition. An address that may recover is worth
            # another attempt, so it outranks a permanent answer.
            if not failed or (exc.code in BROKEN_ADDRESS and failed.code in PERMANENT):
                failed = exc
    raise failed or LibraryError(plan.unavailable, "No address to fetch this edition from")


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


def withdraw(lib: Library, run: str, key: str, reason: str) -> None:
    """A source says that this work is withdrawn: out of the task. If the paper itself is, not only
    this submission of it, the library has listed it by now, and ``settle`` takes its other
    editions and preprints, in this task and every other."""
    with transaction(lib) as c:
        access(lib, c, run, "transfer")
        standing = settle(lib, c, run).get(key)
        if standing is None:
            exclude(c, run, key, reason)
        elif reason == sources.SUBMISSION_WITHDRAWN != standing:
            # On no list, so it has to be kept here: the notice of the paper may be taken back.
            log(c, run, "source_withdrawn", key=key, reason=reason)
        _set(c, run, key, state="unavailable", error="withdrawn", retry=0)


def hold(lib: Library, run: str, key: str) -> None:
    """After ``authorize`` stopped a request: out of the task if a source has withdrawn the work, else
    taken up again as soon as the task wants it. Judged anew, as nothing of that check was kept: an
    operator may have cleared the notice since."""
    with transaction(lib) as c:
        access(lib, c, run, "transfer")
        if key in settle(lib, c, run):
            _set(c, run, key, state="unavailable", error="withdrawn", retry=0)
        else:
            _set(c, run, key, state="pending", error=None, retry=0)


def acquire(lib: Library, run: str, key: str, transport: httpx.BaseTransport | None = None) -> None:
    with provider.lock(lib, "edition:" + key):
        with transaction(lib) as c:
            access(lib, c, run, "transfer")
            if key in settle(lib, c, run) or dropped(c, run, key):
                return
        r, w, row = lookup(lib, run, key, "transfer")
        if row["state"] not in ("pending", "active", "retry_wait") or row["retry"] > time.time():
            return
        path = stage(lib, run, key)
        temp = path.with_suffix(".part")
        temp.unlink(missing_ok=True)
        source = sources.source_of(parse_identifier(w.identifier))
        try:
            _eligible(w, r["scope"].cutoff)
            if v := archived(lib, w, r["scope"].cutoff):
                ident = parse_identifier(w.identifier)
                edition = str(ident)
                if ident.namespace == Namespace.ARXIV and re.fullmatch(
                    r"v[1-9]\d*", v["version_label"]
                ):
                    edition = f"arxiv:{ident.value}{v['version_label']}"
                w = w.model_copy(
                    update={
                        "edition": edition,
                        "edition_date": (v.get("version_date") or {}).get("date") or w.edition_date,
                    }
                )
                _eligible(w, r["scope"].cutoff)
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
            require(r["local"], "local_required")
            require(source in r["scope"].providers, "source_not_configured")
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
                    require(not w.edition or w.edition == theirs.edition, "edition_conflict")
                    w = w.model_copy(
                        update={
                            "edition": theirs.edition,
                            "edition_date": theirs.edition_date or w.edition_date,
                            "facts": theirs.facts.supplement(w.facts) if theirs.facts else w.facts,
                        }
                    )
                    update(lib, run, key, metadata=w.model_dump_json())
                    _eligible(w, r["scope"].cutoff)
                    h, gap = verify(lib, temp, w, titled=titled(w))
                else:
                    check_pressure(lib)
                    w, h, gap = fetch(lib, run, key, w, r["scope"].cutoff, temp, transport)
                quota(lib, temp, h)
                temp.chmod(0o400)
                _fsync_path(temp)
                # Pin the verified hash before the rename. A crash must never make an
                # unrelated PDF already at the final path eligible for handoff.
                update(lib, run, key, hash=h)
                temp.replace(path)
                _fsync_path(path.parent)
            else:
                require(
                    w.edition
                    and row["hash"]
                    and not path.is_symlink()
                    and hash_file(path) == row["hash"],
                    "archive_conflict",
                )
                h, gap = verify(lib, path, w, titled=titled(w))
                quota(lib, path, h)
            update(
                lib, run, key, state="verified", hash=h, error=None, retry=0, representation_gap=gap
            )
        except sources.Withdrawn as e:
            withdraw(lib, run, key, e.message)
        except (OSError, LibraryError) as e:
            code = e.code if isinstance(e, LibraryError) else "storage"
            if code in ("cancelled", "revoked", "absent", "not_running", "invalid_policy"):
                raise
            if code in ("dropped", "withdrawn"):
                hold(lib, run, key)
                return
            if code == "incomplete" and _cut_before(lib, run, key) >= CUT_FILES:
                code = "corrupt"  # the same bytes keep arriving
            state = "conflict" if code.endswith("conflict") else "retry_wait"
            if isinstance(e, sources.Ineligible) or code == "outside_cutoff":
                state = "ineligible"
            elif code in PERMANENT:
                state = "unavailable"
            # One transaction: a delivery source added since this attempt read the scope keeps
            # the edition retryable instead of persisting a stale denial.
            with transaction(lib) as c:
                current = access(lib, c, run, "transfer")["scope"].providers
                if code == "source_not_configured" and source in current:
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
                    retry=after if state == "retry_wait" else 0,
                )
        finally:
            temp.unlink(missing_ok=True)


def _cut_before(lib: Library, run: str, key: str) -> int:
    """How often a file of this work has arrived incomplete. Attempts that ended before a file
    arrived, at an outage or a refusal, say nothing about the file."""
    with transaction(lib) as c:
        [times] = c.execute(
            "SELECT count(*) FROM events WHERE run=? AND kind='changed' "
            "AND json_extract(payload,'$.key')=? AND json_extract(payload,'$.error')='incomplete'",
            (run, key),
        ).fetchone()
    return int(times)


def substitute(
    lib: Library, run: str, key: str, transport: httpx.BaseTransport | None = None
) -> bool:
    """Once per undeliverable work: add its arXiv preprint as a work of its own, counted as one
    with the request, which stays listed as missing. True when the search was put off."""
    with provider.lock(lib, "edition:" + key):
        r, w, row = lookup(lib, run, key, "transfer")
        if (
            r["state"] != "running"
            or stop(r)
            or "arxiv" not in r["scope"].providers
            or row["state"] != "unavailable"
            or row["error"] not in SUBSTITUTABLE
        ):
            return False
        ident = parse_identifier(w.identifier)
        if ident.namespace in (Namespace.ARXIV, Namespace.LOCAL):
            return False
        guard = authorize(lib, run, key, attempt=False)
        requests = sources.Requests(lib, run, key, w.identifier, transport, guard)
        base = stopped = None
        passed: list[str] = []
        try:
            recorded = w.facts.authors if w.facts else []
            base, passed, stopped = sources.preprint(
                requests, ident, _title(w), w.author, recorded, r["scope"].providers
            )
        except sources.Withdrawn as e:
            withdraw(lib, run, key, e.message)
            return False
        except (OSError, LibraryError) as e:
            code = e.code if isinstance(e, LibraryError) else "storage"
            if code in ("cancelled", "revoked", "absent", "not_running", "invalid_policy"):
                raise
            if code == "metadata_conflict":
                update(lib, run, key, state="conflict", error=code)
                return False
            if code in ("dropped", "withdrawn"):  # searched if that is taken back
                return False
            # What the search met for good is its answer; an outage and a source that refuses this
            # host are tried again.
            if code not in PERMANENT | {"budget_reached"}:
                after = e.until if isinstance(e, provider.Cooldown) else time.time() + 60
                update(lib, run, key, retry=after)
                return True
            stopped = code
        with transaction(lib) as c:
            current = access(lib, c, run, "transfer")
            gone = key in settle(lib, c, run) or dropped(c, run, key)
            [state] = c.execute(
                "SELECT state FROM works WHERE run=? AND id=?", (run, key)
            ).fetchone()
            if gone or state != "unavailable":
                return False  # as above, or it is being fetched again
            if current["state"] != "running" or stop(current):
                base, stopped = None, "exploration_ended"
            elif base and lib.registry.withdrawn_identifier("arxiv", base):
                passed = [*passed, base]
                base = None
            found = _add_preprint(lib, c, run, key, base) if base else None
            # Only a search that found nothing is made again when one of these is off the list.
            passed = [] if found else passed
            log(c, run, "substitute_search", key=key, found=found, stopped=stopped, passed=passed)
        return False


def _add_preprint(lib: Library, c: sqlite3.Connection, run: str, key: str, base: str) -> str:
    """The preprint as a work counted with the request."""
    error, requested = c.execute(
        "SELECT error,json_extract(metadata,'$.identifier') FROM works WHERE run=? AND id=?",
        (run, key),
    ).fetchone()
    copy = Stored(identifier=f"arxiv:{base}", substitute_for=key)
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
                f"Preprint of {requested}, not deliverable: {error}",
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


def _item(key: str, w: Stored, path: Path | None = None) -> survey_intake.SurveyItem:
    """One mapping for the PDF and metadata outboxes. Never turn an author hint into a list."""
    ident = parse_identifier(w.edition or w.identifier)
    observed = w.facts
    preprint = ident.namespace == Namespace.ARXIV
    published = observed.published if observed else None
    source = observed.source if observed else None
    if not source and w.edition_date and preprint:
        source = sources.history_url(ident.value)
    if not source and (hint := normalise_date(w.published or str(w.year or ""))):
        published, source = hint[0], "submitted_hint"
    return survey_intake.SurveyItem(
        item_id=key,
        source_kind="paper",
        source_url=sources.landing(ident),
        identifiers=[str(ident)],
        version_label=ident.version,
        title=_title(w) or None,
        authors=observed.authors if observed else [],
        abstract=observed.abstract if observed else None,
        published_at=published,
        public_date_kind=observed.date_kind if observed else ("preprint_v1" if preprint else None),
        updated_at=w.edition_date,
        date_source=source,
        evidence_origins=[
            dict(kind="public_metadata", source=observed.source, edition=observed.edition)
        ]
        if observed
        else [],
        path=str(path) if path else None,
        media_type="application/pdf" if path else None,
    )


def _late_fill(lib: Library, run: str, key: str, w: Stored, job: dict[str, Any]) -> None:
    """Enrich an old receipt independently; the original job and fingerprint are immutable."""
    if not w.facts:
        return
    prior = job["payload"]
    item = _item(key, w)
    if not any(
        getattr(item, name) and not prior.get(name)
        for name in ("title", "authors", "abstract", "published_at", "updated_at")
    ):
        return
    # An earlier accepted job remains binding even after a stop. Any supplemental
    # operation, unlike that reconciliation, still needs the current transfer grant.
    try:
        with transaction(lib) as c:
            scope = access(lib, c, run, "transfer")["scope"]
        _eligible(w, scope.cutoff)
        require(
            sources.source_of(parse_identifier(w.identifier)) in scope.providers,
            "source_not_configured",
        )
        submission = "fill-" + digest([job["job_id"], item.model_dump(mode="json")])[:48]
        ack = survey_intake._accept(
            lib, submission, scope.project, item, admission=admission(lib, run, key)
        )
    except (OSError, LibraryError) as exc:
        with transaction(lib) as c:
            log(
                c,
                run,
                "metadata_fill_failed",
                key=key,
                code=exc.code if isinstance(exc, LibraryError) else "storage",
            )
        return
    _metadata_ack(lib, run, key, submission, ack["job_id"])


def _metadata_ack(lib: Library, run: str, key: str, submission: str, job: str) -> None:
    with transaction(lib) as c:
        if not c.execute(
            "SELECT 1 FROM events WHERE run=? AND kind='metadata_accepted' AND json_extract(payload,'$.submission')=?",
            (run, submission),
        ).fetchone():
            log(c, run, "metadata_accepted", key=key, job=job, submission=submission)


def metadata(lib: Library, run: str, key: str) -> dict[str, Any]:
    """Recover an existing receipt first: enrichment must never change its fingerprint."""
    with provider.lock(lib, "edition:" + key):
        r, w, row = lookup(lib, run, key, "transfer")
        require(row["state"] == "unavailable", "not_unavailable")
        with transaction(lib) as c:
            require(key not in settle(lib, c, run), "withdrawn")
            require(not dropped(c, run, key), "dropped")
        submission = "meta-" + digest([run, key])[:48]
        previous = survey_intake.get_survey_status(lib, submission)["items"]
        job = None
        if previous:
            require(
                len(previous) == 1
                and previous[0]["item_id"] == key
                and not previous[0].get("media_type"),
                "receipt_conflict",
            )
            ack = dict(item_id=key, job_id=previous[0]["job_id"], status="accepted", duplicate=True)
            job = lib.registry.get_job(ack["job_id"])
            require(
                job
                and job["payload"].get("identifiers")
                in (
                    [str(parse_identifier(w.identifier))],
                    [str(parse_identifier(w.edition or w.identifier))],
                ),
                "receipt_conflict",
            )
        else:
            require(
                sources.source_of(parse_identifier(w.identifier)) in r["scope"].providers,
                "source_not_configured",
            )
            with transaction(lib) as c:
                require(
                    c.execute(
                        "SELECT 1 FROM works w WHERE run=? AND id=? AND " + METADATA_ELIGIBLE,  # noqa: S608
                        (run, key),
                    ).fetchone(),
                    "metadata_unverified",
                )
            _eligible(w, r["scope"].cutoff)
            ack = survey_intake._accept(
                lib,
                submission,
                r["scope"].project,
                _item(key, w),
                admission=admission(lib, run, key),
            )
        _metadata_ack(lib, run, key, submission, ack["job_id"])
        if job:
            _late_fill(lib, run, key, w, job)
        return dict(ack, submission_id=submission)


def _discard(lib: Library, run: str, key: str) -> None:
    """Take a ready original that is withdrawn by now out of the task, with its file: before
    another pass, once an operator has cleared the notice, can take up the work again."""
    with provider.lock(lib, "edition:" + key):
        with transaction(lib) as c:
            access(lib, c, run, "transfer")
            if key not in settle(lib, c, run):
                return  # cleared meanwhile: handed on next time
            _set(c, run, key, state="unavailable", error="withdrawn", retry=0)
        stage(lib, run, key).unlink(missing_ok=True)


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
            with transaction(lib) as c:
                access(lib, c, run, "transfer")
                gone = key in settle(lib, c, run)
            if gone:
                _discard(lib, run, key)
                return
            try:
                _eligible(w, r["scope"].cutoff)
                ack = survey_intake._accept(
                    lib,
                    submission,
                    r["scope"].project,
                    _item(key, w, path),
                    expected_digest=row["hash"],
                    admission=admission(lib, run, key),
                )
            except LibraryError as e:
                if e.code in ("changed_file", "metadata_conflict", "edition_conflict"):
                    update(lib, run, key, state="conflict", intake="failed", error=e.code)
                elif e.code == "outside_cutoff":
                    update(lib, run, key, state="ineligible", error=e.code)
                else:
                    update(lib, run, key, error=e.code, retry=time.time() + 60)
                return
            update(lib, run, key, reconcile=True, intake="accepted", job=ack["job_id"], error=None)
            return
        item = items[0]
        job = lib.registry.get_job(item["job_id"])
        require(
            len(items) == 1
            and job
            and job["payload"]["digest"] == row["hash"]
            and item["item_id"] == key
            and job["payload"].get("identifiers") == [str(ident)],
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
            if not existing_only and job:
                _late_fill(lib, run, key, w, job)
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


def _pin(path: Path, pinned: Path) -> None:
    """Hold the bytes at ``path`` under a private name. Linux refuses a hard link to another
    member's read-only file (``fs.protected_hardlinks``): those bytes are copied."""
    try:
        os.link(path, pinned)
    except PermissionError:
        shutil.copyfile(path, pinned)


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
            _pin(path, pinned)
        except FileNotFoundError:
            _pin(lib.archive.artifact_path(row["hash"], "application/pdf"), pinned)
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
                elif row["error"] in ("busy", "cooldown", "provider_outage", "source_refused"):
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
        r = access(lib, c, run)
        if r["state"] != "running" or stop(r) or "arxiv" not in r["scope"].providers:
            return []
        settle(lib, c, run)
        rows = c.execute(
            "SELECT id,metadata,error FROM works w WHERE run=? AND state='unavailable' AND retry<=? "  # noqa: S608
            "AND " + STANDING + " "
            "AND NOT EXISTS (SELECT 1 FROM decisions d WHERE d.run=w.run AND d.id=w.id AND withdrawn=1) "
            "AND w.id NOT IN (SELECT work FROM " + searches("?") + ")",
            (run, time.time(), run),
        ).fetchall()
    return [
        key
        for key, stored, error in rows
        if error in SUBSTITUTABLE
        and parse_identifier(Stored.model_validate_json(stored).identifier).namespace
        not in (Namespace.ARXIV, Namespace.LOCAL)
    ]
