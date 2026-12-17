"""Import a legacy ``.novelty/`` directory (the file-based records of the old novelty-check skill).

Read-only on the source. ``papers/*.md`` become paper rows plus *paraphrase* evidence (the old
bullets are the earlier author's notes, never machine-verified), ``queries.md`` rows become ledger
rows (mode ``imported``). Nothing is guessed: a record without a stable link is skipped and listed,
a check date that the file does not state stays empty, and the claim labels of the old records
(``C1``, ``H05-C1 / C5``, ...) are kept verbatim because they collide across topics; they are not
turned into claim ids.

What the old, model-written files claim never becomes shared paper metadata: the title stays on the
evidence rows, the claimed first public date is stored under a kind that is shown but never used to
pick the first public date, and the paper row is created without title and authors so the first
provider record (fetch, search) fills them.

Idempotent per project: every imported row carries a key derived from its project, file, claim
label and text, so re-running (or importing into a second project) adds only what is missing.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from agent_native_research_library.identifiers import InvalidIdentifier, parse_identifier
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.novelty import (
    MAX_EXCERPT,
    _latest_claims,
    check_claim_id,
    project_label,
)
from agent_native_research_library.registry import new_id
from agent_native_research_library.schemas import PaperDate, PaperIdentifier, PaperRecord, utcnow

_ABSTRACT_ONLY = re.compile(
    r"仅.{0,8}摘要|abstract[- ]only|only (the )?abstract|snippets? only|search[- ]result"
    r"|全文[^：:\n]{0,12}[：:]\s*否",
    re.I,
)
_FULLTEXT = re.compile(
    r"full[- ]?text|verbatim|html|\bSecs?\b|\bSection|全文[^：:\n]{0,12}[：:]\s*是", re.I
)
_DATE = r"(\d{4}-\d{2}-\d{2})"
_VERIFIED = re.compile(r"(?:Verified(?:\s+on)?|核实日期|核对日期)\s*[:：]?\s*" + _DATE)
_FIRST_PUBLIC = re.compile(
    r"(?:First public|最早核实公开|最早公开|首次公开)\s*[:：]\s*(\d{4}(?:-\d{2}(?:-\d{2})?)?)"
)
_URL = re.compile(r"https?://[^\s)\]>]+")
_LOCATOR = re.compile(
    r"\(([^()]*\b(?:Secs?\.?|Sections?|Eqs?\.?|Alg\.?|Algorithm|Tables?|Tab\.|Figs?\.?|Figures?|"
    r"pp?\.|Appendix|App\.)[^()]*)\)"
)
_META = re.compile(
    r"^[-*]\s*\**\s*(?:Authors?|作者|Link|链接|稳定链接|First public|最早|Verified|核实|核对|"
    r"已核对|Access|Versions?|版本|全文)",
    re.I,
)
# a bullet before the first heading that is evidence rather than metadata
_EVIDENCE_START = re.compile(
    r"^[-*]\s*(?:\[[A-Z]\w*\d|\*\*\s*[A-Z]\w*\d|(?:Secs?|Sections?|Abstract|Eqs?|Tables?|Figs?|App)\b)"
)
_BULLET_LABEL = re.compile(
    r"^(?:\[|\*\*)\s*([A-Z][A-Za-z]*\d+[\w.\-]*(?:\s*/\s*[A-Z][A-Za-z]*\d+[\w.\-]*)*)"
)
_NAME_SPLIT = re.compile(r"\s*[,，、]\s*")


def _key(*parts: str) -> str:
    h = hashlib.blake2b("\x1f".join(parts).encode(), digest_size=12)
    return h.hexdigest()


def _identifier(meta: str) -> tuple[PaperIdentifier, str] | None:
    """The first URL of the metadata block that names a paper, strong identifiers first."""
    weak: tuple[PaperIdentifier, str] | None = None
    for m in _URL.finditer(meta):
        url = m.group(0).rstrip(".,;")
        try:
            ident = parse_identifier(url)
        except (InvalidIdentifier, LibraryError, ValueError):
            continue
        if ident.namespace.value != "url":
            return ident, url
        weak = weak or (ident, url)
    return weak


def parse_paper_file(path: Path) -> dict[str, Any]:
    """Parse one ``papers/*.md`` record. ``skip`` is set (with a reason) when it cannot be used."""
    lines = path.read_text(encoding="utf-8").splitlines()
    out: dict[str, Any] = {"file": path.name, "title": None, "authors": [], "sections": []}
    if not lines or not lines[0].startswith("# "):
        out["skip"] = "no title line"
        return out
    out["title"] = lines[0][2:].strip()
    meta: list[str] = []
    section: dict[str, Any] | None = None
    for line in lines[1:]:
        s = line.strip()
        if line.startswith("## "):
            section = {"label": line[3:].strip(), "bullets": []}
            out["sections"].append(section)
        elif section is None:
            if s and _EVIDENCE_START.match(s) and meta:
                section = {"label": None, "bullets": [s[2:].strip()]}
                out["sections"].append(section)
            elif s:
                meta.append(s)
        elif line.lstrip().startswith(("- ", "* ")):
            section["bullets"].append(line.lstrip()[2:].strip())
        elif s and section["bullets"]:
            section["bullets"][-1] += " " + s  # a wrapped continuation line
        elif s:
            section["bullets"].append(s)
    metatext = "\n".join(meta)
    for m in meta:
        if _META.match(m) and re.match(r"^[-*]\s*\**\s*(?:Authors?|作者)", m, re.I):
            parts = re.split(r"[:：]", m, maxsplit=1)
            if len(parts) < 2:
                continue
            names = re.split(r"\sLink:", parts[1])[0]
            out["authors"] = [
                a.strip() for a in _NAME_SPLIT.split(names) if a.strip() and a.strip() != "et al."
            ]
    found = _identifier(metatext)
    out["link"] = found[1] if found else None
    fp = _FIRST_PUBLIC.search(metatext)
    out["first_public"] = fp.group(1) if fp else None
    ver = _VERIFIED.search(metatext)
    out["verified_on"] = ver.group(1) if ver else None  # unknown stays unknown
    # What the old author says they read. Anything that is not clearly the full text is treated
    # as the abstract: the conservative reading. Markers count outside links only.
    prose = _URL.sub(" ", metatext)
    if _ABSTRACT_ONLY.search(prose):
        out["basis"] = "abstract"
    elif _FULLTEXT.search(prose):
        out["basis"] = "fulltext"
    else:
        out["basis"] = "abstract"
        out["basis_guessed"] = True
    if found is None:
        out["skip"] = "no link: the library needs a stable identifier to attach evidence to a paper"
        return out
    out["identifier"] = found[0]
    return out


def _bullet_label(bullet: str, section_label: str | None) -> str:
    """The claim label of an old bullet: its own leading ``[C3.1]`` / ``**C4b`` if it has one,
    else the heading it sits under."""
    m = _BULLET_LABEL.match(bullet)
    return (m.group(1) if m else (section_label or "")).strip()[:200]


# -- queries --------------------------------------------------------------------------------------
_HEADER_ROLES = (
    ("source_window", re.compile(r"来源.{0,3}窗口|source.{0,6}window", re.I)),
    ("query", re.compile(r"查询式|检索式|query", re.I)),
    ("hits", re.compile(r"命中|hits", re.I)),
    ("claim", re.compile(r"主张|claim", re.I)),
    ("date", re.compile(r"日期|date", re.I)),
    ("window", re.compile(r"窗口|window", re.I)),
    ("source", re.compile(r"来源|source", re.I)),
    ("n", re.compile(r"^#$|^no\.?$|^序号$", re.I)),
)
_QUERY_HEADING = re.compile(r"quer(?:y|ies)|查询|检索记录|查新检索", re.I)
_CUTOFF = re.compile(r"(?:[Cc]utoff|截止日?)[^\d\n]{0,12}" + _DATE)
# A date range ("2024-11-25 至 2026-11-25", "after:… before:…") describes a search window, never the
# day the searches were run; the run date is a date in a heading or beside a word for "executed".
_RANGE = re.compile(_DATE + r"\s*(?:至|到|to|[–—~～-])\s*" + _DATE, re.I)
_FILTER = re.compile(r"(?:after|before):" + _DATE, re.I)
_RUN_WORDS = re.compile(r"执行|运行|检索日|executed|\bran\b|\brun\b|\bdate\b", re.I)


def _roles(cells: list[str]) -> dict[str, int] | None:
    roles: dict[str, int] = {}
    for i, cell in enumerate(cells):
        for role, rx in _HEADER_ROLES:
            if rx.search(cell) and role not in roles:
                roles[role] = i
                break
    return roles if "query" in roles else None


def _is_separator(cells: list[str]) -> bool:
    return any(cells) and all(re.fullmatch(r":?-{2,}:?", c) for c in cells if c)


def _separator_follows(lines: list[str], idx: int) -> bool:
    """A Markdown header row is the line directly above the ``|---|`` separator row."""
    for nxt in lines[idx + 1 :]:
        t = nxt.strip()
        if not t:
            continue
        return t.startswith("|") and _is_separator([c.strip() for c in t.strip("|").split("|")])
    return False


def _split_source_window(cell: str) -> tuple[str, str]:
    parts = re.split(r"[，,]", cell, maxsplit=1)
    return (parts[0].strip(), parts[1].strip()) if len(parts) == 2 else ("", cell.strip())


def parse_queries(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Rows of the query log, whichever of the owner's layouts it uses: tables (any column order
    with a header naming the query), ``date | source | window | query | hits`` lines and
    ``- query -> hits`` bullets. The topic, execution date and cut-off come from the lines above.
    Every data-looking line that could not be read is reported in the warnings."""
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    topic: str | None = None
    cutoff: str | None = None
    context_date: str | None = None
    in_queries = False
    ncols = 0
    loose = 0
    cols: dict[str, int] | None = None
    lines = path.read_text(encoding="utf-8").splitlines()
    for idx, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        head = re.match(r"(#{1,6})\s+(.*)", s)
        if s.startswith("Topic:"):
            m = re.match(r"Topic:\s*(\S+)", s)
            topic = m.group(1) if m else None
        elif head:
            m = re.match(r"(\S+)", head.group(2))
            if m and re.fullmatch(r"H\d+", m.group(1)) and len(head.group(1)) == 2:
                topic = m.group(1)
            if len(head.group(1)) <= 2:
                in_queries = bool(_QUERY_HEADING.search(head.group(2)))
                cols = None
        cm = _CUTOFF.search(s)
        if cm and not s.startswith("|"):
            cutoff = cm.group(1)
        if not s.startswith(("|", "-", "*")) and not re.match(_DATE + r"\s*\|", s):
            plain = _FILTER.sub(" ", _RANGE.sub(" ", s))
            dm = re.search(_DATE, plain)
            if dm and (head or _RUN_WORDS.search(plain)):
                context_date = dm.group(1)  # "executed 2026-11-25", "执行日 … 2026-12-01"
        row: dict[str, Any] | None = None
        if s.startswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if _is_separator(cells):
                continue
            header = _roles(cells) if _separator_follows(lines, idx) else None
            if header is not None:
                cols, ncols = header, len(cells)
                continue
            if cols is not None:
                if len(cells) != ncols:
                    warnings.append(
                        f"table row skipped: {len(cells)} cells, the header has {ncols}: {s[:80]}"
                    )
                else:
                    row = _table_row(cells, cols, context_date, warnings)
            elif len(cells) == 5 and re.fullmatch(r"H?\d+", cells[0]):
                n, day, query, window, hits = cells
                row = (
                    {"n": n, "date": day, "query": query, "window": window, "hits": hits}
                    if re.fullmatch(_DATE, day)
                    else None
                )
                if row is None:
                    warnings.append(f"query row {n} skipped: date {day!r}")
            elif re.fullmatch(r"H?\d+", cells[0]):
                warnings.append(f"query row {cells[0]} skipped: {len(cells)} cells, expected 5")
            else:
                warnings.append(f"table row skipped (no header names a query column): {s[:80]}")
        elif re.match(_DATE + r"\s*\|", s):
            parts = [p.strip() for p in s.split("|")]
            if len(parts) >= 5:
                row = {
                    "n": "",
                    "date": parts[0],
                    "source": parts[1],
                    "window": parts[2],
                    "query": parts[3],
                    "hits": " | ".join(parts[4:]),
                }
            else:
                warnings.append(f"query line skipped: {len(parts)} fields, expected 5: {s[:80]}")
        elif in_queries and re.match(r"[-*]\s+", s) and re.search(r"\s(?:->|→)\s", s):
            q, hits = re.split(r"\s(?:->|→)\s", s[2:].strip(), maxsplit=1)
            if context_date is None:
                warnings.append(f"query bullet skipped: no execution date above it: {s[:80]}")
            else:
                row = {
                    "n": "",
                    "date": context_date,
                    "query": q.strip(),
                    "window": "unbounded" if "(unrestricted)" in q.lower() else "",
                    "hits": hits.strip(),
                }
        elif re.match(r"[-*]\s+", s):
            loose += 1
        if row is not None:
            row["topic"] = row.get("topic") or topic
            row["cutoff"] = cutoff
            rows.append(row)
    if loose:
        warnings.append(
            f"{loose} bullet lines in queries.md are free text and were not read as queries"
        )
    early = sum(1 for r in rows if r["cutoff"] and r["date"] < r["cutoff"])
    if early:
        warnings.append(
            f"{early} query rows have a run date before their own cut-off date; check the dates"
        )
    return rows, warnings


def _table_row(
    cells: list[str], cols: dict[str, int], context_date: str | None, warnings: list[str]
) -> dict[str, Any] | None:
    def cell(role: str) -> str:
        i = cols.get(role)
        return cells[i] if i is not None and i < len(cells) else ""

    query = cell("query").strip("` ")
    day = cell("date") or context_date
    if not day or not re.fullmatch(_DATE, day):
        warnings.append(f"query row skipped: no usable date ({day!r}): {query[:60]}")
        return None
    source, window = cell("source"), cell("window")
    if "source_window" in cols:
        source, window = _split_source_window(cell("source_window"))
    return {
        "n": cell("n"),
        "date": day,
        "query": query,
        "window": window,
        "source": source,
        "claim": cell("claim"),
        "hits": cell("hits"),
    }


def _purpose(window: str) -> str | None:
    w = window.strip().lower()
    if w.startswith(("unbounded", "no limit", "unrestricted", "无限", "不限", "历史")) or w in (
        "h",
    ):
        return "unbounded"
    if w in ("", "—", "-"):
        return None
    return "window"


def import_legacy(lib: Library, root: Path, *, project: str, apply: bool = False) -> dict[str, Any]:
    """Import (or, without ``apply``, only describe) a ``.novelty`` directory into ``project``."""
    proj = project_label(project)
    root = Path(root)
    papers_dir = root / "papers"
    queries_file = root / "queries.md"
    if not papers_dir.is_dir() and not queries_file.is_file():
        raise LibraryError("not_found", f"{root} has neither papers/ nor queries.md")
    parsed = (
        [parse_paper_file(p) for p in sorted(papers_dir.glob("*.md"))]
        if papers_dir.is_dir()
        else []
    )
    usable = [p for p in parsed if "skip" not in p]
    skipped = [{"file": p["file"], "reason": p["skip"]} for p in parsed if "skip" in p]
    queries, warnings = parse_queries(queries_file) if queries_file.is_file() else ([], [])
    report: dict[str, Any] = {
        "project": proj,
        "source": str(root),
        "applied": apply,
        "paper_files": len(parsed),
        "papers_usable": len(usable),
        "skipped": skipped,
        "evidence_rows": sum(len(s["bullets"]) for p in usable for s in p["sections"]),
        "evidence_by_basis": {
            b: sum(len(s["bullets"]) for p in usable if p["basis"] == b for s in p["sections"])
            for b in ("fulltext", "abstract")
        },
        "basis_guessed": [p["file"] for p in usable if p.get("basis_guessed")],
        "papers_without_evidence": [
            p["file"] for p in usable if not any(sec["bullets"] for sec in p["sections"])
        ],
        "check_date_unknown": [p["file"] for p in usable if p["verified_on"] is None],
        "query_rows": len(queries),
        "warnings": warnings[:25]
        + ([f"... and {len(warnings) - 25} more"] if len(warnings) > 25 else []),
        "notes": [
            "Evidence is imported as paraphrase: the old bullets are the earlier author's notes and "
            "are not machine-verified. Rows keep the old claim label; they are not attached to claims.",
            "No PDFs are fetched; papers become metadata-only rows (no title or authors) until "
            "fetched. A claimed first public date is stored but never used as the paper's date.",
            "The cross-family review text in queries.md is not imported; it stays in the source file.",
        ],
    }
    if not apply:
        return report

    reg = lib.registry
    new_papers = new_rows = old_rows = new_queries = old_queries = 0
    for p in usable:
        ident = p["identifier"]
        rec = PaperRecord(identifiers=[ident], source="novelty-import", source_url=p["link"])
        outcome = reg.upsert_paper(rec, "import:novelty")
        new_papers += 1 if outcome.created else 0
        pid = outcome.paper_id
        if p["first_public"]:
            reg.record_dates(
                pid,
                "novelty-import",
                [PaperDate(kind="claimed_first_public", value=p["first_public"])],
            )
        with reg.write() as c:  # one transaction per paper
            for sec in p["sections"]:
                for bullet in sec["bullets"]:
                    label = _bullet_label(bullet, sec["label"])
                    loc = _LOCATOR.search(bullet)
                    locator = {"note": loc.group(1)[:120]} if loc else {}
                    legacy = f"{proj}:{p['file']}:{_key(proj, p['file'], label, bullet)}"
                    cur = c.execute(
                        "INSERT INTO novelty_evidence (evidence_id,project,claim_id,claim_revision,"
                        "claim_label,paper_id,version_id,basis,form,excerpt,locator_json,quote_state,"
                        "verified_on,legacy_key,legacy_title,agent,model,created_at) "
                        "VALUES (?,?,NULL,NULL,?,?,NULL,?,'paraphrase',?,?,'not_applicable',?,?,?,"
                        "'novelty-import',NULL,?) ON CONFLICT(owner_uid,legacy_key) DO NOTHING",
                        (
                            new_id(),
                            proj,
                            label or None,
                            pid,
                            p["basis"],
                            bullet[:MAX_EXCERPT],
                            json.dumps(locator, sort_keys=True),
                            p["verified_on"],
                            legacy,
                            p["title"],
                            utcnow(),
                        ),
                    )
                    new_rows += cur.rowcount
                    old_rows += 1 - cur.rowcount
    with reg.write() as c:  # one transaction: the existence check and the insert cannot interleave
        for q in queries:
            created = f"{q['date']}T00:00:00Z"
            sources = json.dumps(
                [
                    {
                        "source": "imported",
                        "status": "imported",
                        "origin": q.get("source") or None,
                        "window": q["window"],
                        "topic": q.get("topic"),
                        "claim_label": q.get("claim") or None,
                        "row": q["n"],
                    }
                ],
                sort_keys=True,
            )
            if c.execute(
                "SELECT 1 FROM search_runs WHERE owner_uid=anrl_uid() AND project=? AND mode='imported' AND query=? "
                "AND created_at=? AND sources_json=?",
                (proj, q["query"], created, sources),
            ).fetchone():
                old_queries += 1
                continue
            c.execute(
                "INSERT INTO search_runs (run_id,query,mode,sources_json,created_at,project,"
                "claim_id,purpose,window_from,window_to,cutoff_date,top_hits_json) "
                "VALUES (?,?,'imported',?,?,?,NULL,?,NULL,NULL,?,?)",
                (
                    new_id(),
                    q["query"],
                    sources,
                    created,
                    proj,
                    _purpose(q["window"]),
                    q["cutoff"],
                    json.dumps([{"title": q["hits"][:300]}]),
                ),
            )
            new_queries += 1
    report.update(
        papers_added=new_papers,
        evidence_added=new_rows,
        evidence_already_imported=old_rows,
        queries_added=new_queries,
        queries_already_imported=old_queries,
    )
    return report


def adopt_imported_evidence(
    lib: Library, project: str, claim_label: str, claim_id: str
) -> dict[str, Any]:
    """Attach imported (legacy) evidence rows with an exact old claim label to a claim.

    The old label stays on the row as provenance. Rows stay ``paraphrase`` and unverified: this
    changes what they belong to, not how far they can be trusted."""
    proj = project_label(project)
    cid = check_claim_id(claim_id)
    if not claim_label or not claim_label.strip():
        raise LibraryError("invalid_argument", "claim_label must name the old claim label")
    with lib.registry.write() as c:
        claim = _latest_claims(c, proj).get(cid)
        if claim is None:
            raise LibraryError("not_found", f"project {proj} has no claim {cid}")
        cur = c.execute(
            "UPDATE novelty_evidence SET claim_id=?, claim_revision=? WHERE owner_uid=anrl_uid() AND project=? AND "
            "claim_label=? AND claim_id IS NULL AND legacy_key IS NOT NULL",
            (cid, claim["revision"], proj, claim_label[:200]),
        )
    return {"project": proj, "claim_id": cid, "claim_label": claim_label, "attached": cur.rowcount}
