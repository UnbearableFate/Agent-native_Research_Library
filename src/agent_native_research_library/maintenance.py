"""Operator maintenance: backup, restore, archive verification, reindex (rebuild from archive).

The archive is content-addressed and immutable; the RAGFlow index is *derived* data and can be
rebuilt from it at any time (``reindex``). Backups never include secrets.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .library import Library, LibraryError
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


def backup(lib: Library, dest_root: Path, *, include_archive: bool = False) -> dict[str, Any]:
    """Write ``dest_root/<UTC stamp>/`` (registry snapshot, metadata, manifest[, archive]).

    Built in a temp dir and renamed into place; an existing backup is never overwritten.
    """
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
    return {"path": str(final), **manifest}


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
    lib: Library, dataset: str | None = None, *, project: str | None = None
) -> dict[str, Any]:
    """Enqueue an index job for every archived version missing from ``dataset``.

    Used to rebuild the derived index from the archive (after loss of RAGFlow data) or to
    populate a new dataset built with a different embedding stack. Idempotent.
    """
    dataset = dataset or lib.cfg.ragflow.primary_dataset
    ver = verify_archive(lib)
    bad = set(ver["missing"]) | set(ver["corrupt"])
    with lib.registry.read() as c:
        rows = c.execute(
            "SELECT v.version_id, v.digest FROM versions v WHERE v.digest IS NOT NULL "
            "AND v.integrity = 'ok' AND NOT EXISTS (SELECT 1 FROM index_documents d "
            "WHERE d.version_id = v.version_id AND d.dataset_name = ? AND d.state = 'indexed')",
            (dataset,),
        ).fetchall()
    queued = skipped = 0
    for r in rows:
        if r["digest"] in bad:
            skipped += 1
            continue
        _, created = lib.registry.enqueue_job(
            "index",
            f"index:{r['version_id']}:{dataset}",
            {"version_id": r["version_id"], "dataset": dataset},
            project=project,
        )
        queued += int(created)
    return {
        "dataset": dataset,
        "candidates": len(rows),
        "newly_queued": queued,
        "skipped_missing_or_corrupt": skipped,
    }


__all__ = ["backup", "restore", "reindex", "verify_archive"]
