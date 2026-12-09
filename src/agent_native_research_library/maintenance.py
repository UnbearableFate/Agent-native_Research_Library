"""Operator maintenance: backup, restore, archive verification, reindex (rebuild from archive).

The archive is content-addressed and immutable; the RAGFlow index is *derived* data and can be
rebuilt from it at any time (``reindex``). Backups never include secrets.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .library import Library, LibraryError
from .ragflow import RagflowError
from .schemas import VersionState
from .storage import hash_file

MANIFEST = "manifest.json"


def verify_archive(lib: Library) -> dict[str, Any]:
    """Re-hash every archived PDF and compare with the registry. Read-only."""
    with lib.registry.read() as c:
        rows = c.execute(
            "SELECT version_id, digest FROM versions WHERE digest IS NOT NULL"
        ).fetchall()
    missing: list[str] = []
    corrupt: list[str] = []
    digests = {r["digest"] for r in rows}
    for d in sorted(digests):
        p = lib.archive.pdf_path(d)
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


def prune_backups(dest_root: Path, keep: int, *, protect: Path | None = None) -> list[str]:
    """Delete the oldest backups in ``dest_root`` beyond ``keep`` (newest kept).

    Only directories this tool created are eligible: a timestamp name *and* a manifest *and* a
    registry snapshot. Anything else in the folder is left alone, as is ``protect``.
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
    doomed = [d for d in mine[:-keep] if d != protect]
    for d in doomed:
        shutil.rmtree(d)
    return [d.name for d in doomed]


def backup(
    lib: Library, dest_root: Path, *, include_archive: bool = False, keep: int | None = None
) -> dict[str, Any]:
    """Write ``dest_root/<UTC stamp>/`` (registry snapshot, metadata, manifest[, archive]).

    Built in a temp dir and renamed into place; an existing backup is never overwritten.
    """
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
        lib.registry.backup_to(tmp / "registry.sqlite3")
        meta = lib.cfg.metadata_dir
        if meta.is_dir():
            shutil.copytree(meta, tmp / "metadata")
        ver = verify_archive(lib)
        if include_archive:
            src = lib.cfg.archive_dir
            if src.is_dir():
                shutil.copytree(src, tmp / "archive")
        manifest = {
            "created_at": stamp,
            "format": 1,
            "includes_archive": include_archive,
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
    if (home / "registry.sqlite3").exists() or (home / "archive").exists():
        raise LibraryError("not_empty", f"{home} already holds a library; refusing to overwrite")
    manifest = json.loads(mf.read_text())
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    shutil.copy2(src / "registry.sqlite3", home / "registry.sqlite3")
    if (src / "metadata").is_dir():
        shutil.copytree(src / "metadata", home / "metadata")
    if (src / "archive").is_dir():
        shutil.copytree(src / "archive", home / "archive")
    # absolute artifact paths in the registry are informational; point them at the new home
    con = sqlite3.connect(home / "registry.sqlite3")
    try:
        for vid, digest in con.execute(
            "SELECT version_id, digest FROM versions WHERE digest IS NOT NULL"
        ).fetchall():
            new = home / "archive" / "blake2b" / digest[:2] / f"{digest}.pdf"
            con.execute("UPDATE versions SET path=? WHERE version_id=?", (str(new), vid))
        con.commit()
    finally:
        con.close()
    return {"restored_to": str(home), "includes_archive": manifest.get("includes_archive", False)}


def reindex(
    lib: Library,
    dataset: str | None = None,
    *,
    verify_remote: bool = True,
    project: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    """Rebuild the derived index from the archive. Idempotent and safe to repeat.

    ``limit`` queues at most that many missing versions (oldest first) per call, so a large
    archive can be indexed in stages that fit the parser's throughput and the owner's budget.

    1. With ``verify_remote`` (default) the registry's belief is checked against RAGFlow: a
       dataset or document that no longer exists is forgotten (``indexed`` rows are only a cache
       of what RAGFlow holds), so a wiped or restored-elsewhere RAGFlow is detected.
    2. Every archived, integrity-ok version lacking an *indexed* document gets an index job;
       a finished job (succeeded/permanently failed) is requeued rather than silently reused.
    Only the configured primary dataset is supported: another dataset would need its own
    embedding stack/fingerprint, and silently filling it with SPECTER3 vectors would mix spaces.
    """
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
    ver = verify_archive(lib)
    bad = set(ver["missing"]) | set(ver["corrupt"])
    with reg.read() as c:
        rows = c.execute(
            "SELECT v.version_id, v.digest FROM versions v WHERE v.digest IS NOT NULL "
            "AND v.integrity = 'ok' AND NOT EXISTS (SELECT 1 FROM index_documents d "
            "WHERE d.version_id = v.version_id AND d.dataset_name = ? AND d.state = 'indexed') "
            "ORDER BY v.created_at, v.version_id",
            (dataset,),
        ).fetchall()
    if limit is not None:
        rows = rows[: max(limit, 0)]
    queued = requeued = skipped = active = 0
    for r in rows:
        if r["digest"] in bad:
            skipped += 1
            continue
        key = f"index:{r['version_id']}:{dataset}"
        existing = reg.find_job_by_key(key)
        if existing is not None and existing["state"] == "leased":
            active += 1  # a worker is on it right now; do not pull its rows from under it
            continue
        if existing is None:
            reg.enqueue_job(
                "index", key, {"version_id": r["version_id"], "dataset": dataset}, project=project
            )
            queued += 1
        elif reg.requeue_job(existing["job_id"], states=("succeeded", "permanent_failure")):
            requeued += 1
        # a document that failed to parse is retried from "uploaded" (parse restarts), exactly
        # like `retry`; versions with no index row yet simply wait for their first upload
        reset = False
        for d in reg.index_documents_for_version(r["version_id"]):
            if d["dataset_name"] == dataset and d["state"] == "parse_failed":
                reg.update_index_document(
                    d["id"],
                    state="uploaded",
                    error=None,
                    parse_started_at=None,
                    running_since=None,
                )
                reset = True
        reg.set_version_state(
            r["version_id"], VersionState.UPLOADED if reset else VersionState.ARCHIVED
        )
    report.update(
        candidates=len(rows),
        newly_queued=queued,
        requeued=requeued,
        skipped_missing_or_corrupt=skipped,
        skipped_active_jobs=active,
    )
    return report


__all__ = ["backup", "restore", "reindex", "verify_archive"]
