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
from collections.abc import Callable, Iterable
from typing import Any

from . import native_text, text_index
from . import outline as outlines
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


DEGRADABLE = ("ragflow_unavailable", "embedding_unavailable", "missing_secret")
CORPUS_ORDER = {"text": 0, "pdf": 1, "native": 2}  # ties: today's text-before-PDF order first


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
    """Search the library: text snapshots (local full text), the native text of archived PDFs
    (local lexical, primary dataset only) and the RAGFlow PDF index (hybrid). ``local_only``
    never contacts RAGFlow or the embedding service. A native hit is a lead to read, not a
    read."""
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
    # Explicit secondary datasets have no local snapshot or native index.
    hits, text_method = (
        text_index.matches(lib, query, filters, max(30, top_k * 4))
        if primary
        else ([], "unavailable")
    )
    ds = reg.get_dataset(name) or {}
    legs: dict[str, Any] = (
        {"text": {"status": "ok", "method": text_method, "count": len(hits)}}
        if text_method != "unavailable"
        else {}
    )
    pdf_hits: list[dict[str, Any]] = []
    pdf_error: Exception | None = None
    note = None
    with reg.read() as c:
        has_docs = (
            None
            if local_only
            else c.execute(
                "SELECT 1 FROM index_documents WHERE dataset_name=? AND state='indexed' LIMIT 1",
                (name,),
            ).fetchone()
        )
        eligible = _native_scope(c, filters) if primary else []
        text_in_scope = text_method != "unavailable" and text_index.in_scope(c, filters)
    if local_only:
        legs["pdf"] = {"status": "skipped", "reason": "local_only"}
    else:
        restricted = any(filters.get(k) for k in ("paper_ids", "project", "source_kind"))
        doc_ids = _doc_ids_for(lib, name, filters) if restricted and has_docs else None
        if has_docs and doc_ids != []:
            try:
                ds = lib.ensure_dataset(name)
                pdf_hits, pdf_legs = _pdf_matches(lib, query, name, top_k, ds, doc_ids)
                legs.update(pdf_legs)
            except (LibraryError, RagflowError) as exc:
                if isinstance(exc, LibraryError) and exc.code not in DEGRADABLE:
                    raise
                pdf_error = exc
        else:
            legs["pdf"] = {"status": "skipped", "reason": "no indexed PDF documents match filters"}
    native_hits: list[dict[str, Any]] = []
    failed: set[tuple[str, int]] = set()
    if primary:  # after the remote legs: its final publication check follows any remote wait
        from . import native_search

        native_hits, legs["native"], failed = native_search.matches(
            lib, query, eligible, top_k=top_k, level=level, per_paper_cap=per_paper_cap
        )
    if pdf_error is not None:
        # degrade only when a local corpus in scope exists (a filtered-out snapshot or a scan
        # without searchable passages is no corpus); ownership and drift errors never degrade
        from . import native_search

        # validated native hits prove a usable corpus; an unusable native leg proves nothing
        native_ok = legs.get("native", {}).get("status") == "ok"
        if not (
            text_in_scope
            or native_hits
            or (native_ok and native_search.covers(lib, sorted({e[0] for e in eligible}), failed))
        ):
            raise pdf_error
        legs["pdf"] = {"status": "error", "error": redact(str(pdf_error))}
        note = (
            "PDF index unavailable; returning local matches (absence from these results is not "
            "absence from the library)."
        )
    elif (
        legs.get("pdf", {}).get("status") == "skipped"
        and not (hits or native_hits)
        and not local_only
    ):
        note = "no indexed documents match filters"

    # Rank each independently scored corpus once. Two RAGFlow legs per PDF must not
    # automatically outweigh every match from a single local index; a PDF result alone keeps its
    # dense + lexical fusion score.
    corpora = {"text": hits, "pdf": pdf_hits, "native": native_hits}
    active = [k for k, v in corpora.items() if v]
    rank_of: dict[int, int] = {}
    for kind, items in corpora.items():
        for i, hit in enumerate(items, 1):
            r = hit["legs"]["native"]["rank"] if kind == "native" else i
            rank_of[id(hit)] = r
            if active != ["pdf"]:
                hit["score"] = round(1 / (RRF_K + r), 5)
    matches = sorted(
        (h for k in corpora for h in corpora[k]),
        key=lambda m: (
            -m["score"],
            CORPUS_ORDER[_corpus(m)],
            rank_of[id(m)],
            m["chunk_id"],
        ),
    )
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


def _corpus(m: dict[str, Any]) -> str:
    if m.get("text_source") == "native":
        return "native"
    return "text" if m["chunk_id"].startswith("text:") else "pdf"


def _paper_filter(filters: dict[str, Any]) -> tuple[str, list[Any]]:
    """The scope a search filter selects, as a predicate over ``papers p`` (the same for every
    leg: a project means papers observed under it)."""
    sql, args = "", []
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
    where, args = _paper_filter(filters)
    with lib.registry.read() as c:
        base = (
            "SELECT d.ragflow_doc_id FROM index_documents d "
            "JOIN versions v ON v.version_id=d.version_id JOIN papers p ON p.paper_id=v.paper_id "
            "WHERE d.dataset_name=? AND d.state='indexed' AND d.ragflow_doc_id IS NOT NULL"
        )
        rows = c.execute(base + where, [dataset, *args]).fetchall()  # noqa: S608 -- fixed predicates
    return [r[0] for r in rows]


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
        "model": MODEL_ID if lib.cfg.ragflow.enabled else None,
        "fingerprint_id": ds.get("fingerprint_id") if lib.cfg.ragflow.enabled else None,
        "method": "local full-text rank (snapshots and native PDF text)"
        if not lib.cfg.ragflow.enabled
        else "local full-text rank (snapshots and native PDF text) and PDF hybrid rank "
        "(dense + lexical RRF); one rank per corpus when several answer",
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
        if not lib.cfg.ragflow.enabled:
            continue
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
    edition); ``auto`` (default) reads the index when the version is indexed, the native text for
    a pinned version that is not, and otherwise returns the archived path.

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
    if version_id:
        v, d, reason = versions[0], indexed_document(lib, versions[0]["version_id"]), "pinned"
    else:
        v, d, reason = select_version(lib, versions)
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
            note="no native text for this version yet; read the archived PDF directly",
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
            "gaps": gaps,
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
    native = {k: x for k, x in native.items() if k != "gap_pages"}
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
