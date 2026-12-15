"""Navigation outlines of archived texts: the headings and the figure, table and algorithm
captions of a PDF per physical page (from its native text), or of a text snapshot per line.

Plain text carries no fonts, so this is a heuristic, tuned and checked on real papers. It can miss
a heading or a caption and, rarely, list a line that is neither. An outline locates what to read:
it is never a read and never evidence.

Captions: a line that starts with Figure/Fig./Table/Tab./Algorithm/Alg. and a number, then ``:``,
``.``, ``|``, a capitalized name or the end of the line. Per kind only the separator the document
uses most is kept, which drops a wrapped in-text mention (``... in\\nTable 3. We ...``) from a
paper whose captions read ``Table 3:``.

Headings: named ones (``Abstract``, ``References``, ``Appendix C: ...``) and short numbered lines
(``3 Results``, ``3.2 ...``, ``B Proofs``, ``B.1 ...``) whose title reads like neither prose, a
table row, a list of authors nor a table-of-contents entry. The numbers must also form a plausible
document order: of all candidates the outline keeps the one chain that advances a section at a
time with the most members (a missed heading costs half a step), so a numbered list item, a table
row or a notation list rarely survives and never hides the headings around it. Letter (appendix)
headings count only after the references or an appendix heading, when the document has one.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from typing import Any

CAPTION_CHARS = 160  # a caption's text is cut (at a space) after this many characters
ITEM_CAP = 15  # headings, and captions, listed per page or line; ``more`` counts the rest

_CAPTION = re.compile(
    r"^(?P<kind>(?i:figure|fig\.|table|tab\.|algorithm|alg\.))\s*"
    r"(?P<num>[A-Z]?\d{1,3}(?:\.\d{1,2})?[a-z]?|[IVXL]{1,6})\b"
    r"(?P<sep>\s*[:.|]|\s+(?=[A-Z])|\s*$)"
)
_KIND = {
    "figure": "figure",
    "fig.": "figure",
    "table": "table",
    "tab.": "table",
    "algorithm": "algorithm",
    "alg.": "algorithm",
}
_NUMBERED = re.compile(r"^(?P<num>(?:[1-9]\d?|[A-Z])(?:\.\d{1,2}){0,3})\.?\s+(?P<title>\S.*)$")
_APPENDIX = re.compile(r"^appendix\s+[A-Z](?:\.\d{1,2})*\b", re.IGNORECASE)
_BACK_MATTER = frozenset(
    {"references", "bibliography", "appendix", "appendices", "supplementary material",
     "supplementary materials"}
)  # fmt: skip
_NAMED = _BACK_MATTER | {
    "abstract", "introduction", "background", "related work", "method", "methods", "methodology",
    "experiments", "results", "discussion", "conclusion", "conclusions", "limitations",
    "acknowledgements", "acknowledgments", "acknowledgement", "acknowledgment", "contents",
    "table of contents", "broader impact", "broader impacts", "impact statement",
    "ethics statement", "reproducibility statement",
}  # fmt: skip
# a wrapped line of prose tends to end in one of these; a heading does not
_FUNCTION = frozenset(
    {"a", "an", "and", "are", "as", "at", "be", "by", "for", "from", "in", "is", "its", "of", "on",
     "or", "our", "that", "the", "their", "this", "to", "was", "we", "were", "which", "with"}
)  # fmt: skip
# a bare decimal (a table cell, not "1.1B"), dot leaders, math, space before punctuation, initials
_PROSE = re.compile(r"(?<![\w.])\d+\.\d+(?![\w.%])|\.\s?\.|[;=<>]|\s[,.:;]|\b[A-Z]\.\s")
_ANCHOR = re.compile(r"\s*\[[#¶§]\]\(#[^)]*\)\s*$")  # "## Results[#](#results)"
_ATX = re.compile(r"^(#{1,6})\s+(.*?)(?:\s+#+)?\s*$")
_SETEXT = re.compile(r"^\s{0,3}(=+|-+)\s*$")
_FENCE = re.compile(r"^\s{0,3}(```|~~~)")


def _title_ok(title: str, *, letter: bool = False, dotted: bool = False) -> bool:
    t = title.strip()
    if dotted and t.endswith(".") and len(t.split()) <= 8:
        t = t[:-1].rstrip()  # "4.1.3 Ablation studies." (a run-in subsection heading)
    if not 2 <= len(t) <= 85 or not t[0].isalpha() or not (t[0].isupper() or not t[0].isascii()):
        return False
    words = t.split()
    if len(words) > 12 or t[-1] in ".,;:-–—" or _PROSE.search(t):
        return False
    # a bare number: a contents entry's page or an affiliation mark; a wrapped line of prose
    if any(w.isdigit() for w in words) or words[-1].lower() in _FUNCTION:
        return False
    if sum(any(c.isdigit() for c in w) for w in words) * 3 > len(words):  # a table row
        return False
    return not (letter and "," in t)  # "J Kaplan, S McCandlish": an author line, not appendix J


def _heading(line: str) -> tuple[str, list[str] | None] | None:
    """``(text, number parts)`` of a heading-shaped line (parts None: a named heading)."""
    s = line.strip()
    if not s or len(s) > 90:
        return None
    if s.lower().rstrip(":").strip() in _NAMED:
        return s, None
    m = _APPENDIX.match(s)
    if m:  # "Appendix C: Proofs", never "... see\nAppendix C."
        rest = s[m.end() :].lstrip(" :.—–-")
        return (s, None) if not s.endswith(".") and (not rest or _title_ok(rest)) else None
    m = _NUMBERED.match(s)
    if m is None:
        return None
    parts = m.group("num").split(".")
    letter = parts[0].isalpha() and len(parts) == 1
    if not _title_ok(m.group("title"), letter=letter, dotted=len(parts) > 1):
        return None
    return s, parts


def _width(rows: list[str]) -> int | None:
    """A page's full line length (its column width): the 80th percentile of its lines of 20+
    characters; None without such lines."""
    lens = sorted(n for n in (len(r.strip()) for r in rows) if n >= 20)
    return lens[len(lens) * 4 // 5] if lens else None


def _caption(lines: list[str], i: int, width: int | None = None) -> dict[str, Any] | None:
    """The caption starting on line ``i``. It runs on while its last line is about full width (a
    wrapped paragraph) and the next line is neither a caption nor a heading; ``width`` None (a
    text snapshot, one paragraph per line) keeps it to its own line."""
    line = lines[i].strip()
    m = _CAPTION.match(line)
    if m is None:
        return None
    kind = _KIND[m.group("kind").lower()]
    sep = m.group("sep").strip() or ("eol" if m.end() == len(line) else "name")
    pieces = [line]
    for nxt in lines[i + 1 : i + 4] if width else ():
        nxt = nxt.strip()
        if (
            len(pieces[-1]) < 0.8 * width
            or not nxt
            or _CAPTION.match(nxt)
            or _heading(nxt)
            or sum(map(len, pieces)) > CAPTION_CHARS
        ):
            break
        pieces.append(nxt)
    text = pieces[0]
    for p in pieces[1:]:
        text += p if text.endswith("-") else " " + p
    if len(text) > CAPTION_CHARS:
        cut = text[:CAPTION_CHARS]
        space = cut.rfind(" ")
        text = (cut[:space] if space > CAPTION_CHARS // 2 else cut).rstrip() + " …"
    return {
        "kind": kind,
        "label": f"{kind.capitalize()} {m.group('num')}",
        "sep": sep,
        "text": text,
    }


def _chain(cands: list[tuple[int, int, int]]) -> set[int]:
    """The members of the best numbering chain among ``(position, number, depth)`` candidates in
    document order (depth 1: ``3``; depth 2+: ``3.1``). A section advances by one (a gain of 1,
    or 1/2 when it skips a missed heading), repeats its number (1/4) or holds a subsection of the
    current section (1) or of the next one (1/2: that heading was missed)."""
    best: dict[int, float] = {0: 0.0}  # the best score of a chain whose current section is n
    end: dict[int, int] = {0: -1}  # ... and its last member
    parent: dict[int, int] = {}
    score: dict[int, float] = {}
    for pos, n, depth in cands:
        steps = ((n - 1, 1.0), (n - 2, 0.5), (n, 0.25)) if depth == 1 else ((n, 1.0), (n - 1, 0.5))
        prev = max(
            ((best[p] + gain, p) for p, gain in steps if p in best and p >= 0),
            default=None,
        )
        if prev is None:
            continue
        score[pos], parent[pos] = prev[0], end[prev[1]]
        if prev[0] >= best.get(n, float("-inf")):
            best[n], end[n] = prev[0], pos
    if not score:
        return set()
    last = max(score, key=lambda p: (score[p], p))
    chain: set[int] = set()
    while last != -1:
        chain.add(last)
        last = parent[last]
    return chain


def _numbering(heads: list[tuple[int, str, list[str] | None]]) -> set[int]:
    """Positions of the numbered headings kept (see the module docstring)."""
    back = next(
        (pos for pos, text, parts in heads if parts is None and text.lower() in _BACK_MATTER),
        None,
    )
    digits = [(pos, int(p[0]), len(p)) for pos, _, p in heads if p and p[0].isdigit()]
    letters = [
        (pos, ord(p[0]) - ord("A") + 1, len(p))
        for pos, _, p in heads
        if p and p[0].isalpha() and (back is None or pos > back)
    ]
    return _chain(digits) | _chain(letters)


def _keep_style(caps: list[tuple[int, dict[str, Any]]]) -> list[tuple[int, dict[str, Any]]]:
    """Per kind, the captions written with the document's most used separator (all on a tie)."""
    seps: dict[str, Counter[str]] = {}
    for _, c in caps:
        seps.setdefault(c["kind"], Counter())[c["sep"]] += 1
    keep: dict[str, set[str]] = {}
    for kind, counts in seps.items():
        top = max(counts.values())
        keep[kind] = {s for s, k in counts.items() if k == top}
    return [(pos, c) for pos, c in caps if c["sep"] in keep[c["kind"]]]


def _group(
    items: list[tuple[int, str, Any]], key: str, where: dict[int, int]
) -> list[dict[str, Any]]:
    """``{key: n, headings, captions}`` per page or line, in order, without repeats."""
    seen: set[tuple[str, str]] = set()
    rows: dict[int, dict[str, Any]] = {}
    for pos, kind, value in sorted(items, key=lambda x: x[0]):
        ident = (kind, value if kind == "heading" else value["label"] + "\0" + value["text"])
        if ident in seen:  # a running header, a repeated caption line
            continue
        seen.add(ident)
        row = rows.setdefault(where[pos], {key: where[pos], "headings": [], "captions": []})
        field = "headings" if kind == "heading" else "captions"
        if len(row[field]) < ITEM_CAP:
            row[field].append(
                value if kind == "heading" else {k: value[k] for k in ("label", "kind", "text")}
            )
        else:
            row.setdefault("more", 0)
            row["more"] += 1
    return [rows[n] for n in sorted(rows)]


def pages(texts: list[tuple[int, str | None]]) -> list[dict[str, Any]]:
    """The outline of a PDF from ``(physical page, native text or None)`` in page order."""
    heads: list[tuple[int, str, list[str] | None]] = []
    caps: list[tuple[int, dict[str, Any]]] = []
    where: dict[int, int] = {}  # position (a line of the whole document) -> page
    base = 0
    for page, text in texts:
        if not text:
            continue
        rows = text.split("\n")
        width = _width(rows)
        for i, row in enumerate(rows):
            c = _caption(rows, i, width)
            h = None if c is not None else _heading(row)
            if c is not None:
                caps.append((base + i, c))
            elif h is not None:
                heads.append((base + i, h[0], h[1]))
            else:
                continue
            where[base + i] = page
        base += len(rows)
    return _assemble(heads, caps, where, "page")


def lines(text: str, *, markdown: bool) -> list[dict[str, Any]]:
    """The outline of a text snapshot, per line (1-based). Markdown headings (ATX and setext,
    outside code fences) when the snapshot has any, else the numbered headings of plain text."""
    rows = text.split("\n")
    fenced: set[int] = set()
    inside = False
    for i, row in enumerate(rows):
        if _FENCE.match(row):
            fenced.add(i)
            inside = not inside
        elif inside:
            fenced.add(i)
    heads: list[tuple[int, str, list[str] | None]] = []
    caps: list[tuple[int, dict[str, Any]]] = []
    where: dict[int, int] = {}
    if markdown:
        for i, row in enumerate(rows):
            if i in fenced:
                continue
            m = _ATX.match(row)
            title = None
            if m and m.group(2).strip():
                title = m.group(1) + " " + _ANCHOR.sub("", m.group(2)).strip()
            elif (
                row.strip()
                and i + 1 < len(rows)
                and i + 1 not in fenced
                and _SETEXT.match(rows[i + 1])
                and not _SETEXT.match(row)
                and not row.lstrip().startswith(("-", "*", "+", ">", "|"))
            ):
                title = _ANCHOR.sub("", row).strip()
            if title:
                heads.append((i, title, None))
                where[i] = i + 1
    marked = {pos for pos, _, _ in heads}
    plain = not marked  # no Markdown heading: look for the numbered headings of plain text
    for i, row in enumerate(rows):
        if i in fenced or i in marked:
            continue
        c = _caption(rows, i)
        h = None if c is not None or not plain else _heading(row)
        if c is not None:
            caps.append((i, c))
        elif h is not None:
            heads.append((i, h[0], h[1]))
        else:
            continue
        where[i] = i + 1
    return _assemble(heads, caps, where, "line")


def _assemble(
    heads: list[tuple[int, str, list[str] | None]],
    caps: list[tuple[int, dict[str, Any]]],
    where: dict[int, int],
    key: str,
) -> list[dict[str, Any]]:
    kept = _numbering(heads)
    items: list[tuple[int, str, Any]] = [
        (pos, "heading", text) for pos, text, parts in heads if parts is None or pos in kept
    ]
    items += [(pos, "caption", c) for pos, c in _keep_style(caps)]
    return _group(items, key, where)


def window(
    entries: list[dict[str, Any]], key: str, start: int, max_chars: int
) -> tuple[list[dict[str, Any]], int | None]:
    """The entries from ``start`` on that fit ``max_chars`` (as JSON; at least one), and where
    the next call should start (None: the outline is complete)."""
    out: list[dict[str, Any]] = []
    used = 0
    for e in entries:
        if e[key] < start:
            continue
        size = len(json.dumps(e, ensure_ascii=False))
        if out and used + size > max_chars:
            return out, e[key]
        out.append(e)
        used += size
    return out, None
