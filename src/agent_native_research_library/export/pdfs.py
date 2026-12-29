"""Read-only PDF export for reading on another machine (e.g. a Mac) without Zotero.

Copies the archived PDFs of a selection into a plain directory with human-readable names, an
``INDEX.json``/``INDEX.md`` and read-only file modes. The directory is meant to be pulled
one-way (``rsync -a --delete host:dir/ ~/Papers/``) or opened over a read-only mount; nothing is
ever written back into the library. Incremental: a file whose archived digest already matches is
left alone. Only files this export created (listed in its own previous index) are ever pruned.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
import unicodedata
from pathlib import Path
from typing import Any

from agent_native_research_library.library import Library
from agent_native_research_library.storage import hash_file

from .fileio import write_text_atomic
from .model import ExportError, Selection

MARKER = ".research-library-pdf-export"
INDEX_JSON = "INDEX.json"
INDEX_MD = "INDEX.md"
_MAX_NAME = 110


def _ascii_words(text: str | None) -> list[str]:
    folded = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.findall(r"[A-Za-z0-9]+", folded)


def readable_name(paper: dict[str, Any], version: dict[str, Any]) -> str:
    """``Surname-2017-Attention-Is-All-You-Need--e3118c03.pdf``; unique through the id suffix."""
    authors = paper.get("authors") or []
    first = authors[0] if authors and isinstance(authors[0], str) else ""
    surname = (_ascii_words(first) or ["Unknown"])[-1]
    year = str(paper.get("year") or "n.d.")
    title = "-".join(_ascii_words(paper.get("title"))[:12]) or "untitled"
    head = f"{surname}-{year}-{title}"[:_MAX_NAME].rstrip("-")
    return f"{head}--{paper['paper_id'][:8]}-{(version.get('version_label') or 'v').replace('/', '_')}.pdf"


def _pick_version(paper: dict[str, Any]) -> dict[str, Any] | None:
    ok = [
        v
        for v in paper.get("versions", [])
        if v.get("media_type", "application/pdf") == "application/pdf"
        and v.get("digest")
        and v.get("integrity") == "ok"  # the file is found by its digest
    ]
    if not ok:
        return None

    def rank(v: dict[str, Any]) -> tuple[int, str]:
        # newest *published* version first (v7 over v1 even if v1 was archived later), then newest
        m = re.fullmatch(r"v(\d+)", str(v.get("version_label") or ""))
        return (int(m.group(1)) if m else -1, v.get("created_at") or "")

    return max(ok, key=rank)


def _copy_verified(src: Path, dest: Path, target: Path, digest: str) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=dest, prefix=".pdf.", suffix=".part")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as inp:
            shutil.copyfileobj(inp, out, 1 << 20)
            out.flush()
            os.fsync(out.fileno())
        if hash_file(tmp) != digest:  # never publish a corrupted copy
            raise ExportError("copy_mismatch", f"copy of {src.name} did not verify")
        os.chmod(tmp, 0o444)
        os.replace(tmp, target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def export_pdfs(lib: Library, sel: Selection, dest: Path, *, prune: bool = False) -> dict[str, Any]:
    if prune and not sel.candidates:
        raise ExportError("empty_selection", "no paper is selected: pruning would remove every PDF")
    dest = dest.expanduser()
    if dest.exists() and not dest.is_dir():
        raise ExportError("invalid_destination", f"{dest} is not a directory")
    if dest.is_dir() and any(dest.iterdir()) and not (dest / MARKER).exists():
        raise ExportError(
            "destination_not_empty",
            f"{dest} has files that this export did not create; use an empty or new directory",
        )
    dest.mkdir(parents=True, exist_ok=True, mode=0o755)
    (dest / MARKER).write_text("created by `research-library export pdfs`; safe to rsync one-way\n")

    previous: dict[str, Any] = {}
    idx_path = dest / INDEX_JSON
    if idx_path.is_file():
        previous = {e["file"]: e for e in json.loads(idx_path.read_text()).get("papers", [])}

    entries: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    copied = unchanged = 0
    for cand in sel.candidates:
        paper = cand.paper
        ver = _pick_version(paper)
        if ver is None:
            skipped.append({"paper_id": cand.paper_id, "reason": "no verified archived PDF"})
            continue
        src = lib.archive.pdf_path(
            ver["digest"]
        )  # by content address; versions.path is only informative
        name = readable_name(paper, ver)
        target = dest / name
        old = previous.get(name)
        if target.is_file() and old and old.get("digest") == ver["digest"]:
            unchanged += 1
        else:
            try:
                _copy_verified(src, dest, target, ver["digest"])
            except (OSError, ExportError) as e:
                # one missing or damaged archive file must not abort (or half-finish) the export
                why = (
                    f"archive file unusable: {e}"
                    if isinstance(e, ExportError) or not src.is_file()
                    else f"could not write the copy: {e}"  # the destination side (space, rights)
                )
                skipped.append({"paper_id": cand.paper_id, "reason": why})
                continue
            copied += 1
        entries.append(
            {
                "file": name,
                "paper_id": cand.paper_id,
                "title": paper.get("title"),
                "authors": paper.get("authors") or [],
                "year": paper.get("year"),
                "identifiers": paper.get("identifiers") or {},
                "version": ver.get("version_label"),
                "digest": ver["digest"],
                "hash": "blake2b-256",
                "bytes": ver.get("size_bytes"),
                "source_url": ver.get("source_url"),
            }
        )

    # Files an earlier run left in the folder that this selection no longer contains stay listed
    # (``retained``): the index is the record of what this export owns, so a later ``--prune`` can
    # always remove them (and ``rsync --delete`` never mirrors an unlisted orphan).
    pruned: list[str] = []
    selected = {e["file"] for e in entries}
    failed_now = {s["paper_id"] for s in skipped}  # their old file may be all the reader has
    for name, old in previous.items():
        f = dest / name
        if name in selected or not f.is_file() or f.parent != dest:
            continue
        if prune and old.get("paper_id") not in failed_now:
            f.unlink()
            pruned.append(name)
        else:
            entries.append({**old, "retained": True})

    entries.sort(key=lambda e: e["file"])
    write_text_atomic(
        idx_path,
        json.dumps({"format": 1, "papers": entries}, indent=1, ensure_ascii=False) + "\n",
    )
    os.chmod(idx_path, 0o444)
    lines = [
        "# Library PDFs (read-only export)",
        "",
        "| Paper | Year | File |",
        "| --- | --- | --- |",
    ]
    lines += [
        f"| {(e['title'] or '').replace('|', '/')} | {e['year'] or ''} | `{e['file']}`"
        f"{' (earlier export, no longer selected)' if e.get('retained') else ''} |"
        for e in entries
    ]
    write_text_atomic(dest / INDEX_MD, "\n".join(lines) + "\n")
    os.chmod(dest / INDEX_MD, 0o444)
    return {
        "destination": str(dest),
        "papers": len(entries),
        "copied": copied,
        "unchanged": unchanged,
        "pruned": pruned,
        "skipped": skipped,
        "omitted_by_selection": [o.as_manifest() for o in sel.omissions],
        "warnings": sel.warnings,
    }
