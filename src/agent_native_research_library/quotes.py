"""Quote matching against the text the library holds (ADR 0010; shared with the audit, ADR 0011 D3).

A quote is compared with the parsed text (or a stored abstract) as a sequence of word tokens. One
implementation serves the evidence check of a novelty record (``novelty.save_evidence``) and the
quote check of a document (``audit``), so both apply the same tokenisation, signs and numbers,
elision rules and states.
"""

from __future__ import annotations

import bisect
import io
import re
import time
import unicodedata
from array import array
from collections import OrderedDict
from collections.abc import Iterable, Iterator
from typing import Any

from . import native_text, retrieval, text_index
from .errors import LibraryError
from .library import Library
from .ragflow import DeadlineExhausted, RagflowError

MIN_VERIFIABLE = 15  # normalised characters; a shorter excerpt cannot be told from a coincidence
MIN_PIECE = 10  # the same, for each part of an excerpt that was elided with an ellipsis
MAX_ELISION_TOKENS = 60  # the parts of an elided quote must lie this close together in the text
MAX_MEMOS = 8  # token streams kept per verification run (the least recently used are dropped)
MAX_MEMO_BYTES = 64 * 1024 * 1024  # token index kept per run across documents (approximate)


def _memo_bytes(memo: dict[Any, Any]) -> int:
    """Approximate size of one document's token streams (text plus the arrays)."""
    return sum(
        len(h.s) + 25 * len(h.offs)
        for v in memo.values()
        if isinstance(v, list)
        for h in v
        if isinstance(h, Hay)
    )


# A quote is compared with the parsed text as a sequence of word tokens, so it must start and end
# on token boundaries ("by 3" is not found in "by 37%"). Whitespace, case, ligatures, quote marks
# and layout line breaks do not matter; signs and comparison symbols do ("p < 0.05" is not
# "p > 0.05"). A hyphen at the end of a line that may split a word is tried both ways, joined
# ("optimi-\nzation") and kept ("state-of-the-\nart"), for the text and for the quote.
# Hyphens; the two lengths of dash (neither breaks a word); the slanted ≤ and ≥; soft hyphens
# vanish.
_FOLD = {0x2010: "-", 0x2011: "-", 0x2012: "–", 0x2015: "—", 0x2A7D: "≤", 0x2A7E: "≥", 0x00AD: None}
_CROSSABLE = "=<>≤≥≈≡∼∈∃⊂⊃⊆⊇"
# PDFium writes a crossed-out relation as the stroke before the sign it crosses out: "\u0338=".
_CROSSED = re.compile(f"(?<![{_CROSSABLE}])\u0338\\s*([{_CROSSABLE}])")
_CJK = "\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
# What may stand between a minus and the token that it belongs to, as in "−(a + b)", "−∇f".
_LEAD = r"[\s\\$|‖(\[{⟨⌊⌈√∑∏∫∂∇∆]"
# Word runs, decimal numbers and CJK characters are tokens; so are the signs that change what a
# formula says: relations and their negations, + ± × ∞, set and logic symbols. A dash belongs to
# the token that it stands before.
_TOKEN = re.compile(
    rf"[^\W\d_{_CJK}][^\W_{_CJK}]*|\d+(?:[.,]\d+)+|(?<![\w.])\.\d+|[^\W_{_CJK}]+|[{_CJK}]|"
    rf"(?P<dash>[\u2212—–-]\s*+(?={_LEAD}*+(?:\.\d|[^\W_]|∞)))|"
    rf"[+±×÷%<>=≤≥≠≮≯≰≱≈≉≢≁≲≳≪≫≺≻∈∉∃∄∀⊂⊃⊄⊅⊆⊇⊈⊉∩∪∧∨¬∞]"
)
# How sure it is that the dash before a number is a minus, by its shape and what stands around it:
# PAUSE     "all — 3 of 5", "all – 3 of 5", "all--3 of 5"
# HYPHEN    "COVID-19", "T5-3B", the bullet "- 3 layers", "5–10", but perhaps "n-1" or "n–1"
# OPERATOR  "n - 1", "f(x)–1", but perhaps "5%-10%": it stands between two operands
# MINUS     "n − 1", "10−4", "10^{-4}", "f(x)-1"
# NEGATIVE  "by -0.3", "(−1)", "x = - 3", "n −1": it belongs to the number
# DOUBLE    "1 − (−0.3)": it is the second one
# PERHAPS   "all – (−0.3)": it is negative, and may be the second one
NONE, PAUSE, HYPHEN, OPERATOR, MINUS, NEGATIVE, DOUBLE, PERHAPS = (1 << i for i in range(8))
Sign = tuple[int, int]  # what it is in a text; if it is in a quotation, what the text may have


def _span(low: int, high: int = NEGATIVE) -> int:
    return 2 * high - low


_PLAIN: Sign = (NONE, _span(NONE, HYPHEN))  # what may be a minus may not be left out
_EXPONENT = re.compile(r"(?:[\^_]\s*[{(]?|\de)\Z")
# A letter, or a word that ends in a digit.
_NAME = re.compile(r"(?<![^\W\d_])[^\W\d_](?:[\w.]*\d)?\Z")
_FORMULA = "([{⟨⌊⌈=<>≤≥≈≡∼∈→$,;:."  # nothing to subtract from after one of these
_BREAK = re.compile(r"(?:\A|[;:.]|(?<![\d\s])\s*,)\Z")  # but a list or a pause may start here
_TUPLE = re.compile(r"[(\[{⟨](?:(?![^\W\d_]{2})[^()\[\]{}⟨⟩])*,\Z")  # though not in "(x, "
# An operand behind a dash, perhaps with a sign of its own: a number, a LaTeX command, or a letter
# that is no article ("- a gate") or label ("(a)").
_OPERAND = re.compile(
    rf"(?!\(\w\)|[ai]\s+[^\W\d_]{{2}}){_LEAD}*+(?:[\u2212–-]{_LEAD}*+)?"
    r"(?:(?P<number>\.?\d)|∞|(?<=\\)[^\W\d_]|[^\W\d_](?![^\W\d_]))"
)
_OPERATORS = "=≤≥≈≡∼∈→([{⟨⌊⌈^+±×÷·"  # a dash behind one of these is a minus before a word as well
_OUTER = re.compile(rf"(?P<dash>[\u2212—–-]\s*+){_LEAD}*+\Z")  # the first of two
_LINE_HYPHEN = re.compile(r"-[ \t]*\r?\n[ \t]*")
_SPLIT = re.compile(r"[^\W\d_]{4}")  # the letters around the hyphen of a split word
_ELLIPSIS = re.compile(r"\s*(?:\[\s*(?:\.{3}|…)\s*\]|\(\s*(?:\.{3}|…)\s*\)|\.(?:\s*\.){2,}|…)\s*")


def _fold_text(text: str) -> str:
    text = _CROSSED.sub("\\1\u0338", text)  # NFKC then makes one sign of the two
    return unicodedata.normalize("NFKC", text).translate(_FOLD).casefold()


def _prepare(texts: list[str]) -> tuple[str, list[int]]:
    """The folded chunks joined with line breaks, and the offset where each chunk starts."""
    folded = [_fold_text(t) for t in texts]
    starts: list[int] = []
    pos = 0
    for f in folded:
        starts.append(pos)
        pos += len(f) + 1
    return "\n".join(folded), starts


def _sign(text: str, at: int, end: int) -> Sign:
    """What the dash at ``at`` is, whose number starts at ``end``. A quotation may write any dash as
    a hyphen, but what it shows as a minus must be able to be one, and a number that it shows as
    negative must be negative."""
    before = text[max(0, at - 32) : at]
    head = before.rstrip()
    dash, last, loose = text[at], head[-1:], end - at > 1
    if dash == "—":
        return PAUSE, _span(NONE, OPERATOR)
    if _EXPONENT.search(head):
        return MINUS, _span(HYPHEN)
    if loose and dash != "\u2212" and _BREAK.search(head) and not _TUPLE.search(head):
        return HYPHEN if dash == "-" else PAUSE, _span(PAUSE)
    if not last or last in _FORMULA or (not loose and len(head) < len(before)):
        return NEGATIVE, _span(MINUS)
    if dash == "\u2212":
        return MINUS, _span(HYPHEN)
    if last in "—–-" or (loose and dash == "–"):  # "--"
        return PAUSE, _span(PAUSE, MINUS)
    name = _NAME.search(head)
    if loose:  # a pause behind a word, or a bullet
        word = last.isalpha() and not name
        return HYPHEN if word or "\n" in before[len(head) :] else OPERATOR, _span(PAUSE)
    if not last.isalnum():
        return MINUS if dash == "-" and last not in "%°" else OPERATOR, _span(PAUSE)
    # The hyphen of "COVID-19" or "T5-3B" may be left out or put in.
    return HYPHEN, _span(NONE if last.isalpha() or name else PAUSE)


def _minus(text: str, at: int, end: int) -> Sign:
    """The same for a dash that no number follows directly. Most of these are hyphens and pauses:
    one is as good as another, or as none. What is plainly a minus may be neither left out nor put
    in, before a letter ("x = −y"), a word ("the loss −log p") or a bracket ("−(0.15)")."""
    dash, close = text[at], text[at - 1 : at]
    if dash == "-" and (close == "-" or (close.isalnum() and text[at + 1].isalpha())):
        return HYPHEN, _span(NONE)  # as nearly always, and "--" is a pause
    before = text[max(0, at - 32) : at]
    head = before.rstrip()
    last = head[-1:]
    word = last.isalpha() and not _NAME.search(head)
    if dash == "\u2212":  # "state−of−the−art" has it for a hyphen
        plain = not word or len(head) < len(before)
    elif last and last in _OPERATORS:
        plain = dash != "—"
    else:  # "f(x) - g(x)", "n-(k)", but not "k-means", "Table 2 - Results" or "the option -v"
        operand = _OPERAND.match(text, end)
        plain = (
            operand is not None
            and (operand["number"] is not None or not word)
            and (_sign(text, at, end)[0] > HYPHEN or (not word and text[end] in "([{|‖"))
        )
    return (MINUS, _span(PAUSE)) if plain else (HYPHEN, _span(NONE))


def _dash(text: str, at: int, end: int) -> Sign:
    """What the dash at ``at`` is, for the token behind it."""
    number = text[end].isdigit() or text[end] == "."
    is_, may_be = (_sign if number else _minus)(text, at, end)
    outer = None if text[at - 1 : at].isalnum() else _OUTER.search(text, max(0, at - 32), at)
    if not outer:
        return is_, may_be
    if is_ < MINUS:  # "all -- 3 of 5", but a quotation may type "1 − (−3)" so
        return is_, may_be | DOUBLE
    if _minus(text, outer.start(), outer.end("dash"))[0] == MINUS:
        return DOUBLE, DOUBLE | PERHAPS
    return is_ | PERHAPS, may_be | DOUBLE  # the first may be a pause


def _tokens(text: str, starts: list[int]) -> Iterator[tuple[str, int, int, int, Sign]]:
    """``(token, chunk, start, end, sign)`` of every token of the joined text, in order."""
    c, sign = 0, _PLAIN
    nxt = starts[1] if len(starts) > 1 else len(text) + 1
    for m in _TOKEN.finditer(text):
        at = m.start()
        if m.lastgroup:
            sign = _dash(text, at, m.end())
            continue
        while at >= nxt:
            c += 1
            nxt = starts[c + 1] if c + 1 < len(starts) else len(text) + 1
        yield m.group(), c, at, m.end(), sign
        sign = _PLAIN


def _joined(
    text: str, toks: Iterator[tuple[str, int, int, int, Sign]], hard: bool
) -> Iterator[tuple[str, int, int, Sign]]:
    """Tokens with line-end hyphens joined (``optimi-\nzation`` -> ``optimization``), as
    ``(token, first_chunk, last_chunk, sign)``; with ``hard`` chunk borders, never across one.
    Only between two letters on either side: ``1e-\n4`` is no word, nor is ``x-\ny``."""
    cur: tuple[str, int, int, int, Sign] | None = None
    for tok, c, at, end, sign in toks:
        if (
            cur is not None
            and _LINE_HYPHEN.fullmatch(text, cur[3], at)
            and _SPLIT.fullmatch(cur[0][-2:] + tok[:2])
            and (not hard or c == cur[2])
        ):
            cur = (cur[0] + tok, cur[1], c, end, cur[4])
            continue
        if cur is not None:
            yield cur[0], cur[1], cur[2], cur[4]
        cur = (tok, c, c, end, sign)
    if cur is not None:
        yield cur[0], cur[1], cur[2], cur[4]


Needle = tuple[list[str], list[int]]  # tokens, and the signs that may stand before each


class Hay:
    """A token stream searchable for a token sequence (matches start and end on token borders),
    held compactly: one string of the tokens and per token its offset, first/last chunk and sign.

    With ``hard`` borders a match must lie inside one chunk: chunks are separate passages (the
    layout regions of native PDF text), never one stream."""

    __slots__ = ("first", "hard", "last", "offs", "s", "signs")

    def __init__(self, toks: Iterable[tuple[str, int, int, Sign]], hard: bool = False) -> None:
        buf = io.StringIO()
        buf.write(" ")
        offs, first, last = array("q"), array("q"), array("q")
        self.signs = bytearray()
        p = 1
        for tok, a, b, sign in toks:
            self.signs.append(sign[0])
            buf.write(tok)
            buf.write(" ")
            offs.append(p)
            first.append(a)
            last.append(b)
            p += len(tok) + 1
        self.s = buf.getvalue()
        self.offs, self.first, self.last, self.hard = offs, first, last, hard

    def __len__(self) -> int:
        return len(self.offs)

    def find(self, needle: Needle, from_tok: int = 0, to_tok: int | None = None) -> int | None:
        """The first token index ``i`` with ``from_tok <= i (<= to_tok)`` where ``needle``
        starts; the search never reads past what such a match could cover."""
        toks, signs = needle
        n = len(toks)
        pat = " " + " ".join(toks) + " "
        stop = len(self.s)
        if to_tok is not None and to_tok + n < len(self.offs):
            stop = self.offs[to_tok + n]
        k = from_tok
        while k < len(self.offs):
            at = self.s.find(pat, self.offs[k] - 1, stop)
            if at < 0:
                return None
            i = bisect.bisect_left(self.offs, at + 1)
            crosses = self.hard and self.first[i] != self.last[i + n - 1]
            if not crosses and all(a & b for a, b in zip(signs, self.signs[i : i + n])):  # noqa: B905
                return i
            k = i + 1  # it crosses a hard border or has another sign: look further
        return None

    def chunks(self, i: int, n: int) -> range:
        """The chunks the ``n`` tokens from ``i`` lie in."""
        return range(self.first[i], self.last[i + n - 1] + 1)


def hays(texts: list[str], hard: bool = False) -> list[Hay]:
    """The searchable streams of ``texts`` (one per chunk, in the given order): line-end
    hyphens kept, and joined."""
    text, starts = _prepare(texts)
    kept = Hay(((t, c, c, sign) for t, c, _, _, sign in _tokens(text, starts)), hard)
    joined = Hay(_joined(text, _tokens(text, starts), hard), hard)
    return [kept, joined]


def _pieces(excerpt: str) -> list[str]:
    """The parts of an excerpt between ellipses (``...``, ``…``, ``[...]``), in order."""
    return [p for p in _ELLIPSIS.split(excerpt) if p.strip()]


def checkable(excerpt: str) -> bool:
    """Long enough that finding it in a text is no coincidence."""
    return sum(len(t) for t, *_ in _tokens(_fold_text(excerpt), [0])) >= MIN_VERIFIABLE


def _needle(toks: Iterable[tuple[str, Sign]]) -> Needle:
    toks = list(toks)
    signs = [sign[1] for _, sign in toks]
    if toks:  # a quotation may start after a sign, or after the first of two
        signs[0] = _span(NONE, DOUBLE) if toks[0][1] == _PLAIN else signs[0] | DOUBLE
    return [t for t, _ in toks], signs


def _needle_pieces(excerpt: str) -> tuple[list[Needle], list[Needle]] | None:
    """``(pieces_kept, pieces_joined)``, or None when the excerpt is too short to verify."""
    parts = _pieces(excerpt)
    kept: list[Needle] = []
    joined: list[Needle] = []
    for part in parts:
        text, starts = _prepare([part])
        kept.append(_needle((t, sign) for t, _, _, _, sign in _tokens(text, starts)))
        joined.append(
            _needle((t, sign) for t, _, _, sign in _joined(text, _tokens(text, starts), False))
        )
    sizes = [sum(len(t) for t in toks) for toks, _ in kept]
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
            needle = needles[0]
            i = hay.find(needle)
            hits = 0
            while i is not None:
                hits += 1
                chunks.update(hay.chunks(i, len(needle[0])))
                i = hay.find(needle, i + 1)
            if hits:
                return True, chunks, hits, 1
            continue
        spans = _chain(hay, needles)  # elided quote: every part, in order, close together
        if spans:
            for i, n in spans:
                chunks.update(hay.chunks(i, n))
            return True, chunks, 1, len(needles)
    return False, set(), 0, len(kept)


def _chain(hay: Hay, needles: list[Needle]) -> list[tuple[int, int]] | None:
    """``(start, length)`` of each part of an elided quote, or None. Each part must start within
    ``MAX_ELISION_TOKENS`` tokens after the end of the previous one (an ellipsis hides a few
    words, not a distance of pages) and, with hard borders, in the same chunk as the first."""
    first = needles[0]
    i = hay.find(first)
    while i is not None:
        spans = [(i, len(first[0]))]
        end = i + len(first[0])
        region = hay.first[i]
        for needle in needles[1:]:
            j = hay.find(needle, end, end + MAX_ELISION_TOKENS)  # only within the legal window
            if j is None or (hay.hard and hay.first[j] != region):
                break
            spans.append((j, len(needle[0])))
            end = j + len(needle[0])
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
    hard: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Look for ``excerpt`` in the parsed chunks. Returns the quote state and detail.

    A quote may cross a chunk boundary of the index, so the search runs over the chunks joined
    in reading order (two plausible orders are tried); the pages of the chunks it overlaps are
    where it was found. With ``hard`` borders (native text: each chunk is one layout region of
    one page) a match lies inside one chunk. ``memo`` keeps the reading orders and their token
    streams of this document, so a run over many rows tokenises it once."""
    memo = {} if memo is None else memo
    orders = memo.get("orders")
    if orders is None:
        orders = memo["orders"] = _orderings(chunks)
    found: tuple[set[int], int, int, list[dict[str, Any]]] | None = None
    for k, ordered in enumerate(orders):
        streams = memo.get(k)
        if streams is None:
            streams = memo[k] = hays([c.get("content", "") for c in ordered], hard)
        m = _match(streams, excerpt)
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
    m = _match(hays([text]), excerpt)
    if m is None:
        return "unverifiable", {"reason": "excerpt_too_short"}
    return ("verified" if m[0] else "not_found"), {"against": "stored abstract"}


EVIDENCE_MODES = ("local_only", "available_index")
CHECKPOINT_DEADLINE_S = 30.0  # the whole strict checkpoint audit consults indexes within this
# Index results that mean an advertised index could not be read (in a checkpoint: incomplete).
INDEX_UNREAD = (
    "ragflow_unavailable",
    "index_unavailable",
    "chunk_list_incomplete",
    "deadline_exhausted",
)
_NATIVE_WAIT = ("native_text_not_ready",)
_NEXT = {
    "native_miss": "read the pinned page (the native text may break the passage differently); "
    "a complete index of this version can settle it",
    "native_miss_index_failed": "read the pinned page; the index of this version failed",
    "native_text_not_ready": "wait: the worker is extracting the native text",
    "not_indexed_yet": "wait for native text or the index of this version",
    "index_not_consulted": "local-only check; a strict checkpoint (available_index) consults the index",
    "index_job_failed": "the index job of this version failed; native text or an operator retry",
    "parse_failed": "the parse of this version failed; native text or an operator retry",
    "ragflow_unavailable": "the index could not be read; retry the check later",
    "index_unavailable": "the index of this version could not be read; retry the check later",
    "chunk_list_incomplete": "the index listing was incomplete; retry the check later",
    "deadline_exhausted": "the checkpoint deadline ran out before this index was read; retry",
    "native_cache_missing": "`research-library native backfill` (the native text was removed)",
    "native_extraction_failed": "read the pinned page directly; native extraction failed",
    "native_text_not_requested": "`research-library native backfill` (an operator step)",
    "native_cache_corrupt": "`research-library native revoke` then backfill; read the page",
    "native_no_text": "the native text of this version has no usable text (scanned or image-only "
    "pages); read the rendered page or use the index",
    "index_no_text": "the index of this version holds no text; read the rendered page",
}


def check_mode(mode: str) -> str:
    if mode not in EVIDENCE_MODES:
        raise LibraryError(
            "invalid_argument", f"evidence_mode must be one of {list(EVIDENCE_MODES)}"
        )
    return mode


class IndexCache:
    """The text sources of versions for one verification run: the native text cache, archived
    text snapshots and (unless ``local_only``) the semantic index. Each source of each version is
    read once; after the first RAGFlow failure no further listing is attempted.

    ``local_only`` never contacts RAGFlow, not even for a version marked indexed. Otherwise an
    indexed version's chunks are listed, within ``deadline_s`` for the whole run when given (one
    listing per version, no polling, no retries). ``checkpoint`` consults the index even after a
    native match, so a disagreement is seen; unread advertised indexes are kept in
    ``incomplete``. No source here ever starts a parser."""

    def __init__(
        self,
        lib: Library,
        *,
        mode: str = "available_index",
        deadline_s: float | None = None,
        checkpoint: bool = False,
    ) -> None:
        self.lib = lib
        self.mode = check_mode(mode)
        self.checkpoint = checkpoint
        self.deadline_s = deadline_s
        self.deadline = time.monotonic() + deadline_s if deadline_s else None
        self.down: str | None = None
        self.remote_calls = 0
        self.incomplete: dict[str, str] = {}  # version_id -> why its advertised index was not read
        self._seen: dict[str, tuple[str, Any]] = {}
        self._native: dict[str, tuple[str, Any]] = {}
        # every distinct native publication a check of this run used, in order of first use:
        # two versions may share bytes and read different publications if one is replaced
        # between their reads, so an observation is never overwritten (the save fences each)
        self.native_observed: list[dict[str, Any]] = []
        self._versions: dict[str, dict[str, Any] | None] = {}
        # the index rows each looked-up PDF version had when it was checked (stale-clearance test)
        self.observed: dict[str, list[list[Any]]] = {}
        # per version and source: reading orders and token streams, least recently used dropped
        self._memos: OrderedDict[str, dict[Any, Any]] = OrderedDict()

    def memo_for(self, key: str) -> dict[Any, Any]:
        """The search structures of one document for this run (least recently used are dropped
        beyond ``MAX_MEMOS`` documents or ``MAX_MEMO_BYTES`` of token index; the one returned
        is kept)."""
        memo = self._memos.pop(key, None)
        if memo is None:
            memo = {}
        while self._memos and (
            len(self._memos) >= MAX_MEMOS
            or sum(_memo_bytes(m) for m in self._memos.values()) > MAX_MEMO_BYTES
        ):
            self._memos.popitem(last=False)
        self._memos[key] = memo
        return memo

    def version(self, version_id: str) -> dict[str, Any] | None:
        if version_id not in self._versions:
            self._versions[version_id] = self.lib.registry.get_version(version_id)
        return self._versions[version_id]

    def snapshot(self, version: dict[str, Any]) -> tuple[str, Any]:
        vid = version["version_id"]
        if vid not in self._seen:
            try:
                lines = text_index.body(self.lib, version).split("\n")
                chunks = [{"content": line, "line": i} for i, line in enumerate(lines, 1)]
                self._seen[vid] = "chunks", (chunks, True)
            except LibraryError as e:
                self._seen[vid] = "error", e.message
        return self._seen[vid]

    def native(self, version: dict[str, Any]) -> tuple[str, Any]:
        """``("pages", (chunks, provenance))``, ``("not_ready", status)``, ``("corrupt", info)``
        or ``("n/a", None)``. Reads the cache only."""
        vid = version["version_id"]
        if vid not in self._native:
            out: tuple[str, Any]
            if version.get("media_type") != "application/pdf" or not version.get("digest"):
                out = "n/a", None
            else:
                text = native_text.load(self.lib, version["digest"])
                if text is None:
                    out = "not_ready", native_text.status(self.lib, version)
                else:
                    try:
                        out = "pages", (text.chunks(), text.provenance())
                        seen = {
                            "digest": version["digest"],
                            "generation": text.generation,
                            "publication": native_text.publication(text),
                        }
                        if seen not in self.native_observed:
                            self.native_observed.append(seen)
                    except native_text.NativeCorrupt as e:
                        out = "corrupt", {"reason": "native_cache_corrupt", "error": str(e)}
            self._native[vid] = out
        return self._native[vid]

    def _remaining(self) -> float | None:
        return None if self.deadline is None else self.deadline - time.monotonic()

    def lookup(self, version_id: str) -> tuple[str, Any]:
        """The semantic index (or the text snapshot) of one version: ``("chunks", (chunks,
        complete))``, ``("not_indexed", None)``, ``("parse_failed", None)``, ``("job_failed",
        None)`` (its index job failed for good), ``("offline", None)`` (indexed, but this run is
        local-only), ``("error", message)`` (this version cannot be read) or ``("down", message)``."""
        if version_id in self._seen:
            return self._seen[version_id]
        version = self.version(version_id)
        if version and version["digest"] and version["media_type"] in text_index.TEXT_TYPES:
            return self.snapshot(version)
        docs = self.lib.registry.index_documents_for_version(version_id)
        self.observed[version_id] = index_rows(docs)
        indexed = [d for d in docs if d["state"] == "indexed"]
        out: tuple[str, Any]
        if indexed and (self.mode == "local_only" or not self.lib.cfg.ragflow.enabled):
            out = "offline", None
        elif indexed:
            if self.down is not None:
                return "down", self.down
            remaining = self._remaining()
            if remaining is not None and remaining <= 0:
                self.down = "deadline exhausted"
                return "down", self.down
            try:
                self.remote_calls += 1
                out = (
                    "chunks",
                    retrieval.fetch_chunks(
                        self.lib,
                        indexed[-1],
                        **({} if remaining is None else {"timeout": remaining}),
                    ),
                )
            except DeadlineExhausted:
                self.down = "deadline exhausted"
                return "down", self.down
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
        elif self._index_job_failed(version_id):
            out = "job_failed", None
        else:
            out = "not_indexed", None
        self._seen[version_id] = out
        return out

    def _index_job_failed(self, version_id: str) -> bool:
        key = f"index:{version_id}:{self.lib.cfg.ragflow.primary_dataset}"
        job = self.lib.registry.find_job_by_key(key)
        return job is not None and job["state"] == "permanent_failure"


def index_rows(docs: list[dict[str, Any]]) -> list[list[Any]]:
    """What a strict checkpoint relied on about a version's index: each document's dataset,
    remote id, state and chunk count (compared again when the result is committed)."""
    return [[d["dataset_name"], d["ragflow_doc_id"], d["state"], d["chunk_count"]] for d in docs]


def _index_result(kind: str, payload: Any) -> str:
    if kind == "down":
        return "deadline_exhausted" if payload == "deadline exhausted" else "ragflow_unavailable"
    return {
        "error": "index_unavailable",
        "parse_failed": "parse_failed",
        "job_failed": "index_job_failed",
        "not_indexed": "not_indexed_yet",
        "offline": "index_not_consulted",
    }[kind]


# Native text that was produced or attempted and is now unusable (an archive from before native
# text, "native_text_not_requested", keeps the index reason first, as before).
_NATIVE_BROKEN = (
    "native_cache_missing",
    "native_extraction_failed",
    "native_cache_corrupt",
    "native_no_text",
)


def _consult(cache: IndexCache, version_id: str) -> tuple[str, list[dict[str, Any]], bool, str]:
    """Read the index of one version (once per run) and record, before any hit is interpreted,
    an advertised index that was not read completely: a match never completes a consultation.
    Returns ``(kind, chunks, complete, what the index said)``; a listing without any text is
    ``index_no_text`` (read, but nothing to search)."""
    ikind, ipay = cache.lookup(version_id)
    if ikind == "chunks":
        chunks, complete = ipay
        index_said = "read" if complete else "chunk_list_incomplete"
        if not any(str(c.get("content") or "").strip() for c in chunks):
            ikind, chunks = "no_text", []
            index_said = "index_no_text" if complete else index_said
    else:
        chunks, complete = [], False
        index_said = _index_result(ikind, ipay)
    if index_said in INDEX_UNREAD and cache.mode != "local_only":
        cache.incomplete.setdefault(version_id, index_said)
    return ikind, chunks, complete, index_said


def _pending_reason(native: str | None, index: str | None) -> str:
    """One primary reason for a pending check, from what each source said."""
    if native == "miss":
        return (
            "native_miss_index_failed"
            if index in ("parse_failed", "index_job_failed")
            else "native_miss"
        )
    if index in INDEX_UNREAD:
        return index
    if native in _NATIVE_WAIT:
        return native
    if native in _NATIVE_BROKEN and index in (
        None,
        "not_indexed_yet",
        "index_not_consulted",
        "index_job_failed",
        "parse_failed",
    ):
        return native  # restoring the native text settles it; the index gives no answer now
    return index or native or "no_text_source"


def check_in_version(
    cache: IndexCache, version_id: str, excerpt: str, want_page: int | None
) -> tuple[str, dict[str, Any]]:
    """The state of ``excerpt`` in the text of one archived version (never another one).

    Precedence for the same bytes: a match in the native text or the index is ``verified`` (the
    first positive stops the check, except in a checkpoint, which also reads the index to record
    a disagreement); only a complete index can make it ``not_found``, and then for that
    extraction only; anything else (a native miss, no text yet, a local-only run, an unreadable
    index) is ``pending`` with the reason and the next action. A text snapshot is checked as
    before (complete and conclusive).

    ``detail["examined"]`` lists the sources whose text was actually searched (none when no text
    was available): selecting a version is not checking it. An advertised index that was not
    read completely is recorded in ``cache.incomplete`` whatever the quote's state, so a positive
    can never stand in for a required consultation."""
    version = cache.version(version_id)
    if version is None:
        return "unverifiable", {"reason": "unknown_version", "version_id": version_id}
    if not version.get("digest"):
        return "unverifiable", {"reason": "version_not_archived", "version_id": version_id}
    if _needle_pieces(excerpt) is None:
        if cache.checkpoint and version["media_type"] not in text_index.TEXT_TYPES:
            _consult(cache, version_id)  # a checkpoint still owes this version's index a read
        return "unverifiable", {"reason": "excerpt_too_short"}
    base: dict[str, Any] = {"version_id": version_id, "digest": version["digest"]}
    examined: list[dict[str, Any]] = []
    if version["media_type"] in text_index.TEXT_TYPES:
        kind, payload = cache.snapshot(version)
        if kind == "error":
            return "pending", {
                **base,
                "reason": "index_unavailable",
                "error": payload,
                "examined": examined,
            }
        chunks, complete = payload
        st, d = find_in_chunks(
            excerpt, chunks, complete, want_page, cache.memo_for(f"{version_id}:text")
        )
        examined.append({"source": "text_snapshot", "result": st, "complete": complete})
        return st, {**base, "source": "text_snapshot", **d, "examined": examined}
    sources: list[dict[str, Any]] = []
    positive: dict[str, Any] | None = None
    native_said: str | None = None
    nkind, npay = cache.native(version)
    if nkind == "pages" and not npay[0]:
        # extracted, but no page delivered usable text (scanned or image-only): attempted, not
        # examined, so it neither checks the version nor counts as a miss
        native_said = "native_no_text"
        sources.append(
            {
                "source": "native",
                "result": "no_text",
                "generation": npay[1]["generation"],
                "gap_pages": npay[1]["gap_pages"],
            }
        )
    elif nkind == "pages":
        chunks, prov = npay
        st, d = find_in_chunks(
            excerpt, chunks, True, want_page, cache.memo_for(f"{version_id}:native"), hard=True
        )
        examined.append(
            {
                "source": "native",
                "result": "match" if st == "verified" else "miss",
                "generation": prov["generation"],
                "build_current": prov["build_current"],
            }
        )
        if st == "verified":
            positive = {**d, "source": "native", "against": "native text", "extraction": prov}
        else:
            native_said = "miss"
            sources.append(
                {
                    "source": "native",
                    "result": "miss",
                    "generation": prov["generation"],
                    "build_current": prov["build_current"],
                    "gap_pages": prov["gap_pages"],
                }
            )
    elif nkind in ("not_ready", "corrupt"):
        native_said = npay.get("reason")
        sources.append({"source": "native", "result": native_said, "state": npay.get("state")})
    if positive is not None and not cache.checkpoint:
        return "verified", {**base, **positive, "examined": examined}
    ikind, chunks, complete, index_said = _consult(cache, version_id)
    if ikind == "chunks":
        st, d = find_in_chunks(
            excerpt, chunks, complete, want_page, cache.memo_for(f"{version_id}:index")
        )
        examined.append(
            {
                "source": "index",
                "result": {"verified": "match", "not_found": "miss"}.get(st, "miss"),
                "complete": complete,
                "chunks": len(chunks),
            }
        )
        if st == "verified":
            if positive is not None:
                return "verified", {
                    **base,
                    **positive,
                    "index": "verified" if complete else "verified_in_incomplete_listing",
                    "examined": examined,
                }
            return "verified", {
                **base,
                **d,
                "source": "index",
                "against": "parsed text",
                "index_complete": complete,
                "examined": examined,
            }
        if st == "not_found":
            if (
                positive is not None
            ):  # positive evidence wins for the same bytes; keep the disagreement
                return "verified", {
                    **base,
                    **positive,
                    "index": "not_found",
                    "disagreement": "the complete index of this version does not contain the excerpt",
                    "examined": examined,
                }
            return "not_found", {
                **base,
                "source": "index",
                "against": "parsed text",
                "conclusive_for": "this extraction only",
                "sources": sources,
                "examined": examined,
            }
    sources.append({"source": "index", "result": index_said})
    if positive is not None:
        return "verified", {**base, **positive, "index": index_said, "examined": examined}
    reason = _pending_reason(native_said, index_said)
    return "pending", {
        **base,
        "reason": reason,
        "sources": sources,
        "next_action": _NEXT.get(reason, ""),
        "examined": examined,
    }
