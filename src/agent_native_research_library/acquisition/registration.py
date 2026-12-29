"""Positive selection receipts. Nothing here resolves a public source or transfers bytes."""

import json
from datetime import date
from typing import Any, Literal

from pydantic import Field

from ..autonomy import Strict, digest, require
from ..errors import LibraryError
from ..identifiers import parse_identifier
from ..library import Library
from ..schemas import Namespace, PaperIdentifier
from . import sources
from .facts import SourceFacts
from .ledger import access, log, transaction


class Work(Strict):
    """Immutable hints, never replaced by the result of resolution."""

    identifier: str
    title: str = Field(default="", max_length=1000)
    author: str = ""
    year: int | None = Field(default=None, ge=1, le=9999)
    published: str | None = None

    def key(self) -> str:
        return digest(str(parse_identifier(self.identifier)))


class Stored(Work):
    known: Work | None = None
    facts: SourceFacts | None = None
    edition: str | None = None
    edition_date: str | None = None
    substitute_for: str | None = None


class Group(Strict):
    basis: Literal["title_match", "abstract_match", "judgment"]
    reason: str = Field(min_length=1, max_length=500, pattern=r"\S")
    items: list[Any] = Field(min_length=1, max_length=100)


def compatible(a: Work, b: Work) -> bool:
    """Compare stated hints only. Initials and name order vary across sources."""

    return (
        (not a.title or not b.title or sources._plain(a.title) == sources._plain(b.title))
        and all(
            x is None or y is None or x == y
            for x, y in ((a.year, b.year), (a.published, b.published))
        )
        and (
            not a.author
            or not b.author
            or sources._plain(a.author) == sources._plain(b.author)
            or bool(sources._words(a.author) & sources._words(b.author))
        )
        and not (a.year and b.published and int(b.published[:4]) != a.year)
        and not (b.year and a.published and int(a.published[:4]) != b.year)
    )


def _parse(raw: Any) -> tuple[Work, PaperIdentifier]:
    try:
        if isinstance(raw, str):
            w = Work(identifier=raw)
        else:
            w = Work.model_validate(raw)
            require(w.title.strip(), "title_required")
        if w.published is not None:
            day = date.fromisoformat(w.published)
            require(day.isoformat() == w.published, "invalid_item")
            require(not w.year or w.year == day.year, "metadata_conflict")
    except ValueError as exc:
        raise LibraryError("invalid_item", "invalid item") from exc
    try:
        ident = parse_identifier(w.identifier)
        # Only persist canonical identifiers which can be parsed back into the same key.
        require(parse_identifier(str(ident)) == ident, "invalid_identifier")
    except ValueError as exc:
        raise LibraryError("invalid_identifier", "invalid identifier") from exc
    return w.model_copy(update={"identifier": str(ident)}), ident


def catalog(lib: Library, identifiers: list[PaperIdentifier]) -> dict[str, dict[str, Any]]:
    """Bulk resolution, keyed by normalized request (including version). No body access."""
    if not identifiers:
        return {}
    values = [[str(i), i.namespace.value, i.value, i.version] for i in identifiers]
    with lib.registry.read() as db:
        rows = db.execute(
            """SELECT j.value->>0 AS request,p.paper_id,p.title,p.year,p.first_public_date,
            json_extract(p.authors_json,'$[0]') AS author, p.authors_json!='[]' AS has_authors,
            length(trim(p.abstract))>0 AS has_abstract,
            (SELECT min(date) FROM paper_dates WHERE paper_id=p.paper_id AND kind='arxiv_version'
              AND detail=j.value->>3 AND i.namespace='arxiv') AS edition_date
            FROM json_each(?) j JOIN identifiers i ON i.namespace=j.value->>1 AND i.value=j.value->>2
            JOIN papers p ON p.paper_id=i.paper_id""",
            (json.dumps(values),),
        )
        return {x["request"]: dict(x) for x in rows}


def _check(work: Work, ident: PaperIdentifier, known: dict[str, Any], cutoff: str) -> Stored:
    require(ident.namespace != Namespace.LOCAL or known, "invalid_identifier")
    title = (known.get("title") or "").strip()
    require(work.title or title or ident.namespace == Namespace.ARXIV, "title_required")
    for day in (known.get("first_public_date"), known.get("edition_date")):
        require(not day or day <= cutoff, "outside_cutoff")
    if not known.get("first_public_date"):
        require(not known.get("year") or known["year"] <= int(cutoff[:4]), "outside_cutoff")
    # A catalog title for a paper need not describe an older pinned edition.
    if title and work.title and not ident.version and ident.namespace != Namespace.ARXIV:
        require(
            sources._plain(title) == sources._plain(work.title),
            "metadata_conflict",
        )
    hints = Work(identifier=work.identifier, title=title[:1000]) if title else None
    return Stored(**work.model_dump(), known=hints)


def excluded(c: Any, run: str) -> dict[str, str]:
    """The works a source's withdrawal keeps out of this task, each with its reason. The last word
    on a work counts."""
    last = {
        key: reason if kind == "source_withdrawn" else None
        for kind, key, reason in c.execute(
            "SELECT kind,json_extract(payload,'$.key'),json_extract(payload,'$.reason') "
            "FROM events WHERE run=? AND kind IN ('source_withdrawn','source_restored') "
            "ORDER BY rowid",
            (run,),
        )
    }
    return {key: reason for key, reason in last.items() if reason is not None}


def screen(lib: Library, run: str, groups: list[Group]) -> dict[str, Any]:
    """First compatible selection wins. Only validation errors are recoverable per item."""
    submitted = sum(len(g.items) for g in groups)
    require(0 < submitted <= 100, "invalid_batch")
    parsed = []
    exceptions = []
    for i, group in enumerate(groups):
        for j, raw in enumerate(group.items):
            try:
                work, ident = _parse(raw)
                parsed.append((i, j, work, ident, work.key()))
            except LibraryError as exc:
                exceptions.append(dict(group=i, item=j, outcome="rejected", code=exc.code))
    registered = repeat = 0
    with transaction(lib) as c:
        task = access(lib, c, run, "explore")
        require(task["local"], "local_required")
        records = catalog(lib, [x[3] for x in parsed])
        papers, marks = lib.registry.withdrawn_marks()
        # A withdrawn submission may still stand under another identifier. In this
        # case the source event is authoritative for this task, not a registry ban.
        withdrawn = excluded(c, run)
        previous = {
            row[0]: Stored.model_validate_json(row[1])
            for row in c.execute(
                "SELECT id,metadata FROM works WHERE run=? AND id IN (SELECT value FROM json_each(?))",
                (run, json.dumps([x[4] for x in parsed])),
            )
        }
        for i, j, work, ident, key in parsed:
            known = records.get(work.identifier, {})
            try:
                require(
                    key not in withdrawn
                    and (ident.namespace.value, ident.value) not in marks
                    and known.get("paper_id") not in papers,
                    "withdrawn",
                )
                cutoff = task["scope"].cutoff
                require(not work.year or work.year <= int(cutoff[:4]), "outside_cutoff")
                require(not work.published or work.published <= cutoff, "outside_cutoff")
                if key in previous:
                    require(compatible(previous[key], work), "metadata_conflict")
                    repeat += 1
                    exceptions.append(dict(group=i, item=j, outcome="repeat"))
                    continue
                stored = _check(work, ident, known, task["scope"].cutoff)
            except LibraryError as exc:
                error = dict(group=i, item=j, outcome="rejected", code=exc.code)
                if exc.code == "withdrawn" and key in previous:
                    error["previously_registered"] = True
                exceptions.append(error)
                continue
            group = groups[i]
            c.execute(
                "INSERT INTO works(run,id,metadata,reason,basis,local,paper) VALUES(?,?,?,?,?,?,?)",
                (
                    run,
                    key,
                    stored.model_dump_json(exclude_none=True),
                    group.reason,
                    group.basis,
                    int(bool(known)),
                    known.get("paper_id"),
                ),
            )
            previous[key] = stored
            log(c, run, "included", key=key, reason=group.reason, basis=group.basis)
            registered += 1
        if registered:
            c.execute("UPDATE runs SET epoch=epoch+? WHERE id=?", (registered, run))
    return dict(
        submitted=submitted,
        registered=registered,
        repeat=repeat,
        rejected=submitted - registered - repeat,
        exceptions=sorted(exceptions, key=lambda x: (x["group"], x["item"])),
    )
