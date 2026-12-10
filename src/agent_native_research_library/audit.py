"""``research-library audit FILE…``: deterministic facts about the citations and quotes of an
agent-written document (ADR 0011 D3). It assigns no grades.

- **Identifiers** anywhere in the text (arXiv, DOI and OpenReview URLs, ``arXiv:`` and
  ``openreview:`` ids, bare DOIs) are resolved from the registry or, with ``online``, through the
  providers (metadata only; a found record is cached as ``search_online`` does).
- **Reference lines** (``[n] …`` lines, or list items under a References / Bibliography / 参考文献
  heading) are compared with the resolved record: the first quoted title (``exact | close |
  different``), the first author's surname, the year. A reference line with no paper identifier is
  reported, unless it carries a web link, which is listed as not verifiable.
- **Quotes** written as ``"…" [arxiv:2509.02046, p. 7]`` (or ``“…”``) are checked with the novelty
  matcher against the parsed full text, else the stored abstract; a quote absent from the abstract
  of a paper without full text is ``not_in_abstract`` ("fetch it", not "wrong").

With ``project`` the widest read scope recorded through ``read_paper`` for that project is
reported per paper. Nothing is written except the discovery cache (``online``).
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from pathlib import Path
from typing import Any

from . import retrieval
from .identifiers import TEXT_ID_RE, paper_identifier
from .library import Library, LibraryError
from .quotes import IndexCache, check_in_version, find_in_text
from .schemas import Action, Namespace, PaperIdentifier, PaperRecord
from .search.arxiv import ArxivProvider
from .search.base import ProviderError
from .search.crossref import CrossrefProvider
from .search.openalex import OpenAlexProvider
from .search.openreview import OpenReviewProvider

CLOSE_TITLE = 0.85  # similarity ratio of normalised titles from which a title counts as close
MAX_BYTES = 4_000_000
SCOPES = ("unknown", "abstract_only", "sections", "full_text")  # narrowest to widest

_REF_NUM = re.compile(r"^\s*\[(\d{1,4})\]\s+(.+)$")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d{1,4}[.)])\s+(.+)$")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_REF_HEADING = re.compile(  # the whole heading text, optionally numbered ("11. References")
    r"^(?:\d+(?:\.\d+)*\.?\s+)?(references|bibliography|works cited|sources|参考文献|参考资料|文献)"
    r"\s*[:：]?$",
    re.IGNORECASE,
)
_SETEXT = re.compile(r"^\s{0,3}(?:=+|-+)\s*$")
_BOLD_LINE = re.compile(r"^\s{0,3}(?:\*\*|__)[^*_]+(?:\*\*|__)\s*:?\s*$")
_TITLE = re.compile(r"\"([^\"\n]{3,400})\"|“([^”\n]{3,400})”")
_YEAR = re.compile(r"(?<!\d)(19\d{2}|20\d{2})(?!\d)")
_URL = re.compile(r"https?://[^\s)\]>\"'<]+")
_QUOTE = re.compile(
    r"(?:\"((?:[^\"\n]|\n(?![ \t]*\n)){1,3000}?)\"|“((?:[^”\n]|\n(?![ \t]*\n)){1,3000}?)”)"
    r"[ \t]*(?:\n[ \t]*)?\[([^\[\]\n]{3,300})\]"  # the citation may wrap to the next line
)
_PAGE = re.compile(r"\bpp?\.\s*(\d{1,5})", re.IGNORECASE)

STRICT_KINDS = frozenset(
    {"unresolved_identifier", "reference_without_identifier", "title_different", "quote_not_found"}
)


# -- parsing ------------------------------------------------------------------------------------
def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return re.sub(r"[^\w]+", " ", s.casefold()).strip()


def _line_of(text: str, pos: int) -> int:
    return text.count("\n", 0, pos) + 1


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
    "参考文献", ...): ``[n]`` lines and list items, each joined with the lines that continue it.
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
            level, title = len(h.group(1)), h.group(2)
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
        m = _REF_NUM.match(line)
        if m and (in_refs is not None or _looks_like_reference(m.group(2))):
            current = {"line": n, "marker": f"[{m.group(1)}]", "text": m.group(2), "pos": start}
            out.append(current)
            continue
        if in_refs is not None and (m := _LIST_ITEM.match(line)):
            current = {"line": n, "marker": None, "text": m.group(1), "pos": start}
            out.append(current)
            continue
        if in_refs is not None and current is not None:  # a wrapped entry
            current["text"] = f"{current['text']} {line.strip()}"
        else:
            current = None
    return out


def parse_reference(text: str) -> dict[str, Any]:
    """Title (first quoted segment), first author (before the first comma or the title), year (the
    last 19xx/20xx outside identifiers, URLs and the title)."""
    ids = _ids_in(text)
    tm = _TITLE.search(text)
    title = (tm.group(1) or tm.group(2)).strip().rstrip(",.;:") if tm else None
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
    def __init__(self, lib: Library, *, online: bool) -> None:
        self.lib = lib
        self.online = online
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
        if pid is None and self.online:
            out.update(self._online(ident))
        self.memo[key] = out
        return out

    def _online(self, ident: PaperIdentifier) -> dict[str, Any]:
        contact = self.lib.cfg.library.contact
        if ident.namespace is Namespace.ARXIV:
            provs: list[Any] = [ArxivProvider(contact=contact)]
        elif ident.namespace is Namespace.OPENREVIEW:
            provs = [OpenReviewProvider()]
        else:
            provs = [OpenAlexProvider(contact=contact), CrossrefProvider(contact=contact)]
        errors: list[str] = []
        for prov in provs:
            try:
                rec: PaperRecord = self.lib.run(_resolve(prov, ident))
            except ProviderError as e:
                errors.append(f"{type(prov).__name__}: {e.code}")
                continue
            pid = None
            if self.lib.cfg.search.cache_discoveries and rec.identifiers:
                pid = self.lib.registry.upsert_paper(rec, f"search:{rec.source}").paper_id
                self.lib.registry.record_observation(
                    f"discovered:audit:{_key(ident)}",
                    action=Action.DISCOVERED.value,
                    paper_id=pid,
                    source_url=rec.source_url,
                )
            if pid is not None:
                return {"paper_id": pid, "resolved_by": rec.source}
            return {  # caching is off: compare with the record, archive nothing
                "paper_id": None,
                "resolved_by": rec.source,
                "record": {
                    "title": rec.title,
                    "authors": list(rec.authors or []),
                    "year": rec.year,
                    "abstract": rec.abstract,
                },
            }
        return {"online_errors": errors}


async def _resolve(provider: Any, ident: PaperIdentifier) -> PaperRecord:
    try:
        return await provider.resolve(ident)
    finally:
        await provider.aclose()


# -- per-paper facts ----------------------------------------------------------------------------
def _paper_facts(lib: Library, pid: str, project: str | None) -> dict[str, Any]:
    reg = lib.registry
    p = reg.get_paper(pid) or {}
    archived = [v for v in p.get("versions", []) if v.get("digest")]
    indexed = retrieval.indexed_documents(lib, archived)
    out: dict[str, Any] = {
        "paper_id": pid,
        "title": p.get("title"),
        "first_author": (p.get("authors") or [None])[0],
        "year": p.get("year"),
        "first_public_date": p.get("first_public_date"),
        "archived_versions": len(archived),
        "indexed": bool(indexed),
        "latest_version_id": archived[-1]["version_id"] if archived else None,
        "read_version_id": indexed[-1][0]["version_id"] if indexed else None,
        "has_abstract": bool(p.get("abstract")),
    }
    if project is not None:
        with reg.read() as c:
            scopes = {
                r[0]
                for r in c.execute(
                    "SELECT DISTINCT read_scope FROM observations WHERE paper_id=? AND project=? "
                    "AND action='read' AND event_id LIKE 'read:%' AND version_id IS NOT NULL",
                    (pid, project),
                )
            }
        out["read_scope"] = max(scopes, key=SCOPES.index) if scopes else None
    return out


def _unindexed(paper: dict[str, Any] | None, cache: IndexCache) -> str:
    """Why a paper has no parsed text: ``no_text_or_abstract`` (nothing archived),
    ``parse_failed`` (its latest version failed to parse for good) or ``not_indexed_yet``."""
    if not paper or not paper.get("archived_versions"):
        return "no_text_or_abstract"
    kind, _ = cache.lookup(paper["latest_version_id"])
    return "parse_failed" if kind == "parse_failed" else "not_indexed_yet"


def _check_quote(
    lib: Library,
    excerpt: str,
    page: int | None,
    paper: dict[str, Any] | None,
    abstract: str | None,
    cache: IndexCache,
) -> tuple[str, dict[str, Any]]:
    """verified | not_found | not_in_abstract | pending | unverifiable."""
    if paper is not None and paper.get("read_version_id"):
        state, detail = check_in_version(cache, paper["read_version_id"], excerpt, page)
        if state == "verified" or not abstract:
            return state, detail
        a_state, a_detail = find_in_text(excerpt, abstract)
        return (a_state, a_detail) if a_state == "verified" else (state, detail)
    if not abstract:
        return "pending", {"reason": _unindexed(paper, cache)}
    state, detail = find_in_text(excerpt, abstract)
    if state == "not_found":
        if paper and paper.get("archived_versions"):  # full text is coming: absence proves nothing
            return "pending", {
                "reason": _unindexed(paper, cache),
                "abstract": "not in the abstract",
            }
        return "not_in_abstract", {"against": "stored abstract", "hint": "fetch the paper"}
    return state, detail


# -- the audit ----------------------------------------------------------------------------------
def audit_text(
    lib: Library,
    text: str,
    *,
    name: str = "<text>",
    project: str | None = None,
    online: bool = False,
    resolver: _Resolver | None = None,
    cache: IndexCache | None = None,
) -> dict[str, Any]:
    """Facts about one document: identifiers, reference lines, quotes, web links, problems."""
    resolve = resolver or _Resolver(lib, online=online)
    cache = cache or IndexCache(lib)
    problems: list[dict[str, Any]] = []

    def problem(kind: str, line: int, **detail: Any) -> None:
        problems.append({"kind": kind, "line": line, "strict": kind in STRICT_KINDS, **detail})

    # identifiers anywhere, and in reference entries once their wrapped lines are joined
    items = reference_lines(text)
    seen = [(ident, _line_of(text, a)) for ident, a, _ in _ids_in(text)]
    seen += [(ident, it["line"]) for it in items for ident, _, _ in _ids_in(it["text"])]
    idents: dict[str, dict[str, Any]] = {}
    for ident, line in sorted(seen, key=lambda f: f[1]):
        key = _key(ident)
        if key not in idents:
            r = resolve(ident)
            idents[key] = {**r, "first_line": line}
            if r["paper_id"] is None and "record" not in r:
                problem("unresolved_identifier", line, ref=key, **_errs(r))
    papers = {
        r["paper_id"]: _paper_facts(lib, r["paper_id"], project)
        for r in idents.values()
        if r["paper_id"]
    }

    def record_of(ref: str) -> dict[str, Any] | None:
        r = idents.get(ref) or {}
        if r.get("paper_id"):
            return papers[r["paper_id"]]
        if r.get("record"):
            rec = r["record"]
            return {
                "title": rec["title"],
                "first_author": (rec["authors"] or [None])[0],
                "year": rec["year"],
                "first_public_date": None,
            }
        return None

    # reference lines
    refs: list[dict[str, Any]] = []
    for item in items:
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
        rec = record_of(entry["identifier"])
        if rec is not None:
            entry["paper_id"] = idents[entry["identifier"]].get("paper_id")
            entry["recorded_title"] = rec["title"]
            entry["title"] = title_match(parsed["title"], rec["title"])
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
                    cited=parsed["title"],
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
    for m in _QUOTE.finditer(text):
        excerpt = " ".join((m.group(1) or m.group(2)).split())
        bracket = m.group(3)
        found = _ids_in(bracket)
        if not found:
            continue  # "…" [3]: not a quote citation in the audited form
        ref = _key(found[0][0])
        pm = _PAGE.search(bracket)
        page = int(pm.group(1)) if pm else None
        line = _line_of(text, m.start())
        r = idents.get(ref) or {}
        q: dict[str, Any] = {"line": line, "ref": ref, "page": page, "excerpt": excerpt[:200]}
        if not r.get("paper_id") and not r.get("record"):
            q["state"], q["detail"] = "unresolved", {}
        else:
            paper = papers.get(r["paper_id"]) if r.get("paper_id") else None
            abstract = (
                (lib.registry.get_paper(r["paper_id"]) or {}).get("abstract")
                if r.get("paper_id")
                else r["record"].get("abstract")
            )
            q["state"], q["detail"] = _check_quote(lib, excerpt, page, paper, abstract, cache)
        quotes.append(q)
        if q["state"] == "not_found":
            problem("quote_not_found", line, ref=ref, excerpt=q["excerpt"])
        elif q["state"] == "not_in_abstract":
            problem("quote_not_in_abstract", line, ref=ref, excerpt=q["excerpt"])
        elif q["state"] in ("pending", "unverifiable"):
            problem(f"quote_{q['state']}", line, ref=ref, reason=q["detail"].get("reason"))
        if q["state"] == "verified" and q["detail"].get("locator_page_matches") is False:
            problem(
                "quote_page_differs",
                line,
                ref=ref,
                cited_page=page,
                found_pages=q["detail"].get("pages_found"),
            )

    web = sorted({u.rstrip(".,;") for u in _URL.findall(text) if not paper_identifier(u)})
    summary = _summary(idents, papers, refs, quotes, web, problems, project)
    return {
        "file": name,
        "summary": summary,
        "problems": problems,
        "identifiers": sorted(idents.values(), key=lambda r: r["first_line"]),
        "papers": papers,
        "references": refs,
        "quotes": quotes,
        "web_links": web,
    }


def _errs(r: dict[str, Any]) -> dict[str, Any]:
    return {"online_errors": r["online_errors"]} if r.get("online_errors") else {}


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
) -> dict[str, Any]:
    paper_refs = [r for r in refs if r["kind"] == "paper"]
    out: dict[str, Any] = {
        "identifiers": len(idents),
        "unresolved": sum(1 for r in idents.values() if not r["paper_id"] and "record" not in r),
        "papers_archived": sum(1 for p in papers.values() if p["archived_versions"]),
        "papers_indexed": sum(1 for p in papers.values() if p["indexed"]),
        "reference_lines": len(refs),
        "references": _count(refs, "kind"),
        "titles": _count(paper_refs, "title"),
        "first_authors": _count(paper_refs, "first_author"),
        "year_differs": sum(1 for r in paper_refs if r.get("year_diff")),
        "quotes": _count(quotes, "state"),
        "web_links": len(web),
        "strict_problems": sum(1 for p in problems if p["strict"]),
    }
    if project is not None:
        out["read_scopes"] = {
            s: sum(1 for p in papers.values() if (p.get("read_scope") or "none") == s)
            for s in ("none", *SCOPES)
        }
    return out


def audit_files(
    lib: Library, paths: list[Path], *, project: str | None = None, online: bool = False
) -> dict[str, Any]:
    resolver = _Resolver(lib, online=online)
    cache = IndexCache(lib)
    files = []
    for path in paths:
        raw = path.read_bytes()
        if len(raw) > MAX_BYTES:
            raise LibraryError("too_large", f"{path} is larger than {MAX_BYTES} bytes")
        files.append(
            audit_text(
                lib,
                raw.decode("utf-8", errors="replace"),
                name=str(path),
                project=project,
                online=online,
                resolver=resolver,
                cache=cache,
            )
        )
    strict = sum(f["summary"]["strict_problems"] for f in files)
    return {"files": files, "strict_problems": strict, "online": online, "project": project}


__all__ = ["audit_files", "audit_text", "parse_reference", "reference_lines", "title_match"]
