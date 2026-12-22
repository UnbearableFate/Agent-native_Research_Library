"""Operator maintenance: backup, restore, relocate, archive verification, reindex (rebuild from
archive).

The archive is content-addressed and immutable; the RAGFlow index is *derived* data and can be
rebuilt from it at any time (``reindex``). Backups never include secrets.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import text_index
from .library import MOVED_TO_FILE, Library, LibraryError
from .ragflow import RagflowError
from .registry import _relocation, checked_migrations
from .schemas import VersionState, utcnow
from .service import known_failure, retry_job
from .storage import Archive, hash_file
from .survey_intake import _inbox

MANIFEST = "manifest.json"


def verify_archive(lib: Library, only: set[str] | None = None) -> dict[str, Any]:
    """Re-hash archived files (all, or just the digests in ``only``) and compare with the registry.
    Read-only."""
    with lib.registry.read() as c:
        rows = c.execute(
            "SELECT version_id, digest, media_type FROM versions WHERE digest IS NOT NULL"
        ).fetchall()
    missing: list[str] = []
    corrupt: list[str] = []
    digests = {(r["digest"], r["media_type"]) for r in rows if only is None or r["digest"] in only}
    for d, media_type in sorted(digests):
        p = lib.archive.artifact_path(d, media_type)
        if not p.is_file():
            missing.append(d)
        elif hash_file(p) != d:
            corrupt.append(d)
    return {
        "artifacts": len(digests),
        "versions": len(rows),
        "missing": missing,
        "corrupt": corrupt,
        "ok": not missing and not corrupt,
    }


_STAMP_RE = re.compile(r"^\d{8}T\d{6}Z$")


def _is_full(d: Path) -> bool:
    try:
        return bool(json.loads((d / MANIFEST).read_text()).get("includes_archive"))
    except (OSError, ValueError):
        return False


def prune_backups(dest_root: Path, keep: int, *, protect: Path | None = None) -> list[str]:
    """Delete the oldest backups in ``dest_root`` beyond ``keep`` (newest kept), per kind.

    Full backups (with the archive) and registry-only backups rotate separately, so a run of small
    nightly backups can never push out the only copy of the archived files. Only directories this tool
    created are eligible: a timestamp name *and* a manifest *and* a registry snapshot. Anything
    else in the folder is left alone, as is ``protect``.
    """
    if keep < 1:
        raise LibraryError("invalid_argument", "--keep must be at least 1")
    mine = sorted(
        d
        for d in dest_root.iterdir()
        if d.is_dir()
        and not d.is_symlink()
        and _STAMP_RE.match(d.name)
        and (d / MANIFEST).is_file()
        and (d / "registry.sqlite3").is_file()
    )
    doomed: list[Path] = []
    for full in (True, False):
        kind = [d for d in mine if _is_full(d) is full]
        doomed += [d for d in kind[:-keep] if d != protect]
    for d in doomed:
        shutil.rmtree(d)
    return sorted(d.name for d in doomed)


def _copy_native(source: Path, target: Path) -> None:
    """Copy a quiescent native cache, preserving publication IDs and revocations.

    Skip unpublished scratch files. SQLite backup includes committed WAL frames;
    never transfer locks, journals or shared memory between filesystems.
    """
    if not source.is_dir():
        return
    target.mkdir(mode=0o700)
    if (source / "pdfium").is_dir():
        shutil.copytree(
            source / "pdfium", target / "pdfium", ignore=shutil.ignore_patterns(".staging")
        )
        for copied in (target / "pdfium").rglob("*"):
            if copied.is_file() and hash_file(copied) != hash_file(
                source / copied.relative_to(target)
            ):
                raise LibraryError("copy_failed", f"native publication mismatch: {copied}")
    index = source / "search.sqlite3"
    if not index.is_file():
        return
    try:
        with (
            contextlib.closing(
                sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True)
            ) as src,
            contextlib.closing(sqlite3.connect(target / index.name)) as dst,
        ):
            (target / index.name).chmod(0o600)
            src.backup(dst)
            dst.execute("PRAGMA journal_mode=DELETE")
            if dst.execute("PRAGMA quick_check").fetchone() != ("ok",):
                raise LibraryError("copy_failed", "native search snapshot failed quick_check")
    except sqlite3.Error as e:
        raise LibraryError("copy_failed", f"native search snapshot failed: {e}") from e


def _require_idle(c: sqlite3.Connection) -> None:
    busy = c.execute(
        "SELECT DISTINCT lease_owner FROM jobs WHERE state='leased' AND lease_expires>?",
        (utcnow(),),
    ).fetchall()
    if busy:
        raise LibraryError(
            "worker_busy",
            f"a worker holds a job lease ({', '.join(str(r[0]) for r in busy)}); stop the worker first",
        )


def backup(
    lib: Library,
    dest_root: Path,
    *,
    include_archive: bool = False,
    include_native: bool = False,
    keep: int | None = None,
) -> dict[str, Any]:
    """Write ``dest_root/<UTC stamp>/`` (registry snapshot, metadata, manifest[, archive]).

    Built in a temp dir and renamed into place; an existing backup is never overwritten.
    """
    if include_native and not include_archive:
        raise LibraryError("invalid_argument", "--include-native requires --include-archive")
    if include_native:
        with lib.registry.write() as c:
            _require_idle(c)
    if keep is not None and keep < 1:
        raise LibraryError("invalid_argument", "--keep must be at least 1")
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    final = dest_root / stamp
    if final.exists():
        raise LibraryError("exists", f"{final} already exists")
    dest_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = dest_root / f".{stamp}.partial"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(mode=0o700)
    try:
        if include_archive:
            # A worker moves received bytes from the inbox to their immutable archive name.
            # Pin the inbox at the SQLite snapshot. The larger permanent archive can then be
            # copied while workers and new submissions continue.
            with _inbox(lib) as inbox:
                lib.registry.backup_to(tmp / "registry.sqlite3")
                shutil.copytree(
                    inbox, tmp / "archive" / inbox.name, ignore=shutil.ignore_patterns(".*")
                )
            shutil.copytree(
                lib.cfg.archive_dir,
                tmp / "archive",
                dirs_exist_ok=True,
                ignore=shutil.ignore_patterns(inbox.name),
            )
        else:
            lib.registry.backup_to(tmp / "registry.sqlite3")
        if include_native:
            _copy_native(lib.cfg.native_dir, tmp / "native")
        meta = lib.cfg.metadata_dir
        if meta.is_dir():
            shutil.copytree(meta, tmp / "metadata")
        ver = verify_archive(lib)
        manifest = {
            "created_at": stamp,
            "format": 1,
            "includes_archive": include_archive,
            "private_host_state_included": False,
            "separate_backup_required": private_stores(lib.cfg.home),
            "includes_native": (tmp / "native").is_dir(),
            "archive_artifacts": ver["artifacts"],
            "archive_ok_at_backup": ver["ok"],
            "archive_missing": ver["missing"],
            "archive_corrupt": ver["corrupt"],
            "note": "secrets are never included; the RAGFlow index is rebuilt with `reindex`",
        }
        (tmp / MANIFEST).write_text(json.dumps(manifest, indent=1))
        os.replace(tmp, final)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    out = {"path": str(final), **manifest}
    if keep is not None:
        out["pruned"] = prune_backups(dest_root, keep, protect=final)  # only after success
    return out


def restore(src: Path, home: Path) -> dict[str, Any]:
    """Restore a backup into an *empty* library home; refuses to touch existing data."""
    mf = src / MANIFEST
    if not mf.is_file() or not (src / "registry.sqlite3").is_file():
        raise LibraryError("invalid_backup", f"{src} is not a research-library backup")
    home = home.expanduser()
    if any((home / name).exists() for name in ("registry.sqlite3", "archive", "native")):
        raise LibraryError("not_empty", f"{home} already holds a library; refusing to overwrite")
    manifest = json.loads(mf.read_text())
    if manifest.get("includes_native") and not (src / "native").is_dir():
        raise LibraryError("invalid_backup", "missing native cache declared by manifest")
    registry = src / "registry.sqlite3"
    with contextlib.closing(
        sqlite3.connect(registry.absolute().as_uri() + "?mode=ro", uri=True)
    ) as db:
        checked_migrations(db)
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copy2(registry, home / "registry.sqlite3")
    if (src / "metadata").is_dir():
        shutil.copytree(src / "metadata", home / "metadata")
    if (src / "archive").is_dir():
        shutil.copytree(src / "archive", home / "archive")
    if manifest.get("includes_native"):
        _copy_native(src / "native", home / "native")
    _repoint_paths(home / "registry.sqlite3", home)
    return {"restored_to": str(home), "includes_archive": manifest.get("includes_archive", False)}


def _repoint_paths(registry_file: Path, home: Path) -> None:
    """Absolute artifact paths in the registry are informational; point them at ``home``."""
    con = sqlite3.connect(registry_file)
    try:
        # Older backups can be restored before their registry runs migrations.
        has_type = any(row[1] == "media_type" for row in con.execute("PRAGMA table_info(versions)"))
        type_column = "media_type" if has_type else "'application/pdf'"
        for vid, digest, media_type in con.execute(
            f"SELECT version_id, digest, {type_column} FROM versions WHERE digest IS NOT NULL"  # noqa: S608 -- fixed schema fragment
        ).fetchall():
            new = Archive(home).artifact_path(digest, media_type)
            con.execute("UPDATE versions SET path=? WHERE version_id=?", (str(new), vid))
        con.commit()
    finally:
        con.close()


def private_stores(home: Path) -> list[str]:
    return [
        name
        for name in ("foreground", "session-cache", "acquisition-v2")
        if os.path.lexists(home / name)
    ]


def relocate(lib: Library, new_home: Path, *, cancel: bool = False) -> dict[str, Any]:
    """Move this library to an empty ``new_home`` (ADR 0011 D9).

    1. Mark the registry as moving, in the same transaction that checks that no worker holds a
       lease (refused otherwise: stop the worker first). From then on every write to this
       registry, by any process, fails with ``library_moved``.
    2. Copy into a temporary sibling of ``new_home``: the registry through SQLite's backup API, the
       archive (each copied PDF checked against its digest), the metadata. Repoint the stored PDF
       paths and clear the marks in the copy; rename it into place.
    3. Mark this registry as moved to ``new_home``.

    On failure the copy is removed and the moving mark cleared. The config file is not edited and
    the old home is not deleted; the RAGFlow dataset stays where it is (the library id moves with
    the registry). Running it again with the same target resumes an interrupted move, also one that
    stopped after the copy was in place. ``cancel`` clears the mark of an interrupted move whose
    copy is not complete."""
    reg = lib.registry
    old = lib.cfg.home.resolve()
    if not cancel and private_stores(old):
        raise LibraryError(
            "private_state", "Reconcile and move private host state separately first"
        )
    mark = reg.relocation()
    if cancel:
        if mark is None or mark["state"] != "moving":
            raise LibraryError("invalid_state", "no relocation of this library is in progress")
        if _finished_copy(Path(mark["target"]), old, reg.library_id()):
            raise LibraryError(
                "invalid_state",
                f"the copy at {mark['target']} is complete: run relocate {mark['target']} again "
                "to finish the move, or delete that directory first to cancel it",
            )
        reg.set_meta("moving_to", None, allow_moving=True)
        return {"cancelled": mark["target"], "home": str(old)}
    new = new_home.expanduser().resolve()
    if mark is not None and mark["state"] == "moved":
        raise LibraryError("library_moved", f"this library was already moved to {mark['target']}")
    if mark is not None and mark["target"] != str(new):
        raise LibraryError(
            "invalid_state",
            f"a move to {mark['target']} was interrupted: run relocate with that target again, "
            "or relocate --cancel",
        )
    if new == old or new.is_relative_to(old) or old.is_relative_to(new):
        raise LibraryError("invalid_argument", f"{new} must lie outside the current home {old}")
    if mark is not None and _finished_copy(new, old, reg.library_id()):
        return _finish_relocation(lib, old, new, None)  # stopped after the rename: just mark
    if new.exists() and (not new.is_dir() or any(new.iterdir())):
        raise LibraryError("not_empty", f"{new} exists and is not empty")
    with reg.write(allow_moving=True) as c:
        if _relocation(c) != mark:  # another relocate marked it since we looked
            raise LibraryError(
                "invalid_state", "another relocation of this library started; run relocate again"
            )
        _require_idle(c)
        c.execute(
            "INSERT INTO library_meta (key,value,updated_at) VALUES ('moving_to',?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (str(new), utcnow()),
        )
    tmp = new.parent / f".{new.name}.relocating"
    try:
        new.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(mode=0o700)
        before = verify_archive(lib)  # damage already in the source is carried over and reported
        damaged = set(before["missing"]) | set(before["corrupt"])
        reg.backup_to(tmp / "registry.sqlite3")
        for sub in ("archive", "metadata"):
            if (old / sub).is_dir():
                shutil.copytree(
                    old / sub,
                    tmp / sub,
                    ignore=shutil.ignore_patterns(".capture-*", ".publish.lock"),
                )
        _copy_native(lib.cfg.native_dir, tmp / "native")
        copied = Archive(tmp)
        con = sqlite3.connect(tmp / "registry.sqlite3")
        try:
            artifacts = con.execute(
                "SELECT DISTINCT digest, media_type FROM versions WHERE digest IS NOT NULL"
            )
            bad = []
            for digest, media_type in artifacts:
                path = copied.artifact_path(digest, media_type)
                if digest not in damaged and (not path.is_file() or hash_file(path) != digest):
                    bad.append(digest)
            if bad:
                raise LibraryError(
                    "copy_failed", f"{len(bad)} archived files differ after copying: {bad[:3]}"
                )
            con.execute("DELETE FROM library_meta WHERE key IN ('moving_to','moved_to')")
            con.execute(
                "INSERT INTO library_meta (key,value,updated_at) VALUES ('relocated_from',?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, "
                "updated_at=excluded.updated_at",
                (str(old), utcnow()),
            )
            con.commit()
        finally:
            con.close()
        _repoint_paths(tmp / "registry.sqlite3", new)
        if new.exists():
            new.rmdir()  # empty, checked above
        os.replace(tmp, new)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        with contextlib.suppress(Exception):
            reg.set_meta("moving_to", None, allow_moving=True)
        raise
    return _finish_relocation(lib, old, new, sorted(damaged))


def _finished_copy(new: Path, old: Path, library_id: str) -> bool:
    """Whether ``new`` holds the complete copy of this library that ``relocate`` renames into place
    last: same library id, moved from ``old``, no marks."""
    db = new / "registry.sqlite3"
    if not db.is_file():
        return False
    try:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            meta = dict(con.execute("SELECT key, value FROM library_meta").fetchall())
        finally:
            con.close()
    except sqlite3.Error:
        return False
    return (
        meta.get("library_id") == library_id
        and meta.get("relocated_from") == str(old)
        and not {"moving_to", "moved_to"} & meta.keys()
    )


def _finish_relocation(
    lib: Library, old: Path, new: Path, damaged: list[str] | None
) -> dict[str, Any]:
    """Mark this registry as moved to ``new`` (whose copy is in place) and say what to do next.
    ``damaged`` is None when a re-run only finished an earlier move."""
    reg = lib.registry
    with reg.write(allow_moving=True) as c:
        c.execute(
            "INSERT INTO library_meta (key,value,updated_at) VALUES ('moved_to',?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (str(new), utcnow()),
        )
        c.execute("DELETE FROM library_meta WHERE key='moving_to'")
    (old / MOVED_TO_FILE).write_text(f"{new}\n", encoding="utf-8")  # outlives the old registry
    con = sqlite3.connect(f"file:{new / 'registry.sqlite3'}?mode=ro", uri=True)
    try:
        archived = con.execute(
            "SELECT COUNT(DISTINCT digest) FROM versions WHERE digest IS NOT NULL"
        ).fetchone()[0]
    finally:
        con.close()
    left = sorted(
        p.name
        for p in old.iterdir()
        if p.name not in ("archive", "metadata", "registry.sqlite3", MOVED_TO_FILE)
    )
    cfg_file = lib.cfg.config_file
    change = [f"library.home: {new}"]
    if lib.cfg.library.registry_path is not None:
        change.append(f"remove library.registry_path (the registry is now {new}/registry.sqlite3)")
    return {
        "moved_from": str(old),
        "moved_to": str(new),
        "library_id": reg.library_id(),
        "archived_pdfs": archived,
        "archive_damage_carried_over": damaged,
        "resumed": damaged is None,
        "left_in_old_home": left,
        "config_file": str(cfg_file) if cfg_file else None,
        "config_change": change,
        "next": [
            (
                f"edit {cfg_file}: "
                if cfg_file
                else "edit /etc/anrl/config.yaml (or the config you select with --config or "
                "RESEARCH_LIBRARY_CONFIG everywhere): "
            )
            + "; ".join(change),
            "restart the worker and every agent session (their MCP servers) with that config; "
            "until then they can read but every write fails with library_moved",
            f"the RAGFlow dataset {lib.cfg.ragflow.primary_dataset!r} stays as it is",
            f"the old home {old} is kept; once the new one works, delete its archive/ and "
            f"metadata/ but keep registry.sqlite3 and {MOVED_TO_FILE}: they turn away every "
            "process still configured for the old home (with them gone, such a process would "
            "start an empty library there)",
        ],
    }


def _known_failure(reg: Any, job: dict[str, Any] | None, version_id: str, dataset: str) -> bool:
    """Is this version's index job a failure that retrying will not fix (``known_failure``)?
    Such a version stays out until ``--retry-failed``."""
    if job is None or job["state"] != "permanent_failure":
        return False
    strikes = max(
        (
            d.get("parse_failures") or 0
            for d in reg.index_documents_for_version(version_id)
            if d["dataset_name"] == dataset
        ),
        default=0,
    )
    return known_failure(job.get("error_code"), strikes)


def reindex(
    lib: Library,
    dataset: str | None = None,
    *,
    verify_remote: bool = True,
    project: str | None = None,
    limit: int | None = None,
    retry_failed: bool = False,
) -> dict[str, Any]:
    """Rebuild the derived index from the archive. Idempotent and safe to repeat.

    ``limit`` bounds the *window*: the oldest N versions still missing from the index, counting
    those already queued or running (so repeating the call while a stage is in flight adds only as
    many as have finished). Versions whose artifact is missing/corrupt, and versions whose last
    index job failed deterministically (a PDF MinerU cannot read), are left out of the window
    instead of being re-parsed on every call; ``retry_failed`` puts the latter back.

    1. With ``verify_remote`` (default) the registry's belief is checked against RAGFlow: a
       dataset or document that no longer exists is forgotten (``indexed`` rows are only a cache
       of what RAGFlow holds), so a wiped or restored-elsewhere RAGFlow is detected.
    2. Every archived, integrity-ok version lacking an *indexed* document gets an index job;
       a finished job (succeeded/permanently failed) is requeued rather than silently reused.
    Only the configured primary dataset is supported: another dataset would need its own
    embedding stack/fingerprint, and silently filling it with SPECTER3 vectors would mix spaces.
    """
    if not lib.cfg.ragflow.enabled:
        raise LibraryError("ragflow_unavailable", "Use native backfill with RAGFlow disabled")
    primary = lib.cfg.ragflow.primary_dataset
    dataset = dataset or primary
    if dataset != primary:
        raise LibraryError(
            "dataset_not_configured",
            f"only the primary dataset {primary!r} can be rebuilt; a secondary dataset needs its "
            "own embedding configuration (not implemented)",
        )
    reg = lib.registry
    report: dict[str, Any] = {"dataset": dataset, "remote_verified": False}
    snapshots = text_index.missing_versions(lib)
    text_check = verify_archive(lib, {r["digest"] for r in snapshots}) if snapshots else {}
    damaged = set(text_check.get("corrupt", [])) | set(text_check.get("missing", []))
    rebuilt = 0
    for snapshot in snapshots:
        if limit is not None and rebuilt >= limit:
            break
        if snapshot["digest"] not in damaged:
            text_index.index_version(lib, snapshot["version_id"])
            rebuilt += 1
    report["text_rebuilt"] = rebuilt
    report["text_missing_or_corrupt"] = len(damaged)
    if verify_remote:
        ds = reg.get_dataset(dataset)
        if ds is not None:
            try:
                rf = lib.ragflow()
                remote = rf.find_dataset(dataset)
                lost_rows: list[int] = []
                if remote is None or remote["id"] != ds["ragflow_id"]:
                    report["dataset_lost"] = True
                    reg.drop_dataset(dataset)  # ensure_dataset recreates it, with a fresh id
                    lost_rows = [-1]
                else:
                    for row in reg.index_documents_for_dataset(dataset):
                        if row["state"] != "indexed" or not row["ragflow_doc_id"]:
                            continue
                        doc = rf.get_document(ds["ragflow_id"], row["ragflow_doc_id"])
                        if doc is None or not doc.done or doc.chunk_count <= 0:
                            lost_rows.append(row["id"])
                            continue
                        # document metadata lives in MySQL; the chunks live in the doc store.
                        # A rebuilt/lost Elasticsearch volume leaves the former intact.
                        chunks, _ = rf.list_chunks(ds["ragflow_id"], doc.id, page_size=1)
                        if not chunks:
                            lost_rows.append(row["id"])
                    reg.drop_index_documents([r for r in lost_rows if r > 0])
                report["stale_index_rows"] = len([r for r in lost_rows if r != -1]) or (
                    "all" if lost_rows == [-1] else 0
                )
                report["remote_verified"] = True
            except RagflowError as e:
                raise LibraryError("ragflow_unavailable", str(e)) from e
    with reg.read() as c:
        cands = c.execute(
            "SELECT v.version_id, v.digest FROM versions v WHERE v.digest IS NOT NULL "
            "AND v.media_type='application/pdf' AND v.integrity = 'ok' AND NOT EXISTS (SELECT 1 FROM index_documents d "
            "WHERE d.version_id = v.version_id AND d.dataset_name = ? AND d.state = 'indexed') "
            "ORDER BY v.created_at, v.version_id",
            (dataset,),
        ).fetchall()
    ver = verify_archive(lib, {r["digest"] for r in cands})  # only what could be indexed
    bad = set(ver["missing"]) | set(ver["corrupt"])
    window: list[tuple[Any, dict[str, Any] | None]] = []
    skipped = known_failures = 0
    for r in cands:
        if r["digest"] in bad:
            skipped += 1
            continue
        existing = reg.find_job_by_key(f"index:{r['version_id']}:{dataset}")
        if not retry_failed and _known_failure(reg, existing, r["version_id"], dataset):
            known_failures += 1
            continue
        window.append((r, existing))
    candidates = len(window)
    if limit is not None:
        window = window[: max(limit - rebuilt, 0)]
    queued = requeued = active = in_flight = 0
    for r, existing in window:
        vid = r["version_id"]
        state = existing["state"] if existing else None
        if state == "leased":
            active += 1  # a worker is on it right now; do not pull its rows from under it
            continue
        if state in ("queued", "retry_wait"):
            in_flight += 1  # already on its way: nothing to do, and no state to rewrite
            continue
        if state == "permanent_failure":
            # the guarded transition of `retry`: the job as it is now decides, in one transaction
            try:
                retry_job(lib, existing["job_id"], known_failures=retry_failed)  # type: ignore[index]
                requeued += 1
            except LibraryError as e:
                if e.code == "known_failure":
                    known_failures += 1  # it failed again after the window was drawn
                elif e.code == "not_retryable":
                    in_flight += 1  # another caller or a worker has it by now
                else:
                    raise
            continue
        # no job, or one that succeeded before its index was lost. A document that failed to
        # parse restarts from "uploaded": reset the row BEFORE a job can be leased for it.
        reset = False
        for d in reg.index_documents_for_version(vid):
            if d["dataset_name"] == dataset and d["state"] == "parse_failed":
                reg.update_index_document(
                    d["id"],
                    state="uploaded",
                    error=None,
                    parse_started_at=None,
                    running_since=None,
                )
                reset = True
        if existing is None:
            _, done = reg.enqueue_job(
                "index",
                f"index:{vid}:{dataset}",
                {"version_id": vid, "dataset": dataset},
                project=project,
            )
            queued += int(done)
        else:
            done = reg.requeue_job(existing["job_id"], states=("succeeded",))
            requeued += int(done)
        if done:  # otherwise the job is someone else's by now, and so is the version's state
            reg.set_version_state(vid, VersionState.UPLOADED if reset else VersionState.ARCHIVED)
    report.update(
        candidates=candidates,
        window=len(window),
        newly_queued=queued,
        requeued=requeued,
        already_in_flight=in_flight,
        skipped_missing_or_corrupt=skipped,
        skipped_known_failures=known_failures,
        skipped_active_jobs=active,
    )
    return report


__all__ = ["backup", "restore", "reindex", "verify_archive"]
