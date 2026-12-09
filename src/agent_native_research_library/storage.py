"""Immutable content-addressed archive for PDFs (and metadata snapshots).

Layout (under ``<home>``)::

    archive/blake2b/ab/<digest>.pdf      # never overwritten, never deleted automatically
    metadata/<paper_uuid>/<version_uuid>.json

Digests are BLAKE2b-256 (project rule: no SHA-256). Writes go through a temp file in the
same filesystem plus an atomic ``os.replace``/``os.link``; directories are 0700 and files
0600/0400.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

HASH_NAME = "blake2b"
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def hash_file(path: Path, chunk: int = 1024 * 1024) -> str:
    h = hashlib.blake2b(digest_size=32)
    with path.open("rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


class Archive:
    def __init__(self, root: Path) -> None:
        self.root = root

    # -- paths ---------------------------------------------------------------
    def pdf_path(self, digest: str) -> Path:
        if not DIGEST_RE.match(digest):
            raise ValueError("invalid digest")
        return self.root / "archive" / HASH_NAME / digest[:2] / f"{digest}.pdf"

    def exists(self, digest: str) -> bool:
        return self.pdf_path(digest).is_file()

    # -- writes --------------------------------------------------------------
    def adopt(self, tmp_file: Path, digest: str) -> tuple[Path, bool]:
        """Move a verified temp file into the archive. Returns ``(path, created)``.

        The caller supplies the digest it computed while streaming; we re-hash from disk
        so a wrong digest can never poison the store. An existing artifact is never
        replaced: identical bytes dedupe, and a (practically impossible) mismatch raises.
        """
        actual = hash_file(tmp_file)
        if actual != digest:
            raise ValueError("digest mismatch between stream hash and file hash")
        dest = self.pdf_path(digest)
        if dest.is_file():
            tmp_file.unlink(missing_ok=True)
            return dest, False
        dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(tmp_file, 0o400)
        try:
            os.link(tmp_file, dest)  # atomic and fails if dest exists: never overwrites
        except FileExistsError:
            tmp_file.unlink(missing_ok=True)
            return dest, False
        except OSError:
            os.replace(tmp_file, dest)  # filesystems without hard links
            return dest, True
        tmp_file.unlink(missing_ok=True)
        return dest, True

    def write_metadata(self, paper_id: str, version_id: str, doc: dict[str, Any]) -> Path:
        d = self.root / "metadata" / paper_id
        d.mkdir(parents=True, exist_ok=True, mode=0o700)
        dest = d / f"{version_id}.json"
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".meta-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(doc, f, indent=1, sort_keys=True, default=str)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, dest)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return dest


def ensure_dirs(home: Path) -> None:
    for sub in ("archive", "metadata", "exports", "logs", "tmp", "backups"):
        (home / sub).mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(home, 0o700)
