"""Import a legacy ``.novelty/`` directory (the file-based records of the old novelty-check skill).

Read-only on the source. ``papers/*.md`` become paper rows plus *paraphrase* evidence (the old
bullets are the earlier author's notes, never machine-verified), ``queries.md`` tables become
ledger rows (mode ``imported``). Nothing is guessed: a record without a stable link is skipped and
listed, and the claim labels of the old records (``C1``, ``H05-C1 / C5``, ...) are kept verbatim
because they collide across topics; they are not turned into claim ids.

Idempotent: every imported row carries a key derived from its file, position and text.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

from .identifiers import InvalidIdentifier, parse_identifier
from .library import Library, LibraryError
from .novelty import MAX_EXCERPT, project_label
from .registry import new_id
from .schemas import PaperDate, PaperRecord, utcnow

_ABSTRACT_ONLY = re.compile(
    r"仅.{0,8}摘要|abstract[- ]only|only (the )?abstract|snippets? only|search[- ]result", re.I
)
_FULLTEXT = re.compile(r"full[- ]?text|verbatim|html|\bSecs?\b|\bSection", re.I)
_VERIFIED = re.compile(r"Verified:\s*(\d{4}-\d{2}-\d{2})")
_FIRST_PUBLIC = re.compile(r"First public:\s*(\d{4}(?:-\d{2}(?:-\d{2})?)?)")
_URL = re.compile(r"https?://[^\s)\]>]+")
_LOCATOR = re.compile(
    r"\(([^()]*\b(?:Secs?\.?|Sections?|Eqs?\.?|Alg\.?|Algorithm|Tables?|Tab\.|Figs?\.?|Figures?|"
    r"pp?\.|Appendix|App\.)[^()]*)\)"
)
_DATE = r"(\d{4}-\d{2}-\d{2})"


def _key(*parts: str) -> str:
    h = hashlib.blake2b("\x1f".join(parts).encode(), digest_size=12)
    return h.hexdigest()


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
        if line.startswith("## "):
            section = {"label": line[3:].strip(), "bullets": []}
            out["sections"].append(section)
        elif section is None:
            if line.strip():
                meta.append(line.strip())
        elif line.lstrip().startswith(("- ", "* ")):
            section["bullets"].append(line.lstrip()[2:].strip())
        elif line.strip() and section["bullets"]:
            section["bullets"][-1] += " " + line.strip()  # a wrapped continuation line
        elif line.strip():
            section["bullets"].append(line.strip())
    metatext = "\n".join(meta)
    for m in meta:
        if m.startswith(("- Authors:", "- Author:")):
            names = m.split(":", 1)[1]
            out["authors"] = [
                a.strip() for a in names.split(",") if a.strip() and a.strip() != "et al."
            ]
        elif m.startswith("- Link:"):
            u = _URL.search(m)
            out["link"] = u.group(0).rstrip(".,;") if u else None
    fp = _FIRST_PUBLIC.search(metatext)
    out["first_public"] = fp.group(1) if fp else None
    ver = _VERIFIED.search(metatext)
    out["verified_on"] = ver.group(1) if ver else None
    # What the old author says they read. Anything that is not clearly the full text is treated
    # as the abstract: the conservative reading.
    if _ABSTRACT_ONLY.search(metatext):
        out["basis"] = "abstract"
    elif _FULLTEXT.search(metatext):
        out["basis"] = "fulltext"
    else:
        out["basis"] = "abstract"
        out["basis_guessed"] = True
    link = out.get("link")
    if not link:
        out["skip"] = "no link: the library needs a stable identifier to attach evidence to a paper"
        return out
    try:
        out["identifier"] = parse_identifier(link)
    except (InvalidIdentifier, LibraryError, ValueError) as e:
        out["skip"] = f"link not usable as an identifier ({link}): {e}"
    return out


def parse_queries(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    """Rows of the query-log tables, with the topic and cut-off that precede them."""
    rows: list[dict[str, Any]] = []
    warnings: list[str] = []
    topic: str | None = None
    cutoff: str | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if s.startswith("Topic:"):
            m = re.match(r"Topic:\s*(\S+)", s)
            topic = m.group(1) if m else None
        elif s.startswith("## "):
            m = re.match(r"##\s+(\S+)", s)
            heading = m.group(1) if m else None
            if heading and re.fullmatch(r"H\d+", heading):
                topic = heading
        if re.search(r"[Cc]utoff:?\s*" + _DATE, s) and not s.startswith("|"):
            cutoff = re.search(r"[Cc]utoff:?\s*" + _DATE, s).group(1)  # type: ignore[union-attr]
        if not s.startswith("|"):
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if not cells or not re.fullmatch(r"H?\d+", cells[0]):
            continue  # header or separator row
        if len(cells) != 5:
            warnings.append(f"query row {cells[0]} skipped: {len(cells)} cells, expected 5")
            continue
        n, day, query, window, hits = cells
        if not re.fullmatch(_DATE, day):
            warnings.append(f"query row {n} skipped: date {day!r}")
            continue
        rows.append(
            {
                "n": n,
                "date": day,
                "query": query,
                "window": window,
                "hits": hits,
                "topic": topic,
                "cutoff": cutoff,
            }
        )
    return rows, warnings


def _purpose(window: str) -> str | None:
    w = window.strip().lower()
    if w.startswith("unbounded"):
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
        "query_rows": len(queries),
        "warnings": warnings,
        "notes": [
            "Evidence is imported as paraphrase: the old bullets are the earlier author's notes and "
            "are not machine-verified. Rows keep the old claim label; they are not attached to claims.",
            "No PDFs are fetched; papers become metadata-only rows until fetched.",
            "The cross-family review text in queries.md is not imported; it stays in the source file.",
        ],
    }
    if not apply:
        return report

    reg = lib.registry
    new_papers = new_rows = new_queries = 0
    for p in usable:
        ident = p["identifier"]
        rec = PaperRecord(
            identifiers=[ident],
            source="novelty-import",
            title=p["title"],
            authors=p["authors"],
            source_url=p["link"],
        )
        outcome = reg.upsert_paper(rec, "import:novelty")
        new_papers += 1 if outcome.created else 0
        pid = outcome.paper_id
        if p["first_public"]:
            kind = "preprint_v1" if ident.namespace.value == "arxiv" else "publication"
            reg.record_dates(pid, "novelty-import", [PaperDate(kind=kind, value=p["first_public"])])
        verified_on = p["verified_on"] or utcnow()[:10]
        for si, sec in enumerate(p["sections"]):
            for bi, bullet in enumerate(sec["bullets"]):
                text = bullet[:MAX_EXCERPT]
                loc = _LOCATOR.search(bullet)
                locator = {"note": loc.group(1)[:120]} if loc else {}
                legacy = f"{p['file']}#{si}.{bi}:{_key(sec['label'], bullet)}"
                with reg.write() as c:
                    cur = c.execute(
                        "INSERT INTO novelty_evidence (evidence_id,project,claim_id,claim_revision,"
                        "claim_label,paper_id,version_id,basis,form,excerpt,locator_json,quote_state,"
                        "verified_on,legacy_key,agent,model,created_at) "
                        "VALUES (?,?,NULL,NULL,?,?,NULL,?,'paraphrase',?,?,'not_applicable',?,?,"
                        "'novelty-import',NULL,?) ON CONFLICT(legacy_key) DO NOTHING",
                        (
                            new_id(),
                            proj,
                            sec["label"][:200],
                            pid,
                            p["basis"],
                            text,
                            json.dumps(locator, sort_keys=True),
                            verified_on,
                            legacy,
                            utcnow(),
                        ),
                    )
                    new_rows += cur.rowcount
    for q in queries:
        created = f"{q['date']}T00:00:00Z"
        with reg.read() as c:
            exists = c.execute(
                "SELECT 1 FROM search_runs WHERE project=? AND mode='imported' AND query=? "
                "AND created_at=?",
                (proj, q["query"], created),
            ).fetchone()
        if exists:
            continue
        reg.record_search_run(
            q["query"],
            "imported",
            [
                {
                    "source": "imported",
                    "status": "imported",
                    "window": q["window"],
                    "topic": q["topic"],
                    "row": q["n"],
                }
            ],
            project=proj,
            purpose=_purpose(q["window"]),
            cutoff_date=q["cutoff"],
            top_hits=[{"title": q["hits"][:300]}],
            created_at=created,
        )
        new_queries += 1
    report.update(papers_added=new_papers, evidence_added=new_rows, queries_added=new_queries)
    return report
