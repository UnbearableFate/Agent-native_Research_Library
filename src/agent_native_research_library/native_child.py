"""The extraction subprocess (``native_text.extract``): PDFium text of one archived PDF.

Runs as ``python -I -c <boot> <package parent> <pdf> <out dir> <settings json>``, never inside the
MCP server or a worker thread (PDFium is not thread-safe). It limits its own address space, CPU
time and file size before it loads PDFium, hashes the bytes it actually reads, writes one UTF-8
file per extracted page into ``out dir`` and prints one JSON summary on stdout. It imports only
the standard library and ``pypdfium2``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import resource
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any

# A page with fewer word characters than this is a gap (image-only or sparse), as for quotes.
GAP_MIN_CHARS = 15
NORMALIZATION = "crlf-lf;fffe-hyphen-newline;c0-fffd;v1"
_C0 = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_WORD = re.compile(r"[^\W_]", re.UNICODE)


def normalize(text: str) -> str:
    """PDFium's page text as stored: line breaks as ``\\n``; U+FFFE (PDFium's mark for a hyphen at
    a line end, whose line break it drops) as ``-\\n`` so the quote matcher tries the word both
    joined and hyphenated; other control characters (unmapped glyphs) as U+FFFD."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("￾", "-\n")
    return _C0.sub("�", text)


def word_chars(text: str) -> int:
    return len(_WORD.findall(unicodedata.normalize("NFKC", text)))


def _limits(settings: dict[str, Any]) -> None:
    mem = int(settings["memory_mb"]) * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
    cpu = max(1, int(float(settings["timeout_s"])) + 1)
    resource.setrlimit(resource.RLIMIT_CPU, (cpu, cpu + 1))
    fsize = int(settings["max_output_bytes"]) + 65536
    resource.setrlimit(resource.RLIMIT_FSIZE, (fsize, fsize))


def _emit(obj: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(obj, ensure_ascii=True, separators=(",", ":")))
    sys.stdout.flush()


def _write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)


def main(argv: list[str]) -> int:
    src, out_dir, settings = argv[0], Path(argv[1]), json.loads(argv[2])
    started = time.monotonic()
    try:
        _limits(settings)
        data = Path(src).read_bytes()
    except (OSError, ValueError) as exc:
        _emit({"ok": False, "error": "source_unreadable", "detail": type(exc).__name__})
        return 2
    digest = hashlib.blake2b(data, digest_size=32).hexdigest()
    try:
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw
        from pypdfium2.version import PDFIUM_INFO, PYPDFIUM_INFO
    except MemoryError:
        _emit({"ok": False, "error": "resource_limit", "detail": "MemoryError", "digest": digest})
        return 3
    except (ImportError, OSError) as exc:  # the engine itself could not be loaded
        low = str(exc).lower()
        kind = "resource_limit" if "memory" in low or "allocate" in low else "engine_unavailable"
        _emit({"ok": False, "error": kind, "detail": type(exc).__name__, "digest": digest})
        return 3
    try:
        pdf = pdfium.PdfDocument(data)
    except MemoryError:
        _emit({"ok": False, "error": "resource_limit", "detail": "MemoryError", "digest": digest})
        return 3
    except Exception as exc:  # noqa: BLE001 - PdfiumError and anything a damaged file raises
        _emit({"ok": False, "error": "unreadable", "detail": str(exc)[:200], "digest": digest})
        return 3
    max_pages = int(settings["max_pages"])
    max_page_chars = int(settings["max_page_chars"])
    budget = int(settings["max_output_bytes"])
    used = 0
    pages: list[dict[str, Any]] = []
    count = len(pdf)
    for i in range(count):
        n = i + 1
        if n > max_pages:
            pages.append({"page": n, "gap": "truncated", "detail": "page limit"})
            continue
        if used >= budget:
            pages.append({"page": n, "gap": "truncated", "detail": "output limit"})
            continue
        try:
            page = pdf[i]
            textpage = page.get_textpage()
            text = textpage.get_text_range()
            images = sum(1 for _ in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=3))
            textpage.close()
            page.close()
        except MemoryError:
            _emit(
                {"ok": False, "error": "resource_limit", "detail": "MemoryError", "digest": digest}
            )
            return 3
        except Exception as exc:  # noqa: BLE001 - one bad page is a gap, not a failed document
            pages.append({"page": n, "gap": "extraction_error", "detail": type(exc).__name__})
            continue
        text = normalize(text)
        entry: dict[str, Any] = {"page": n, "gap": None}
        if len(text) > max_page_chars:
            text = text[:max_page_chars]
            entry.update(gap="truncated", detail="page character limit")
        body = text.encode("utf-8")
        if used + len(body) > budget:
            body = body[: budget - used].decode("utf-8", errors="ignore").encode("utf-8")
            text = body.decode("utf-8")
            entry.update(gap="truncated", detail="output limit")
        chars = word_chars(text)
        if chars < GAP_MIN_CHARS and entry["gap"] is None:
            entry["gap"] = "image_only" if images else "sparse"
        name = f"p{n:05d}.txt"
        _write(out_dir / name, body)
        used += len(body)
        entry.update(file=name, bytes=len(body), chars=len(text), word_chars=chars, images=images)
        pages.append(entry)
    pdf.close()
    _emit(
        {
            "ok": True,
            "digest": digest,
            "page_count": count,
            "pages": pages,
            "engine_version": str(PYPDFIUM_INFO),
            "pdfium_build": str(PDFIUM_INFO),
            "normalization": NORMALIZATION,
            "seconds": round(time.monotonic() - started, 3),
        }
    )
    return 0


if __name__ == "__main__":  # pragma: no cover - started through native_text.child_argv
    sys.exit(main(sys.argv[1:]))
