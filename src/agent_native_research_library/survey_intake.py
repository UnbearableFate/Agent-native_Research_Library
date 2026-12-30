"""Accept agent-collected material on this host; never fetch a URL in a manifest."""

from __future__ import annotations

import codecs
import fcntl
import hashlib
import json
import os
import re
import sqlite3
import stat
import tempfile
from collections.abc import Iterator
from contextlib import AbstractContextManager, ExitStack, contextmanager, nullcontext
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from . import annotations as notes
from . import native_text
from .dates import normalise_date, reported_year
from .errors import LibraryError, LibraryMoved
from .identifiers import canonical_url, parse_identifier
from .ingest import LeaseLost, Permanent
from .library import Library
from .registry import Registry, new_id
from .schemas import Namespace, PaperDate, PaperIdentifier, PaperRecord, ReadScope, utcnow
from .security import redact
from .storage import _fsync_path, data_dir, data_file, hash_file

Label = Annotated[
    str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/ -]*$")
]
Short = Annotated[str, Field(min_length=1, max_length=600)]
Media = Literal["application/pdf", "text/markdown", "text/plain"]


class SurveyNote(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    kind: Literal["summary"] = "summary"
    basis: Literal["fulltext", "abstract", "metadata_only"]
    basis_detail: str | None = Field(default=None, max_length=120)
    model: Label
    agent: Label | None = None
    content: dict[str, Any]


class SurveyItem(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    item_id: Label
    source_kind: Literal["paper", "blog", "repo_doc", "web_doc"]
    source_url: str | None = None
    source_urls: list[str] = Field(default_factory=list, max_length=24)
    identifiers: list[Short] = Field(default_factory=list, max_length=24)
    version_label: Short | None = None
    path: str | None = Field(default=None, min_length=1, max_length=4096)
    media_type: Media | None = None
    paper_id: str | None = None
    version_id: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=1000)
    authors: list[Short] = Field(default_factory=list, max_length=300)
    abstract: str | None = Field(default=None, max_length=32000)
    published_at: str | None = None
    public_date_kind: Literal["publication", "preprint_v1"] | None = None
    updated_at: str | None = None
    retrieved_at: str | None = None
    date_source: Short | None = None
    note: SurveyNote | None = None
    evidence_origins: list[dict[str, Any]] = Field(default_factory=list, max_length=40)
    read_scope: ReadScope = ReadScope.UNKNOWN
    locator: Short | None = None
    agent: Label | None = None
    task_id: Label | None = None

    @model_validator(mode="after")
    def check_item(self) -> SurveyItem:
        if bool(self.path) != bool(self.media_type):
            raise ValueError("a file needs both path and media_type")
        if self.paper_id:
            if self.path or self.identifiers:
                raise ValueError("existing-paper notes use paper_id with optional version_id")
        elif not self.source_url or self.version_id:
            raise ValueError("new material requires source_url; version_id requires paper_id")
        if self.source_url:
            canonical_url(self.source_url)
        for url in self.source_urls:
            canonical_url(url)
        for value in self.identifiers:
            if parse_identifier(value).namespace == Namespace.LOCAL:
                raise ValueError("public submissions cannot claim private local-digest identifiers")
        for reported_date in (self.published_at, self.updated_at, self.retrieved_at):
            if reported_date is not None and normalise_date(reported_date) is None:
                raise ValueError("invalid publication, update or retrieval date")
        if self.note:
            self.note.content = notes.validate_content(self.note.kind, self.note.content)
        fulltext = self.read_scope in (ReadScope.FULL_TEXT, ReadScope.SECTIONS) or (
            self.note and self.note.basis == "fulltext"
        )
        if fulltext and not (self.version_id or self.path):
            raise ValueError("a fulltext note or read needs a file or an exact existing version")
        return self


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


INBOX = "survey-inbox"  # below ``archive/``: accepted files that no worker has imported yet


@contextmanager
def _inbox(lib: Library) -> Iterator[Path]:
    # These files are owned by the library. The lock coordinates publishing, adoption and
    # collection of staging files a process died with before recording its receipt.
    inbox = lib.cfg.home / "archive" / INBOX
    data_dir(inbox, lib.cfg.home)
    _fsync_path(inbox.parent)
    with (inbox / ".publish.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield inbox


def _open_source(lib: Library, path: str) -> int:
    """Walk beneath a configured root using anchored directory fds, never following symlinks."""
    dirs = lib.cfg.library.import_dirs
    if not dirs:
        raise LibraryError("import_not_allowed", "configure library.import_dirs for local files")
    candidate = Path(path)
    if ".." in candidate.parts:
        raise LibraryError("path_not_allowed", "parent traversal in submission path")
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    for root in dirs:
        configured = root.expanduser().absolute()
        base = configured.resolve()
        relative = candidate
        if candidate.is_absolute():
            # Only the configured root may be an alias. Never resolve the submitted suffix.
            prefix = configured if candidate.is_relative_to(configured) else base
            if not candidate.is_relative_to(prefix):
                continue
            relative = candidate.relative_to(prefix)
        parts = relative.parts
        if not parts:
            continue
        try:
            fd = os.open(base, dir_flags)
        except FileNotFoundError:
            continue
        try:
            for component in parts[:-1]:
                child = os.open(component, dir_flags, dir_fd=fd)
                os.close(fd)
                fd = child
            return os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise LibraryError(
                "path_not_allowed", "file cannot be opened below import root"
            ) from exc
        finally:
            os.close(fd)
    raise LibraryError("path_not_allowed", "file missing or outside library.import_dirs")


def _copy(lib: Library, item: SurveyItem, tmp: Path) -> tuple[str, int]:
    assert item.path and item.media_type
    size = 0
    digest = hashlib.blake2b(digest_size=32)
    decoder = (
        codecs.getincrementaldecoder("utf-8")() if item.media_type != "application/pdf" else None
    )
    with os.fdopen(_open_source(lib, item.path), "rb") as src, tmp.open("wb") as dest:
        before = os.fstat(src.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise LibraryError("invalid_file", "expected a regular file")
        while block := src.read(1024 * 1024):
            if size == 0:
                is_pdf = b"%PDF-" in block[:1024]
                if is_pdf != (decoder is None):
                    raise LibraryError("invalid_file", "media_type disagrees with PDF signature")
            size += len(block)
            if size > lib.cfg.library.max_pdf_bytes:
                raise LibraryError("too_large", "file exceeds library.max_pdf_bytes")
            if decoder is not None:
                decoder.decode(block)
                if b"\x00" in block:
                    raise LibraryError("invalid_file", "text contains binary NUL bytes")
            dest.write(block)
            digest.update(block)
        if decoder is not None:
            decoder.decode(b"", final=True)
        after = os.fstat(src.fileno())
        if (
            not size
            or after.st_size != size
            or (before.st_mtime_ns, before.st_size) != (after.st_mtime_ns, size)
        ):
            raise LibraryError("invalid_file", "empty or changed during capture")
        dest.flush()
        os.fsync(dest.fileno())
    return digest.hexdigest(), size


@contextmanager
def _capture(lib: Library, item: SurveyItem) -> Iterator[tuple[Path | None, str | None, int]]:
    if not item.path:
        yield None, None, 0
        return
    # Create and lock the working copy under the publisher lock. Collectors can then distinguish
    # an active stream from an abandoned file even when the process died halfway through copying.
    with ExitStack() as stack:
        with _inbox(lib) as inbox:
            blank = stack.enter_context(
                tempfile.NamedTemporaryFile(dir=inbox, prefix=".capture-", delete=False)
            )
            tmp = Path(blank.name)
            data_file(tmp, 0o600)
            stack.callback(tmp.unlink, missing_ok=True)
            fcntl.flock(blank, fcntl.LOCK_EX)
        digest, size = _copy(lib, item, tmp)
        yield tmp, digest, size


def _validate_existing(lib: Library, item: SurveyItem) -> None:
    if item.paper_id:
        paper = lib.registry.get_paper(item.paper_id)
        if not paper:
            raise LibraryError("not_found", "unknown paper_id")
        if paper["source_kind"] != item.source_kind:
            raise LibraryError("identity_conflict", "source_kind disagrees with existing paper")
        if item.version_id:
            version = lib.registry.get_version(item.version_id)
            if not version or version["paper_id"] != item.paper_id or not version["digest"]:
                raise LibraryError("invalid_version", "version_id must be archived for this paper")


def _refuse_withdrawn(conn: sqlite3.Connection, identifiers: list[PaperIdentifier]) -> None:
    """No new file for a paper that a source has withdrawn."""
    for ident in identifiers:
        if reason := Registry.withdrawal(conn, ident.namespace.value, ident.value):
            raise LibraryError("withdrawn", f"withdrawn: {reason}")


def fits(lib: Library, conn: sqlite3.Connection, digest: str, size: int) -> bool:
    """Whether the archive quota leaves room for a file, which one held or staged always has."""
    limit = lib.cfg.library.max_archive_bytes
    if not limit:
        return True
    used, known = conn.execute(
        "SELECT COALESCE(SUM(bytes),0),COALESCE(MAX(digest=?),0) FROM "
        "(SELECT digest, MAX(size_bytes) AS bytes FROM "
        "(SELECT digest,size_bytes FROM versions WHERE digest IS NOT NULL UNION ALL "
        "SELECT digest,size_bytes FROM survey_items WHERE digest IS NOT NULL) GROUP BY digest)",
        (digest,),
    ).fetchone()
    return bool(known) or used + size <= limit


def _accept(
    lib: Library,
    submission: str,
    project: str,
    item: SurveyItem,
    *,
    expected_digest: str | None = None,
    admission: AbstractContextManager[None] | None = None,
) -> dict[str, Any]:
    _validate_existing(lib, item)
    payload = item.model_dump(mode="json", exclude={"path"}, exclude_none=True)
    if len(_json(payload).encode()) > 256 * 1024:
        raise LibraryError("too_large", "manifest item exceeds 256 KiB")
    identifiers: list[PaperIdentifier] = []  # those a new file would be archived under
    if not item.paper_id:
        # Reject contradictory explicit labels before taking ownership of bytes.
        record, _, _ = _record(payload)
        if item.path:
            identifiers = record.identifiers
    with _capture(lib, item) as (tmp, digest, size):
        if expected_digest is not None and digest != expected_digest:
            raise LibraryError("changed_file", "staged bytes differ from the reserved intake")
        payload.update(digest=digest, size_bytes=size)
        fingerprint = hashlib.blake2b(
            _json([project, payload]).encode(), digest_size=32
        ).hexdigest()
        reg = lib.registry
        with _inbox(lib) as inbox:
            with reg.read() as conn:
                prev = conn.execute(
                    "SELECT * FROM survey_items WHERE owner_uid=anrl_uid() AND submission_id=? AND item_id=?",
                    (submission, item.item_id),
                ).fetchone()
                if prev:
                    if fingerprint != prev["fingerprint"]:
                        raise LibraryError(
                            "idempotency_conflict", "item was submitted with different content"
                        )
                    return {
                        "item_id": item.item_id,
                        "status": "accepted",
                        "job_id": prev["job_id"],
                        "duplicate": True,
                    }
                _refuse_withdrawn(conn, identifiers)  # before its bytes are staged
                if digest and not fits(lib, conn, digest, size):
                    raise LibraryError("quota_exceeded", "distinct bytes exceed archive quota")
            if digest:
                assert item.media_type is not None and tmp is not None
                staged = inbox / digest
                archived = lib.archive.artifact_path(digest, item.media_type)
                if not staged.exists() and (
                    not archived.is_file() or hash_file(archived) != digest
                ):
                    data_file(tmp, 0o400)
                    os.replace(tmp, staged)
                    _fsync_path(inbox)
            # Only after the library owns durable bytes can the item and its job become visible.
            jid = new_id()
            now = utcnow()
            with admission or nullcontext(), reg.write(durable=True) as conn:
                _refuse_withdrawn(conn, identifiers)  # listed while the file was copied
                conn.execute(
                    "INSERT INTO jobs(owner_uid,job_id,idempotency_key,type,payload_json,state,next_run,project,created_at,updated_at)"
                    " VALUES (anrl_uid(),?,?,'survey_import',?,'queued',?,?,?,?)",
                    (
                        jid,
                        "survey:" + _json([submission, item.item_id]),
                        _json(payload),
                        now,
                        project,
                        now,
                        now,
                    ),
                )
                conn.execute(
                    "INSERT INTO survey_items VALUES (anrl_uid(),?,?,?,?,?,?)",
                    (submission, item.item_id, jid, fingerprint, digest, size),
                )
            return {
                "item_id": item.item_id,
                "status": "accepted",
                "job_id": jid,
                "duplicate": False,
            }


def submit_survey(
    lib: Library, submission_id: str, project: str, items: list[dict[str, Any]]
) -> dict[str, Any]:
    notes._plain("submission_id", submission_id, required=True)
    notes._plain("project", project, required=True)
    if not 1 <= len(items) <= 250:
        raise LibraryError("invalid_argument", "submit between 1 and 250 items")
    with lib.registry.keep():
        # what it does not find is deleted: ask a connection of its own, opened under the lock
        with _inbox(lib) as inbox, lib.registry.read(lib.actor_uid) as conn:
            _collect(inbox, conn)
        receipts = [_receive(lib, submission_id, project, raw) for raw in items]
    return {"submission_id": submission_id, "items": receipts}


def _collect(inbox: Path, conn: sqlite3.Connection) -> None:
    """Delete what a process left in the inbox that died before it recorded the receipt."""
    for partial in inbox.glob(".capture-*"):
        try:
            with partial.open("rb") as stream:
                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                partial.unlink(missing_ok=True)
        except (BlockingIOError, FileNotFoundError):
            continue
    for staged in inbox.glob("[0-9a-f]*"):
        if not conn.execute(
            "SELECT 1 FROM survey_items WHERE digest=? LIMIT 1", (staged.name,)
        ).fetchone():
            staged.unlink()


def _receive(lib: Library, submission_id: str, project: str, raw: Any) -> dict[str, Any]:
    """The receipt of one item, accepted or not."""
    try:
        item = SurveyItem.model_validate(raw)
        receipt = _accept(lib, submission_id, project, item)
        receipt.update(source_kind=item.source_kind, locator=item.locator)
        if item.media_type:
            receipt["media_type"] = item.media_type
        return receipt
    except LibraryMoved:
        raise
    except (OSError, ValueError, LibraryError, Permanent) as exc:
        location: list[str | int] = []
        if isinstance(exc, ValidationError):
            err = exc.errors(include_input=False)[0]
            location = list(err["loc"])
            message = str(err["msg"])
        elif isinstance(exc, LibraryError) and isinstance(exc.__cause__, ValidationError):
            location = ["note", "content", *exc.__cause__.errors(include_input=False)[0]["loc"]]
            message = str(exc)
        elif isinstance(exc, OSError):
            message = "filesystem error accepting file"
        else:
            message = str(exc)
        return {
            "item_id": raw.get("item_id") if isinstance(raw, dict) else None,
            "status": "rejected",
            "error_code": getattr(exc, "code", "invalid_item"),
            "error": redact(message),
            **({"location": location} if location else {}),
        }


def get_survey_status(
    lib: Library, submission_id: str, owner_uid: int | None = None
) -> dict[str, Any]:
    with lib.registry.read(owner_uid) as conn:
        rows = conn.execute(
            "SELECT s.item_id,j.* FROM survey_items s JOIN jobs j USING(job_id) "
            "WHERE s.owner_uid=anrl_uid() AND s.submission_id=? ORDER BY s.rowid",
            (submission_id,),
        ).fetchall()
        results = [json.loads(row["result_json"] or "{}") for row in rows]
        follow_ups = [r[k] for r in results for k in ("index_job_id", "native_job_id") if r.get(k)]
        jobs = {
            job["job_id"]: job
            for job in conn.execute(
                "SELECT job_id,state,error FROM jobs WHERE job_id IN "
                "(SELECT value FROM json_each(?))",
                (_json(follow_ups),),
            )
        }
    items = []
    for row, result in zip(rows, results, strict=True):
        child, nat = (jobs.get(result.get(k)) for k in ("index_job_id", "native_job_id"))
        payload = json.loads(row["payload_json"])
        items.append(
            {
                "item_id": row["item_id"],
                "job_id": row["job_id"],
                "status": "accepted",
                "import_state": row["state"],
                "error_code": row["error_code"],
                "error": row["error"],
                "source_kind": payload["source_kind"],
                **({"media_type": payload["media_type"]} if "media_type" in payload else {}),
                "locator": payload.get("locator"),
                "source_url": payload.get("source_url"),
                "published_at": payload.get("published_at"),
                "updated_at": payload.get("updated_at"),
                "retrieved_at": payload.get("retrieved_at"),
                "accepted_at": row["created_at"],
                "evidence_origins": payload.get("evidence_origins", []),
                **result,
                **({"index_state": child["state"], "index_error": child["error"]} if child else {}),
                **({"native_state": nat["state"], "native_error": nat["error"]} if nat else {}),
            }
        )
    return {
        "submission_id": submission_id,
        "owner_uid": lib.actor_uid if owner_uid is None else owner_uid,
        "items": items,
    }


def _record(item: dict[str, Any]) -> tuple[PaperRecord, str, str]:
    from urllib.parse import urlsplit

    url = canonical_url(item["source_url"])
    identifiers = [parse_identifier(s) for s in item.get("identifiers", [])]
    source_id = parse_identifier(url)
    if source_id.namespace != Namespace.URL and any(
        i.namespace == source_id.namespace and i.value != source_id.value for i in identifiers
    ):
        raise Permanent("identity_conflict", "identifier disagrees with source_url")
    identifiers.append(source_id)
    version_label = item.get("version_label")
    if item["source_kind"] == "repo_doc":
        parts = urlsplit(url)
        path = parts.path.strip("/").split("/")
        if parts.hostname == "github.com" and len(path) >= 5 and path[2] == "blob":
            org, repo, _, ref, *filename = path
            stable = f"https://github.com/{org.lower()}/{repo.lower()}/blob/HEAD/" + "/".join(
                filename
            )
            identifiers.insert(0, PaperIdentifier(namespace=Namespace.URL, value=stable))
            if len(ref) == 40 and all(c in "0123456789abcdefABCDEF" for c in ref):
                if version_label and version_label != ref:
                    raise Permanent(
                        "invalid_version", "version label disagrees with commit permalink"
                    )
                version_label = ref
    ns = next(
        (
            n
            for n in (
                Namespace.ARXIV,
                Namespace.DOI,
                Namespace.OPENREVIEW,
                Namespace.S2,
                Namespace.OPENALEX,
            )
            if any(i.namespace == n for i in identifiers)
        ),
        Namespace.URL,
    )
    # Agents also use the human-readable arXiv label, including in durable jobs queued earlier.
    if ns == Namespace.ARXIV and (
        match := re.fullmatch(r"arxiv\s+(v[1-9]\d*)", version_label or "", re.IGNORECASE)
    ):
        version_label = match.group(1).lower()
    labels = {i.version for i in identifiers if i.namespace == ns and i.version}
    if len(labels) > 1 or (labels and version_label and version_label not in labels):
        raise Permanent("invalid_version", "version label disagrees with a versioned identifier")
    label = version_label or next(iter(labels), None)
    if label is None:
        label = (
            "snapshot-" + item["digest"]
            if item.get("digest")
            and (item["source_kind"] != "paper" or item["media_type"] != "application/pdf")
            else "unversioned"
        )
    dates = []
    kind = item.get("public_date_kind") or "publication"
    if public := normalise_date(item.get("published_at")):
        dates.append(PaperDate(kind=kind, value=public[0]))
    if updated := normalise_date(item.get("updated_at")):
        edition_kind = (
            "arxiv_version" if ns == Namespace.ARXIV and kind == "preprint_v1" else "latest_version"
        )
        dates.append(PaperDate(kind=edition_kind, value=updated[0], detail=label))
    record = PaperRecord(
        identifiers=list(dict.fromkeys(identifiers)),
        title=item.get("title"),
        authors=item.get("authors", []),
        abstract=item.get("abstract"),
        year=reported_year(item.get("published_at")),
        dates=dates,
        version=label,
        source=item.get("date_source") or url,
        source_url=url,
    )
    return record, ns.value, label


def _bind_version(
    lib: Library, item: dict[str, Any], job: dict[str, Any]
) -> tuple[str, str, str, tuple[str, ...]]:
    reg = lib.registry
    record, source, label = _record(item)
    # Survey workers serialize the identity+version operation, including digest-less placeholder
    # selection and promotion, so racing submissions do not attach to one another's placeholders.
    with _inbox(lib) as inbox:
        job["_lease"].check()
        try:
            identity = reg.upsert_paper(
                record,
                "survey",
                source_kind=item["source_kind"],
                fill_only_dates=item.get("public_date_kind") is not None,
            )
            pid = identity.paper_id
        except LibraryMoved:
            raise
        except LibraryError as exc:
            raise Permanent(exc.code, exc.message) from exc
        digest = item.get("digest")
        exact = reg.find_version(pid, source, label, digest=digest)
        meta: dict[str, Any] = {
            k: item[k]
            for k in (
                "source_url",
                "source_urls",
                "version_label",
                "published_at",
                "public_date_kind",
                "updated_at",
                "date_source",
                "retrieved_at",
                "source_kind",
            )
            if k in item
        }
        meta["date_source"] = item.get("date_source") or item["source_url"]
        for field in ("published_at", "updated_at"):
            if field in meta:
                meta[field + "_source"] = meta["date_source"]
        if not digest:
            if exact:
                # A metadata-only observation cannot revise an already archived snapshot.
                return pid, exact["version_id"], exact["integrity"], identity.metadata_conflicts
            vid = reg.ensure_pending_version(pid, source, label, record.source_url, meta)
            return pid, vid, "ok", identity.metadata_conflicts
        media = item["media_type"]
        staged = inbox / digest
        path = lib.archive.artifact_path(digest, media)
        if staged.is_file():
            lib.archive.adopt(staged, digest, media_type=media)
        if not path.is_file():
            raise Permanent("artifact_missing", "accepted bytes are missing from storage")
        if exact:
            if exact["media_type"] != media:
                raise Permanent(
                    "media_type_conflict", "archived version has a different media type"
                )
            vid, integrity = exact["version_id"], exact["integrity"]
            meta.update(exact["metadata"])
        else:
            vid = reg.ensure_pending_version(pid, source, label, record.source_url, meta)
            with reg.write() as conn:
                prev = conn.execute(
                    "SELECT metadata_json,source_url FROM versions WHERE version_id=?", (vid,)
                ).fetchone()
                previous = json.loads(prev["metadata_json"])
                # Date claims from a placeholder retain their original authority when the exact
                # bytes supply a previously missing date (possibly from a different source).
                for field in ("published_at", "updated_at"):
                    if field in previous and field not in meta:
                        meta[field] = previous[field]
                        meta[field + "_source"] = (
                            previous.get(field + "_source")
                            or previous.get("date_source")
                            or prev["source_url"]
                        )
                urls = [
                    prev["source_url"],
                    *previous.get("source_urls", []),
                    item["source_url"],
                    *meta.get("source_urls", []),
                ]
                meta["source_urls"] = list(dict.fromkeys(url for url in urls if url))
                conn.execute(
                    "UPDATE versions SET media_type=?,source_url=?,metadata_json=? WHERE version_id=?",
                    (media, record.source_url, _json({**previous, **meta}), vid),
                )
            vid, integrity = reg.attach_artifact(
                vid,
                digest=digest,
                path=str(path),
                size=item["size_bytes"],
                final_url=item["source_url"],
                retrieved_at=item.get("retrieved_at"),
                warnings=[],
                license_=None,
            )
        # A worker may have stopped after committing the version but before writing its sidecar.
        if not (lib.cfg.metadata_dir / pid / f"{vid}.json").is_file():
            lib.archive.write_metadata(
                pid,
                vid,
                {
                    "record": record.model_dump(mode="json"),
                    **meta,
                    "media_type": media,
                    "digest": digest,
                    "integrity": integrity,
                },
            )
        return pid, vid, integrity, identity.metadata_conflicts


def handle_survey_import(lib: Library, job: dict[str, Any]) -> dict[str, Any]:
    from copy import copy

    lib = copy(lib)
    lib.registry = copy(lib.registry)
    lib.actor_uid = lib.registry.actor_uid = job["owner_uid"]
    item = job["payload"]
    reg = lib.registry
    differences: tuple[str, ...] = ()
    if item.get("paper_id"):
        pid, vid, integrity = item["paper_id"], item.get("version_id"), None
    else:
        pid, vid, integrity, differences = _bind_version(lib, item, job)
    job["_lease"].check()
    # Preserve each submitting project's attribution even when its bytes and index job dedupe.
    obs = {
        "paper_id": pid,
        "version_id": vid,
        "agent": item.get("agent"),
        "project": job["project"],
        "task_id": item.get("task_id"),
        "source_url": item.get("source_url"),
    }
    reg.record_observation(
        job["job_id"] + ":source", action="fetched" if item.get("digest") else "discovered", **obs
    )
    if item["read_scope"] != "unknown":
        reg.record_observation(
            job["job_id"] + ":read",
            action="read",
            read_scope=item["read_scope"],
            locator=item.get("locator"),
            **obs,
        )
    result = {
        "paper_id": pid,
        "version_id": vid,
        "integrity": integrity,
        "note_state": "not_requested",
        "index_state": "not_requested",
    }
    if differences:
        result["metadata_conflicts"] = list(differences)
    if note := item.get("note"):
        saved = notes.save_annotation(
            lib,
            paper_id=pid,
            version_id=vid,
            project=job["project"],
            task_id=item.get("task_id"),
            skill="ordinary-research-survey",
            agent=note.get("agent") or item.get("agent"),
            model=note["model"],
            kind=note["kind"],
            content=note["content"],
            basis=note["basis"],
            basis_detail=note.get("basis_detail"),
            idempotency_key=job["job_id"],
            evidence_origins=item.get("evidence_origins"),
        )
        result.update(annotation_id=saved["annotation_id"], note_state="saved")
    job["_lease"].check()
    if item.get("digest"):
        assert vid is not None
        result["index_state"] = "pending"
        # Make the bound version and saved note visible independently of a later index failure.
        with reg.write() as conn:
            owned = conn.execute(
                "UPDATE jobs SET result_json=? WHERE job_id=? AND state='leased' AND lease_owner=?",
                (_json(result), job["job_id"], job["lease_owner"]),
            )
            if owned.rowcount != 1:
                raise LeaseLost(job["job_id"])
        if item["media_type"] == "application/pdf":
            # Native text first and independently of the index: a short local job that the local
            # lane runs; the index job below may wait behind uploads and parses for a long time.
            nat, _ = native_text.enqueue(lib, vid, project=job["project"])
            result.update(native_job_id=nat["job_id"], native_state=nat["state"])
            if not lib.cfg.ragflow.enabled:
                result.update(index_state="disabled")
                return result
            ds = lib.cfg.ragflow.primary_dataset
            idx, _ = reg.enqueue_job(
                "index",
                f"index:{vid}:{ds}",
                {"version_id": vid, "dataset": ds},
                project=job["project"],
            )
            result.update(index_job_id=idx["job_id"], index_state=idx["state"])
        else:
            from .text_index import index_version

            index_version(lib, vid)
            result["index_state"] = "indexed"
    return result
