"""Operator maintenance: backup, restore, archive verification, reindex (rebuild from archive).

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

from .library import Library, LibraryError
from .ragflow import RagflowError
from .registry import dates_of_record
from .schemas import Namespace, PaperDate, PaperIdentifier, VersionState
from .search.arxiv import ArxivProvider
from .search.base import ProviderError
from .search.crossref import CrossrefProvider
from .search.openalex import OpenAlexProvider
from .search.semantic_scholar import SemanticScholarProvider
from .service import PARSE_VERDICT_ERRORS, TRANSIENT_INDEX_ERRORS
from .storage import hash_file

MANIFEST = "manifest.json"


def verify_archive(lib: Library, only: set[str] | None = None) -> dict[str, Any]:
    """Re-hash archived PDFs (all, or just the digests in ``only``) and compare with the registry.
    Read-only."""
    with lib.registry.read() as c:
        rows = c.execute(
            "SELECT version_id, digest FROM versions WHERE digest IS NOT NULL"
        ).fetchall()
    missing: list[str] = []
    corrupt: list[str] = []
    digests = {r["digest"] for r in rows if only is None or r["digest"] in only}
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


def _is_full(d: Path) -> bool:
    try:
        return bool(json.loads((d / MANIFEST).read_text()).get("includes_archive"))
    except (OSError, ValueError):
        return False


def prune_backups(dest_root: Path, keep: int, *, protect: Path | None = None) -> list[str]:
    """Delete the oldest backups in ``dest_root`` beyond ``keep`` (newest kept), per kind.

    Full backups (with the archive) and registry-only backups rotate separately, so a run of small
    nightly backups can never push out the only copy of the PDFs. Only directories this tool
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


def _known_failure(reg: Any, job: dict[str, Any] | None, version_id: str, dataset: str) -> bool:
    """Is this version's index job a failure that retrying will not fix?

    Not for a transient cause (dependency outage, a parser queue verdict). A parse verdict
    (``parse_failed``, ``empty_parse``, ``parse_timeout``) counts only once it has happened twice:
    the first may have been the parser being down, and one retry is cheap. Anything else that is
    permanent stays out until ``--retry-failed``."""
    if job is None or job["state"] != "permanent_failure":
        return False
    code = job.get("error_code")
    if code in TRANSIENT_INDEX_ERRORS:
        return False
    if code in PARSE_VERDICT_ERRORS:
        strikes = max(
            (
                d.get("parse_failures") or 0
                for d in reg.index_documents_for_version(version_id)
                if d["dataset_name"] == dataset
            ),
            default=0,
        )
        return bool(strikes >= 2)
    return True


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
    with reg.read() as c:
        cands = c.execute(
            "SELECT v.version_id, v.digest FROM versions v WHERE v.digest IS NOT NULL "
            "AND v.integrity = 'ok' AND NOT EXISTS (SELECT 1 FROM index_documents d "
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
        window = window[: max(limit, 0)]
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
        # a document that failed to parse is retried from "uploaded" (parse restarts), exactly
        # like `retry`. Reset the row BEFORE the job can be leased again.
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
            _, created = reg.enqueue_job(
                "index",
                f"index:{vid}:{dataset}",
                {"version_id": vid, "dataset": dataset},
                project=project,
            )
            queued += int(created)
        elif reg.requeue_job(existing["job_id"], states=("succeeded", "permanent_failure")):
            requeued += 1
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


def refresh_dates(
    lib: Library, *, limit: int | None = None, all_papers: bool = False, dry_run: bool = False
) -> dict[str, Any]:
    """Fill first-public / version dates for papers that predate them (network, writes the registry).

    Per paper: arXiv ids use the arXiv API (+ OAI-PMH version dates); otherwise the DOI via OpenAlex
    then Crossref, or the Semantic Scholar id. Papers with none of these (OpenReview, URLs, local
    imports) are reported as skipped, never guessed. ``dry_run`` still asks the providers but
    writes nothing.
    """
    papers = lib.registry.papers_for_date_refresh(limit, all_papers=all_papers)
    contact = lib.cfg.library.contact
    items: list[dict[str, Any]] = []
    for p in papers:
        pid = p["paper_id"]
        idents = p["identifiers"]
        item: dict[str, Any] = {"paper_id": pid, "title": p.get("title")}
        try:
            stored = lib.run(_collect_dates(idents, contact, lib, pid, dry_run))
        except ProviderError as e:
            item.update(status="failed", code=e.code)
        else:
            if stored is None:
                item.update(status="skipped", reason="no arXiv/DOI/S2 identifier to ask a provider")
            else:
                item.update(status="updated" if stored else "no_dates", dates=stored)
                fresh = lib.registry.get_paper(pid) or {}
                item["first_public_date"] = fresh.get("first_public_date")
        items.append(item)
    counts: dict[str, int] = {}
    for i in items:
        counts[i["status"]] = counts.get(i["status"], 0) + 1
    return {"dry_run": dry_run, "papers": len(items), "counts": counts, "items": items}


async def _collect_dates(
    idents: dict[str, list[str]], contact: str | None, lib: Library, paper_id: str, dry_run: bool
) -> int | None:
    """Number of usable dates stored, or ``None`` when no provider can be asked."""
    gathered: list[tuple[str, list[PaperDate]]] = []
    if idents.get("arxiv"):
        ident = PaperIdentifier(namespace=Namespace.ARXIV, value=idents["arxiv"][0])
        arxiv = ArxivProvider(contact=contact)
        try:
            rec = await arxiv.resolve(ident)
            gathered.append(("arxiv", dates_of_record(rec)))
            if lib.cfg.library.arxiv_version_dates:
                with contextlib.suppress(ProviderError):  # a bonus; the entry dates still count
                    gathered.append(("arxiv", await arxiv.version_dates(ident)))
        finally:
            await arxiv.aclose()
    elif idents.get("doi") or idents.get("s2"):
        if idents.get("s2") and not idents.get("doi"):
            ident = PaperIdentifier(namespace=Namespace.S2, value=idents["s2"][0])
            providers: list[Any] = [SemanticScholarProvider()]
        else:
            ident = PaperIdentifier(namespace=Namespace.DOI, value=idents["doi"][0])
            providers = [OpenAlexProvider(contact=contact), CrossrefProvider(contact=contact)]
        last: ProviderError | None = None
        for prov in providers:
            try:
                rec = await prov.resolve(ident)
            except ProviderError as e:
                last = e
                continue
            finally:
                await prov.aclose()
            gathered.append((rec.source, dates_of_record(rec)))
            last = None
            break
        if last is not None:
            raise last
    else:
        return None
    total = 0
    for source, dates in gathered:
        if dry_run:
            total += len(dates)
        else:
            total += lib.registry.record_dates(paper_id, source, dates)
    return total
