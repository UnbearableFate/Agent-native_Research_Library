"""Local retrieval facade over RAGFlow, plus bounded paper reading.

SPECTER3 is asymmetric and RAGFlow v1.1.0's OpenAI-compatible embedding driver sends the
query exactly like a document (see reports/P0.md), so the instruction prefix is added *here*,
once, in the question that goes to the dense leg. To keep that prefix out of lexical scoring
we run two RAGFlow calls and fuse them with reciprocal rank fusion:

* dense leg   : question = ``Instruct: ...\\nQuery: <q>``, lexical weight 0
* lexical leg : question = ``<q>`` (raw),                lexical weight 1

Scores from the legs are not comparable, so only ranks are fused. Every result reports which
leg(s) found it, the dataset and the model.
"""

from __future__ import annotations

import uuid
from typing import Any

from .embedding.model import MODEL_ID, Role, prompt_for
from .errors import LibraryMoved
from .ledger import optional_task_label
from .library import Library, LibraryError
from .ragflow import RagflowError
from .schemas import ReadScope
from .security import redact

RRF_K = 60
RERANK_CANDIDATES = 64  # RAGFlow's default rerank_candidates_count (a per-request field)
MAX_CANDIDATES_PER_LEG = 100  # RAGFlow v1.1.0 refuses page_size above 100
# Passages kept per paper in a passage-level result. Chosen on the benchmark dev queries (5 vs 3: more
# exact-evidence passages found, 3.6 vs 4.7 distinct papers per top-10); see reports/P3.md.
PER_PAPER_CAP = 5
MATCHES_PER_PAPER = 3  # supporting passages shown under each paper in a paper-level result
MAX_EXCERPT_CHARS = 700


def dense_question(query: str) -> str:
    return prompt_for(Role.QUERY_PASSAGE) + query


def rrf(rankings: dict[str, list[str]], k: int = RRF_K) -> dict[str, float]:
    """Reciprocal rank fusion: ``sum(1 / (k + rank))`` over the legs that returned the item."""
    scores: dict[str, float] = {}
    for ranked in rankings.values():
        for rank, key in enumerate(ranked, start=1):
            scores[key] = scores.get(key, 0.0) + 1.0 / (k + rank)
    return scores


def _page(chunk: dict[str, Any]) -> int | None:
    pos = chunk.get("positions") or []
    try:
        return int(pos[0][0]) if pos else None
    except (TypeError, ValueError, IndexError):
        return None


def _excerpt(text: str, limit: int = MAX_EXCERPT_CHARS) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " …"


def search_local(
    lib: Library,
    query: str,
    *,
    top_k: int = 10,
    level: str = "passage",
    filters: dict[str, Any] | None = None,
    dataset: str | None = None,
    per_paper_cap: int | None = None,
) -> dict[str, Any]:
    if not query.strip():
        raise LibraryError("invalid_query", "query is empty")
    if level not in ("passage", "paper"):
        raise LibraryError("invalid_level", "level must be 'passage' or 'paper'")
    top_k = max(1, min(top_k, 50))
    reg = lib.registry
    name = dataset or lib.cfg.ragflow.primary_dataset
    if name != lib.cfg.ragflow.primary_dataset and reg.get_dataset(name) is None:
        # a read-only tool must not create datasets (or adopt a foreign one by name)
        raise LibraryError("not_found", f"unknown dataset {name!r}")
    ds = lib.ensure_dataset(name)  # verifies model/parser fingerprint: no silent mismatch
    filters = filters or {}

    doc_ids: list[str] | None = None
    if filters.get("paper_ids") or filters.get("project"):
        doc_ids = _doc_ids_for(lib, name, filters)
        if not doc_ids:
            return _envelope(
                lib, name, ds, query, level, [], {}, note="no indexed documents match filters"
            )

    # RAGFlow rejects page * page_size above the request's rerank_candidates_count (default 64)
    # with code 102, so a deeper request (top_k > 16) used to fail BOTH legs. Ask for the depth we
    # need and raise the window to match; the API caps page_size at 100.
    cand = min(MAX_CANDIDATES_PER_LEG, max(30, top_k * 4))
    window = cand if cand > RERANK_CANDIDATES else None
    rf = lib.ragflow()
    legs: dict[str, dict[str, Any]] = {}
    ranked: dict[str, list[str]] = {}
    chunks: dict[str, dict[str, Any]] = {}
    for leg, question, weight in (("dense", dense_question(query), 0.0), ("lexical", query, 1.0)):
        try:
            data = rf.retrieve(
                question,
                [ds["ragflow_id"]],
                page_size=cand,
                keywords_similarity_weight=weight,
                document_ids=doc_ids,
                rerank_candidates_count=window,
            )
        except RagflowError as e:
            legs[leg] = {"status": "error", "error": str(e)}
            continue
        got = data.get("chunks") or []
        ranked[leg] = [c["id"] for c in got]
        legs[leg] = {"status": "ok", "count": len(got), "weight_lexical": weight}
        for c in got:
            entry = chunks.setdefault(c["id"], {"chunk": c, "legs": {}})
            entry["legs"][leg] = {
                "rank": ranked[leg].index(c["id"]) + 1,
                "vector_similarity": c.get("vector_similarity"),
                "term_similarity": c.get("term_similarity"),
            }
    if not ranked:
        raise LibraryError(
            "ragflow_unavailable",
            "both retrieval legs failed: " + "; ".join(str(v.get("error")) for v in legs.values()),
        )
    fused = rrf(ranked)

    matches: list[dict[str, Any]] = []
    for cid, score in sorted(fused.items(), key=lambda kv: -kv[1]):
        c = chunks[cid]["chunk"]
        row = reg.index_document_by_remote(name, c["document_id"])
        if row is None:  # remote document unknown to the registry (stray): never invent provenance
            continue
        matches.append(
            {
                "chunk_id": cid,
                "text": _excerpt(c.get("content", "")),
                "page": _page(c),
                "section": None,  # parser gives no reliable section mapping: report unknown
                "score": round(score, 5),
                "legs": chunks[cid]["legs"],
                "paper_id": row["paper_id"],
                "version_id": row["version_id"],
                "dataset": name,
                "model": MODEL_ID,
            }
        )
    return _envelope(
        lib, name, ds, query, level, matches, legs, top_k=top_k, per_paper_cap=per_paper_cap
    )


def _doc_ids_for(lib: Library, dataset: str, filters: dict[str, Any]) -> list[str]:
    reg = lib.registry
    paper_ids = set(filters.get("paper_ids") or [])
    if filters.get("project"):
        with reg.read() as c:
            rows = c.execute(
                "SELECT DISTINCT paper_id FROM observations WHERE project=? AND "
                "paper_id IS NOT NULL",
                (filters["project"],),
            ).fetchall()
        proj = {r["paper_id"] for r in rows}
        paper_ids = proj if not paper_ids else paper_ids & proj
    out: list[str] = []
    for pid in paper_ids:
        for v in reg.versions_of(pid):
            for d in reg.index_documents_for_version(v["version_id"]):
                if d["dataset_name"] == dataset and d["state"] == "indexed" and d["ragflow_doc_id"]:
                    out.append(d["ragflow_doc_id"])
    return out


def _envelope(
    lib: Library,
    name: str,
    ds: dict[str, Any],
    query: str,
    level: str,
    matches: list[dict[str, Any]],
    legs: dict[str, Any],
    *,
    top_k: int = 10,
    per_paper_cap: int | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    reg = lib.registry
    if per_paper_cap is None:
        per_paper_cap = PER_PAPER_CAP if level == "passage" else MATCHES_PER_PAPER
    if level == "passage":
        # Cap hits per paper so one paper cannot crowd out the rest.
        per: dict[str, int] = {}
        kept = []
        for m in matches:
            if per.get(m["paper_id"], 0) >= per_paper_cap:
                continue
            per[m["paper_id"]] = per.get(m["paper_id"], 0) + 1
            kept.append(m)
            if len(kept) >= top_k:
                break
        results: list[dict[str, Any]] = kept
    else:
        grouped: dict[str, dict[str, Any]] = {}
        for m in matches:
            g = grouped.setdefault(
                m["paper_id"], {"paper_id": m["paper_id"], "score": m["score"], "matches": []}
            )
            if len(g["matches"]) < per_paper_cap:
                g["matches"].append(m)
        results = sorted(grouped.values(), key=lambda g: -g["score"])[:top_k]
    for r in results:
        pid = r["paper_id"]
        paper = reg.get_paper(pid) or {}
        r.update(
            title=paper.get("title"), identifiers=paper.get("identifiers"), year=paper.get("year")
        )
    return {
        "query": query,
        "level": level,
        "dataset": name,
        "model": MODEL_ID,
        "fingerprint_id": ds["fingerprint_id"],
        "method": "dense(prompted query, lexical_weight=0) + lexical(raw query, weight=1) via RRF(k=60)",
        "legs": legs,
        "results": results,
        "note": note,
    }


# -- reading ---------------------------------------------------------------------------------
def _chunk_sort_key(c: dict[str, Any]) -> tuple[int, int, int]:
    pos = c.get("positions") or []
    if pos:
        try:
            return (0, int(pos[0][0]), int(pos[0][3]))
        except (TypeError, ValueError, IndexError):
            pass
    return (1, 0, 0)


def indexed_documents(
    lib: Library, versions: list[dict[str, Any]]
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """``(version, index document)`` pairs whose document is fully indexed, in version order.

    The last pair is what ``read_paper`` reads by default; anything that must quote the same text
    (novelty evidence) picks its version the same way."""
    return [
        (v, d)
        for v in versions
        for d in lib.registry.index_documents_for_version(v["version_id"])
        if d["state"] == "indexed"
    ]


def fetch_chunks(lib: Library, doc: dict[str, Any]) -> tuple[list[dict[str, Any]], bool]:
    """All parsed chunks of one indexed document as ``(chunks, complete)``.

    ``complete`` is False when RAGFlow returned fewer chunks than were indexed. Raises
    ``RagflowError`` when the index cannot be read."""
    ds = lib.registry.get_dataset(doc["dataset_name"])
    if ds is None:
        raise RagflowError(f"dataset {doc['dataset_name']} is not registered", retryable=False)
    rf = lib.ragflow()
    chunks: list[dict[str, Any]] = []
    pg = 1
    while True:
        batch, total = rf.list_chunks(
            ds["ragflow_id"], doc["ragflow_doc_id"], page=pg, page_size=100
        )
        chunks += batch
        if len(chunks) >= total or not batch:
            break
        pg += 1
    expected = doc.get("chunk_count")
    return chunks, expected is None or len(chunks) == int(expected)


def read_paper(
    lib: Library,
    paper_id: str,
    *,
    version_id: str | None = None,
    page: int | None = None,
    max_chars: int = 8000,
    offset: int = 0,
    section: str | None = None,
    agent: str | None = None,
    project: str | None = None,
    task_id: str | None = None,
    record: bool = True,
) -> dict[str, Any]:
    """Return bounded text for a paper and say honestly what was (not) returned.

    ``read_scope`` is ``full_text`` only when the entire text was returned; otherwise
    ``sections`` (a page/window was returned). Nothing is ever marked read unless text was
    actually delivered. Without a semantic index we return the archived PDF path instead.
    """
    reg = lib.registry
    task_id = optional_task_label(task_id)
    if offset < 0:
        raise LibraryError("invalid_argument", "offset must be >= 0")
    if page is not None and page < 1:
        raise LibraryError("invalid_argument", "page must be >= 1")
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
    indexed = indexed_documents(lib, versions)
    out: dict[str, Any] = {"paper_id": paper_id}
    if section:
        out["section_note"] = (
            "section selection is not available: the parser does not provide "
            "a reliable section mapping; use page= or offset="
        )
    if not indexed:
        v = versions[-1]
        out.update(
            version_id=v["version_id"],
            text=None,
            index_state=v["state"],
            pdf_path=v["path"],
            read_scope=ReadScope.UNKNOWN.value,
            note="semantic index is pending or unavailable; read the archived PDF directly",
        )
        return out
    v, d = indexed[-1]
    try:
        all_chunks, complete = fetch_chunks(lib, d)
    except RagflowError as e:
        # index lost or RAGFlow down: the archived PDF is still authoritative
        out.update(
            version_id=v["version_id"],
            text=None,
            index_state="unavailable",
            pdf_path=v["path"],
            read_scope=ReadScope.UNKNOWN.value,
            note=f"the semantic index could not be read ({redact(str(e))[:160]}); "
            "read the archived PDF directly. `research-library reindex` rebuilds the index.",
        )
        return out
    all_chunks.sort(key=_chunk_sort_key)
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
        version_id=v["version_id"],
        text=window,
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
        try:
            reg.record_observation(
                f"read:{uuid.uuid4().hex}",
                action="read",
                read_scope=scope.value,
                paper_id=paper_id,
                version_id=v["version_id"],
                project=project,
                agent=agent,
                task_id=task_id,
                locator=out["locator"],
            )
        except LibraryMoved as e:  # a moved library still reads; the read is not recorded
            out["read_not_recorded"] = e.message
    return out
