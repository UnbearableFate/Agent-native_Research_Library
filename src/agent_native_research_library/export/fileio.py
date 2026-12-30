"""Atomic, never-overwriting file helpers for exports."""

from __future__ import annotations

import errno
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def _synced_temp(path: Path, text: str) -> Iterator[Path]:
    """A temp file with ``text``, flushed to disk, in the directory of ``path``; it is removed at
    the end unless the caller moved it."""
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".part")
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        yield tmp
    finally:
        tmp.unlink(missing_ok=True)


def write_text_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` through a temp file in the same directory + ``os.replace``.

    Used inside a freshly created private export directory, so replacing here only ever
    replaces our own earlier draft of the same file.
    """
    with _synced_temp(path, text) as tmp:
        os.replace(tmp, path)


def write_new_file_atomic(path: Path, text: str) -> None:
    """Atomically create ``path`` with ``text``; raise ``FileExistsError`` if it exists.

    The content is fully written to a temp file first and then published with ``os.link``,
    which fails instead of replacing an existing file (no check-then-replace race). On
    filesystems without hard links it falls back to an existence check + ``os.replace``.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with _synced_temp(path, text) as tmp:
        try:
            os.link(tmp, path)
        except OSError as e:
            if e.errno == errno.EEXIST:
                raise FileExistsError(str(path)) from e
            if e.errno not in (errno.EPERM, errno.ENOTSUP, errno.EXDEV, errno.EMLINK):
                raise
            if path.exists():
                raise FileExistsError(str(path)) from e
            os.replace(tmp, path)
