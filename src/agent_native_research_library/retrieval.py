"""Local retrieval facade, plus bounded paper reading.

Each query is ranked several ways and only the ranks are fused (reciprocal rank fusion), since
the scores are not comparable:

* dense   : SPECTER3 vectors: the parsed PDF chunks in RAGFlow and, for papers, the
  title-and-abstract vectors of the local search index as well;
* lexical : BM25 over the local search index (``search_index``): titles and abstracts, parsed
  chunks, and the native text of the PDFs RAGFlow does not hold;
* text    : the full-text index of text snapshots (``text_index``).

SPECTER3 is asymmetric and RAGFlow v1.1.0's OpenAI-compatible embedding driver sends the query
exactly like a document (see reports/P0.md), so the instruction prefix is added *here*, once, in
the question of the RAGFlow leg, which asks for vector rank only. RAGFlow's term score only
reorders the vector candidates and adds none, so the lexical ranking is the local one.
"""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Callable, Iterable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from itertools import zip_longest
from typing import Any

from . import native_text, search_index, text_index
from . import outline as outlines
from .embedding.model import MODEL_ID, Role, prompt_for
from .errors import DEGRADABLE, LibraryMoved
from .identifiers import edition_order
from .labels import optional_task_label
from .library import Library, LibraryError
from .ragflow import DeadlineExhausted, RagflowError
from .registry import WITHDRAWN_PAPERS
from .schemas import ReadScope
from .security import redact

RRF_K = 10  # chosen on the benchmark queries; see reports/R1.md
RERANK_CANDIDATES = 64  # RAGFlow's default rerank_candidates_count (a per-request field)
MAX_CANDIDATES_PER_LEG = 100  # RAGFlow v1.1.0 refuses page_size above 100
# Passages kept per paper in a passage-level result. Chosen on the benchmark dev queries (5 vs 3: more
# exact-evidence passages found, 3.6 vs 4.7 distinct papers per top-10); see reports/P3.md.
PER_PAPER_CAP = 5
MATCHES_PER_PAPER = 3  # supporting passages shown under each paper in a paper-level result
PASSAGE_WEIGHTS = (0.5, 0.5, 1.0)  # BM25 weights of title, section and body
PAPER_WEIGHTS = (2.0, 1.0, 1.0)  # a title match says more about a paper than about a passage
NATIVE_EXPAND = 8  # versions one native passage expands to at most (shared bytes)


def dense_question(query: str) -> str:
    return prompt_for(Role.QUERY_PASSAGE) + query


def rrf(rankings: dict[str, dict[str, int]], k: int = RRF_K) -> dict[str, float]:
    """Reciprocal rank fusion: ``sum(1 / (k + rank))`` over the legs that ranked the item."""
    scores: dict[str, float] = {}
    for ranks in rankings.values():
        for key, rank in ranks.items():
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return scores


def _ranks(keys: Iterable[str]) -> dict[str, int]:
    """``{key: rank}`` of a ranked list, a repeated key at its first place."""
    return {key: rank for rank, key in enumerate(dict.fromkeys(keys), start=1)}


def chunk_page(chunk: dict[str, Any]) -> int | None:
    pos = chunk.get("positions") or []
    try:
        return int(pos[0][0]) if pos else None
    except (TypeError, ValueError, IndexError):
        return None


def search_local(
    lib: Library,
    query: str,
    *,
    top_k: int = 10,
    level: str = "passage",
    filters: dict[str, Any] | None = None,
    dataset: str | None = None,
    per_paper_cap: int | None = None,
    local_only: bool = False,
) -> dict[str, Any]:
    """Search the library. ``level="passage"`` ranks the text the library holds (parsed PDF
    chunks, text snapshots, native text of PDFs not yet parsed); ``level="paper"`` ranks papers,
    every one findable by its title and abstract, with or without full text. ``local_only``
    never contacts RAGFlow or the embedding service (lexical ranking only). A hit is a lead to
    read, not a read."""
    if not query.strip():
        raise LibraryError("invalid_query", "query is empty")
    if level not in ("passage", "paper"):
        raise LibraryError("invalid_level", "level must be 'passage' or 'paper'")
    top_k = max(1, min(top_k, 50))
    reg = lib.registry
    local_only = local_only or not lib.cfg.ragflow.enabled
    name = dataset or lib.cfg.ragflow.primary_dataset
    primary = name == lib.cfg.ragflow.primary_dataset
    if not primary and reg.get_dataset(name) is None:
        # a read-only tool must not create datasets (or adopt a foreign one by name)
        raise LibraryError("not_found", f"unknown dataset {name!r}")
    filters = filters or {}
    category = filters.get("source_kind")
    if category and category not in text_index.SOURCE_KINDS:
        raise LibraryError("invalid_argument", f"unknown source_kind {category!r}")
    if per_paper_cap is None:
        per_paper_cap = PER_PAPER_CAP if level == "passage" else MATCHES_PER_PAPER
    cand = min(MAX_CANDIDATES_PER_LEG, max(30, top_k * 4))
    restricted = any(filters.get(k) for k in ("paper_ids", "project", "source_kind"))
    legs: dict[str, Any] = {}

    # Explicit secondary datasets have no snapshot, native or title-and-abstract index.
    text_hits: list[dict[str, Any]] = []
    with reg.read() as c:
        c.execute("BEGIN")  # one snapshot of the scope, until this block ends
        docs = _documents(c, name, filters)
        eligible = _native_scope(c, filters) if primary else []
        papers = _paper_ids(c, filters) if primary else set()
        parsed = _indexed_versions(c, name) if lib.cfg.ragflow.enabled else set()
        text_in_scope = primary and text_index.in_scope(c, filters)
        known = c.execute("SELECT fingerprint_id FROM datasets WHERE name=?", (name,)).fetchone()
    terms = search_index.terms_of(query)
    if primary:
        text_hits, method = text_index.matches(
            lib,
            terms,
            filters,
            cand,
            per_version=max(1, per_paper_cap),
            allowed=papers if filters.get("cutoff") else None,
        )
        legs["text"] = {"status": "ok", "method": method, "count": len(text_hits)}

    versions: dict[str, list[tuple[str, str]]] = {}
    for digest, pid, vid in eligible:
        if vid not in parsed:
            versions.setdefault(digest, []).append((pid, vid))
    allowed = {
        "chunk": set(docs),
        "native": set(versions),
        "paper": papers if level == "paper" else set(),
    }
    limit = max(500 if level == "paper" else 200, top_k * 10)
    per_source = max(1, per_paper_cap)

    def ranking() -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, float], str | None]:
        """What ``search_index.lexical`` gives, and why there is nothing if so."""
        weights = PASSAGE_WEIGHTS if level == "passage" else PAPER_WEIGHTS
        try:
            found = search_index.lexical(
                lib, terms, allowed, limit=limit, per_source=per_source, weights=weights
            )
        except search_index.Unavailable as e:
            return [], {}, {}, e.reason
        return *found, None

    remote: dict[str, Future[Any]] = {}
    answers: dict[str, Any] = {}
    remote_error: Exception | None = None
    with ThreadPoolExecutor(2) as pool:  # the services answer while the local index is searched
        if local_only:
            legs["dense"] = {"status": "skipped", "reason": "local_only"}
        elif not docs:
            legs["dense"] = {
                "status": "skipped",
                "reason": "no indexed PDF documents match filters",
            }
        else:
            remote["dense"] = pool.submit(
                _dense, lib, query, name, docs, cand, restricted=restricted
            )
        if level == "paper" and primary:
            if local_only:
                legs["paper_vectors"] = {"status": "skipped", "reason": "local_only"}
            else:
                remote["paper_vectors"] = pool.submit(
                    _nearest, lib, query, papers, limit=max(MAX_CANDIDATES_PER_LEG, cand)
                )
        with search_index.changes(lib) as changed:
            rows, held, rarity, unavailable = ranking()
            wait(remote.values())
            if remote and changed():  # what was removed meanwhile must not be served
                rows, held, rarity, unavailable = ranking()
        if unavailable:
            legs["lexical"] = {"status": "unavailable", "reason": unavailable}
        for leg, asked in remote.items():
            try:
                answers[leg] = asked.result()
                legs[leg] = {"status": "ok"}
            except (LibraryError, RagflowError) as exc:
                if isinstance(exc, LibraryError) and exc.code not in DEGRADABLE:
                    raise
                remote_error = remote_error or exc
                legs[leg] = {"status": "error", "error": redact(str(exc))}
            except search_index.Unavailable as exc:
                legs[leg] = {"status": "unavailable", "reason": exc.reason}
    fingerprint_id = known["fingerprint_id"] if known else None
    dense_hits: list[dict[str, Any]] = []
    if "dense" in answers:
        fingerprint_id, dense_hits = answers["dense"]
        legs["dense"]["count"] = len(dense_hits)
    by_vector: list[tuple[str, float]] = []
    if "paper_vectors" in answers:
        by_vector, missing = answers["paper_vectors"]
        legs["paper_vectors"].update(count=len(by_vector), papers_without_vector=missing)

    lexical_hits: list[dict[str, Any]] = []
    lexical_papers: list[str] = []
    if "lexical" not in legs:
        # after the services answered, so that the check of the publications is the last word
        lexical_hits, lexical_papers, legs["lexical"] = _lexical(
            lib, name, rows, held, docs, versions, limit=limit, per_source=per_source
        )
        if level == "paper":
            legs["lexical"]["papers_not_indexed"] = len(papers - set(held["paper"]))
    if filters.get("cutoff") and level == "paper" and local_only:
        # A managed check can precede the first index build. Check missing paper
        # units in the registry before reporting a successful local zero.
        missing_papers = papers.difference(held.get("paper", {}))
        if missing_papers:
            wanted = set(terms)
            with reg.read() as c:
                fallback = {
                    pid: score
                    for pid, title, abstract in c.execute(
                        "SELECT paper_id,title,abstract FROM papers WHERE paper_id IN "
                        "(SELECT value FROM json_each(?)) ORDER BY paper_id",
                        (json.dumps(sorted(missing_papers)),),
                    )
                    if (score := search_index.metadata_overlap(wanted, title or "", abstract or ""))
                }
            lexical_papers.extend(sorted(fallback, key=lambda p: -fallback[p]))
            legs["registry"] = dict(status="ok", method="registry_terms", count=len(fallback))
    if remote_error is not None and not (text_in_scope or search_index.searchable(lib, held)):
        # degrade only when a local corpus in scope exists; ownership and drift errors never do
        if isinstance(remote_error, RagflowError):
            raise LibraryError("ragflow_unavailable", redact(str(remote_error))) from remote_error
        raise remote_error
    note = None
    if remote_error is not None:
        note = (
            "Vector search unavailable; returning local matches (absence from these results is "
            "not absence from the library)."
        )

    ranked = {"dense": dense_hits, "lexical": lexical_hits, "text": text_hits}
    passages = _fused(ranked)
    if level == "passage":
        results = _passage_results(passages, top_k, per_paper_cap)
        found = len(results)
    else:
        by_paper_vector = [pid for pid, _ in by_vector]
        by_chunk_vector = list(dict.fromkeys(h["paper_id"] for h in dense_hits))
        ranks = {
            # A paper with no full text can only be in the title-and-abstract ranking, one
            # found through a passage maybe only in the other: take both lists in turn, so
            # that neither is penalised for missing from one.
            "dense": _ranks(
                p
                for pair in zip_longest(by_paper_vector, by_chunk_vector)
                for p in pair
                if p is not None
            ),
            "lexical": _ranks(lexical_papers),
            "text": _ranks(h["paper_id"] for h in text_hits),
        }
        results = _paper_results(ranks, passages, top_k, per_paper_cap)
        found = len(set().union(*ranks.values()))
    if not results and not local_only and legs["dense"]["status"] == "skipped":
        note = "no indexed documents match filters"
    out = _envelope(lib, name, fingerprint_id, query, level, results, legs, rarity, note=note)
    if level == "paper":
        out["truncated"] = found > len(results)  # more papers matched than top_k
    return out


def similar_papers(
    lib: Library, paper_id: str, *, top_k: int = 10, filters: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The library's papers closest to one paper by their title-and-abstract vectors."""
    pid = lib.resolve_paper_id(paper_id)
    paper = lib.registry.get_paper(pid)
    if paper is None:
        raise LibraryError("not_found", f"unknown paper {paper_id}")
    top_k = max(1, min(top_k, 50))
    filters = filters or {}
    with lib.registry.read() as c:
        allowed = _paper_ids(c, filters)
    try:
        own = search_index.vector_of(lib, pid)
        if own is None:
            raise LibraryError(
                "not_indexed",
                "this paper has no title/abstract vector yet: the worker adds it, or run "
                "`research-library search-index sync`",
            )
        near, missing = search_index.nearest(
            lib, own[0], own[1], allowed=allowed - {pid}, limit=top_k
        )
    except search_index.Unavailable as e:
        raise LibraryError("not_indexed", f"the search index is unavailable ({e.reason})") from e
    results = [{"paper_id": p, "score": round(s, 4), "matches": []} for p, s in near]
    env = _envelope(lib, lib.cfg.ragflow.primary_dataset, None, "", "paper", results, {}, {})
    return {
        "paper_id": pid,
        "title": paper.get("title"),
        "model": MODEL_ID,
        "method": "cosine of SPECTER3 title-and-abstract vectors",
        "papers_without_vector": missing,
        "results": env["results"],
    }


def _paper_filter(filters: dict[str, Any]) -> tuple[str, list[Any]]:
    """The scope a search filter selects, as a predicate over ``papers p`` (the same for every
    leg: a project means papers observed under it). Withdrawn papers are in no scope."""
    sql, args = f" AND p.paper_id NOT IN ({WITHDRAWN_PAPERS})", []
    if filters.get("cutoff"):
        sql += " AND coalesce(p.first_public_date,cast(p.year AS TEXT),'')<=?"
        args.append(filters["cutoff"])
    if filters.get("project"):
        sql += (
            " AND EXISTS (SELECT 1 FROM observations o WHERE o.paper_id=p.paper_id AND o.project=?)"
        )
        args.append(filters["project"])
    if filters.get("paper_ids"):
        pids = list(filters["paper_ids"])
        sql += f" AND p.paper_id IN ({','.join('?' for _ in pids)})"
        args.extend(pids)
    if filters.get("source_kind"):
        sql += " AND p.source_kind=?"
        args.append(filters["source_kind"])
    return sql, args


def _paper_ids(c: Any, filters: dict[str, Any]) -> set[str]:
    where, args = _paper_filter(filters)
    base = "SELECT p.paper_id FROM papers p WHERE 1=1"
    return {r[0] for r in c.execute(base + where, args)}  # noqa: S608 -- fixed predicates


def _documents(c: Any, dataset: str, filters: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """``{ragflow_doc_id: (paper_id, version_id)}`` of the indexed documents in scope."""
    where, args = _paper_filter(filters)
    base = (
        "SELECT d.ragflow_doc_id, v.paper_id, v.version_id FROM index_documents d "
        "JOIN versions v ON v.version_id=d.version_id JOIN papers p ON p.paper_id=v.paper_id "
        "WHERE d.dataset_name=? AND d.state='indexed' AND d.ragflow_doc_id IS NOT NULL"
    )
    rows = c.execute(base + where, [dataset, *args]).fetchall()  # noqa: S608 -- fixed predicates
    return {r[0]: (r[1], r[2]) for r in rows}


def _indexed_versions(c: Any, dataset: str) -> set[str]:
    """The versions the dataset holds: searched as their chunks, not as native text."""
    return {
        r[0]
        for r in c.execute(
            "SELECT version_id FROM index_documents WHERE dataset_name=? AND state='indexed'",
            (dataset,),
        )
    }


def _native_scope(c: Any, filters: dict[str, Any]) -> list[tuple[str, str, str]]:
    """``(digest, paper_id, version_id)`` of the archived PDFs a search may return from native
    text: one registry snapshot, the caller's filters applied, byte conflicts excluded."""
    where, args = _paper_filter(filters)
    base = (
        "SELECT v.digest, v.paper_id, v.version_id FROM versions v "
        "JOIN papers p ON p.paper_id=v.paper_id "
        "WHERE v.media_type='application/pdf' AND v.digest IS NOT NULL "
        "AND v.integrity != 'byte_conflict'"
    )
    rows = c.execute(base + where, args).fetchall()  # noqa: S608 -- fixed predicates
    return [(r[0], r[1], r[2]) for r in rows]


def _dense(
    lib: Library,
    query: str,
    name: str,
    docs: dict[str, tuple[str, str]],
    cand: int,
    *,
    restricted: bool,
) -> tuple[str | None, list[dict[str, Any]]]:
    """The fingerprint of the dataset, and the chunk vector ranking of RAGFlow among ``docs``."""
    dataset = lib.ensure_dataset(name)
    # RAGFlow refuses a window below the page size with code 102. A larger one only costs time in
    # the whole dataset; among a few documents its approximate search misses hits below 64.
    window = max(RERANK_CANDIDATES, cand) if restricted else cand
    data = lib.ragflow().retrieve(
        dense_question(query),
        [dataset["ragflow_id"]],
        page_size=cand,
        keywords_similarity_weight=0.0,
        document_ids=list(docs) if restricted else None,
        rerank_candidates_count=window,
    )
    hits: list[dict[str, Any]] = []
    for c in data.get("chunks") or []:
        doc = docs.get(c["document_id"])
        if doc is None:  # unknown to the registry or out of scope: never invent provenance
            continue
        rank = len(hits) + 1
        hits.append(
            {
                "chunk_id": c["id"],
                "paper_id": doc[0],
                "version_id": doc[1],
                "text": c.get("content", ""),
                "page": chunk_page(c),
                "section": None,
                "dataset": name,
                "model": MODEL_ID,
                "legs": {"dense": {"rank": rank, "similarity": c.get("vector_similarity")}},
            }
        )
    return dataset["fingerprint_id"], hits


def _nearest(
    lib: Library, query: str, papers: set[str], *, limit: int
) -> tuple[list[tuple[str, float]], int]:
    """The papers by their title-and-abstract vectors, as ``search_index.nearest`` gives them."""
    [vector], fingerprint = lib.encode([query], Role.QUERY_PAPER)
    return search_index.nearest(lib, vector, fingerprint, allowed=papers, limit=limit)


def _lexical(
    lib: Library,
    dataset: str,
    rows: list[dict[str, Any]],
    held: dict[str, dict[str, str]],
    docs: dict[str, tuple[str, str]],
    versions: dict[str, list[tuple[str, str]]],
    *,
    limit: int,
    per_source: int,
) -> tuple[list[dict[str, Any]], list[str], dict[str, Any]]:
    """What is served of the units that ``search_index.lexical`` ranked: passage hits, the papers
    in rank order (all kinds of units), and the report of this leg. ``versions``: the ``(paper,
    version)`` pairs of each native digest. Native passages are read from the native cache and
    checked; a stale or damaged one is neither served, counted for its paper, nor counted against
    ``limit`` or ``per_source``."""
    found: list[tuple[str, dict[str, Any] | None]] = []  # (paper, passage) in BM25 order
    winners: dict[str, native_text.NativeText | None] = {}
    stale: list[str] = []  # the digest of each native unit no longer served
    unreadable: set[tuple[str, int]] = set()  # (digest, page)
    per_native: dict[str, int] = {}
    rank = taken = 0
    for row in rows:
        if taken >= limit:
            break
        if row["kind"] == "native":
            if per_native.get(row["key"], 0) >= per_source:
                continue
        else:
            taken += 1
        if row["kind"] == "paper":
            found.append((row["key"], None))
            continue
        if row["kind"] == "chunk":
            pid, vid = docs[row["key"]]
            rank += 1
            found.append(
                (
                    pid,
                    {
                        "chunk_id": row["chunk_id"],
                        "paper_id": pid,
                        "version_id": vid,
                        "text": row["body"],
                        "page": row["page"],
                        "section": row["section"],
                        "dataset": dataset,
                        "model": MODEL_ID,
                        "legs": {"lexical": {"rank": rank}},
                    },
                )
            )
            continue
        where = (row["key"], row["page"])
        passage = None
        if where not in unreadable:
            passage = search_index.native_passage(lib, row, winners)
        if passage is None:
            unreadable.add(where)
            stale.append(row["key"])
            continue
        per_native[row["key"]] = per_native.get(row["key"], 0) + 1
        taken += 1
        rank += 1
        for pid, vid in sorted(set(versions[row["key"]]))[:NATIVE_EXPAND]:
            found.append(
                (
                    pid,
                    {
                        "chunk_id": f"native:{vid}:{row['page']}:{row['start']}",
                        "paper_id": pid,
                        "version_id": vid,
                        "page": row["page"],
                        "section": None,
                        "offset": row["start"],
                        "text_source": "native",
                        "digest": row["key"],
                        **passage,
                        "dataset": None,
                        "model": None,
                        "legs": {"lexical": {"rank": rank}},
                    },
                )
            )
    # a withdrawal may have come while pages were read: serve only what is still published
    digests = {h["digest"] for _, h in found if h and "digest" in h}
    current = {d: search_index.publication_of(lib, d) for d in digests}
    hits: list[dict[str, Any]] = []
    ranked_papers: list[str] = []
    for pid, hit in found:
        if hit is not None:
            digest = hit.pop("digest", None)
            if digest is not None and current[digest] != hit["publication"]:
                stale.append(digest)
                continue
            hits.append(hit)
        ranked_papers.append(pid)
    return (
        hits,
        ranked_papers,
        {
            "status": "ok",
            "method": "bm25",
            "count": len(hits),
            "stale": len(stale),
            "documents_without_chunks": len(docs) - len(held["chunk"]),
            "pdfs_without_text": len((set(versions) - set(held["native"])) | set(stale)),
        },
    )


def _fused(ranked: dict[str, list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """One list of passages from the legs' hits, by the fusion of their ranks."""
    merged: dict[str, dict[str, Any]] = {}
    ranks: dict[str, dict[str, int]] = {leg: {} for leg in ranked}
    for leg, hits in ranked.items():
        for position, hit in enumerate(hits, start=1):
            key = hit["chunk_id"]
            rank = hit["legs"].get(leg, {}).get("rank", position)
            ranks[leg][key] = rank
            kept = merged.setdefault(key, hit)
            if kept is not hit:
                kept["legs"].update(hit["legs"])
                kept["section"] = kept["section"] or hit["section"]
    scores = rrf(ranks)
    for key, hit in merged.items():
        hit["score"] = round(scores[key], 5)
    return sorted(
        merged.values(),
        key=lambda h: (
            -h["score"],
            ranks.get("dense", {}).get(h["chunk_id"], 10**6),
            h["chunk_id"],
        ),
    )


def _passage_results(
    passages: list[dict[str, Any]], top_k: int, per_paper_cap: int
) -> list[dict[str, Any]]:
    """The best ``top_k`` passages, at most ``per_paper_cap`` of one paper."""
    per: dict[str, int] = {}
    kept = []
    for m in passages:
        if per.get(m["paper_id"], 0) >= per_paper_cap:
            continue
        per[m["paper_id"]] = per.get(m["paper_id"], 0) + 1
        kept.append(m)
        if len(kept) >= top_k:
            break
    return kept


def _paper_results(
    ranks: dict[str, dict[str, int]],
    passages: list[dict[str, Any]],
    top_k: int,
    per_paper_cap: int,
) -> list[dict[str, Any]]:
    """The best ``top_k`` papers by the fusion of the paper rankings, each with its best
    passages (none for a paper found by title and abstract alone)."""
    scores = rrf(ranks)
    order = sorted(scores, key=lambda p: (-scores[p], ranks["dense"].get(p, 10**6), p))[:top_k]
    matches: dict[str, list[dict[str, Any]]] = {pid: [] for pid in order}
    for m in passages:
        kept = matches.get(m["paper_id"])
        if kept is not None and len(kept) < per_paper_cap:
            kept.append(m)
    return [
        {
            "paper_id": pid,
            "score": round(scores[pid], 5),
            "legs": {leg: {"rank": r[pid]} for leg, r in ranks.items() if pid in r},
            "matches": matches[pid],
        }
        for pid in order
    ]


def _envelope(
    lib: Library,
    name: str,
    fingerprint_id: str | None,
    query: str,
    level: str,
    results: list[dict[str, Any]],
    legs: dict[str, Any],
    rarity: dict[str, float],
    *,
    note: str | None = None,
) -> dict[str, Any]:
    """Cut the excerpts and add the paper metadata to the results."""
    shown = [m for r in results for m in r.get("matches", [r])]
    unlabelled = [m["chunk_id"] for m in shown if m.get("dataset") and not m["section"]]
    sections = search_index.chunk_sections(lib, unlabelled) if unlabelled else {}
    with lib.registry.keep():
        papers = {
            pid: lib.registry.get_paper(pid) or {} for pid in {r["paper_id"] for r in results}
        }
    for r in results:
        paper = papers[r["paper_id"]]
        for m in r.get("matches", [r]):
            m["section"] = m.get("section") or sections.get(m["chunk_id"])
            m["text"] = search_index.excerpt(m["text"], rarity)
            if m.get("media_type") is None:
                version: dict[str, Any] = next(
                    (v for v in paper.get("versions", []) if v["version_id"] == m["version_id"]), {}
                )
                m.update(
                    media_type="application/pdf",
                    source_kind=paper.get("source_kind", "paper"),
                    source_url=version.get("source_url"),
                    version_label=version.get("version_label"),
                    locator=f"p. {m['page']}" if m["page"] else None,
                )
        r.update(
            source_kind=paper.get("source_kind", "paper"),
            title=paper.get("title"),
            identifiers=paper.get("identifiers"),
            year=paper.get("year"),
        )
        if "matches" in r:
            r["full_text_held"] = any(v.get("digest") for v in paper.get("versions", []))
            if not r["matches"]:
                r["abstract"] = search_index.excerpt(paper.get("abstract") or "", rarity)
    return {
        "query": query,
        "level": level,
        "dataset": name,
        "model": MODEL_ID if lib.cfg.ragflow.enabled else None,
        "fingerprint_id": fingerprint_id if lib.cfg.ragflow.enabled else None,
        "method": "reciprocal rank fusion of SPECTER3 vector and local BM25 ranks"
        if lib.cfg.ragflow.enabled
        else "local BM25 rank",
        "legs": legs,
        "results": results,
        "note": note,
    }


# -- reading ---------------------------------------------------------------------------------
def chunk_order(c: dict[str, Any]) -> tuple[int, int, int]:
    pos = c.get("positions") or []
    if pos:
        try:
            return (0, int(pos[0][0]), int(pos[0][3]))
        except (TypeError, ValueError, IndexError):
            pass
    return (1, 0, 0)


def indexed_document(lib: Library, version_id: str) -> dict[str, Any] | None:
    if not lib.cfg.ragflow.enabled:
        return None
    docs = [
        d for d in lib.registry.index_documents_for_version(version_id) if d["state"] == "indexed"
    ]
    return docs[-1] if docs else None


def fetch_chunks(
    lib: Library, doc: dict[str, Any], timeout: float | None = None
) -> tuple[list[dict[str, Any]], bool]:
    """All parsed chunks of one indexed document as ``(chunks, complete)``.

    ``complete`` is False unless the listing is provably complete (see ``_list_chunks``). Raises
    ``RagflowError`` when the index cannot be read. With ``timeout`` the whole listing is bounded
    in wall-clock time: each request streams its response under the absolute deadline and closes
    the connection when it expires (a trickling responder cannot extend it); the caller also
    waits for the listing thread at most that long, and a page that arrives after the deadline is
    discarded (``DeadlineExhausted``). The thread ends at the latest when its current read times
    out (at most the budget that was left when that request started)."""
    ds = lib.registry.get_dataset(doc["dataset_name"])
    if ds is None:
        raise RagflowError(f"dataset {doc['dataset_name']} is not registered", retryable=False)
    rf = lib.ragflow()
    if timeout is None:
        return _list_chunks(rf, ds, doc, None)
    deadline = time.monotonic() + timeout
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["result"] = _list_chunks(rf, ds, doc, deadline)
        except BaseException as e:  # noqa: BLE001 - handed to the caller
            box["error"] = e

    worker = threading.Thread(target=run, name="chunk-listing", daemon=True)
    worker.start()
    worker.join(max(0.0, deadline - time.monotonic()))
    if worker.is_alive() or time.monotonic() > deadline:
        raise DeadlineExhausted("chunk listing: deadline exhausted")
    if "error" in box:
        raise box["error"]
    return box["result"]


def _list_chunks(
    rf: Any, ds: dict[str, Any], doc: dict[str, Any], deadline: float | None
) -> tuple[list[dict[str, Any]], bool]:
    """Every page of one document's chunk listing, and whether it is provably complete: one
    stable total across pages, no empty page before that total, no repeated chunk id, and as
    many chunks as the total and the stored chunk count."""
    chunks: list[dict[str, Any]] = []
    totals: set[int] = set()
    ids: set[Any] = set()
    repeated = early_end = False
    pg = 1
    while True:
        extra: dict[str, Any] = {}
        if deadline is not None:
            left = deadline - time.monotonic()
            if left <= 0:
                raise DeadlineExhausted("chunk listing: deadline exhausted")
            extra["timeout"] = left
            extra["deadline"] = deadline
        batch, total = rf.list_chunks(
            ds["ragflow_id"], doc["ragflow_doc_id"], page=pg, page_size=100, **extra
        )
        if deadline is not None and time.monotonic() > deadline:
            raise DeadlineExhausted("chunk listing: a page arrived after the deadline")
        totals.add(int(total))
        if not batch:
            early_end = len(chunks) < int(total)
            break
        for ch in batch:
            cid = ch.get("id")
            if cid is not None:
                repeated = repeated or cid in ids
                ids.add(cid)
        chunks += batch
        if len(chunks) >= int(total) or repeated:  # a page served again: stop, incomplete
            break
        pg += 1
    expected = doc.get("chunk_count")
    complete = (
        len(totals) == 1
        and not repeated
        and not early_end
        and len(chunks) == next(iter(totals))
        and (expected is None or len(chunks) == int(expected))
    )
    return chunks, complete


TEXT_SOURCES = ("auto", "native", "index")
LAYOUT_NOTE = (
    "native PDF text of physical pages: columns, tables, formulas and figure labels may be out of "
    "order or incomplete. An indexed version also has its tables as Markdown and formulas as LaTeX "
    "(source=index), placed by the parser's own page positions: find them there by label and "
    "content, never by this page or offset. Cross-check decisive numbers, disagreements and "
    "ambiguous layout against another representation such as the pinned page image (pdf_path); "
    "report unresolved gaps"
)
OUTLINE_NOTE = (
    "navigation only: headings and captions found heuristically in the text (one can be missing "
    "or, rarely, wrong); nothing was recorded as read. Read the place before relying on it: an "
    "outline page is a physical PDF page (read it with source=native), a line a snapshot line"
)
GAP_RANGES = 20  # gap ranges an outline's coverage lists; ``gaps_more`` counts the rest


def read_paper(
    lib: Library,
    paper_id: str,
    *,
    version_id: str | None = None,
    page: int | None = None,
    max_chars: int = 8000,
    offset: int = 0,
    section: str | None = None,
    line_start: int | None = None,
    line_end: int | None = None,
    agent: str | None = None,
    project: str | None = None,
    task_id: str | None = None,
    record: bool = True,
    source: str = "auto",
    outline: bool = False,
) -> dict[str, Any]:
    """Return bounded text for a paper and say honestly what was (not) returned.

    ``read_scope`` is ``full_text`` only when the entire text was returned; otherwise
    ``sections`` (a page/window was returned). Nothing is ever marked read unless usable text was
    actually delivered.

    ``source`` (PDFs): ``native`` reads the local native text of a pinned version and never
    contacts RAGFlow; ``index`` reads the semantic index of the selected version (never another
    edition); ``auto`` (default) reads the index when the version is indexed, else its native
    text; with neither it returns the archived path.

    ``outline`` returns no text but the headings and figure/table/algorithm captions of the pinned
    version (``outline.py``): per physical page from the native text of a PDF, from ``page`` on;
    per line of a text snapshot, from ``line_start`` on; whole entries up to ``max_chars`` of JSON
    (a smaller budget than ``outline.WINDOW_MIN`` is refused), with where to continue. It locates
    what to read and is never recorded as a read."""
    reg = lib.registry
    task_id = optional_task_label(task_id)
    if source not in TEXT_SOURCES:
        raise LibraryError("invalid_argument", f"source must be one of {list(TEXT_SOURCES)}")
    if offset < 0:
        raise LibraryError("invalid_argument", "offset must be >= 0")
    if page is not None and page < 1:
        raise LibraryError("invalid_argument", "page must be >= 1")
    if outline:
        if not version_id:
            raise LibraryError("invalid_argument", "an outline needs version_id (pin the version)")
        if offset or section or line_end is not None:
            raise LibraryError(
                "invalid_argument",
                "an outline starts at page= (PDF) or line_start= (text snapshot); offset, "
                "section and line_end do not apply",
            )
        if line_start is not None and line_start < 1:
            raise LibraryError("invalid_argument", "line_start must be >= 1")
        if max_chars < outlines.WINDOW_MIN:
            raise LibraryError(
                "invalid_argument",
                f"an outline needs max_chars of at least {outlines.WINDOW_MIN} (one page's or "
                "line's entry must fit)",
            )
    paper_id = lib.resolve_paper_id(paper_id)  # accepts paper_id or any verified alias
    paper = reg.get_paper(paper_id)
    if paper is None:
        raise LibraryError("not_found", f"unknown paper {paper_id}")
    max_chars = max(200, min(max_chars, 50_000))
    versions = [v for v in paper["versions"] if v.get("digest")]
    if version_id:
        versions = [v for v in versions if v["version_id"] == version_id]
        if not versions:
            raise LibraryError("not_found", f"version {version_id} not archived for this paper")
    if not versions:
        return {
            "paper_id": paper_id,
            "text": None,
            "index_state": "none",
            "pdf_path": None,
            "read_scope": ReadScope.UNKNOWN.value,
            "note": "no archived full text for this paper (metadata only)",
        }
    v = edition_order(versions)[-1]
    d = indexed_document(lib, v["version_id"])
    reason = "pinned" if version_id else "latest_archived"
    if v["media_type"] in text_index.TEXT_TYPES:
        if page is not None or section:
            raise LibraryError(
                "invalid_argument", "use line_start/line_end or offset for a text snapshot"
            )
        if outline:
            return _snapshot_outline(lib, paper, v, reason, line_start, max_chars)
        out = text_index.read_snapshot(lib, v, line_start, line_end, offset, max_chars)
        out.update(source_kind=paper["source_kind"], text_source="text_snapshot")
        out["selection_reason"] = reason
        if record and out["text"]:
            _record_read(lib, out, project, agent, task_id)
        return out
    if line_start is not None or line_end is not None:
        raise LibraryError("invalid_argument", "line ranges apply to text snapshots")
    native = native_text.status(lib, v, verify=False)  # a native read verifies what it serves
    out = {
        "paper_id": paper_id,
        "media_type": "application/pdf",
        "source_kind": paper["source_kind"],
        "version_id": v["version_id"],
        "version_label": v.get("version_label"),
        "selection_reason": reason,
        "readiness": {
            "native": native["state"],
            "index": "disabled" if not lib.cfg.ragflow.enabled else "indexed" if d else v["state"],
        },
    }
    if not version_id:
        out["version_unpinned"] = True
    if outline:
        if source == "index":
            raise LibraryError(
                "invalid_argument", "an outline reads the native text (source native or auto)"
            )
        return _native_outline(lib, out, v, native, page, max_chars)
    if section:
        out["section_note"] = (
            "section selection is not available: the parser does not provide "
            "a reliable section mapping; use page= or offset="
        )
    if source == "native" and not version_id:
        raise LibraryError("invalid_argument", "a native read needs version_id (pin the version)")
    if source == "native" or (source == "auto" and d is None):
        return _native_read(
            lib, out, v, native, page, offset, max_chars, project, agent, task_id, record
        )
    if d is None:
        out.update(
            text=None,
            text_source=None,
            index_state=v["state"],
            pdf_path=v["path"],
            read_scope=ReadScope.UNKNOWN.value,
            note="the semantic index of this version is pending or unavailable (an indexed read "
            "never switches to another edition)",
        )
        return out
    try:
        all_chunks, complete = fetch_chunks(lib, d)
    except (LibraryError, RagflowError) as e:
        if isinstance(e, LibraryError) and e.code not in DEGRADABLE:
            raise
        # index lost, RAGFlow down or no key for it: the archived PDF is still authoritative
        out.update(
            text=None,
            text_source=None,
            index_state="unavailable",
            pdf_path=v["path"],
            read_scope=ReadScope.UNKNOWN.value,
            note=f"the semantic index could not be read ({redact(str(e))[:160]}); "
            "read the archived PDF directly, or pass version_id and source=native. "
            "`research-library reindex` rebuilds the index.",
        )
        return out
    all_chunks.sort(key=chunk_order)
    selected = all_chunks
    if page is not None:
        selected = [
            c for c in all_chunks if any(int(p[0]) == page for p in (c.get("positions") or []) if p)
        ]
    full = "\n\n".join(c.get("content", "") for c in selected)
    window = full[offset : offset + max_chars]
    truncated = offset > 0 or len(full) > offset + max_chars
    # full_text only if: no page filter, window starts at 0 and covers everything, and the
    # chunk list we paged through is complete (matches the count recorded at index time).
    whole = page is None and offset == 0 and len(window) == len(full) and complete
    pages = sorted({int(p[0]) for c in selected for p in (c.get("positions") or []) if p})
    scope = ReadScope.FULL_TEXT if whole else ReadScope.SECTIONS
    out.update(
        text=window,
        text_source="index",
        index_state="indexed",
        pdf_path=v["path"],
        read_scope=scope.value,
        coverage={
            "chars_returned": len(window),
            "chars_available": len(full),
            "offset": offset,
            "truncated": truncated,
            "chunks_available": len(all_chunks),
            "chunks_expected": d.get("chunk_count"),
            "chunk_list_complete": complete,
            "pages_in_selection": pages or None,
            "page_mapping": "from parser positions" if pages else "unknown",
        },
        locator=(f"page={page}" if page is not None else f"chars={offset}-{offset + len(window)}"),
    )
    if record and window:
        _record_read(lib, out, project, agent, task_id)
    return out


def _native_read(
    lib: Library,
    out: dict[str, Any],
    v: dict[str, Any],
    native: dict[str, Any],
    page: int | None,
    offset: int,
    max_chars: int,
    project: str | None,
    agent: str | None,
    task_id: str | None,
    record: bool,
) -> dict[str, Any]:
    """The native text of one version: page text from the cache, with physical page
    offsets and gaps. Only the pages that overlap the requested window are read (their sizes come
    from the manifest), each checked against its hash; an entry that fails is skipped for an
    intact one of another build. No usable text means no text and no read, never a simulated
    one."""

    def load(cand: native_text.NativeText) -> list[tuple[int, str | None, str | None, int | None]]:
        _page_in(cand, page)
        return _native_window(cand, page, offset, max_chars)

    text, pages, native = _intact(lib, v, native, load)
    out["readiness"]["native"] = native["state"]
    if text is None:
        out.update(
            text=None,
            text_source=None,
            native=native,
            reason=native.get("reason", "native_text_not_ready"),
            next_action=native.get("next_action"),
            pdf_path=v["path"],
            read_scope=ReadScope.UNKNOWN.value,
            note="no native text for this version yet (readiness tells about its index); "
            "read the archived PDF directly",
        )
        return out
    count = text.manifest["page_count"]
    chosen = [p for p in pages if page is None or p[0] == page]
    spans: list[dict[str, Any]] = []
    pos = 0
    for n, body, gap, size in chosen:
        if size is None:
            continue
        if spans:
            pos += 2
        spans.append({"page": n, "start": pos, "end": pos + size, "gap": gap, "body": body})
        pos += size
    total = pos
    end = min(total, offset + max_chars)
    in_window = [sp for sp in spans if sp["start"] < end and sp["end"] > offset]
    pieces: list[str] = []
    cursor = offset
    for sp in in_window:
        a, b = max(sp["start"], offset), min(sp["end"], end)
        if a > cursor:  # the separator between two pages
            pieces.append("\n\n"[: a - cursor])
        pieces.append(sp["body"][a - sp["start"] : b - sp["start"]])
        cursor = b
    if in_window and end > cursor:
        pieces.append("\n\n"[: end - cursor])
    window = "".join(pieces) if in_window else ""
    full_len = total
    usable = any(
        sp["gap"] in native_text.USABLE_GAPS
        and sp["body"][
            max(sp["start"], offset) - sp["start"] : min(sp["end"], end) - sp["start"]
        ].strip()
        for sp in in_window
    )
    gaps = [{"page": n, "reason": gap} for n, _, gap, _ in chosen if gap is not None]
    whole = (
        page is None
        and offset == 0
        and len(window) == full_len
        and not any(g for _, _, g, _ in pages)
    )
    scope = (
        ReadScope.FULL_TEXT
        if whole and usable
        else ReadScope.SECTIONS
        if usable
        else ReadScope.UNKNOWN
    )
    out.update(
        text=window,
        text_source="native",
        extraction=text.provenance(),
        native=native,
        pdf_path=v["path"],
        read_scope=scope.value,
        coverage={
            "chars_returned": len(window),
            "chars_available": full_len,
            "offset": offset,
            "truncated": offset > 0 or full_len > end,
            "page_count": count,
            "pages_in_selection": [s["page"] for s in in_window] or None,
            "page_offsets": [
                {
                    "page": s["page"],
                    "start": max(s["start"], offset) - offset,
                    "end": min(s["end"], end) - offset,
                }
                for s in in_window
            ],
            "gaps": gaps[: native_text.MAX_GAPS],
            **({"gaps_more": more} if (more := len(gaps) - native_text.MAX_GAPS) > 0 else {}),
            "page_mapping": "physical PDF pages (1-based)",
        },
        layout_note=LAYOUT_NOTE
        + (
            " OCR pages are machine transcriptions. Verify against the page image."
            if native.get("ocr_pages")
            else ""
        ),
        locator=(f"page={page}" if page is not None else f"chars={offset}-{end}"),
    )
    if not usable:
        out["note"] = (
            "no usable text in this selection (gap pages only); nothing was recorded as read"
        )
    if record and usable:
        _record_read(lib, out, project, agent, task_id)
    return out


def _page_in(text: native_text.NativeText, page: int | None) -> None:
    count = text.manifest["page_count"]
    if page is not None and page > count:
        raise LibraryError(
            "invalid_argument", f"page {page} is beyond the document ({count} pages)"
        )


def _intact(
    lib: Library,
    v: dict[str, Any],
    native: dict[str, Any],
    load: Callable[[native_text.NativeText], Any],
) -> tuple[native_text.NativeText | None, Any, dict[str, Any]]:
    """The first native entry of ``v`` that ``load`` reads intact (an entry that fails its hash
    check is skipped for one of another build), what it loaded, and the native status as served."""
    corrupt = False
    for cand in native_text.candidates(lib, v["digest"]):
        try:
            loaded = load(cand)
        except native_text.NativeCorrupt:
            corrupt = True
            continue
        return cand, loaded, _served(lib, v, native, cand, False)
    return None, None, _served(lib, v, native, None, corrupt)


def _served(
    lib: Library,
    v: dict[str, Any],
    native: dict[str, Any],
    text: native_text.NativeText | None,
    corrupt: bool,
) -> dict[str, Any]:
    """The native status as served: the entry actually used (maybe an intact one of another
    build), or why none could be. ``native`` is the cheap status taken before the entries were
    listed; when it said ready but none was found, the entry went away in between (a
    revocation) and the status is taken again."""
    if text is None:
        if corrupt:  # the job's diagnostics, never the build fields of an entry that failed
            return {
                **{k: native[k] for k in ("job_id", "job_state") if k in native},
                "state": "corrupt",
                "reason": "native_cache_corrupt",
                "next_action": "read the archived PDF; `research-library native backfill` (an "
                "operator step) rebuilds the native text",
            }
        if native["state"] != "ready":
            return native
        again = native_text.status(lib, v, verify=False)
        if again["state"] != "ready":
            return again
        return {  # ... and another arrived since: nothing was served either way
            "job_id": again.get("job_id"),
            "state": "missing",
            "reason": "native_cache_changed",
            "next_action": "read again (the native text changed during this read)",
        }
    served = {
        **{k: x for k, x in native.items() if k not in ("reason", "next_action")},
        "state": "ready",
        **text.provenance(),
    }
    if not text.current:
        served["next_action"] = "an earlier build is served; `research-library native backfill`"
    return served


def _native_outline(
    lib: Library,
    out: dict[str, Any],
    v: dict[str, Any],
    native: dict[str, Any],
    start: int | None,
    max_chars: int,
) -> dict[str, Any]:
    """The outline of one pinned PDF from its native text: every page is read (and checked
    against its hash) because the numbering is judged over the whole document; an entry that
    fails is skipped for an intact one of another build. Never recorded as a read."""

    def load(cand: native_text.NativeText) -> list[tuple[int, str | None, str | None]]:
        _page_in(cand, start)
        return [
            (
                p["page"],
                cand.page_text(p["page"]) if p["gap"] in native_text.USABLE_GAPS else None,
                p["gap"],
            )
            for p in cand.manifest["pages"]
        ]

    text, pages, native = _intact(lib, v, native, load)
    # an outline gives gaps per window (``coverage.gaps``), never the document's whole list
    native = {k: x for k, x in native.items() if not k.startswith("gap_pages")}
    out["readiness"]["native"] = native["state"]
    if text is None:
        out.update(
            outline=None,
            native=native,
            reason=native.get("reason", "native_text_not_ready"),
            next_action=native.get("next_action"),
            pdf_path=v["path"],
            read_scope=ReadScope.UNKNOWN.value,
            note="no native text for this version yet, so no outline",
        )
        return out
    count = text.manifest["page_count"]
    first = start or 1
    found = outlines.pages([(n, body) for n, body, _ in pages])
    shown, nxt = outlines.window(found.entries, "page", first, max_chars)
    examined = found.stop - 1 if found.stop else count  # the last page examined
    last = nxt - 1 if nxt else examined
    coverage: dict[str, Any] = {
        "page_count": count,
        "first_page": first,
        "last_page": last if last >= first else None,  # None: nothing from first_page examined
        "next_page": nxt,
        "truncated": nxt is not None,
        "gaps": [],
        "page_mapping": "physical PDF pages (1-based)",
    }
    if last >= first:
        coverage["gaps"], more = _gap_ranges(
            (n, g) for n, _, g in pages if g and first <= n <= last
        )
        if more:
            coverage["gaps_more"] = more
    if found.stop is not None:
        coverage.update(unexamined_from=found.stop, limit=found.limit)
    out.update(
        outline=shown,
        text_source="native_outline",
        native=native,
        pdf_path=v["path"],
        read_scope=ReadScope.UNKNOWN.value,
        coverage=coverage,
        note=_outline_note(found, "page"),
    )
    return out


def _gap_ranges(gaps: Iterable[tuple[int, str]]) -> tuple[list[dict[str, Any]], int]:
    """Runs of consecutive gap pages with one reason, the first ``GAP_RANGES`` of them, and how
    many more there are."""
    runs: list[dict[str, Any]] = []
    more = 0
    prev: tuple[int, str] | None = None
    for n, reason in gaps:
        if prev is not None and prev == (n - 1, reason):
            if not more:  # the run is the last one listed
                runs[-1]["last"] = n
        elif len(runs) < GAP_RANGES:
            runs.append({"first": n, "last": n, "reason": reason})
        else:
            more += 1
        prev = (n, reason)
    return runs, more


def _outline_note(found: outlines.Outline, unit: str) -> str:
    if found.stop is None:
        return OUTLINE_NOTE
    why = (
        f"it keeps at most {outlines.CANDIDATES_MAX} heading and caption candidates"
        if found.limit == "candidates"
        else f"it examines at most {outlines.LINES_MAX} lines"
    )
    return (
        f"{OUTLINE_NOTE}. The outline examined the text before {unit} {found.stop} only ({why}); "
        "search or read past it"
    )


def _snapshot_outline(
    lib: Library,
    paper: dict[str, Any],
    v: dict[str, Any],
    reason: str,
    start: int | None,
    max_chars: int,
) -> dict[str, Any]:
    """The outline of a text snapshot, per line. Never recorded as a read."""
    body = text_index.body(lib, v)
    count = body.count("\n") + 1
    first = start or 1
    if first > count:
        raise LibraryError(
            "invalid_argument", f"line {first} is beyond the snapshot ({count} lines)"
        )
    found = outlines.lines(body, markdown=v["media_type"] == "text/markdown")
    shown, nxt = outlines.window(found.entries, "line", first, max_chars)
    coverage: dict[str, Any] = {
        "line_count": count,
        "first_line": first,
        "next_line": nxt,
        "truncated": nxt is not None,
    }
    if found.stop is not None:
        coverage.update(unexamined_from=found.stop, limit=found.limit)
    return {
        "paper_id": v["paper_id"],
        "version_id": v["version_id"],
        "version_label": v["version_label"],
        "source_url": v["source_url"],
        "media_type": v["media_type"],
        "source_kind": paper["source_kind"],
        "selection_reason": reason,
        "outline": shown,
        "text_source": "text_snapshot_outline",
        "local_path": str(lib.archive.artifact_path(v["digest"], v["media_type"])),
        "read_scope": ReadScope.UNKNOWN.value,
        "coverage": coverage,
        "note": _outline_note(found, "line"),
    }


def _native_window(
    text: native_text.NativeText, page: int | None, offset: int, max_chars: int
) -> list[tuple[int, str | None, str | None, int | None]]:
    """``(page, text or None, gap, chars or None)`` for every page of the selection; the text is
    read (and verified) only for pages that overlap ``offset .. offset + max_chars``."""
    meta = [
        (p["page"], p.get("gap"), p.get("chars") if p.get("file") else None)
        for p in text.manifest["pages"]
        if page is None or p["page"] == page
    ]
    out: list[tuple[int, str | None, str | None, int | None]] = []
    pos = 0
    started = False
    end = offset + max_chars
    for n, gap, size in meta:
        if size is None:
            out.append((n, None, gap, None))
            continue
        if started:
            pos += 2
        started = True
        a, b = pos, pos + size
        body = text.page_text(n) if a < end and b > offset else None
        out.append((n, body if body is not None else "", gap, size))
        pos = b
    return out


def _record_read(
    lib: Library, out: dict[str, Any], project: str | None, agent: str | None, task_id: str | None
) -> None:
    try:
        lib.registry.record_observation(
            f"read:{uuid.uuid4().hex}",
            action="read",
            read_scope=out["read_scope"],
            paper_id=out["paper_id"],
            version_id=out["version_id"],
            project=project,
            agent=agent,
            task_id=task_id,
            locator=out["locator"],
        )
    except LibraryMoved as e:
        out["read_not_recorded"] = e.message
