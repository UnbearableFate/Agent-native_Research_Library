"""Immutable content-addressed archive for PDFs and UTF-8 text snapshots (and metadata snapshots).

Layout (under ``<home>``)::

    archive/blake2b/ab/<digest>.pdf      # never overwritten, never deleted automatically
    archive/blake2b/ab/<digest>.txt      # plain text and Markdown share stored bytes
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
import stat
import tempfile
from pathlib import Path
from typing import Any, BinaryIO

HASH_NAME = "blake2b"
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")


def hash_stream(f: BinaryIO, chunk: int = 1024 * 1024) -> str:
    h = hashlib.blake2b(digest_size=32)
    while block := f.read(chunk):
        h.update(block)
    return h.hexdigest()


def hash_file(path: Path, chunk: int = 1024 * 1024) -> str:
    with path.open("rb") as f:
        return hash_stream(f, chunk)


def _fsync_path(path: Path) -> None:
    """Flush a file or directory to stable storage (best effort on exotic filesystems)."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) * path.is_dir())
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def shared(path: Path) -> bool:
    # Only a deliberately provisioned setgid team directory changes creation modes.
    mode = path.lstat().st_mode
    return stat.S_ISDIR(mode) and stat.S_IMODE(mode) == 0o2770


def data_dir(path: Path, home: Path) -> None:
    team = shared(home)
    path.mkdir(parents=True, exist_ok=True, mode=0o770 if team else 0o700)
    if team and (not shared(path) or path.stat().st_gid != home.stat().st_gid):
        raise PermissionError(f"Check group inheritance and default ACL: {path}")


def data_file(path: Path, mode: int) -> None:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise PermissionError(path)
    if shared(path.parent):
        mode |= mode >> 3
        if info.st_gid != path.parent.stat().st_gid:
            raise PermissionError(path)
    if stat.S_IMODE(info.st_mode) != mode:
        if info.st_uid != os.getuid():
            raise PermissionError(path)
        path.chmod(mode)


class Archive:
    def __init__(self, root: Path) -> None:
        self.root = root

    # -- paths ---------------------------------------------------------------
    def pdf_path(self, digest: str) -> Path:
        return self.artifact_path(digest, "application/pdf")

    def artifact_path(self, digest: str, media_type: str) -> Path:
        if not DIGEST_RE.fullmatch(digest):
            raise ValueError("invalid digest")
        suffix = {"application/pdf": ".pdf", "text/markdown": ".txt", "text/plain": ".txt"}.get(
            media_type
        )
        if suffix is None:
            raise ValueError("unsupported archive media type")
        return self.root / "archive" / HASH_NAME / digest[:2] / f"{digest}{suffix}"

    def exists(self, digest: str) -> bool:
        return self.pdf_path(digest).is_file()

    # -- writes --------------------------------------------------------------
    def adopt(
        self, tmp_file: Path, digest: str, *, media_type: str = "application/pdf"
    ) -> tuple[Path, bool]:
        """Move a verified temp file into the archive. Returns ``(path, created)``.

        The caller supplies the digest it computed while streaming; we re-hash from disk
        so a wrong digest can never poison the store. Identical existing bytes dedupe. An
        existing artifact whose bytes no longer hash to its name (a crash-truncated or bit-rotted
        file) is moved to ``archive/quarantine/`` and replaced by the verified bytes: the store
        repairs itself the next time the paper is fetched, and nothing is silently lost.
        """
        actual = hash_file(tmp_file)
        if actual != digest:
            raise ValueError("digest mismatch between stream hash and file hash")
        dest = self.artifact_path(digest, media_type)
        if dest.is_file():
            if hash_file(dest) == digest:
                tmp_file.unlink(missing_ok=True)
                return dest, False
            self._quarantine(dest, digest)
        data_dir(dest.parent, self.root)
        _fsync_path(tmp_file)  # bytes durable before the name appears
        data_file(tmp_file, 0o400)
        try:
            os.link(tmp_file, dest)  # atomic and fails if dest exists: never overwrites
        except FileExistsError:
            tmp_file.unlink(missing_ok=True)
            return dest, False
        except OSError:
            os.replace(tmp_file, dest)  # filesystems without hard links
            _fsync_path(dest.parent)
            return dest, True
        tmp_file.unlink(missing_ok=True)
        _fsync_path(dest.parent)  # the new directory entry is durable too
        return dest, True

    def _quarantine(self, path: Path, digest: str) -> Path:
        qdir = self.root / "archive" / "quarantine"
        data_dir(qdir, self.root)
        target = qdir / f"{digest}.{os.urandom(4).hex()}.corrupt"
        os.replace(path, target)
        return target

    def write_metadata(self, paper_id: str, version_id: str, doc: dict[str, Any]) -> Path:
        d = self.root / "metadata" / paper_id
        data_dir(d, self.root)
        dest = d / f"{version_id}.json"
        fd, tmp = tempfile.mkstemp(dir=d, prefix=".meta-", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                json.dump(doc, f, indent=1, sort_keys=True, default=str)
                f.flush()
                os.fsync(f.fileno())
            data_file(Path(tmp), 0o600)
            os.replace(tmp, dest)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return dest


def ensure_dirs(home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    if shared(home):
        try:
            os.getxattr(home, "system.posix_acl_default")
        except OSError as exc:
            raise PermissionError(f"Missing team default ACL: {home}") from exc
    else:
        home.chmod(0o700)
    for sub in ("archive", "metadata", "exports", "logs", "tmp"):
        data_dir(home / sub, home)
