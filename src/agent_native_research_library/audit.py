"""``research-library audit FILE…``: deterministic facts about the citations and quotes of an
agent-written document (ADR 0011 D3). It assigns no grades.

- **Identifiers** anywhere in the text (arXiv, DOI and OpenReview URLs, ``arXiv:`` and
  ``openreview:`` ids, bare DOIs) are resolved from the registry.
- **Reference lines** (``[n] …`` lines, or list items under a References / Bibliography / 参考文献
  heading) are compared with the resolved record: the first quoted title (``exact | close |
  different``), the first author's surname, the year. A reference line with no paper identifier is
  reported, unless it carries a web link, which is listed as not verifiable.
- **Quotes** written as ``"…" [arxiv:2509.02046, p. 7]`` (or ``“…”``) are checked with the novelty
  matcher against the parsed full text, else the stored abstract; a quote absent from the abstract
  of a paper without full text is ``not_in_abstract`` ("submit its source", not "wrong"). A
  quotation beside an identifier in any other form is reported as ``quote_not_checked``.

With ``project`` the widest read scope recorded through ``read_paper`` for that project is
reported per paper. The audit is read-only.
"""

from __future__ import annotations

import difflib
import hashlib
import re
import time
import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from pathlib import Path
from typing import Any

from . import retrieval
from .identifiers import TEXT_ID_RE, edition_order, paper_identifier
from .library import Library, LibraryError
from .quotes import (
    CHECKPOINT_DEADLINE_S,
    IndexCache,
    check_in_version,
    check_mode,
    checkable,
    find_in_text,
)
from .schemas import Namespace, PaperIdentifier

CLOSE_TITLE = 0.85  # similarity ratio of normalised titles from which a title counts as close
MAX_BYTES = 4_000_000
SCOPES = ("unknown", "abstract_only", "sections", "full_text")  # narrowest to widest

_REF_NUM = re.compile(r"^\s*\[(\d{1,4})\]\s+(.+)$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,4}[.)])\s+(.+)$")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*)$")
_REF_HEADING = re.compile(  # the whole heading text, optionally numbered ("11. References")
    r"^(?:\d+(?:\.\d+)*\.?\s+)?(references|bibliography|works cited|sources|参考文献|参考资料|文献)"
    r"\s*[:：]?$",
    re.IGNORECASE,
)
_SETEXT = re.compile(r"^\s{0,3}(?:=+|-+)\s*$")
_BOLD_LINE = re.compile(r"^\s{0,3}(?:\*\*|__)[^*_]+(?:\*\*|__)\s*+:?+\s*+$")
_TITLE = re.compile(r"\"([^\"\n]{3,400})\"|“([^”\n]{3,400})”")
_YEAR = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
_URL = re.compile(r"https?://[^\s)\]>\"'<]+")
# A citation bracket may wrap over soft line breaks (never a blank line): a reflowed paragraph
# keeps its citations and their pins.
_SOFT = r"(?:[^\[\]\n]|\n(?![ \t]*\n))"
_SPAN = r"(?:\"((?:[^\"\n]|\n(?![ \t]*\n)){1,3000}?)\"|“((?:[^”\n]|\n(?![ \t]*\n)){1,3000}?)”)"
_MARK = r"[.,;:，。；：、]?"  # what may stand between a quotation and its citation
_QUOTE = re.compile(  # the citation may wrap to the next line
    _SPAN + rf"(?P<mark>{_MARK})[ \t]*(?:\n[ \t]*)?\[(?P<cite>" + _SOFT + r"{3,400})\]"
)
_QUOTED = re.compile(_SPAN)
_NUMBERED = re.compile(_MARK + r"[ \t]*\[\d{1,4}\b(?!\.)")  # "…" [3] cites a numbered reference
_WRAP = re.compile(_MARK + r"[ \t]*\n?")
_BLOCK = re.compile(r"(?:^[ \t]{0,3}>.*(?:\n|\Z))+", re.MULTILINE)
_PAGE = re.compile(r"\bpp?\.\s*(\d{1,5})", re.IGNORECASE)

STRICT_KINDS = frozenset(
    {
        "unresolved_identifier",
        "reference_without_identifier",
        "title_different",
        "quote_not_found",
        "citation_pin_invalid",
        "checkpoint_incomplete",
        "quote_source_ambiguous",
    }
)
# A pin that names no single archived version of the paper: the citation must be fixed (an
# explicit version_id token, or the right label). A label of a version the library does not hold
# is not invalid, only unresolved (``version_not_archived``: its quotes stay pending).
PIN_INVALID = frozenset(
    {
        "unknown_version",
        "foreign_version",
        "pinned_version_not_archived",
        "contradictory_pin",
        "ambiguous_pin",
        "malformed_pin",
        "conflicting_pins",
    }
)
# An explicit version pin as written after an identifier: ``version_id=<32 hex>`` or
# ``version:<32 hex>``. Anything else written in that form is a malformed pin, never no pin.
_PIN = re.compile(r"\bversion(_id)?[ \t]*([:=])[ \t]*([^\s,;\[\]()]*)", re.IGNORECASE)
# What "version:" may introduce outside a citation bracket: nothing (a link follows), a year or a
# word ("published version: NeurIPS 2024"), but no word of hex letters and no edition ("v3").
_VENUE = re.compile(r"|(?:19|20)\d\d|(?!v\d)[a-f]*[^\W\d_a-f].*")
# The pins written right after an identifier in prose: one or more, over soft line breaks.
_ADJACENT_PIN = re.compile(
    r"(?:[ \t]*+\n?+[ \t]*+[,;]?+[ \t]*+\n?+[ \t]*+version(?:_id)?[ \t]*[:=][ \t]*[^\s,;\[\]()]*)+",
    re.IGNORECASE,
)
_HEX32 = re.compile(r"[0-9a-f]{32}")
_BRACKET = re.compile(r"\[(" + _SOFT + r"{1,400})\]")


# -- parsing ------------------------------------------------------------------------------------
def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^\w]+", " ", s.casefold()).strip()


def _lines(text: str) -> Callable[[int], int]:
    """The line number (from 1) of a position in this text."""
    ends = [m.start() for m in re.finditer("\n", text)]
    return lambda pos: bisect_left(ends, pos) + 1


def _ids_in(text: str, offset: int = 0) -> list[tuple[PaperIdentifier, int, int]]:
    out = []
    for m in TEXT_ID_RE.finditer(text):
        ident = paper_identifier(m.group(0))
        if ident is not None:
            out.append((ident, offset + m.start(), offset + m.end()))
    return out


def _key(ident: PaperIdentifier) -> str:
    return f"{ident.namespace.value}:{ident.value}"


def _looks_like_reference(text: str) -> bool:
    return bool(_TITLE.search(text) or TEXT_ID_RE.search(text) or _URL.search(text))


def reference_lines(text: str) -> list[dict[str, Any]]:
    """The entries of a references section (a heading whose whole text is "References",
    "参考文献", ...): ``[n]`` lines and list items, each joined with the lines that continue it
    and the notes listed under it.
    Outside such a section a ``[n]`` line counts only when it carries a quoted title, a paper
    identifier or a link (so wrapped prose that starts with ``[4]`` is not a reference)."""
    out: list[dict[str, Any]] = []
    in_refs: int | None = None  # heading level of the open references section
    pos = 0
    current: dict[str, Any] | None = None  # the entry the next lines may continue
    lines = text.split("\n")
    for n, line in enumerate(lines, start=1):
        start = pos
        pos += len(line) + 1
        h = _HEADING.match(line)
        nxt = lines[n] if n < len(lines) else ""
        if h:
            level, title = len(h.group(1)), h.group(2).strip().rstrip("#").rstrip()
        elif (
            line.strip()
            and _SETEXT.match(nxt)
            and current is None  # not the last line of a wrapped entry
            and not _REF_NUM.match(line)
            and not _LIST_ITEM.match(line)
        ):  # "References" underlined with === or ---
            level, title = (1 if nxt.strip()[0] == "=" else 2), line
        elif _BOLD_LINE.match(line):  # **References** on a line of its own
            level, title = 7, line  # ends at the next heading of any level
        else:
            level = 0
        if level:
            if in_refs is not None and level <= in_refs:
                in_refs = None
            if _REF_HEADING.match(title.strip().strip("*_ ")):
                in_refs = level
            current = None
            continue
        if _SETEXT.match(line):  # an underline or a rule: never content, ends an entry
            current = None
            continue
        if not line.strip():
            current = None
            continue
        indent = len(line) - len(line.lstrip())
        m = _REF_NUM.match(line)
        if m and (in_refs is not None or _looks_like_reference(m.group(2))):
            current = {
                "line": n,
                "end_line": n,
                "marker": f"[{m.group(1)}]",
                "text": m.group(2),
                "pos": start,
                "indent": indent,
            }
            out.append(current)
            continue
        m = _LIST_ITEM.match(line)
        note = (  # an item under an entry that is no reference of its own
            m
            and current is not None
            and indent > current["indent"]
            and not _looks_like_reference(m.group(1))
        )
        if in_refs is not None and m and not note:
            current = {
                "line": n,
                "end_line": n,
                "marker": None,
                "text": m.group(1),
                "pos": start,
                "indent": indent,
            }
            out.append(current)
            continue
        if in_refs is not None and current is not None:  # a wrapped entry
            current["text"] = f"{current['text']} {line.strip()}"
            current["end_line"] = n
        else:
            current = None
    return out


def parse_reference(text: str) -> dict[str, Any]:
    """Title (first quoted segment), first author (before the first comma or the title), year (the
    last 19xx/20xx outside identifiers, URLs and the title). ``titles`` also holds what that quote
    mark opens up to each later closing one, for a title with quoted words in it."""
    ids = _ids_in(text)
    tm = _TITLE.search(text)
    titles = []
    if tm:
        close = '"' if tm.group(1) else "”"
        ends = [i for i in range(tm.end() - 1, len(text)) if text[i] == close]
        titles = [text[tm.start() + 1 : i].strip().rstrip(",.;:") for i in ends[:5]]
    title = titles[0] if titles else None
    head = text[: tm.start()] if tm else text
    first = head.split(",")[0] if "," in head else (head if tm else "")
    skip = [(a, b) for _, a, b in ids]
    skip += [(m.start(), m.end()) for m in _URL.finditer(text)]
    if tm:
        skip.append((tm.start(), tm.end()))
    years = [
        int(m.group(1))
        for m in _YEAR.finditer(text)
        if not any(a <= m.start() < b for a, b in skip)
    ]
    return {
        "identifiers": [_key(i) for i, _, _ in ids],
        "title": title,
        "titles": titles,
        "author_tokens": [t for t in _fold(first).split() if len(t) >= 2 and not t.isdigit()],
        "year": years[-1] if years else None,
        "web_links": [m.group(0) for m in _URL.finditer(text) if not paper_identifier(m.group(0))],
    }


def title_match(cited: str | None, recorded: str | None) -> str | None:
    if not cited or not recorded:
        return None
    a, b = _fold(cited), _fold(recorded)
    if a == b:
        return "exact"
    return "close" if difflib.SequenceMatcher(None, a, b).ratio() >= CLOSE_TITLE else "different"


def _surname(author: str) -> str | None:
    toks = _fold(author).split()
    return toks[-1] if toks else None


# -- resolution ---------------------------------------------------------------------------------
class _Resolver:
    """The canonical paper of an identifier (``namespace:value``), separately from any version
    the citation pins."""

    def __init__(self, lib: Library) -> None:
        self.lib = lib
        self.memo: dict[str, dict[str, Any]] = {}

    def __call__(self, ident: PaperIdentifier) -> dict[str, Any]:
        key = _key(ident)
        if key in self.memo:
            return self.memo[key]
        reg = self.lib.registry
        pid = reg.resolve_paper(ident.namespace.value, ident.value)
        out: dict[str, Any] = {
            "ref": key,
            "paper_id": pid,
            "resolved_by": "registry" if pid else None,
        }
        self.memo[key] = out
        return out


def _pins(segment: str, prose: bool = False) -> list[str]:
    """The explicit version pins written in one segment, as written (lower case, in order; a
    sentence's closing punctuation is not part of a pin). ``prose``: not in a citation bracket."""
    pins = []
    for m in _PIN.finditer(segment):
        pin = m[3].lower().rstrip(".:!?\"'`")
        if m[1] or m[2] == "=" or not (prose and _VENUE.fullmatch(pin)):
            pins.append(pin)
    return list(dict.fromkeys(pins))


def _tail_pins(
    text: str, ids: list[tuple[PaperIdentifier, int, int]], k: int, end: int, prose: bool = False
) -> list[str]:
    """Pins written after identifier ``k`` and before the next identifier (or ``end``)."""
    stop = ids[k + 1][1] if k + 1 < len(ids) and ids[k + 1][1] < end else end
    return _pins(text[ids[k][2] : stop], prose)


def _pins_by_position(
    text: str, ids: list[tuple[PaperIdentifier, int, int]], reference: bool = False
) -> list[list[str]]:
    """For each identifier, the pins that belong to it: inside a bracket, what is written after
    it up to the next identifier or the bracket's end; in prose, a pin written right after it.
    Any after it, up to the next identifier, in the text of a ``reference``."""
    brackets = [(m.start(1), m.end(1)) for m in _BRACKET.finditer(text)]
    out = []
    for k, (_, a, b) in enumerate(ids):
        end = next((hi for lo, hi in brackets if lo <= a and b <= hi), b)
        pins = _tail_pins(text, ids, k, end)
        if reference:
            pins += _tail_pins(text, ids, k, len(text), prose=True)
        elif m := _ADJACENT_PIN.match(text, b):
            pins += _pins(m.group(0), prose=True)
        out.append(list(dict.fromkeys(pins)))
    return out


def _selector_key(ident: PaperIdentifier, pins: list[str]) -> str:
    """One citation selector: the paper key, an arXiv version label (``v3``) and the explicit
    pins, as written."""
    key = _key(ident)
    if ident.namespace is Namespace.ARXIV and ident.version:
        key += ident.version
    if pins:
        key += "@" + "|".join(pins)
    return key


def _pin(lib: Library, pid: str, ident: PaperIdentifier, pins: list[str]) -> dict[str, Any]:
    """The version a selector names (never a substitute): an explicit ``version_id`` pin, else
    an arXiv ``vN`` label among the archived **arXiv** versions (a DOI edition labelled ``v1``
    is not arXiv v1), else (no pin written) the newest archived edition. A malformed pin or two
    different pins are errors, never "no pin"."""
    reg = lib.registry
    label = ident.version if ident.namespace is Namespace.ARXIV else None
    paper = reg.get_paper(pid) or {}
    archived = [v for v in paper.get("versions", []) if v.get("digest")]
    token = pins[0] if pins else None
    out: dict[str, Any] = {
        "pin": {"label": label, "version_id": token, "written": pins} if (label or pins) else None,
    }
    if any(not _HEX32.fullmatch(x) for x in pins):
        return {**out, "error": "malformed_pin"}
    if len(pins) > 1:
        return {**out, "error": "conflicting_pins"}
    if token:
        v = reg.get_version(token)
        if v is None:
            return {**out, "error": "unknown_version"}
        if v["paper_id"] != pid:
            return {**out, "error": "foreign_version"}
        if not v.get("digest"):
            return {**out, "error": "pinned_version_not_archived"}
        if label and (v["version_label"], v.get("source")) != (label, "arxiv"):
            return {
                **out,
                "error": "contradictory_pin",
                "version_label": v["version_label"],
                "version_source": v.get("source"),
            }
        return {**out, "version": v, "selection_reason": "pinned_version_id"}
    if label:
        hits = [v for v in archived if v["version_label"] == label and v.get("source") == "arxiv"]
        if not hits:
            return {**out, "error": "version_not_archived"}
        if len(hits) > 1:  # e.g. a byte conflict: two archives under one label
            return {**out, "error": "ambiguous_pin", "candidates": [v["version_id"] for v in hits]}
        return {**out, "version": hits[0], "selection_reason": "pinned_label"}
    if not archived:
        return {**out, "selection_reason": "no_archived_version"}
    newest = edition_order(archived)[-1]
    return {**out, "version": newest, "selection_reason": "latest_archived", "unpinned": True}


# -- per-paper facts ----------------------------------------------------------------------------
def _paper_facts(lib: Library, pid: str) -> dict[str, Any]:
    reg = lib.registry
    p = reg.get_paper(pid) or {}
    archived = [v for v in p.get("versions", []) if v.get("digest")]
    newest = edition_order(archived)[-1] if archived else None
    return {
        "paper_id": pid,
        "title": p.get("title"),
        "first_author": (p.get("authors") or [None])[0],
        "year": p.get("year"),
        "first_public_date": p.get("first_public_date"),
        "archived_versions": len(archived),
        "indexed": newest is not None
        and (
            newest["state"] == "indexed"
            or retrieval.indexed_document(lib, newest["version_id"]) is not None
        ),
        "latest_version_id": newest and newest["version_id"],
        "has_abstract": bool(p.get("abstract")),
        "withdrawn": reg.withdrawn(pid),
    }


def _version_scope(lib: Library, pid: str, vid: str, project: str) -> str | None:
    """The widest read scope ``read_paper`` recorded for this project and this version (a read of
    another revision is not a read of this one)."""
    with lib.registry.read() as c:
        scopes = {
            r[0]
            for r in c.execute(
                "SELECT DISTINCT read_scope FROM observations WHERE paper_id=? AND version_id=? "
                "AND project=? AND action='read' AND event_id LIKE 'read:%'",
                (pid, vid, project),
            )
        }
    return max(scopes, key=SCOPES.index) if scopes else None


def _check_quote(
    excerpt: str,
    page: int | None,
    sel: dict[str, Any],
    abstract: str | None,
    cache: IndexCache,
) -> tuple[str, dict[str, Any]]:
    """verified | not_found | not_in_abstract | pending | unverifiable, for the version the
    selector names (an abstract match is paper-level, never a check of a version's text)."""
    if sel.get("error") in PIN_INVALID:
        return "unverifiable", {"reason": sel["error"], "selector": sel["selector"]}
    vid = sel.get("version_id")
    if sel.get("error") == "version_not_archived":
        state, detail = (
            "pending",
            {
                "reason": "pin_not_archived",
                "pin": sel["pin"],
                "next_action": "submit the pinned version, or cite a version the library holds",
            },
        )
    elif vid is None:  # nothing archived for this paper
        if not abstract:
            return "pending", {"reason": "no_text_or_abstract"}
        state, detail = find_in_text(excerpt, abstract)
        if state == "not_found":
            return "not_in_abstract", {
                "against": "stored abstract",
                "hint": "submit the source file",
            }
        return state, {**detail, "source": "abstract", "version_specific": False}
    else:
        state, detail = check_in_version(cache, vid, excerpt, page)
        if sel.get("unpinned"):
            detail = {
                **detail,
                "version_unpinned": True,
                "selection_reason": sel["selection_reason"],
            }
    if state == "verified" or not abstract:
        return state, detail
    a_state, a_detail = find_in_text(excerpt, abstract)
    if a_state != "verified":
        return state, detail
    if sel.get("pinned") or state == "not_found":
        # the paper-level abstract never discharges a pinned full-text check, and never a
        # conclusive miss in the version's text: it is context, not a check of that version
        return state, {**detail, "abstract_match": {"state": "verified", "version_specific": False}}
    return "verified", {
        **a_detail,
        "source": "abstract",
        "version_specific": False,
        "full_text": {"state": state, "reason": detail.get("reason"), "version_id": vid},
    }


def resolution_facts(c: Any, keys: list[list[str]]) -> dict[str, Any]:
    """What the resolution of these identifiers depends on, read on connection ``c``: the paper
    each identifier names and, per paper, its versions (label, digest, integrity), its index rows
    and its abstract. A save compares them again inside its write transaction."""
    ids: dict[str, str | None] = {}
    for ns, value in keys:
        r = c.execute(
            "SELECT paper_id FROM identifiers WHERE namespace=? AND value=?", (ns, value)
        ).fetchone()
        ids[f"{ns}:{value}"] = r[0] if r else None
    papers: dict[str, Any] = {}
    for pid in sorted({p for p in ids.values() if p}):
        abstract = c.execute("SELECT abstract FROM papers WHERE paper_id=?", (pid,)).fetchone()
        papers[pid] = {
            "versions": [
                list(r)
                for r in c.execute(
                    "SELECT version_id, source, version_label, digest, integrity, media_type "
                    "FROM versions "
                    "WHERE paper_id=? ORDER BY created_at, rowid",
                    (pid,),
                )
            ],
            "index": [
                list(r)
                for r in c.execute(
                    "SELECT d.version_id, d.dataset_name, d.ragflow_doc_id, d.state, d.chunk_count "
                    "FROM index_documents d JOIN versions v ON v.version_id=d.version_id "
                    "WHERE v.paper_id=? ORDER BY d.rowid",
                    (pid,),
                )
            ],
            "abstract": hashlib.blake2b(
                ((abstract[0] if abstract else None) or "").encode(), digest_size=8
            ).hexdigest(),
        }
    return {"ids": ids, "papers": papers}


# -- the audit ----------------------------------------------------------------------------------
def _unchecked_quotes(
    text: str, checked: list[tuple[int, int]], mentions: list[tuple[PaperIdentifier, int, int]]
) -> list[tuple[int, str, list[str]]]:
    """The quotations that are not in the audited form although an identifier stands on their
    lines (a block quote may name it on the line below, or behind a blank one): line, text and
    those identifiers. ``checked`` are the audited ones, in text order. A block quote is one
    quotation, unless marked ones make up at least half of it."""
    line_of = _lines(text)
    named: dict[int, list[str]] = {}
    for ident, _, line in mentions:
        named.setdefault(line, []).append(_key(ident))
    starts, ends = [a for a, _ in checked], [b for _, b in checked]

    def words(quoted: str) -> str:
        quoted = re.sub(r"(?m)^[ \t]*>", "", quoted)
        return " ".join(TEXT_ID_RE.sub("", _BRACKET.sub("", quoted)).split())

    # Its start and end, and the end of the lines that may name its source.
    spans = [
        (m.start(), m.end(), m.end())
        for m in _QUOTED.finditer(text)
        if not _NUMBERED.match(text, m.end())
    ]
    marked = [a for a, _, _ in spans]
    blocks: set[tuple[int, int, int]] = set()
    for m in reversed(list(_BLOCK.finditer(text))):
        first, last = bisect_left(marked, m.start()), bisect_left(marked, m.end())
        pieces = [m.start(), *(x for a, b, _ in spans[first:last] for x in (a, b)), m.end()]
        rest = " ".join(text[a:b] for a, b in zip(pieces[::2], pieces[1::2], strict=True))
        if 2 * len(words(rest)) > len(words(m.group(0))):
            spans[first:last] = [(m.start(), m.end(), m.end())]
            blocks.add(spans[first])
        else:
            spans[first:last] = [(a, b, max(b, m.end())) for a, b, _ in spans[first:last]]
    out = []
    for span in spans:
        a, b, reach = span
        first, last = line_of(a), line_of(_WRAP.match(text, reach).end())  # type: ignore[union-attr]
        refs = [key for line in range(first, last + 1) for key in named.get(line, [])]
        audited = span not in blocks and bisect_right(ends, a) < bisect_left(starts, b)
        excerpt = words(text[a:b] if span in blocks else text[a + 1 : b - 1])
        if refs and not audited and checkable(excerpt):
            out.append((first, excerpt, refs))
    return out


def audit_text(
    lib: Library,
    text: str,
    *,
    name: str = "<text>",
    project: str | None = None,
    resolver: _Resolver | None = None,
    cache: IndexCache | None = None,
    evidence_mode: str = "available_index",
    checkpoint: bool = False,
) -> dict[str, Any]:
    """Facts about one document: identifiers, citation selectors (the version each one names and
    the version checked), reference lines, quotes, web links, problems.

    ``evidence_mode`` = ``local_only`` never contacts RAGFlow; its result is ``draft_only``: it
    can leave an indexed misquote pending, never certify it. A ``checkpoint`` (with
    ``available_index``) reads the complete same-version index of every quoted indexed version
    within one shared deadline; an index it could not read makes the checkpoint incomplete (a
    strict problem), and a version not indexed yet stays pending."""
    check_mode(evidence_mode)
    if checkpoint and evidence_mode != "available_index":
        raise LibraryError(
            "invalid_argument", "a checkpoint audit needs evidence_mode=available_index"
        )
    resolve = resolver or _Resolver(lib)
    cache = cache or IndexCache(
        lib,
        mode=evidence_mode,
        deadline_s=CHECKPOINT_DEADLINE_S if checkpoint else None,
        checkpoint=checkpoint,
    )
    problems: list[dict[str, Any]] = []

    def problem(kind: str, line: int, **detail: Any) -> None:
        problems.append({"kind": kind, "line": line, "strict": kind in STRICT_KINDS, **detail})

    # identifiers anywhere, and in reference entries once their wrapped lines are joined; each
    # occurrence carries the pins written with it (absent, valid, malformed or conflicting)
    items = reference_lines(text)
    all_ids = _ids_in(text)
    quote_matches = []
    for m in _QUOTE.finditer(text):
        bracket = m["cite"].replace("\n", " ")  # same offsets, soft wraps read as spaces
        found = _ids_in(bracket)
        # "…" [3] is not a quote citation in the audited form, nor is a short term: "gate", […]
        if found and (not m["mark"] or checkable(m.group(1) or m.group(2))):
            sources = [
                (ident, _tail_pins(bracket, found, k, len(bracket)))
                for k, (ident, _, _) in enumerate(found)
            ]
            quote_matches.append((m, sources))
    spans = [m.span("cite") for m, _ in quote_matches]
    ref_lines = {n for it in items for n in range(it["line"], it["end_line"] + 1)}
    line_of = _lines(text)
    mentions = [(ident, a, line_of(a)) for ident, a, _ in all_ids]
    ref_ids: list[list[tuple[PaperIdentifier, list[str]]]] = []  # of each item, with their pins
    for it in items:
        ids = _ids_in(it["text"])
        pins_of = _pins_by_position(it["text"], ids, reference=True)
        ref_ids.append([(ident, pins) for (ident, _, _), pins in zip(ids, pins_of, strict=True)])
    references = [
        (ident, it["line"], pins, "reference")
        for it, cited in zip(items, ref_ids, strict=True)
        for ident, pins in cited
    ]
    seen = [(ident, line) for ident, _, line in mentions] + [(i, n) for i, n, _, _ in references]
    keys = sorted({(i.namespace.value, i.value) for i, _ in seen})
    with lib.registry.read() as c:  # before anything is resolved: a later change is detectable
        resolution = {
            "keys": [list(k) for k in keys],
            **resolution_facts(c, [list(k) for k in keys]),
        }
    # selector occurrences: an identifier inside a quote's bracket or a reference entry belongs
    # to that citation (with its version token), not to a separate prose mention
    occurrences = [
        (ident, line, pins, "mention")
        for (ident, a, line), pins in zip(mentions, _pins_by_position(text, all_ids), strict=True)
        if line not in ref_lines and not any(lo <= a < hi for lo, hi in spans)
    ] + references
    idents: dict[str, dict[str, Any]] = {}
    for ident, line in sorted(seen, key=lambda f: f[1]):
        key = _key(ident)
        if key not in idents:
            r = resolve(ident)
            idents[key] = {**r, "first_line": line}
            if r["paper_id"] is None:
                problem("unresolved_identifier", line, ref=key)
    papers = {
        r["paper_id"]: _paper_facts(lib, r["paper_id"]) for r in idents.values() if r["paper_id"]
    }
    for key, r in idents.items():
        if r["paper_id"] and (reason := papers[r["paper_id"]]["withdrawn"]):
            problem("cited_paper_withdrawn", r["first_line"], ref=key, reason=reason)
    selectors: dict[str, dict[str, Any]] = {}

    def selector(ident: PaperIdentifier, pins: list[str], line: int, kind: str) -> dict[str, Any]:
        key = _selector_key(ident, pins)
        sel = selectors.get(key)
        if sel is None:
            pid = (idents.get(_key(ident)) or resolve(ident))["paper_id"]
            sel = {"selector": key, "ref": _key(ident), "paper_id": pid, "occurrences": []}
            if pid is not None:
                pin = _pin(lib, pid, ident, pins)
                v = pin.pop("version", None)
                sel.update(pin)
                sel.update(
                    pinned=pin["pin"] is not None,
                    error=pin.get("error"),
                    version_id=v["version_id"] if v else None,
                    version_label=v["version_label"] if v else None,
                    digest=v["digest"] if v else None,
                    integrity=v["integrity"] if v else None,
                )
                if project is not None and v is not None:
                    sel["read_scope"] = _version_scope(lib, pid, v["version_id"], project)
                if sel["error"] in PIN_INVALID:
                    problem("citation_pin_invalid", line, selector=key, reason=sel["error"])
                elif sel["error"]:
                    problem("citation_pin_unresolved", line, selector=key, reason=sel["error"])
            selectors[key] = sel
        if kind != "quote":
            sel["occurrences"].append({"line": line, "kind": kind})
        return sel

    for ident, line, pins, kind in sorted(occurrences, key=lambda f: f[1]):
        selector(ident, pins, line, kind)

    def record_of(ref: str) -> dict[str, Any] | None:
        r = idents.get(ref) or {}
        if r.get("paper_id"):
            return papers[r["paper_id"]]
        return None

    # reference lines
    refs: list[dict[str, Any]] = []
    for item, cited in zip(items, ref_ids, strict=True):
        parsed = parse_reference(item["text"])
        entry: dict[str, Any] = {
            "line": item["line"],
            "marker": item["marker"],
            "identifier": parsed["identifiers"][0] if parsed["identifiers"] else None,
            "cited_title": parsed["title"],
            "cited_year": parsed["year"],
        }
        if entry["identifier"] is None:
            if parsed["web_links"]:
                entry["kind"] = "web"
                entry["web_link"] = parsed["web_links"][0]
            else:
                entry["kind"] = "no_identifier"
                problem("reference_without_identifier", item["line"], text=item["text"][:160])
            refs.append(entry)
            continue
        entry["kind"] = "paper"
        entry["selector"] = _selector_key(*cited[0])
        rec = record_of(entry["identifier"])
        if rec is not None:
            entry["paper_id"] = idents[entry["identifier"]].get("paper_id")
            entry["recorded_title"] = rec["title"]
            matches = {title_match(t, rec["title"]): t for t in reversed(parsed["titles"])}
            entry["title"] = next(
                (m for m in ("exact", "close", "different") if m in matches), None
            )
            entry["cited_title"] = matches.get(entry["title"])
            sur = _surname(rec["first_author"] or "")
            entry["first_author"] = (
                None
                if not sur or not parsed["author_tokens"]
                else "match"
                if sur in parsed["author_tokens"]
                else "mismatch"
            )
            ry = rec["year"] or (
                int(rec["first_public_date"][:4]) if rec.get("first_public_date") else None
            )
            entry["recorded_year"] = ry
            entry["year_diff"] = (parsed["year"] - ry) if (parsed["year"] and ry) else None
            if entry["title"] == "different":
                problem(
                    "title_different",
                    item["line"],
                    ref=entry["identifier"],
                    cited=entry["cited_title"],
                    recorded=rec["title"],
                )
            if entry["first_author"] == "mismatch":
                problem(
                    "author_mismatch",
                    item["line"],
                    ref=entry["identifier"],
                    recorded=rec["first_author"],
                )
            if entry["year_diff"]:
                problem(
                    "year_differs",
                    item["line"],
                    ref=entry["identifier"],
                    cited=parsed["year"],
                    recorded=ry,
                )
        refs.append(entry)

    # quotes
    quotes: list[dict[str, Any]] = []
    abstracts: dict[str, str | None] = {}
    for m, sources in quote_matches:
        excerpt = " ".join((m.group(1) or m.group(2)).split())
        bracket = m["cite"]
        ident, pins = sources[0]
        ref = _key(ident)
        pm = _PAGE.search(bracket)
        page = int(pm.group(1)) if pm else None
        line = line_of(m.start())
        title = (record_of(ref) or {}).get("title")
        if line in ref_lines and title_match(excerpt, title) == "exact":
            continue  # the title of a reference, compared above
        sel = selector(ident, pins, line, "quote")
        others = {_selector_key(i, p) for i, p in sources[1:]} - {sel["selector"]}
        for other, other_pins in sources[1:]:  # every identifier is resolved and its pins checked
            if _selector_key(other, other_pins) in others:
                selector(other, other_pins, line, "mention")
        if others:  # one quote, one source: a quote attributed to several cannot be audited
            problem(
                "quote_source_ambiguous",
                line,
                selectors=[sel["selector"], *sorted(others)],
                hint="cite one version per quotation; put other sources in their own brackets",
            )
        q: dict[str, Any] = {
            "line": line,
            "ref": ref,
            "selector": sel["selector"],
            "page": page,
            "excerpt": excerpt[:200],
        }
        if not sel.get("paper_id"):
            q["state"], q["detail"] = "unresolved", {}
        else:
            pid = sel["paper_id"]
            if pid not in abstracts:
                abstracts[pid] = (lib.registry.get_paper(pid) or {}).get("abstract")
            q["state"], q["detail"] = _check_quote(excerpt, page, sel, abstracts[pid], cache)
        d = q["detail"]
        examined = d.get("examined") or []
        # checked only when a source actually searched this version's text (not when it was
        # merely selected, e.g. while its native text is still being extracted)
        q["checked_version_id"] = (
            d.get("version_id") if examined and d.get("source") != "abstract" else None
        )
        sel["occurrences"].append(
            {
                "line": line,
                "kind": "quote",
                "page": page,
                "state": q["state"],
                "source": d.get("source"),
                "checked_version_id": q["checked_version_id"],
                "pages_found": d.get("pages_found"),
                "reason": d.get("reason"),
                "examined": examined,
                "sources": d.get("sources"),  # e.g. a native entry without usable text
            }
        )
        quotes.append(q)
        if q["state"] == "not_found":
            problem(
                "quote_not_found", line, ref=ref, selector=sel["selector"], excerpt=q["excerpt"]
            )
        elif q["state"] == "not_in_abstract":
            problem("quote_not_in_abstract", line, ref=ref, excerpt=q["excerpt"])
        elif q["state"] in ("pending", "unverifiable"):
            problem(f"quote_{q['state']}", line, ref=ref, reason=d.get("reason"))
        if d.get("version_unpinned"):
            problem("quote_version_unpinned", line, ref=ref, selection=d.get("selection_reason"))
        if q["state"] == "verified" and d.get("disagreement"):
            problem("quote_source_disagreement", line, ref=ref, detail=d["disagreement"])
        if q["state"] == "verified" and d.get("locator_page_matches") is False:
            problem(
                "quote_page_differs",
                line,
                ref=ref,
                cited_page=page,
                found_pages=d.get("pages_found"),
            )
    checked = [m.span() for m, _ in quote_matches]
    for line, excerpt, quoted_refs in _unchecked_quotes(text, checked, mentions):
        if line in ref_lines:
            continue
        known = [(record_of(ref) or {}).get("title") for ref in quoted_refs]
        if not any(title_match(excerpt, t) in ("exact", "close") for t in known):
            problem(
                "quote_not_checked",
                line,
                ref=quoted_refs[0],
                excerpt=excerpt[:200],
                hint='write "…" [arxiv:ID, version_id=…, p. N] to have the quotation checked',
            )
    for sel in selectors.values():
        sel["checked"] = any(o.get("checked_version_id") for o in sel["occurrences"])
    check_info: dict[str, Any] | None = None
    if checkpoint:
        incomplete: list[dict[str, Any]] = [
            {"version_id": v, "reason": r} for v, r in sorted(cache.incomplete.items())
        ]
        if not incomplete and cache.deadline is not None and time.monotonic() > cache.deadline:
            # the whole audit, local matching included, ran past the shared deadline: what it
            # established is not a clearance (the work is kept; retry the checkpoint)
            incomplete.append({"version_id": None, "reason": "deadline_exhausted"})
        check_info = {
            "complete": not incomplete,
            "deadline_s": cache.deadline_s,
            "index_reads": cache.remote_calls,
            "incomplete": incomplete,
        }
        if incomplete:
            problem(
                "checkpoint_incomplete",
                0,
                versions=check_info["incomplete"],
                next_action="retry the strict checkpoint later; the draft is kept",
            )

    web = sorted({u.rstrip(".,;") for u in _URL.findall(text) if not paper_identifier(u)})
    summary = _summary(idents, papers, refs, quotes, web, problems, project, selectors)
    summary["evidence_mode"] = evidence_mode
    summary["draft_only"] = evidence_mode == "local_only"
    if check_info is not None:
        summary["checkpoint"] = check_info
    return {
        "file": name,
        "summary": summary,
        "problems": problems,
        "identifiers": sorted(idents.values(), key=lambda r: r["first_line"]),
        "selectors": sorted(selectors.values(), key=lambda s: s["selector"]),
        "papers": papers,
        "references": refs,
        "quotes": quotes,
        "web_links": web,
        "index_observed": cache.observed,
        "native_observed": [dict(e) for e in cache.native_observed],  # a copy: the cache grows
        "resolution_observed": resolution,
    }


def _count(items: list[dict[str, Any]], field: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in items:
        v = i.get(field)
        if v is not None:
            out[str(v)] = out.get(str(v), 0) + 1
    return out


def _summary(
    idents: dict[str, dict[str, Any]],
    papers: dict[str, dict[str, Any]],
    refs: list[dict[str, Any]],
    quotes: list[dict[str, Any]],
    web: list[str],
    problems: list[dict[str, Any]],
    project: str | None,
    selectors: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    paper_refs = [r for r in refs if r["kind"] == "paper"]
    out: dict[str, Any] = {
        "identifiers": len(idents),
        "unresolved": sum(1 for r in idents.values() if not r["paper_id"]),
        "papers_archived": sum(1 for p in papers.values() if p["archived_versions"]),
        "papers_indexed": sum(1 for p in papers.values() if p["indexed"]),
        "reference_lines": len(refs),
        "references": _count(refs, "kind"),
        "titles": _count(paper_refs, "title"),
        "first_authors": _count(paper_refs, "first_author"),
        "year_differs": sum(1 for r in paper_refs if r.get("year_diff")),
        "quotes": _count(quotes, "state"),
        "quotes_not_checked": sum(1 for p in problems if p["kind"] == "quote_not_checked"),
        "web_links": len(web),
        "strict_problems": sum(1 for p in problems if p["strict"]),
    }
    out["selectors"] = len(selectors)
    out["pinned_selectors"] = sum(1 for s in selectors.values() if s.get("pinned"))
    if project is not None:
        # per cited (paper, version): the read scope of that version under the project
        cited = {
            (s["paper_id"], s["version_id"]): s.get("read_scope")
            for s in selectors.values()
            if s.get("version_id")
        }
        out["read_scopes"] = {
            s: sum(1 for scope in cited.values() if (scope or "none") == s)
            for s in ("none", *SCOPES)
        }
    return out


def text_digest(text: str) -> str:
    """The digest ``dossier save`` stores for this text (BLAKE2b-256 of its UTF-8 bytes)."""
    return hashlib.blake2b(text.encode("utf-8"), digest_size=32).hexdigest()


def audit_files(
    lib: Library,
    paths: list[Path],
    *,
    project: str | None = None,
    evidence_mode: str = "available_index",
    checkpoint: bool = False,
) -> dict[str, Any]:
    """Audit files; one cache (and, for a checkpoint, one deadline) for all of them. Each file
    reports the digest ``dossier save`` would store for its text, so a checkpoint is bound to
    the exact bytes."""
    resolver = _Resolver(lib)
    cache = IndexCache(
        lib,
        mode=check_mode(evidence_mode),
        deadline_s=CHECKPOINT_DEADLINE_S if checkpoint else None,
        checkpoint=checkpoint,
    )
    files = []
    for path in paths:
        raw = path.read_bytes()
        if len(raw) > MAX_BYTES:
            raise LibraryError("too_large", f"{path} is larger than {MAX_BYTES} bytes")
        # as Path.read_text decodes it for `dossier save` (universal newlines)
        text = raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
        out = audit_text(
            lib,
            text,
            name=str(path),
            project=project,
            resolver=resolver,
            cache=cache,
            evidence_mode=evidence_mode,
            checkpoint=checkpoint,
        )
        out["digest"] = text_digest(text)
        files.append(out)
    strict = sum(f["summary"]["strict_problems"] for f in files)
    return {
        "files": files,
        "strict_problems": strict,
        "project": project,
        "evidence_mode": evidence_mode,
        "draft_only": evidence_mode == "local_only",
        "checkpoint": checkpoint,
    }


__all__ = ["audit_files", "audit_text", "parse_reference", "reference_lines", "title_match"]
