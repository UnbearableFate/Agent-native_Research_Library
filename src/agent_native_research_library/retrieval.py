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

import threading
import time
import uuid
from typing import Any

from . import native_text, text_index
from .embedding.model import MODEL_ID, Role, prompt_for
from .errors import LibraryMoved
from .labels import optional_task_label
from .library import Library, LibraryError
from .ragflow import DeadlineExhausted, RagflowError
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
    filters = filters or {}
    category = filters.get("source_kind")
    if category and category not in text_index.SOURCE_KINDS:
        raise LibraryError("invalid_argument", f"unknown source_kind {category!r}")
    # Explicit secondary datasets have no local snapshot index.
    hits, text_method = (
        text_index.matches(lib, query, filters, max(30, top_k * 4))
        if name == lib.cfg.ragflow.primary_dataset
        else ([], "unavailable")
    )
    ds = reg.get_dataset(name) or {}
    legs: dict[str, Any] = (
        {"text": {"status": "ok", "method": text_method, "count": len(hits)}}
        if text_method != "unavailable"
        else {}
    )
    pdf_hits: list[dict[str, Any]] = []
    note = None
    with reg.read() as c:
        has_docs = c.execute(
            "SELECT 1 FROM index_documents WHERE dataset_name=? AND state='indexed' LIMIT 1",
            (name,),
        ).fetchone()
        has_text = (
            c.execute("SELECT 1 FROM text_passages LIMIT 1").fetchone()
            if text_method != "unavailable"
            else None
        )
    restricted = any(filters.get(k) for k in ("paper_ids", "project", "source_kind"))
    doc_ids = _doc_ids_for(lib, name, filters) if restricted and has_docs else None
    if has_docs and doc_ids != []:
        try:
            ds = lib.ensure_dataset(name)
            pdf_hits, pdf_legs = _pdf_matches(lib, query, name, top_k, ds, doc_ids)
            legs.update(pdf_legs)
        except (LibraryError, RagflowError) as exc:
            if (
                not has_text
                or isinstance(exc, LibraryError)
                and exc.code
                not in ("ragflow_unavailable", "embedding_unavailable", "missing_secret")
            ):
                raise
            legs["pdf"] = {"status": "error", "error": redact(str(exc))}
            note = "PDF index unavailable; returning local text matches."
    else:
        legs["pdf"] = {"status": "skipped", "reason": "no indexed PDF documents match filters"}
        if not hits:
            note = "no indexed documents match filters"

    # Preserve the rank of each independently scored corpus. Two RAGFlow legs per PDF must
    # not automatically outweigh every text match from the single local FTS index.
    for rank, hit in enumerate(hits, 1):
        hit["score"] = round(1 / (RRF_K + rank), 5)
    if hits and pdf_hits:
        for rank, hit in enumerate(pdf_hits, 1):
            hit["score"] = round(1 / (RRF_K + rank), 5)
    matches = sorted([*hits, *pdf_hits], key=lambda m: -m["score"])
    return _envelope(
        lib,
        name,
        ds,
        query,
        level,
        matches,
        legs,
        top_k=top_k,
        per_paper_cap=per_paper_cap,
        note=note,
    )


def _pdf_matches(
    lib: Library, query: str, name: str, top_k: int, ds: dict[str, Any], doc_ids: list[str] | None
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    reg = lib.registry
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
    return matches, legs


def _doc_ids_for(lib: Library, dataset: str, filters: dict[str, Any]) -> list[str]:
    reg = lib.registry
    paper_ids = set(filters.get("paper_ids") or [])
    with reg.read() as c:
        if filters.get("project"):
            rows = c.execute(
                "SELECT DISTINCT paper_id FROM observations WHERE project=? AND paper_id IS NOT NULL",
                (filters["project"],),
            )
            project_ids = {r["paper_id"] for r in rows}
            paper_ids = paper_ids & project_ids if filters.get("paper_ids") else project_ids
        if filters.get("source_kind"):
            rows = c.execute(
                "SELECT paper_id FROM papers WHERE source_kind=?", (filters["source_kind"],)
            )
            kind_ids = {r["paper_id"] for r in rows}
            paper_ids = (
                paper_ids & kind_ids
                if filters.get("paper_ids") or filters.get("project")
                else kind_ids
            )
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
    papers: dict[str, dict[str, Any]] = {}
    for r in results:
        pid = r["paper_id"]
        if pid not in papers:
            papers[pid] = reg.get_paper(pid) or {}
        paper = papers[pid]
        for m in r.get("matches", [r]):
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
    return {
        "query": query,
        "level": level,
        "dataset": name,
        "model": MODEL_ID,
        "fingerprint_id": ds.get("fingerprint_id"),
        "method": "local full-text rank and PDF hybrid rank (dense + lexical RRF)",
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


def select_version(
    lib: Library, versions: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any] | None, str]:
    """The legacy selection for an unpinned read or quote check, with its reason: the newest text
    snapshot or indexed PDF (``text_snapshot`` | ``indexed``), else the newest archived file
    (``latest_archived``). It depends on index state, so pinned callers never use it."""
    for version in reversed(versions):
        if version["media_type"] in text_index.TEXT_TYPES:
            return version, None, "text_snapshot"
        docs = lib.registry.index_documents_for_version(version["version_id"])
        for doc in reversed(docs):
            if doc["state"] == "indexed":
                return version, doc, "indexed"
    return versions[-1], None, "latest_archived"


def readable_version(
    lib: Library, versions: list[dict[str, Any]]
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """``select_version`` without the reason."""
    version, doc, _ = select_version(lib, versions)
    return version, doc


def indexed_document(lib: Library, version_id: str) -> dict[str, Any] | None:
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
    "native PDF text: columns, tables, formulas and figure labels may be out of order or "
    "incomplete; check the rendered page before relying on them, or state the gap"
)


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
) -> dict[str, Any]:
    """Return bounded text for a paper and say honestly what was (not) returned.

    ``read_scope`` is ``full_text`` only when the entire text was returned; otherwise
    ``sections`` (a page/window was returned). Nothing is ever marked read unless usable text was
    actually delivered.

    ``source`` (PDFs): ``native`` reads the local native text of a pinned version and never
    contacts RAGFlow; ``index`` reads the semantic index of the selected version (never another
    edition); ``auto`` (default) reads the index when the version is indexed, the native text for
    a pinned version that is not, and otherwise returns the archived path."""
    reg = lib.registry
    task_id = optional_task_label(task_id)
    if source not in TEXT_SOURCES:
        raise LibraryError("invalid_argument", f"source must be one of {list(TEXT_SOURCES)}")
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
    if version_id:
        v, d, reason = versions[0], indexed_document(lib, versions[0]["version_id"]), "pinned"
    else:
        v, d, reason = select_version(lib, versions)
    if v["media_type"] in text_index.TEXT_TYPES:
        if page is not None or section:
            raise LibraryError(
                "invalid_argument", "use line_start/line_end or offset for a text snapshot"
            )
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
        "readiness": {"native": native["state"], "index": "indexed" if d else v["state"]},
    }
    if not version_id:
        out["version_unpinned"] = True
    if section:
        out["section_note"] = (
            "section selection is not available: the parser does not provide "
            "a reliable section mapping; use page= or offset="
        )
    if source == "native" or (source == "auto" and version_id and d is None):
        if not version_id:
            raise LibraryError(
                "invalid_argument", "a native read needs version_id (pin the version)"
            )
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
            note=(
                "the semantic index of this version is pending or unavailable; pass version_id "
                "(and source=native) for its native text, or read the archived PDF"
                if source == "auto"
                else "the semantic index of this version is pending or unavailable (an indexed "
                "read never switches to another edition)"
            ),
        )
        return out
    try:
        all_chunks, complete = fetch_chunks(lib, d)
    except RagflowError as e:
        # index lost or RAGFlow down: the archived PDF is still authoritative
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
    """The native text of one pinned version: page text from the cache, with physical page
    offsets and gaps. Only the pages that overlap the requested window are read (their sizes come
    from the manifest), each checked against its hash; an entry that fails is skipped for an
    intact one of another build. No usable text means no text and no read, never a simulated
    one."""
    text: native_text.NativeText | None = None
    pages: list[tuple[int, str | None, str | None, int | None]] = []
    count = 0
    corrupt = False
    for cand in native_text.candidates(lib, v["digest"]):
        try:
            count = cand.manifest["page_count"]
            if page is not None and page > count:
                raise LibraryError(
                    "invalid_argument", f"page {page} is beyond the document ({count} pages)"
                )
            pages = _native_window(cand, page, offset, max_chars)
        except native_text.NativeCorrupt:
            corrupt = True
            continue
        text = cand
        break
    if text is None and corrupt:
        native = {**native, "state": "corrupt", "reason": "native_cache_corrupt"}
    elif text is not None:  # what was actually served (maybe an intact entry of another build)
        native = {
            **{k: x for k, x in native.items() if k not in ("reason", "next_action")},
            "state": "ready",
            **text.provenance(),
        }
        if not text.current:
            native["next_action"] = "an earlier build is served; `research-library native backfill`"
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
            note="no native text for this version yet; read the archived PDF directly",
        )
        return out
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
            "gaps": gaps,
            "page_mapping": "physical PDF pages (1-based)",
        },
        layout_note=LAYOUT_NOTE,
        locator=(f"page={page}" if page is not None else f"chars={offset}-{end}"),
    )
    if not usable:
        out["note"] = (
            "no usable text in this selection (gap pages only); nothing was recorded as read"
        )
    if record and usable:
        _record_read(lib, out, project, agent, task_id)
    return out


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
