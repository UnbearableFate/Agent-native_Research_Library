"""Managed local discovery. Metadata-only paths never call full-text retrieval."""

import json
from sqlite3 import Connection, Row
from typing import Any
from urllib.parse import urlsplit

from .. import search_index
from ..autonomy import digest, require
from ..config import _is_loopback_host
from ..embedding.model import Role
from ..errors import DEGRADABLE, LibraryError
from ..identifiers import InvalidIdentifier, identity_key, parse_identifier
from ..library import Library
from ..registry import WITHDRAWN_PAPERS
from ..retrieval import rrf, search_local
from ..schemas import utcnow
from ..text_index import _terms
from .ledger import access, log, transaction

PAGE_BYTES = 24 * 1024
# YYYY and YYYY-MM are prefixes of dates within their period. Keep uncertain dates,
# including undated holdings, rather than claiming more precision than the source.
ELIGIBLE = (
    f"paper_id NOT IN ({WITHDRAWN_PAPERS}) AND coalesce(first_public_date,cast(year AS TEXT),'')<=?"
)


def _cursor(run: str, terms: list[str], pid: str) -> str:
    return digest(["exact", run, terms, pid])[:24] + ":" + pid


def _marked(text: str, phrase: str) -> str | None:
    """A normalized matching fragment. Match fields separately, never across their boundary."""
    words = " " + " ".join(_terms(text)) + " "
    start = words.find(phrase)
    if start < 0:
        return None
    return words[max(0, start - 50) : start + 180].strip()


def _vectors(
    lib: Library, query: str, allowed: set[str], top_k: int, legs: dict[str, Any]
) -> list[str]:
    if not allowed:
        legs["paper_vectors"] = dict(status="skipped", reason="no_current_local_vectors")
        return []
    try:
        [vector], fingerprint = lib.encode([query], Role.QUERY_PAPER)
        hits, missing = search_index.nearest(
            lib, vector, fingerprint, allowed=allowed, limit=top_k + 1
        )
        legs["paper_vectors"] = dict(status="ok", count=len(hits), missing=missing)
        return [pid for pid, _ in hits]
    except LibraryError as exc:
        if exc.code not in DEGRADABLE:
            raise
        legs["paper_vectors"] = dict(status="unavailable", reason=exc.code)
    except search_index.Unavailable as exc:
        legs["paper_vectors"] = dict(status="unavailable", reason=exc.reason)
    return []


def _candidates(
    lib: Library,
    db: Connection,
    query: str,
    terms: list[str],
    cutoff: str,
    after: str,
    limit: int,
    *,
    exact: bool,
    report: dict[str, Any],
) -> list[str]:
    # Managed local checks never send a query to a remote endpoint. Only encode a
    # Prefill suggestion query for current document vectors in an enabled local stack.
    vectors = (
        not exact
        and lib.cfg.ragflow.enabled
        and _is_loopback_host(urlsplit(lib.cfg.embedding.base_url).hostname or "")
    )
    coverage = report["coverage"]
    try:
        hits, stamps, embedded = search_index.paper_matches(
            lib, terms, exact=exact, vectors=vectors
        )
    except search_index.Unavailable as exc:
        hits, stamps, embedded = [], {}, {}
        coverage.update(source="registry", gaps=[exc.reason])
    phrase = " " + " ".join(terms) + " "
    matches, wanted = set(hits), set(terms)
    current, allowed = set(), set()
    missing = 0
    exact_ids: list[str] = []
    fallback: dict[str, int] = {}
    for pid, title, abstract in db.execute(
        f"SELECT paper_id,title,abstract FROM papers WHERE {ELIGIBLE} "  # noqa: S608 - constant
        "AND paper_id>? ORDER BY paper_id",
        (cutoff, after),
    ):
        title, abstract = (title or "").strip(), (abstract or "").strip()
        fresh = stamps.get(pid) == search_index._stamp(title, abstract)
        if not fresh:
            missing += 1
        if exact:
            if (not fresh or pid in matches) and (
                _marked(title, phrase) is not None or _marked(abstract, phrase) is not None
            ):
                exact_ids.append(pid)
                if len(exact_ids) > limit:
                    break
            continue
        if fresh:
            current.add(pid)
        else:
            # A lagging index is not absence. Give unindexed lexical matches a
            # separate rank rather than comparing term counts with BM25 scores.
            score = search_index.metadata_overlap(wanted, title, abstract)
            if score:
                fallback[pid] = score
        if pid in embedded and embedded[pid] == search_index._stamp(
            search_index.PAPER_FORMAT, title, abstract
        ):
            allowed.add(pid)
    if missing and coverage["source"] != "registry":
        coverage.update(source="paper_index+registry", gaps=["paper_index_lag"])
    if exact:
        return exact_ids
    lexical = [pid for pid in hits if pid in current]
    legs = report["legs"] = dict(
        lexical=dict(
            status="ok",
            method="bm25" if not missing else "bm25+registry_terms",
            papers_not_indexed=missing,
        )
    )
    # The SELECT above is finished. In ranked mode no transaction spans encoding;
    # projection takes a new snapshot and filters any intervening withdrawals.
    dense = _vectors(lib, query, allowed, limit, legs)
    vector_leg = legs["paper_vectors"]
    if vector_leg["status"] != "ok":
        coverage["gaps"].append(vector_leg["reason"])
    else:
        vector_leg["papers_without_vector"] = (
            len(current) + missing - len(allowed) + vector_leg.pop("missing")
        )
        if vector_leg["papers_without_vector"]:
            coverage["gaps"].append("partial_paper_vectors")
    rankings = {
        "lexical": lexical,
        "registry": sorted(fallback, key=lambda p: -fallback[p]),
        "vectors": dense,
    }
    scores = rrf({k: {pid: i for i, pid in enumerate(ids, 1)} for k, ids in rankings.items()})
    return sorted(scores, key=lambda p: -scores[p])[: limit + 1]


def _project(
    db: Connection,
    ids: list[str],
    registered: list[Row],
    terms: list[str],
    exact: bool,
    cutoff: str,
) -> list[dict[str, Any]]:
    in_run = {paper for paper, _ in registered if paper}
    selected = {identity_key(parse_identifier(ident)) for _, ident in registered}
    identifiers: dict[str, str] = {}
    wanted = json.dumps(ids)
    for pid, namespace, value in db.execute(
        "SELECT paper_id,namespace,value FROM identifiers WHERE paper_id IN (SELECT value FROM json_each(?)) "
        "ORDER BY CASE namespace WHEN 'arxiv' THEN 1 WHEN 'doi' THEN 2 WHEN 'openreview' THEN 3 "
        "WHEN 'local' THEN 4 ELSE 5 END, id",
        (wanted,),
    ):
        raw = f"{namespace}:{value}"
        if raw in selected:
            in_run.add(pid)
        try:
            if str(parse_identifier(raw)) == raw:
                identifiers.setdefault(pid, raw)
        except InvalidIdentifier:
            continue
    phrase = " " + " ".join(terms) + " "
    rows = []
    for pid, title, year, abstract, held in db.execute(
        "SELECT p.paper_id,title,year,abstract,EXISTS (SELECT 1 FROM versions v "  # noqa: S608 - constant
        "WHERE v.paper_id=p.paper_id AND digest IS NOT NULL) FROM json_each(?) j "
        f"JOIN papers p ON p.paper_id=j.value WHERE {ELIGIBLE} ORDER BY j.key",
        (wanted, cutoff),
    ):
        row = dict(
            paper_id=pid,
            identifier=identifiers.get(pid),
            title=title,
            year=year,
            has_file=bool(held),
            in_run=pid in in_run,
        )
        if not row["identifier"]:
            row["unresolved"] = True
        if title and len(title) > 500:
            row.update(title=title[:500], title_truncated=True)
        if exact:
            if not _marked(row["title"] or "", phrase):
                row["fragment"] = _marked(title or "", phrase) or _marked(abstract or "", phrase)
        elif abstract:
            row["fragment"] = search_index.excerpt(abstract, dict.fromkeys(terms, 1.0), limit=230)
        rows.append(row)
    return rows


def _bounded(items: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    remaining = PAGE_BYTES - 2
    for item in items[:limit]:
        size = len(json.dumps(item).encode()) + 2
        if size > remaining:
            if not rows:  # oversized full-text result: navigate by paper ID, not a cut identifier
                rows.append(dict(paper_id=item["paper_id"], compact=True))
            break
        rows.append(item)
        remaining -= size
    return rows


def local(
    lib: Library,
    run: str,
    query: str,
    top_k: int | None = None,
    *,
    mode: str | None = None,
    after: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    with transaction(lib) as c:
        scope = access(lib, c, run, "explore")["scope"]
        prefill = scope.workflow == "research-prefill"
        if mode is None:
            mode = "exact" if prefill else "ranked"
        require(mode in ("exact", "ranked"), "invalid_mode")
        exact = mode == "exact"
        terms = list(_terms(query)) if exact else search_index.terms_of(query)
        require(terms, "invalid_query")
        require(top_k is None if exact else after is None and limit is None, "invalid_page")
        size = (50 if limit is None else limit) if exact else (10 if top_k is None else top_k)
        require(type(size) is int and 1 <= size <= (100 if exact else 50), "invalid_page")
        boundary = ""
        if after is not None:
            require(isinstance(after, str), "invalid_cursor")
            boundary = after.partition(":")[2]
            require(boundary and after == _cursor(run, terms, boundary), "invalid_cursor")
        registered = (
            c.execute(
                "SELECT paper,json_extract(metadata,'$.identifier') FROM works WHERE run=?", (run,)
            ).fetchall()
            if prefill or exact
            else []
        )
    coverage = dict(source="paper_index", as_of=utcnow(), gaps=[], cutoff=scope.cutoff)
    report: dict[str, Any] = dict(mode=mode, coverage=coverage)
    if prefill or exact:
        report["scope"] = "metadata_only"
        with lib.registry.read() as db:
            if exact:
                db.execute("BEGIN")
            ids = _candidates(
                lib, db, query, terms, scope.cutoff, boundary, size, exact=exact, report=report
            )
            if not exact:
                db.execute("BEGIN")
            items = _project(db, ids, registered, terms, exact, scope.cutoff)
    else:
        report.update(
            search_local(
                lib,
                query,
                local_only=True,
                level="paper",
                top_k=size,
                filters={"cutoff": scope.cutoff},
            )
        )
        report.pop("query", None)  # the request is logged; don't echo an unbounded input
        coverage.update(source="search_local")
        lexical = report["legs"]["lexical"]
        if lexical["status"] != "ok":
            coverage["gaps"].append(lexical["reason"])
        elif lexical["papers_not_indexed"]:
            coverage["gaps"].append("paper_index_lag")
        items = report["results"]
    rows = report["results"] = _bounded(items, size)
    if exact:
        coverage.update(live="New or edited matches behind the cursor require a fresh pass.")
        report["next_after"] = (
            _cursor(run, terms, rows[-1]["paper_id"]) if len(rows) < len(items) else None
        )
    else:
        report["truncated"] = (
            report.get("truncated", False)
            or len(rows) < len(items)
            or any(row.get("compact") for row in rows)
        )
    with transaction(lib) as c:
        access(lib, c, run, "explore")
        c.execute("UPDATE runs SET local=1 WHERE id=?", (run,))
        log(
            c,
            run,
            "local",
            query=query,
            mode=mode,
            after=after,
            limit=size,
            shown=len(rows),
            next_after=report.get("next_after"),
            coverage=coverage,
        )
    return report
