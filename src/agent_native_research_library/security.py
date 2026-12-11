"""Path containment for local inputs and redaction for logs and public receipts."""

from __future__ import annotations

import re
from pathlib import Path

__all__ = ["UnsafePath", "contain_path", "redact"]


class UnsafePath(ValueError):
    """A path escapes its base directory or is otherwise malformed."""


def contain_path(base: Path, candidate: str | Path, *, must_exist: bool = True) -> Path:
    """Resolve ``candidate`` and require it to lie inside ``base``.

    Relative candidates are interpreted relative to ``base``. Symlinks and ``..`` are
    resolved; any symlink along the way that points outside ``base`` is rejected.
    Raises :class:`UnsafePath` on escape or NUL bytes, ``FileNotFoundError`` when
    ``must_exist`` and the target is missing.
    """
    if "\x00" in str(candidate) or "\x00" in str(base):
        raise UnsafePath("path contains a NUL byte")
    try:
        base_resolved = Path(base).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise UnsafePath("base directory is not usable") from exc

    raw = Path(candidate)
    if not raw.is_absolute():
        raw = base_resolved / raw
    try:
        resolved = raw.resolve(strict=must_exist)
    except FileNotFoundError:
        raise
    except (OSError, RuntimeError) as exc:
        raise UnsafePath("path cannot be resolved") from exc
    if not resolved.is_relative_to(base_resolved):
        raise UnsafePath("path escapes the base directory")

    # Check every intermediate symlink individually (lexical walk from the base).
    lexical = Path(raw)
    try:
        rel = Path(lexical.absolute()).relative_to(base_resolved)
    except ValueError:
        rel = None
    if rel is not None:
        cur = base_resolved
        for part in rel.parts:
            cur = cur / part
            if cur.is_symlink():
                try:
                    try:
                        target = cur.resolve(strict=True)
                    except FileNotFoundError:  # dangling link: judge by its target
                        target = cur.resolve(strict=False)
                except (OSError, RuntimeError) as exc:  # e.g. symlink loop
                    raise UnsafePath("path cannot be resolved") from exc
                if not target.is_relative_to(base_resolved):
                    raise UnsafePath("symlink points outside the base directory")
    return resolved


# --------------------------------------------------------------------------- redact

_REDACTED = "[REDACTED]"
_REDACTIONS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"(?i)(authorization[\"']?\s*[:=]\s*[\"']?)[^\r\n\"']+"),
        rf"\1{_REDACTED}",
    ),
    (re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+"), rf"\1{_REDACTED}"),
    (
        re.compile(
            r"(?i)(?<![A-Za-z0-9])((?:api[_-]?key|access[_-]?token|token|password|passwd|secret)"
            r"(?:=|[\"']\s*:\s*[\"']))[^\s&\"',;]+"
        ),
        rf"\1{_REDACTED}",
    ),
    (re.compile(r"ragflow-[A-Za-z0-9_-]{16,}"), "ragflow-" + _REDACTED),
    (re.compile(r"(?i)(\b[a-z][a-z0-9+.-]*://)[^\s/@:]+:[^\s/@]*@"), rf"\1{_REDACTED}@"),
)


def redact(text: str) -> str:
    """Mask secrets so the text is safe for logs and error messages."""
    for pattern, repl in _REDACTIONS:
        text = pattern.sub(repl, text)
    return text
