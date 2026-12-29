"""The extraction subprocess (``native_text.extract``): PDFium text of one archived PDF.

Runs as ``python -I -c <boot> <package parent> <pdf> <out dir> <settings json>``, never inside the
MCP server or a worker thread (PDFium is not thread-safe). It limits its own address space, CPU
time and file size before it loads PDFium, hashes the bytes it actually reads, writes one UTF-8
file per extracted page into ``out dir`` and prints one JSON summary on stdout. It imports only
the standard library and ``pypdfium2``.

Each page's text is split into layout regions where PDFium's text order moves back up the page
(a new column, or a float placed later in the content stream); the manifest records the region
starts as ``breaks`` and the quote matcher never matches across them. When the character
positions cannot be mapped to the text, every line break is a border (``layout: lines``). A
page cut at a limit is cut at whitespace, so no partial word remains at its end.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import resource
import struct
import subprocess
import sys
import time
import unicodedata
from pathlib import Path
from typing import Any

# A page with fewer word characters than this is a gap (image-only or sparse), as for quotes.
GAP_MIN_CHARS = 15
MAX_LISTED = 50_000  # pages of a file that the manifest lists, whatever the file claims
NORMALIZATION = "crlf-lf;fffe-hyphen-newline;c0-fffd;regions-up-gutter;cut-at-space;v3"
REGION_RISE = 1.5  # a line that starts this many line heights above the previous one: new region
# A horizontal gap inside a line (or between two lines on one baseline) wider than GUTTER_EM font
# sizes, and wider than GUTTER_RATIO times the line's typical word gap, splits the row into parts
# (wider than GUTTER_MAX_EM always). A row with two parts of at least COLUMN_WORDS words each is
# columnar; columnar rows at most RUN_ROWS rows apart whose gutters line up (within one font size)
# are columns printed row by row.
GUTTER_EM = 0.8
GUTTER_RATIO = 2.0
GUTTER_MAX_EM = 2.0
COLUMN_WORDS = 3
RUN_ROWS = 3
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


def write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        n = os.write(fd, view)
        if n <= 0:
            raise OSError(errno.EIO, "short write")
        view = view[n:]


def _write(path: Path, data: bytes) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        write_all(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)


def cut_at_space(text: str, limit: int) -> str:
    """``text`` cut to at most ``limit`` characters at a whitespace border (no partial word)."""
    if len(text) <= limit:
        return text
    if text[limit].isspace():
        return text[:limit]
    for k in range(limit - 1, -1, -1):
        if text[k].isspace():
            return text[: k + 1]
    return ""


def _line_starts(text: str) -> list[int]:
    starts = [0]
    i = text.find("\r\n")
    while i >= 0:
        if i + 2 < len(text):
            starts.append(i + 2)
        i = text.find("\r\n", i + 2)
    return starts


class _Row:
    """One printed row: a PDFium line, plus the lines PDFium emitted beside it on its baseline.
    ``parts`` are the text offsets where the row's parts (split at gutters) start."""

    def __init__(self, start: int, left: float, right: float, size: float) -> None:
        self.start, self.left, self.right, self.size = start, left, right, size
        self.parts: list[int] = [start]
        self.xs: list[float] = []  # where each part after the first starts (a gutter's right edge)
        self.words: list[int] = []

    @property
    def columnar(self) -> bool:
        return sum(w >= COLUMN_WORDS for w in self.words) >= 2

    def aligned(self, other: _Row) -> bool:
        tol = max(self.size, other.size)
        return any(abs(x - y) <= tol for x in self.xs for y in other.xs)


def regions(textpage: Any, raw: Any, text: str) -> tuple[list[int], str]:
    """Offsets in ``text`` (PDFium's page text) where a layout region starts, and the method:
    ``regions`` (from character positions) or ``lines`` (positions not mappable: every line is a
    region).

    A region starts where reading order rises above the previous line (a new column or a float
    placed above). Columns printed row by row (two or more adjacent rows each split by a gutter
    into parts of several words) are cut at every gutter and around every row of the run, and a
    row beside such a run that does not overlap its neighbour horizontally starts a region: text
    on the two sides of a gutter is never one passage. A single split row (a run-in heading, an
    equation and its number, a running header, a table row) is read left to right, as other
    extractors do."""
    import ctypes

    starts = _line_starts(text)
    n = textpage.count_chars()
    # get_text_range leaves out characters without a code point: map text offsets to indices
    index = [c for c in range(n) if raw.FPDFText_GetUnicode(textpage.raw, c)]
    if len(index) != len(text):
        return starts[1:], "lines"
    tp = textpage.raw
    lft, rgt, bot, top_ = (ctypes.c_double() for _ in range(4))

    def box(k: int) -> tuple[float, float, float, float] | None:
        if not raw.FPDFText_GetCharBox(tp, index[k], lft, rgt, bot, top_):
            return None
        if top_.value - bot.value <= 0 and rgt.value <= lft.value:
            return None  # no position (a generated character)
        return lft.value, rgt.value, top_.value, top_.value - bot.value

    def words(a: int, b: int) -> int:
        return sum(1 for w in text[a:b].split() if _WORD.search(w))

    rows: list[_Row] = []
    rises: set[int] = set()
    prev: tuple[float, float, float, float, float] | None = None  # top, height, left, right, size
    for s, e in zip(starts, [*starts[1:], len(text)], strict=True):
        chars: list[tuple[int, float, float, float, float, bool]] = []
        spaced = False
        for k in range(s, e):
            if text[k] in " \t\r\n":
                spaced = True
                continue
            b = box(k)
            if b is None:
                continue
            chars.append((k, *b, spaced))
            spaced = False
        if not chars:
            continue
        size = max(float(raw.FPDFText_GetFontSize(tp, index[chars[0][0]])), chars[0][4], 1.0)
        gaps = [(b[1] - a[2], b[0], b[1]) for a, b in zip(chars, chars[1:], strict=False)]
        spaces = sorted(g for (g, _, _), c in zip(gaps, chars[1:], strict=False) if c[5] and g > 0)
        typical = spaces[(len(spaces) - 1) // 2] if spaces else 0.0
        limit = max(GUTTER_EM * size, min(GUTTER_RATIO * typical, GUTTER_MAX_EM * size))
        top, height = chars[0][3], chars[0][4]
        left, right = min(c[1] for c in chars), max(c[2] for c in chars)
        cuts = [(k, x) for g, k, x in gaps if g > limit]
        beside = False
        if prev is not None and s > 0:
            ptop, pheight, pleft, pright, psize = prev
            unit = max(pheight, height, 1.0)
            if top > ptop + REGION_RISE * unit:
                rises.add(s)
            far = GUTTER_EM * max(psize, size)
            beside = abs(top - ptop) < 0.5 * unit and (left - pright > far or pleft - right > far)
        if beside and rows:
            row = rows[-1]
            row.parts.append(s)
            row.xs.append(left)
            row.left, row.right = min(row.left, left), max(row.right, right)
        else:
            row = _Row(s, left, right, size)
            rows.append(row)
        row.parts += [k for k, _ in cuts]
        row.xs += [x for _, x in cuts]
        prev = (top, height, left, right, size)
    ends = [r.start for r in rows[1:]] + ([len(text)] if rows else [])
    for row, end in zip(rows, ends, strict=True):
        order = sorted(zip(row.parts, [None, *row.xs], strict=True))  # beside lines: by offset
        row.parts = [k for k, _ in order]
        bounds = [*row.parts, end]
        row.words = [words(a, b) for a, b in zip(bounds, bounds[1:], strict=False)]
    m = len(rows)
    columnar = [r.columnar for r in rows]
    run = [
        columnar[i]
        and any(
            columnar[j] and rows[i].aligned(rows[j])
            for j in range(max(0, i - RUN_ROWS), min(m, i + RUN_ROWS + 1))
            if j != i
        )
        for i in range(m)
    ]
    near_run = [any(run[max(0, i - 2) : i + 3]) for i in range(m)]
    block = [len(r.parts) > 1 and (run[i] or (i > 0 and run[i - 1]) or (i + 1 < m and run[i + 1]))
             for i, r in enumerate(rows)]  # fmt: skip
    breaks = set(rises)
    for i, r in enumerate(rows):
        if block[i]:
            breaks.update(r.parts)  # every gutter of the row, and the row's start
        if i == 0:
            continue
        q = rows[i - 1]
        disjoint = r.left > q.right or q.left > r.right
        if block[i - 1] or (near_run[i] and disjoint):
            breaks.add(r.start)
    return sorted(b for b in breaks if 0 < b < len(text)), "regions"


def _normalized(text: str, breaks: list[int]) -> tuple[str, list[int]]:
    """The normalized page text and the region starts in it."""
    cuts = [0, *breaks, len(text)]
    parts = [normalize(text[a:b]) for a, b in zip(cuts, cuts[1:], strict=False)]
    out, pos = [], 0
    for part in parts[:-1]:
        pos += len(part)
        out.append(pos)
    return "".join(parts), out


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
        # the loader names the memory limit in one of these ways
        limit = any(x in str(exc).lower() for x in ("memory", "allocate", "failed to map segment"))
        kind = "resource_limit" if limit else "engine_unavailable"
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
    count = min(len(pdf), MAX_LISTED)  # a tiny damaged file can claim a million
    if count < len(pdf):
        max_pages = min(max_pages, count - 1)  # the last one listed stands for the rest
    ocr: subprocess.Popen[bytes] | None = None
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
            breaks, layout = regions(textpage, raw, text)
            images = sum(1 for _ in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=3))
            textpage.close()
            raster = None
            if settings.get("ocr_command") and images and word_chars(text) < GAP_MIN_CHARS:
                scale = min(2.5, 2399 / max(page.get_size()))
                bitmap = page.render(scale=scale, force_bitmap_format=raw.FPDFBitmap_BGR)
                pixels = memoryview(bitmap.buffer).cast("B")
                raster = struct.pack("<II", bitmap.width, bitmap.height) + b"".join(
                    pixels[y * bitmap.stride : y * bitmap.stride + bitmap.width * 3]
                    for y in range(bitmap.height)
                )
                pixels.release()
                bitmap.close()
            page.close()
        except MemoryError:
            _emit(
                {"ok": False, "error": "resource_limit", "detail": "MemoryError", "digest": digest}
            )
            return 3
        except Exception as exc:  # noqa: BLE001 - one bad page is a gap, not a failed document
            pages.append({"page": n, "gap": "extraction_error", "detail": type(exc).__name__})
            continue
        recognized = False
        if raster:
            try:
                if ocr is None:
                    ocr = subprocess.Popen(  # noqa: S603 - trusted host config, no shell
                        settings["ocr_command"], stdin=subprocess.PIPE, stdout=subprocess.PIPE
                    )
                assert ocr.stdin and ocr.stdout
                ocr.stdin.write(raster)
                ocr.stdin.flush()
                lines = json.loads(ocr.stdout.readline(budget + 1))
                if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
                    raise ValueError("invalid OCR output")
                candidate = "\r\n".join(lines)
                if word_chars(candidate) > word_chars(text):
                    text = candidate
                    breaks, layout = _line_starts(text)[1:], "lines"
                    recognized = True
            except (OSError, ValueError, TypeError) as exc:
                _emit(
                    {"ok": False, "error": "engine_unavailable", "detail": f"DirectML: {exc}"[:200]}
                )
                return 3
        text, breaks = _normalized(text, breaks)
        entry: dict[str, Any] = {"page": n, "gap": None}
        if recognized:
            entry["ocr"] = True
        if len(text) > max_page_chars:
            text = cut_at_space(text, max_page_chars)
            entry.update(gap="truncated", detail="page character limit")
        body = text.encode("utf-8")
        if used + len(body) > budget:
            fits = body[: budget - used].decode("utf-8", errors="ignore")
            text = cut_at_space(text, len(fits))
            body = text.encode("utf-8")
            entry.update(gap="truncated", detail="output limit")
        breaks = [b for b in breaks if 0 < b < len(text)]
        chars = word_chars(text)
        if chars < GAP_MIN_CHARS and entry["gap"] is None:
            entry["gap"] = "image_only" if images else "sparse"
        name = f"p{n:05d}.txt"
        try:
            _write(out_dir / name, body)
        except OSError as exc:  # the cache filesystem, not the document: the parent retries
            kind = "resource_limit" if exc.errno == errno.EFBIG else "cache_io"
            _emit({"ok": False, "error": kind, "detail": f"{exc.errno}: {exc.strerror}"[:200]})
            return 4
        used += len(body)
        entry.update(
            file=name,
            bytes=len(body),
            chars=len(text),
            word_chars=chars,
            images=images,
            breaks=breaks,
            layout=layout,
        )
        pages.append(entry)
    pdf.close()
    if ocr is not None:
        ocr.communicate()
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
