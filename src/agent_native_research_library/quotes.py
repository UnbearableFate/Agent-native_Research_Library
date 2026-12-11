"""Quote matching against the text the library holds (ADR 0010; shared with the audit, ADR 0011 D3).

A quote is compared with the parsed text (or a stored abstract) as a sequence of word tokens. One
implementation serves the evidence check of a novelty record (``novelty.save_evidence``) and the
quote check of a document (``audit``), so both apply the same tokenisation, signs and numbers,
elision rules and states.
"""

from __future__ import annotations

import bisect
import re
import unicodedata
from typing import Any

from . import retrieval, text_index
from .errors import LibraryError
from .library import Library
from .ragflow import RagflowError

MIN_VERIFIABLE = 15  # normalised characters; a shorter excerpt cannot be told from a coincidence
MIN_PIECE = 10  # the same, for each part of an excerpt that was elided with an ellipsis
MAX_ELISION_TOKENS = 60  # the parts of an elided quote must lie this close together in the text

# A quote is compared with the parsed text as a sequence of word tokens, so it must start and end
# on token boundaries ("by 3" is not found in "by 37%"). Whitespace, case, ligatures, quote marks
# and layout line breaks do not matter; signs and comparison symbols do ("p < 0.05" is not "p > 0.05"). A hyphen at the end of a line is tried both ways, joined
# ("optimi-\nzation") and kept ("state-of-the-\nart"), for the text and for the quote.
_FOLD = {0x2010: "-", 0x2011: "-", 0x2212: "-", 0x00AD: None}  # hyphens, minus sign; soft hyphen
_CJK = "぀-ヿ㐀-䶿一-鿿豈-﫿"
# Word runs, decimal numbers and CJK characters are tokens; so are the signs and comparison
# symbols that change what a number says (a leading + or -, < > = ≤ ≥ ≠ ± × % ...).
_TOKEN = re.compile(rf"\d+(?:[.,]\d+)+|(?<!\w)[+\-](?=\d)|[<>=≤≥≠≈±×÷%]|[{_CJK}]|[^\W_{_CJK}]+")
_LINE_HYPHEN = re.compile(r"-[ \t]*\r?\n[ \t]*")
_ELLIPSIS = re.compile(r"\s*(?:\[\s*(?:\.{3}|…)\s*\]|\(\s*(?:\.{3}|…)\s*\)|\.(?:\s*\.){2,}|…)\s*")


def streams(texts: list[str]) -> tuple[list[tuple[str, int, int]], list[tuple[str, int, int]]]:
    """Token streams of ``texts`` (one per chunk, read in the given order) as
    ``(token, first_chunk, last_chunk)``: with line-end hyphens kept, and with them joined."""
    folded = [unicodedata.normalize("NFKC", t).translate(_FOLD).casefold() for t in texts]
    starts: list[int] = []
    pos = 0
    for f in folded:
        starts.append(pos)
        pos += len(f) + 1
    text = "\n".join(folded)
    ms = list(_TOKEN.finditer(text))
    chunk = [bisect.bisect_right(starts, m.start()) - 1 for m in ms]
    kept = [(m.group(), chunk[i], chunk[i]) for i, m in enumerate(ms)]
    joined: list[tuple[str, int, int]] = []
    i = 0
    while i < len(ms):
        tok, first, last = ms[i].group(), chunk[i], chunk[i]
        while i + 1 < len(ms) and _LINE_HYPHEN.fullmatch(text[ms[i].end() : ms[i + 1].start()]):
            i += 1
            tok += ms[i].group()
            last = chunk[i]
        joined.append((tok, first, last))
        i += 1
    return kept, joined


class Hay:
    """A token stream searchable for a token sequence (matches start and end on token borders)."""

    def __init__(self, stream: list[tuple[str, int, int]]) -> None:
        self.stream = stream
        self.s = " " + " ".join(t for t, _, _ in stream) + " "
        self.offs: list[int] = []
        p = 1
        for t, _, _ in stream:
            self.offs.append(p)
            p += len(t) + 1

    def find(self, needle: list[str], from_tok: int = 0) -> int | None:
        if from_tok >= len(self.offs):
            return None
        at = self.s.find(" " + " ".join(needle) + " ", self.offs[from_tok] - 1)
        return None if at < 0 else bisect.bisect_left(self.offs, at + 1)


def _pieces(excerpt: str) -> list[str]:
    """The parts of an excerpt between ellipses (``...``, ``…``, ``[...]``), in order."""
    return [p for p in _ELLIPSIS.split(excerpt) if p.strip()]


def _needle_pieces(excerpt: str) -> tuple[list[list[str]], list[list[str]]] | None:
    """``(pieces_kept, pieces_joined)``, or None when the excerpt is too short to verify."""
    parts = _pieces(excerpt)
    kept: list[list[str]] = []
    joined: list[list[str]] = []
    for part in parts:
        k, j = streams([part])
        kept.append([t for t, _, _ in k])
        joined.append([t for t, _, _ in j])
    sizes = [sum(len(t) for t in toks) for toks in kept]
    if not sizes or sum(sizes) < MIN_VERIFIABLE or (len(parts) > 1 and min(sizes) < MIN_PIECE):
        return None
    return kept, joined


def _match(haystacks: list[Hay], excerpt: str) -> tuple[bool, set[int], int, int] | None:
    """Look for ``excerpt`` in the token streams. Returns ``(found, chunks, occurrences, pieces)``
    or ``None`` when the excerpt is too short."""
    pieces = _needle_pieces(excerpt)
    if pieces is None:
        return None
    kept, joined = pieces
    for hay, needles in (
        (haystacks[0], kept),
        (haystacks[1], joined),
        (haystacks[0], joined),
        (haystacks[1], kept),
    ):
        chunks: set[int] = set()
        if len(needles) == 1:  # every occurrence counts, so every page it is on is reported
            toks = needles[0]
            i = hay.find(toks)
            hits = 0
            while i is not None:
                hits += 1
                for _, c0, c1 in hay.stream[i : i + len(toks)]:
                    chunks.update(range(c0, c1 + 1))
                i = hay.find(toks, i + 1)
            if hits:
                return True, chunks, hits, 1
            continue
        spans = _chain(hay, needles)  # elided quote: every part, in order, close together
        if spans:
            for i, n in spans:
                for _, c0, c1 in hay.stream[i : i + n]:
                    chunks.update(range(c0, c1 + 1))
            return True, chunks, 1, len(needles)
    return False, set(), 0, len(kept)


def _chain(hay: Hay, needles: list[list[str]]) -> list[tuple[int, int]] | None:
    """``(start, length)`` of each part of an elided quote, or None. Each part must start within
    ``MAX_ELISION_TOKENS`` tokens after the end of the previous one: an ellipsis hides a few
    words, not a distance of pages."""
    first = needles[0]
    i = hay.find(first)
    while i is not None:
        spans = [(i, len(first))]
        end = i + len(first)
        for toks in needles[1:]:
            j = hay.find(toks, end)
            if j is None or j - end > MAX_ELISION_TOKENS:
                break
            spans.append((j, len(toks)))
            end = j + len(toks)
        else:
            return spans
        i = hay.find(first, i + 1)
    return None


def _orderings(chunks: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Plausible reading orders of a document's chunks: by page then top (what RAGFlow and
    ``read_paper`` give), and by page, then column, then top (two-column papers)."""
    by_top = sorted(chunks, key=_chunk_order)
    cols = sorted(chunks, key=_chunk_order_columns(chunks))
    return [by_top] if cols == by_top else [by_top, cols]


def _box(c: dict[str, Any]) -> tuple[int, float, float, float] | None:
    pos = c.get("positions") or []
    try:
        p = pos[0]
        return int(p[0]), float(p[1]), float(p[2]), float(p[3])
    except (TypeError, ValueError, IndexError, KeyError):
        return None


def _chunk_order(c: dict[str, Any]) -> tuple[int, int, float]:
    b = _box(c)
    return (0, b[0], b[3]) if b else (1, 0, 0.0)


def _chunk_order_columns(chunks: list[dict[str, Any]]) -> Any:
    width: dict[int, float] = {}
    left: dict[int, float] = {}
    for c in chunks:
        b = _box(c)
        if b:
            width[b[0]] = max(width.get(b[0], 0.0), b[2])
            left[b[0]] = min(left.get(b[0], b[1]), b[1])

    def key(c: dict[str, Any]) -> tuple[int, int, int, float]:
        b = _box(c)
        if not b:
            return (1, 0, 0, 0.0)
        mid = (left[b[0]] + width[b[0]]) / 2
        return (0, b[0], 0 if b[1] < mid else 1, b[3])

    return key


def find_in_chunks(
    excerpt: str,
    chunks: list[dict[str, Any]],
    complete: bool,
    want_page: int | None,
    memo: dict[Any, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Look for ``excerpt`` in the parsed chunks. Returns the quote state and detail.

    A quote may cross a chunk boundary, so the search runs over the chunks joined in reading
    order (two plausible orders are tried); the pages of the chunks it overlaps are where it was
    found. ``memo`` keeps the reading orders and their token streams of this document, so a run
    over many rows tokenises it once."""
    memo = {} if memo is None else memo
    orders = memo.get("orders")
    if orders is None:
        orders = memo["orders"] = _orderings(chunks)
    found: tuple[set[int], int, int, list[dict[str, Any]]] | None = None
    for k, ordered in enumerate(orders):
        hays = memo.get(k)
        if hays is None:
            hays = memo[k] = [Hay(s) for s in streams([c.get("content", "") for c in ordered])]
        m = _match(hays, excerpt)
        if m is None:
            return "unverifiable", {"reason": "excerpt_too_short"}
        if m[0]:
            found = (m[1], m[2], m[3], ordered)
            break
    against = "archived text snapshot" if chunks and "line" in chunks[0] else "parsed text"
    if found is None:
        if not complete:
            # the list RAGFlow returned is shorter than the indexed chunk count: absence proves nothing
            return "pending", {"reason": "chunk_list_incomplete"}
        return "not_found", {"against": against}
    idx, hits, pieces, ordered = found
    pages = sorted({int(p[0]) for i in idx for p in (ordered[i].get("positions") or []) if p})
    detail: dict[str, Any] = {
        "against": against,
        "occurrences": hits,
        "pages_found": pages or None,
        "locator_page_matches": (want_page in pages) if (want_page and pages) else None,
    }
    if chunks and "line" in chunks[0]:
        detail["lines_found"] = sorted({ordered[i]["line"] for i in idx})
    if pieces > 1:
        detail["elided_parts"] = pieces  # verified, but an ellipsis hides words
    return "verified", detail


def find_in_text(excerpt: str, text: str) -> tuple[str, dict[str, Any]]:
    m = _match([Hay(s) for s in streams([text])], excerpt)
    if m is None:
        return "unverifiable", {"reason": "excerpt_too_short"}
    return ("verified" if m[0] else "not_found"), {"against": "stored abstract"}


class IndexCache:
    """Parsed text of versions for one verification run: each version is listed once, and after
    the first RAGFlow failure no further listing is attempted."""

    def __init__(self, lib: Library) -> None:
        self.lib = lib
        self.down: str | None = None
        self._seen: dict[str, tuple[str, Any]] = {}
        self.memo: dict[str, dict[Any, Any]] = {}  # per version: reading orders and token streams

    def lookup(self, version_id: str) -> tuple[str, Any]:
        """``("chunks", (chunks, complete))``, ``("not_indexed", None)``, ``("parse_failed",
        None)``, ``("error", message)`` (this version cannot be read) or ``("down", message)``."""
        if version_id in self._seen:
            return self._seen[version_id]
        version = self.lib.registry.get_version(version_id)
        if version and version["digest"] and version["media_type"] in text_index.TEXT_TYPES:
            try:
                lines = text_index.body(self.lib, version).split("\n")
                chunks = [{"content": line, "line": i} for i, line in enumerate(lines, 1)]
                self._seen[version_id] = "chunks", (chunks, True)
            except LibraryError as e:
                self._seen[version_id] = "error", e.message
            return self._seen[version_id]
        docs = self.lib.registry.index_documents_for_version(version_id)
        indexed = [d for d in docs if d["state"] == "indexed"]
        out: tuple[str, Any]
        if indexed:
            if self.down is not None:
                return "down", self.down
            try:
                out = "chunks", retrieval.fetch_chunks(self.lib, indexed[-1])
            except RagflowError as e:
                if getattr(e, "retryable", True):
                    self.down = str(e)[:120]
                    return "down", self.down
                out = "error", str(e)[:120]  # this document only (e.g. its dataset is unknown)
            except LibraryError as e:  # e.g. the API key is missing: nothing can be read
                self.down = str(e)[:120]
                return "down", self.down
        elif docs and all(d["state"] == "parse_failed" for d in docs):
            out = "parse_failed", None
        else:
            out = "not_indexed", None
        self._seen[version_id] = out
        return out


def check_in_version(
    cache: IndexCache, version_id: str, excerpt: str, want_page: int | None
) -> tuple[str, dict[str, Any]]:
    """The state of ``excerpt`` in the parsed text of one version. A cause that can pass (no parsed
    text yet, a failed parse, a RAGFlow outage, an incomplete chunk list) is ``pending`` with the
    reason, never a failure."""
    kind, payload = cache.lookup(version_id)
    if kind == "down":
        return "pending", {"reason": "ragflow_unavailable", "error": payload}
    if kind == "error":
        return "pending", {"reason": "index_unavailable", "error": payload}
    if kind == "parse_failed":
        return "pending", {"reason": "parse_failed"}
    if kind == "not_indexed":
        return "pending", {"reason": "not_indexed_yet"}
    chunks, complete = payload
    memo = cache.memo.setdefault(version_id, {})
    return find_in_chunks(excerpt, chunks, complete, want_page, memo)
