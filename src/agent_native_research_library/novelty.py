"""Records of a novelty check (ADR 0010): claims, evidence, assessments, reviews, review packet.

Everything here is project-scoped and append-only. The library stores, validates, verifies and
exports; it never judges novelty and never calls an LLM. Verdicts and the reviewer's identity are
the calling session's, stored with the coverage that supports them so they can be audited.

``project`` is an organisational label, not an access control: any agent on this machine that
names the project can read it. Nothing here is exported by ``passport``, ``pdfs`` or BibTeX.
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from .library import Library, LibraryError
from .ragflow import RagflowError
from .registry import new_id
from .schemas import utcnow

CLAIM_KINDS = ("mechanism", "setup", "finding")
VERDICTS = ("prior_art", "partial_overlap", "no_equivalent_found", "insufficient_evidence")
BASES = ("fulltext", "abstract")
FORMS = ("verbatim", "paraphrase")
PURPOSES = ("local", "window", "unbounded", "citation", "rephrase")
REVIEW_STATUS = ("completed", "not_completed")
FAMILIES = ("claude", "gpt", "gemini", "other")
LOCATOR_KEYS = ("section", "page", "equation", "table", "figure", "algorithm", "note")
MAX_EXCERPT = 1500
MIN_VERIFIABLE = 15  # normalised characters; a shorter excerpt cannot be told from a coincidence

_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")
_CLAIM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,23}$")
_CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


# -- small helpers ---------------------------------------------------------------------------------
def today() -> str:
    return datetime.now(UTC).date().isoformat()


def _clean(v: str) -> str:
    return _CTRL.sub("", v).strip()


def _dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def project_label(project: str) -> str:
    p = _clean(project or "")
    if not _LABEL.match(p):
        raise LibraryError(
            "invalid_argument", "project must be a short label (letters, digits, . _ -)"
        )
    return p


def _claim_label(claim_id: str) -> str:
    c = _clean(claim_id or "")
    if not _CLAIM.match(c):
        raise LibraryError("invalid_argument", f"claim_id {claim_id!r} must look like C1")
    return c


def _text(name: str, value: Any, *, max_len: int, required: bool = True) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise LibraryError("invalid_argument", f"{name} is required")
        return None
    if not isinstance(value, str):
        raise LibraryError("invalid_argument", f"{name} must be text")
    v = _clean(value)
    if len(v) > max_len:
        raise LibraryError("invalid_argument", f"{name} is limited to {max_len} characters")
    return v


def _strings(name: str, value: Any, *, max_items: int, max_len: int) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(x, str) for x in value):
        raise LibraryError("invalid_argument", f"{name} must be a list of strings")
    if len(value) > max_items:
        raise LibraryError("invalid_argument", f"{name} is limited to {max_items} entries")
    out = [_clean(x) for x in value if _clean(x)]
    if any(len(x) > max_len for x in out):
        raise LibraryError(
            "invalid_argument", f"{name} entries are limited to {max_len} characters"
        )
    return out


def _day(name: str, value: str | None) -> str:
    if value is None:
        return today()
    if not _ISO_DAY.match(value):
        raise LibraryError("invalid_argument", f"{name} must be YYYY-MM-DD")
    try:
        date.fromisoformat(value)
    except ValueError as e:
        raise LibraryError("invalid_argument", f"{name} is not a real date") from e
    return value


def _label(name: str, value: str | None) -> str | None:
    if value is None or not str(value).strip():
        return None
    v = _clean(str(value))
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._:\-/ ]{0,63}$", v):
        raise LibraryError("invalid_argument", f"{name} must be a short plain label")
    return v


def default_project(start: Path | str | None = None) -> str:
    """The project label for a working directory: the repository directory name (nearest ``.git``
    ancestor), else the directory's own name, with characters a label cannot hold replaced."""
    here = Path(start or Path.cwd()).resolve()
    root = next((p for p in (here, *here.parents) if (p / ".git").exists()), here)
    name = re.sub(r"[^A-Za-z0-9._\-]+", "-", root.name).strip("-._") or "project"
    return project_label(name[:64])


def adopt_imported_evidence(
    lib: Library, project: str, claim_label: str, claim_id: str
) -> dict[str, Any]:
    """Attach imported (legacy) evidence rows with an exact old claim label to a claim.

    The old label stays on the row as provenance. Rows stay ``paraphrase`` and unverified: this
    changes what they belong to, not how far they can be trusted."""
    proj = project_label(project)
    cid = _claim_label(claim_id)
    with lib.registry.write() as c:
        claim = _latest_claims(c, proj).get(cid)
        if claim is None:
            raise LibraryError("not_found", f"project {proj} has no claim {cid}")
        cur = c.execute(
            "UPDATE novelty_evidence SET claim_id=?, claim_revision=? WHERE project=? AND "
            "claim_label=? AND claim_id IS NULL AND legacy_key IS NOT NULL",
            (cid, claim["revision"], proj, claim_label),
        )
    return {"project": proj, "claim_id": cid, "claim_label": claim_label, "attached": cur.rowcount}


def ledger_fields(
    lib: Library,
    *,
    project: str | None,
    claim_id: str | None,
    purpose: str | None,
    cutoff_date: str | None,
) -> dict[str, Any]:
    """Validate the novelty-check attribution of a search and return its ``search_runs`` fields
    (empty for a plain search)."""
    if project is None or not str(project).strip():
        if claim_id or purpose or cutoff_date:
            raise LibraryError(
                "invalid_argument", "claim_id, purpose and cutoff_date need a project"
            )
        return {}
    proj = project_label(project)
    cid: str | None = None
    if claim_id:
        cid = _claim_label(claim_id)
        with lib.registry.read() as c:
            if cid not in _latest_claims(c, proj):
                raise LibraryError(
                    "not_found", f"project {proj} has no claim {cid}; save_claims first"
                )
    if purpose is not None and purpose not in PURPOSES:
        raise LibraryError("invalid_argument", f"purpose must be one of {list(PURPOSES)}")
    return {
        "project": proj,
        "claim_id": cid,
        "purpose": purpose,
        "cutoff_date": _day("cutoff_date", cutoff_date),
    }


# -- claims & proposal ---------------------------------------------------------------------------
def save_claims(
    lib: Library,
    project: str,
    claims: list[dict[str, Any]],
    *,
    proposal: str | None = None,
    agent: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Store numbered claims (and optionally the proposal text) as new revisions.

    A claim whose text, kind, hypothesis flag and conditions are unchanged stays as it is; a
    changed claim gets the next revision. Evidence and assessments refer to a claim revision, so
    a revised claim marks them stale in ``get_novelty_state``. Claims are never deleted.
    """
    proj = project_label(project)
    if not isinstance(claims, list) or len(claims) > 30:
        raise LibraryError("invalid_argument", "claims must be a list of at most 30 claims")
    parsed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in claims:
        if not isinstance(item, dict):
            raise LibraryError("invalid_argument", "each claim must be an object")
        extra = set(item) - {"claim_id", "text", "kind", "hypothesis", "conditions"}
        if extra:
            raise LibraryError("invalid_argument", f"unknown claim fields: {sorted(extra)}")
        cid = _claim_label(item.get("claim_id", ""))
        if cid in seen:
            raise LibraryError("invalid_argument", f"claim {cid} appears twice")
        seen.add(cid)
        kind = item.get("kind")
        if kind not in CLAIM_KINDS:
            raise LibraryError(
                "invalid_argument", f"claim {cid}: kind must be one of {list(CLAIM_KINDS)}"
            )
        parsed.append(
            {
                "claim_id": cid,
                "kind": kind,
                "hypothesis": 1 if item.get("hypothesis") else 0,
                "text": _text(f"claim {cid} text", item.get("text"), max_len=1000),
                "conditions": _strings(
                    f"claim {cid} conditions", item.get("conditions"), max_items=12, max_len=400
                ),
            }
        )
    prop = _text("proposal", proposal, max_len=20000, required=False)
    agent_l, model_l = _label("agent", agent), _label("model", model)
    now = utcnow()
    results: list[dict[str, Any]] = []
    with lib.registry.write() as c:
        for p in parsed:
            row = c.execute(
                "SELECT revision, kind, hypothesis, text, conditions_json FROM novelty_claims "
                "WHERE project=? AND claim_id=? ORDER BY revision DESC LIMIT 1",
                (proj, p["claim_id"]),
            ).fetchone()
            same = (
                row is not None
                and row["kind"] == p["kind"]
                and row["hypothesis"] == p["hypothesis"]
                and row["text"] == p["text"]
                and json.loads(row["conditions_json"]) == p["conditions"]
            )
            if same:
                results.append(
                    {"claim_id": p["claim_id"], "revision": row["revision"], "status": "unchanged"}
                )
                continue
            rev = (row["revision"] + 1) if row else 1
            c.execute(
                "INSERT INTO novelty_claims (project,claim_id,revision,kind,hypothesis,text,"
                "conditions_json,agent,model,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    proj,
                    p["claim_id"],
                    rev,
                    p["kind"],
                    p["hypothesis"],
                    p["text"],
                    _dumps(p["conditions"]),
                    agent_l,
                    model_l,
                    now,
                ),
            )
            results.append(
                {
                    "claim_id": p["claim_id"],
                    "revision": rev,
                    "status": "new" if rev == 1 else "revised",
                }
            )
        proposal_rev: int | None = None
        if prop is not None:
            last = c.execute(
                "SELECT revision, text FROM novelty_proposals WHERE project=? "
                "ORDER BY revision DESC LIMIT 1",
                (proj,),
            ).fetchone()
            if last is not None and last["text"] == prop:
                proposal_rev = last["revision"]
            else:
                proposal_rev = (last["revision"] + 1) if last else 1
                c.execute(
                    "INSERT INTO novelty_proposals (project,revision,text,agent,model,created_at) "
                    "VALUES (?,?,?,?,?,?)",
                    (proj, proposal_rev, prop, agent_l, model_l, now),
                )
    return {"project": proj, "claims": results, "proposal_revision": proposal_rev}


def _latest_claims(c: Any, project: str) -> dict[str, dict[str, Any]]:
    rows = c.execute(
        "SELECT * FROM novelty_claims WHERE project=? AND revision="
        "(SELECT MAX(revision) FROM novelty_claims x WHERE x.project=novelty_claims.project "
        "AND x.claim_id=novelty_claims.claim_id) ORDER BY claim_id",
        (project,),
    ).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        d["conditions"] = json.loads(d.pop("conditions_json"))
        d["hypothesis"] = bool(d["hypothesis"])
        out[d["claim_id"]] = d
    return out


# -- evidence ---------------------------------------------------------------------------------------
def _locator(value: Any, basis: str) -> dict[str, Any]:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise LibraryError("invalid_argument", "locator must be an object")
    extra = set(value) - set(LOCATOR_KEYS)
    if extra:
        raise LibraryError(
            "invalid_argument", f"unknown locator keys {sorted(extra)}; use {list(LOCATOR_KEYS)}"
        )
    out: dict[str, Any] = {}
    for k, v in value.items():
        if v is None or v == "":
            continue
        if k == "page":
            try:
                page = int(v)
            except (TypeError, ValueError) as e:
                raise LibraryError("invalid_argument", "locator.page must be a page number") from e
            if page < 1:
                raise LibraryError("invalid_argument", "locator.page must be >= 1")
            out[k] = page
        else:
            out[k] = _text(f"locator.{k}", str(v), max_len=120)
    if basis == "fulltext" and not [k for k in out if k != "note"]:
        raise LibraryError(
            "locator_required",
            "evidence from the full text needs a location: locator.section, page, equation, "
            "table, figure or algorithm",
        )
    return out


def save_evidence(
    lib: Library,
    *,
    project: str,
    claim_id: str,
    paper_id: str,
    excerpt: str,
    locator: dict[str, Any] | None,
    basis: str,
    form: str = "verbatim",
    version_id: str | None = None,
    verified_on: str | None = None,
    agent: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Store what a paper says about a claim, and where. No judgement belongs here.

    ``basis`` = ``fulltext`` (the original was read; needs an archived PDF and a locator) or
    ``abstract`` ("abstract only"). ``form`` = ``verbatim`` (copied from the paper; the library
    looks for it in the parsed text, or in the stored abstract) or ``paraphrase`` (the author's
    statement of what the paper shows at that place; never machine-checked).
    """
    proj = project_label(project)
    cid = _claim_label(claim_id)
    if basis not in BASES:
        raise LibraryError("invalid_argument", f"basis must be one of {list(BASES)}")
    if form not in FORMS:
        raise LibraryError("invalid_argument", f"form must be one of {list(FORMS)}")
    text = _text("excerpt", excerpt, max_len=MAX_EXCERPT)
    assert text is not None
    loc = _locator(locator, basis)
    day = _day("verified_on", verified_on)
    reg = lib.registry
    pid = lib.resolve_paper_id(paper_id)
    paper = reg.get_paper(pid)
    if paper is None:
        raise LibraryError("not_found", f"unknown paper {paper_id}")
    with reg.read() as c:
        claim = _latest_claims(c, proj).get(cid)
    if claim is None:
        raise LibraryError("not_found", f"project {proj} has no claim {cid}; save_claims first")

    versions = {v["version_id"]: v for v in paper["versions"]}
    archived = [v for v in paper["versions"] if v.get("digest")]
    vid = version_id
    if vid is not None and vid not in versions:
        raise LibraryError("not_found", f"version {vid} does not belong to paper {pid}")
    if basis == "fulltext":
        if vid is None:
            if not archived:
                raise LibraryError(
                    "basis_unsupported",
                    "basis=fulltext needs an archived PDF of this paper (fetch_paper first); "
                    "use basis=abstract for 'abstract only' evidence",
                )
            vid = archived[-1]["version_id"]
        elif not versions[vid].get("digest"):
            raise LibraryError(
                "basis_unsupported",
                f"version {vid} has no archived PDF; basis=fulltext is not possible",
            )
    else:
        vid = None

    evidence_id = new_id()
    state = "not_applicable" if form == "paraphrase" else "pending"
    with reg.write() as c:
        c.execute(
            "INSERT INTO novelty_evidence (evidence_id,project,claim_id,claim_revision,paper_id,"
            "version_id,basis,form,excerpt,locator_json,quote_state,verified_on,agent,model,"
            "created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                evidence_id,
                proj,
                cid,
                claim["revision"],
                pid,
                vid,
                basis,
                form,
                text,
                _dumps(loc),
                state,
                day,
                _label("agent", agent),
                _label("model", model),
                utcnow(),
            ),
        )
    if form == "verbatim":
        verify_evidence_row(lib, evidence_id)
    row = _evidence_row(lib, evidence_id)
    return {
        "evidence_id": evidence_id,
        "project": proj,
        "claim_id": cid,
        "claim_revision": claim["revision"],
        "paper_id": pid,
        "version_id": vid,
        "basis": basis,
        "form": form,
        "quote_state": row["quote_state"],
        "quote_detail": row["quote_detail"],
        "note": _STATE_NOTES[row["quote_state"]],
    }


_STATE_NOTES = {
    "verified": "the excerpt was found in the parsed text (MinerU output; formulas may differ from the PDF)",
    "not_found": "indexed text exists but the excerpt was not found: a quote error, or a formula/OCR difference; check the PDF",
    "pending": "no parsed text yet; the excerpt is checked automatically when indexing finishes",
    "unverifiable": "no text to check against (see quote_detail) or the excerpt is too short to verify",
    "not_applicable": "a paraphrase is the author's statement and is not machine-checked",
}


def _evidence_row(lib: Library, evidence_id: str) -> dict[str, Any]:
    with lib.registry.read() as c:
        r = c.execute(
            "SELECT * FROM novelty_evidence WHERE evidence_id=?", (evidence_id,)
        ).fetchone()
    if r is None:
        raise LibraryError("not_found", f"unknown evidence {evidence_id}")
    d = dict(r)
    d["locator"] = json.loads(d.pop("locator_json"))
    d["quote_detail"] = json.loads(d.pop("quote_detail_json") or "null")
    return d


_FOLD = {
    0x2018: "'",
    0x2019: "'",
    0x201C: '"',
    0x201D: '"',
    0x2013: "-",
    0x2014: "-",
    0x2212: "-",
    0x00AD: None,  # soft hyphen
}


def normalise_for_match(text: str) -> str:
    """Whitespace-, hyphenation-, ligature-, quote- and case-insensitive form of ``text``."""
    t = unicodedata.normalize("NFKC", text).translate(_FOLD)
    t = re.sub(r"-\s*\n\s*", "", t)
    return re.sub(r"\s+", "", t.casefold())


def _indexed_chunks(lib: Library, version_id: str) -> tuple[list[dict[str, Any]], bool] | None:
    """All parsed chunks of a version, ``(chunks, complete)``, or ``None`` if none are indexed."""
    reg = lib.registry
    docs = [d for d in reg.index_documents_for_version(version_id) if d["state"] == "indexed"]
    if not docs:
        return None
    d = docs[-1]
    ds = reg.get_dataset(d["dataset_name"])
    if ds is None:
        return None
    rf = lib.ragflow()
    chunks: list[dict[str, Any]] = []
    page = 1
    while True:
        batch, total = rf.list_chunks(
            ds["ragflow_id"], d["ragflow_doc_id"], page=page, page_size=100
        )
        chunks += batch
        if len(chunks) >= total or not batch:
            break
        page += 1
    expected = d.get("chunk_count")
    return chunks, expected is None or len(chunks) == int(expected)


def verify_evidence_row(lib: Library, evidence_id: str) -> str:
    """Check one verbatim evidence row against the text the library holds. Returns its state.

    ``abstract`` evidence is checked against the stored abstract; ``fulltext`` evidence against the
    parsed chunks of its version. With no parsed text the state stays ``pending`` (the version may
    still be indexing) and a RAGFlow outage is reported as ``pending`` too, never as a failure.
    """
    row = _evidence_row(lib, evidence_id)
    if row["form"] != "verbatim":
        return str(row["quote_state"])
    needle = normalise_for_match(row["excerpt"])
    state: str
    detail: dict[str, Any] = {}
    if len(needle) < MIN_VERIFIABLE:
        state, detail = "unverifiable", {"reason": "excerpt_too_short"}
    elif row["basis"] == "abstract":
        abstract = (lib.registry.get_paper(row["paper_id"]) or {}).get("abstract")
        if not abstract:
            state, detail = "unverifiable", {"reason": "no_stored_abstract"}
        elif needle in normalise_for_match(abstract):
            state, detail = "verified", {"against": "stored abstract"}
        else:
            state, detail = "not_found", {"against": "stored abstract"}
    else:
        try:
            got = _indexed_chunks(lib, row["version_id"])
        except RagflowError as e:
            got = None
            detail = {"reason": "ragflow_unavailable", "error": str(e)[:120]}
        if got is None:
            state = "pending"
            detail = detail or {"reason": "not_indexed_yet"}
            # a version whose parse has failed for good will never have text
            idx = lib.registry.index_documents_for_version(row["version_id"])
            if idx and all(d["state"] in ("parse_failed", "failed") for d in idx):
                state, detail = "unverifiable", {"reason": "parse_failed"}
        else:
            chunks, complete = got
            chunks.sort(key=_chunk_order)
            state, detail = _find_in_chunks(needle, chunks, complete, row["locator"].get("page"))
    with lib.registry.write() as c:
        c.execute(
            "UPDATE novelty_evidence SET quote_state=?, quote_checked_at=?, quote_detail_json=? "
            "WHERE evidence_id=?",
            (state, utcnow(), _dumps(detail), evidence_id),
        )
    return state


def _find_in_chunks(
    needle: str, chunks: list[dict[str, Any]], complete: bool, want_page: int | None
) -> tuple[str, dict[str, Any]]:
    """Look for ``needle`` in the concatenated parsed chunks. Returns the quote state and detail.

    A quote may cross a chunk boundary, so the search runs over the joined text and each hit is
    mapped back to the chunks it overlaps; the pages of those chunks are where it was found."""
    parts = [normalise_for_match(c.get("content", "")) for c in chunks]
    joined = "".join(parts)
    spans: list[tuple[int, int]] = []
    pos = 0
    for part in parts:
        spans.append((pos, pos + len(part)))
        pos += len(part)
    pages: set[int] = set()
    hits = 0
    at = joined.find(needle)
    while at != -1:
        hits += 1
        end = at + len(needle)
        for (lo, hi), chunk in zip(spans, chunks, strict=True):
            if lo < end and at < hi:
                pages.update(int(p[0]) for p in (chunk.get("positions") or []) if p)
        at = joined.find(needle, at + 1)
    if not hits:
        if not complete:
            # the list RAGFlow returned is shorter than the indexed chunk count: absence proves nothing
            return "unverifiable", {"reason": "chunk_list_incomplete"}
        return "not_found", {"against": "parsed text"}
    found = sorted(pages)
    return "verified", {
        "against": "parsed text",
        "occurrences": hits,
        "pages_found": found or None,
        "locator_page_matches": (want_page in found) if (want_page and found) else None,
    }


def _chunk_order(c: dict[str, Any]) -> tuple[int, int, int]:
    pos = c.get("positions") or []
    if pos:
        try:
            return (0, int(pos[0][0]), int(pos[0][3]))
        except (TypeError, ValueError, IndexError):
            pass
    return (1, 0, 0)


def verify_pending(
    lib: Library, *, project: str | None = None, version_id: str | None = None, limit: int = 200
) -> dict[str, Any]:
    """Re-check evidence still ``pending`` (optionally of one project or version)."""
    sql = "SELECT evidence_id FROM novelty_evidence WHERE quote_state='pending'"
    args: list[Any] = []
    if project:
        sql += " AND project=?"
        args.append(project_label(project))
    if version_id:
        sql += " AND version_id=?"
        args.append(version_id)
    sql += " ORDER BY created_at LIMIT ?"
    args.append(max(1, min(limit, 1000)))
    with lib.registry.read() as c:
        ids = [r["evidence_id"] for r in c.execute(sql, args)]
    counts: dict[str, int] = {}
    for eid in ids:
        st = verify_evidence_row(lib, eid)
        counts[st] = counts.get(st, 0) + 1
    return {"checked": len(ids), "states": counts}


def verify_pending_for_version(lib: Library, version_id: str) -> None:
    """Called when a version finishes indexing; never raises (it must not fail the index job)."""
    try:
        verify_pending(lib, version_id=version_id)
    except Exception:  # noqa: BLE001
        import logging

        logging.getLogger(__name__).warning(
            "evidence verification after indexing failed", exc_info=True
        )


# -- assessments & reviews -------------------------------------------------------------------------------
def save_assessment(
    lib: Library,
    *,
    project: str,
    claim_id: str,
    verdict: str,
    closest_paper_id: str | None = None,
    locator: dict[str, Any] | None = None,
    covered: list[str] | None = None,
    remaining: list[str] | None = None,
    unknown: list[str] | None = None,
    cutoff_date: str | None = None,
    coverage_gaps: str | None = None,
    agent: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Store the session's conclusion for one claim. The library does not decide it; it stores
    it with ``warnings`` for what the recorded evidence and searches do not support."""
    proj = project_label(project)
    cid = _claim_label(claim_id)
    if verdict not in VERDICTS:
        raise LibraryError("invalid_argument", f"verdict must be one of {list(VERDICTS)}")
    reg = lib.registry
    with reg.read() as c:
        claim = _latest_claims(c, proj).get(cid)
    if claim is None:
        raise LibraryError("not_found", f"project {proj} has no claim {cid}")
    closest = lib.resolve_paper_id(closest_paper_id) if closest_paper_id else None
    if closest and reg.get_paper(closest) is None:
        raise LibraryError("not_found", f"unknown paper {closest_paper_id}")
    if verdict in ("prior_art", "partial_overlap") and closest is None:
        raise LibraryError("invalid_argument", f"verdict {verdict} needs closest_paper_id")
    loc: dict[str, Any] = {}
    if locator:
        loc = _locator(locator, "abstract")
    cov = _strings("covered", covered, max_items=20, max_len=500)
    rem = _strings("remaining", remaining, max_items=20, max_len=500)
    unk = _strings("unknown", unknown, max_items=20, max_len=500)
    cutoff = _day("cutoff_date", cutoff_date)
    gaps = _text("coverage_gaps", coverage_gaps, max_len=2000, required=False)

    warnings: list[str] = []
    with reg.read() as c:
        ev = c.execute(
            "SELECT basis, form, quote_state, paper_id FROM novelty_evidence "
            "WHERE project=? AND claim_id=?",
            (proj, cid),
        ).fetchall()
        runs = c.execute(
            "SELECT purpose FROM search_runs WHERE project=? AND claim_id=? AND mode='online'",
            (proj, cid),
        ).fetchall()
    if verdict in ("prior_art", "partial_overlap"):
        mine = [e for e in ev if e["paper_id"] == closest]
        if not mine:
            warnings.append("no recorded evidence for the closest paper on this claim")
        elif all(e["basis"] == "abstract" for e in mine):
            warnings.append("the evidence for the closest paper is abstract-only")
        if any(e["quote_state"] == "not_found" for e in mine):
            warnings.append("some excerpts of the closest paper were not found in its parsed text")
    if verdict == "no_equivalent_found":
        purposes = {r["purpose"] for r in runs}
        if not runs:
            warnings.append("no online search is recorded for this claim")
        elif "unbounded" not in purposes:
            warnings.append(
                "no unbounded (any start year) mechanism search is recorded for this claim"
            )
    if claim["revision"] > 1 and not ev:
        warnings.append("the claim was revised and has no evidence recorded yet")

    aid = new_id()
    with reg.write() as c:
        rev = (
            (
                c.execute(
                    "SELECT COALESCE(MAX(revision),0) FROM novelty_assessments WHERE project=? AND claim_id=?",
                    (proj, cid),
                ).fetchone()[0]
            )
            + 1
        )
        c.execute(
            "INSERT INTO novelty_assessments (assessment_id,project,claim_id,claim_revision,revision,"
            "verdict,closest_paper_id,locator_json,covered_json,remaining_json,unknown_json,"
            "cutoff_date,coverage_gaps,warnings_json,agent,model,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                aid,
                proj,
                cid,
                claim["revision"],
                rev,
                verdict,
                closest,
                _dumps(loc),
                _dumps(cov),
                _dumps(rem),
                _dumps(unk),
                cutoff,
                gaps,
                _dumps(warnings),
                _label("agent", agent),
                _label("model", model),
                utcnow(),
            ),
        )
    return {
        "assessment_id": aid,
        "project": proj,
        "claim_id": cid,
        "revision": rev,
        "claim_revision": claim["revision"],
        "verdict": verdict,
        "warnings": warnings,
    }


def _family(name: str | None, field: str) -> str | None:
    if name is None or not str(name).strip():
        return None
    f = str(name).strip().lower()
    if f not in FAMILIES:
        raise LibraryError("invalid_argument", f"{field} must be one of {list(FAMILIES)}")
    return f


def save_review(
    lib: Library,
    *,
    project: str,
    status: str,
    session_family: str | None = None,
    reviewer_family: str | None = None,
    reviewer_model: str | None = None,
    reviewer_effort: str | None = None,
    reason: str | None = None,
    unresolved: list[str] | None = None,
) -> dict[str, Any]:
    """Record the cross-family review. A review by the session's own family cannot be
    ``completed`` (same-family reviewers share blind spots); say ``not_completed`` and why."""
    proj = project_label(project)
    if status not in REVIEW_STATUS:
        raise LibraryError("invalid_argument", f"status must be one of {list(REVIEW_STATUS)}")
    sf, rf = _family(session_family, "session_family"), _family(reviewer_family, "reviewer_family")
    model = _label("reviewer_model", reviewer_model)
    effort = _label("reviewer_effort", reviewer_effort)
    why = _text("reason", reason, max_len=1000, required=False)
    if status == "completed":
        if not (sf and rf and model and effort):
            raise LibraryError(
                "invalid_argument",
                "a completed review records session_family, reviewer_family, reviewer_model and "
                "reviewer_effort",
            )
        if sf == rf:
            raise LibraryError(
                "same_family_review",
                "the reviewer is from the session's own model family; that is not an independent "
                "review. Record status=not_completed with the reason.",
            )
    elif not why:
        raise LibraryError("invalid_argument", "status=not_completed needs a reason")
    items = _strings("unresolved", unresolved, max_items=20, max_len=1000)
    rid = new_id()
    with lib.registry.write() as c:
        c.execute(
            "INSERT INTO novelty_reviews (review_id,project,session_family,reviewer_family,"
            "reviewer_model,reviewer_effort,status,reason,unresolved_json,created_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (rid, proj, sf, rf, model, effort, status, why, _dumps(items), utcnow()),
        )
    return {"review_id": rid, "project": proj, "status": status}


# -- state ----------------------------------------------------------------------------------------------------
def _source_names(sources: Any, *, ok: bool) -> set[str]:
    """Sources that answered (``ok``) or that failed; imported rows are neither."""
    if not isinstance(sources, list):
        return set()
    wanted = ("ok",) if ok else ("failed", "unavailable")
    return {
        str(s["source"])
        for s in sources
        if isinstance(s, dict) and s.get("source") and s.get("status") in wanted
    }


def _query_ledger(c: Any, project: str) -> list[dict[str, Any]]:
    """One entry per (claim, query text).

    ``last_run`` is the latest attempt; ``last_full_run`` the latest attempt in which no source
    failed (a resumed query must start from there, not from ``last_run``). ``sources_failed`` are
    the sources that failed on the latest attempt, whatever an earlier attempt achieved, because
    the latest window was not searched there. ``sources_ok`` are all sources that ever answered."""
    rows = c.execute(
        "SELECT query, mode, purpose, claim_id, window_from, window_to, cutoff_date, "
        "sources_json, created_at FROM search_runs WHERE project=? ORDER BY created_at, rowid",
        (project,),
    ).fetchall()
    ledger: dict[tuple[str | None, str], dict[str, Any]] = {}
    answered: dict[tuple[str | None, str], set[str]] = {}
    for r in rows:
        key = (r["claim_id"], r["query"].strip().lower())
        sources = json.loads(r["sources_json"] or "[]")
        failed = _source_names(sources, ok=False)
        answered.setdefault(key, set()).update(_source_names(sources, ok=True))
        e = ledger.setdefault(
            key,
            {
                "claim_id": r["claim_id"],
                "query": r["query"],
                "runs": 0,
                "first_run": r["created_at"][:10],
                "last_full_run": None,
            },
        )
        e.update(
            runs=e["runs"] + 1,
            last_run=r["created_at"][:10],
            last_purpose=r["purpose"],
            window_from=r["window_from"],
            window_to=r["window_to"],
            cutoff_date=r["cutoff_date"],
            imported=r["mode"] == "imported",
            sources_failed=sorted(failed),
        )
        if not failed:
            e["last_full_run"] = r["created_at"][:10]
    for key, e in ledger.items():
        e["sources_ok"] = sorted(answered[key])
    return list(ledger.values())


def get_novelty_state(lib: Library, project: str) -> dict[str, Any]:
    """Everything a new run needs before it starts: claims, evidence with staleness, queries
    already run (with last execution date), judgements, reviews, and the configured subagent."""
    proj = project_label(project)
    reg = lib.registry
    with reg.read() as c:
        claims = _latest_claims(c, proj)
        prop = c.execute(
            "SELECT revision, text, created_at FROM novelty_proposals WHERE project=? "
            "ORDER BY revision DESC LIMIT 1",
            (proj,),
        ).fetchone()
        ev_rows = [
            dict(r)
            for r in c.execute(
                "SELECT * FROM novelty_evidence WHERE project=? ORDER BY created_at, rowid", (proj,)
            )
        ]
        ass = [
            dict(r)
            for r in c.execute(
                "SELECT * FROM novelty_assessments WHERE project=? AND revision=("
                "SELECT MAX(revision) FROM novelty_assessments x WHERE x.project=novelty_assessments.project "
                "AND x.claim_id=novelty_assessments.claim_id) ORDER BY claim_id",
                (proj,),
            )
        ]
        reviews = [
            dict(r)
            for r in c.execute(
                "SELECT * FROM novelty_reviews WHERE project=? ORDER BY created_at DESC, rowid DESC LIMIT 3",
                (proj,),
            )
        ]
        queries = _query_ledger(c, proj)
    evidence: list[dict[str, Any]] = []
    unattached: dict[str, dict[str, Any]] = {}
    papers: dict[str, dict[str, Any]] = {}
    for e in ev_rows:
        if e["paper_id"] not in papers:
            papers[e["paper_id"]] = reg.get_paper(e["paper_id"]) or {}
        paper = papers[e["paper_id"]]
        if e["legacy_key"] and e["claim_id"] is None:
            # imported rows that belong to no claim yet are summarised: one line per paper
            u = unattached.setdefault(
                e["paper_id"],
                {
                    "paper_id": e["paper_id"],
                    "title": paper.get("title"),
                    "first_public_date": paper.get("first_public_date"),
                    "basis": e["basis"],
                    "claim_labels": set(),
                    "rows": 0,
                },
            )
            u["claim_labels"].add(e["claim_label"])
            u["rows"] += 1
            continue
        archived = [v for v in paper.get("versions", []) if v.get("digest")]
        flags: list[str] = []
        latest = claims.get(e["claim_id"]) if e["claim_id"] else None
        if (
            latest is not None
            and e["claim_revision"] is not None
            and e["claim_revision"] < latest["revision"]
        ):
            flags.append("claim_revised")
        if e["basis"] == "abstract":
            flags.append("abstract_only")
        if e["version_id"] and archived and archived[-1]["version_id"] != e["version_id"]:
            flags.append("newer_version_archived")
        if e["quote_state"] in ("not_found", "pending"):
            flags.append(f"quote_{e['quote_state']}")
        if e["legacy_key"]:
            flags.append("imported_unverified")
        evidence.append(
            {
                "evidence_id": e["evidence_id"],
                "claim_id": e["claim_id"],
                "claim_label": e["claim_label"],
                "claim_revision": e["claim_revision"],
                "paper_id": e["paper_id"],
                "title": paper.get("title"),
                "first_public_date": paper.get("first_public_date"),
                "version_id": e["version_id"],
                "basis": e["basis"],
                "form": e["form"],
                "locator": json.loads(e["locator_json"]),
                "quote_state": e["quote_state"],
                "imported": bool(e["legacy_key"]),
                "verified_on": e["verified_on"],
                "flags": flags,
                "excerpt": e["excerpt"][:300],
            }
        )
    per_claim: list[dict[str, Any]] = []
    for cid, cl in claims.items():
        mine = [e for e in evidence if e["claim_id"] == cid]
        qs = [q for q in queries if q["claim_id"] == cid]
        per_claim.append(
            {
                "claim_id": cid,
                "revision": cl["revision"],
                "kind": cl["kind"],
                "hypothesis": cl["hypothesis"],
                "text": cl["text"],
                "conditions": cl["conditions"],
                "evidence_count": len(mine),
                "evidence_flagged": sum(1 for e in mine if e["flags"]),
                "queries_run": len(qs),
                "last_query_date": max((q["last_run"] for q in qs), default=None),
            }
        )
    agents = lib.cfg.agents
    return {
        "project": proj,
        "today": today(),
        "proposal": dict(prop) if prop else None,
        "claims": per_claim,
        "evidence": evidence,
        "imported_unattached": [
            {**u, "claim_labels": sorted(u["claim_labels"])} for u in unattached.values()
        ],
        "queries": queries,
        "assessments": [
            {
                "claim_id": a["claim_id"],
                "claim_revision": a["claim_revision"],
                "revision": a["revision"],
                "verdict": a["verdict"],
                "closest_paper_id": a["closest_paper_id"],
                "cutoff_date": a["cutoff_date"],
                "warnings": json.loads(a["warnings_json"]),
                "stale": (claims.get(a["claim_id"]) or {}).get("revision", 0) > a["claim_revision"],
            }
            for a in ass
        ],
        "reviews": [
            {
                k: r[k]
                for k in (
                    "review_id",
                    "status",
                    "session_family",
                    "reviewer_family",
                    "reviewer_model",
                    "reviewer_effort",
                    "reason",
                    "created_at",
                )
            }
            for r in reviews
        ],
        "subagent": {
            "agent": "literature-search",
            "model": agents.search_model,
            "effort": agents.search_effort,
            "max_parallel": agents.max_parallel_search,
        },
        "notes": [
            "Resume a query from its last_full_run (the latest run with no failed source), not from last_run; add at least one unseen phrasing per claim.",
            "imported_unattached = rows imported from a legacy .novelty directory that belong to no claim yet (paraphrases, not machine-verified); re-record what you rely on with save_evidence. "
            "Evidence flags: claim_revised, abstract_only, newer_version_archived, quote_not_found, quote_pending, imported_unverified.",
        ],
    }


# -- exports --------------------------------------------------------------------------------------------------------
def _paper_line(paper: dict[str, Any]) -> str:
    ids = paper.get("identifiers") or {}
    link = None
    if ids.get("arxiv"):
        link = f"https://arxiv.org/abs/{ids['arxiv'][0]}"
    elif ids.get("doi"):
        link = f"https://doi.org/{ids['doi'][0]}"
    elif ids.get("openreview"):
        link = f"https://openreview.net/forum?id={ids['openreview'][0]}"
    fp = paper.get("first_public_date")
    prec = paper.get("first_public_precision")
    when = (
        f"first public {fp}" + (f" ({prec} precision)" if prec and prec != "day" else "")
        if fp
        else "first public date unknown"
    )
    authors = ", ".join((paper.get("authors") or [])[:6]) or "authors unknown"
    return f"{paper.get('title') or 'untitled'} — {authors} — {link or 'no stable link'} — {when}"


def export_review_packet(
    lib: Library, project: str, claim_ids: list[str] | None = None
) -> dict[str, Any]:
    """The independent reviewer's material: proposal, numbered claims with their necessary
    conditions, candidate links and evidence excerpts. No verdicts, no generated notes."""
    proj = project_label(project)
    reg = lib.registry
    with reg.read() as c:
        claims = _latest_claims(c, proj)
        prop = c.execute(
            "SELECT text FROM novelty_proposals WHERE project=? ORDER BY revision DESC LIMIT 1",
            (proj,),
        ).fetchone()
        ev = [
            dict(r)
            for r in c.execute(
                "SELECT * FROM novelty_evidence WHERE project=? ORDER BY claim_id, created_at",
                (proj,),
            )
        ]
    if claim_ids:
        want = {_claim_label(x) for x in claim_ids}
        missing = want - set(claims)
        if missing:
            raise LibraryError("not_found", f"unknown claims {sorted(missing)}")
        claims = {k: v for k, v in claims.items() if k in want}
    if not claims:
        raise LibraryError("not_found", f"project {proj} has no claims")
    lines = ["# Novelty review packet", ""]
    if prop:
        lines += ["## Proposal", prop["text"], ""]
    lines += ["## Claims and necessary conditions"]
    for cid, cl in claims.items():
        tag = " (hypothesis)" if cl["hypothesis"] else ""
        lines.append(f"- **{cid}** [{cl['kind']}]{tag}: {cl['text']}")
        for cond in cl["conditions"]:
            lines.append(f"  - condition: {cond}")
    lines += ["", "## Candidate papers and evidence"]
    papers: dict[str, dict[str, Any]] = {}
    for e in ev:
        if e["claim_id"] in claims:
            papers.setdefault(e["paper_id"], reg.get_paper(e["paper_id"]) or {})
    for p in papers.values():
        lines.append(f"- {_paper_line(p)}")
    for cid in claims:
        mine = [e for e in ev if e["claim_id"] == cid]
        lines += ["", f"### Evidence for {cid}"]
        if not mine:
            lines.append("(none recorded)")
        for e in mine:
            p = papers.get(e["paper_id"], {})
            loc = (
                ", ".join(f"{k} {v}" for k, v in json.loads(e["locator_json"]).items())
                or "no location"
            )
            what = "abstract only" if e["basis"] == "abstract" else "full text"
            kind = "quote" if e["form"] == "verbatim" else "paraphrase"
            lines.append(
                f"- {p.get('title') or e['paper_id']} [{what}; {kind}; {loc}; "
                f"checked {e['verified_on']}; text check: {e['quote_state']}]"
            )
            lines.append(f"  > {e['excerpt']}")
    lines += [
        "",
        "## Question",
        "For each claim, which paper most likely did it already? Give the place in the paper, which "
        "necessary conditions it satisfies and which stay unknown. If the prior work covers the "
        "components only separately, say what step the combination still lacks. Name the single "
        "missing work or query most likely to change the judgement.",
    ]
    text = "\n".join(lines) + "\n"
    return {
        "project": proj,
        "claims": len(claims),
        "papers": len(papers),
        "evidence": sum(1 for e in ev if e["claim_id"] in claims),
        "excludes": "verdicts, session conclusions and model-written notes",
        "text": text,
    }


def export_novelty_report(lib: Library, project: str) -> dict[str, Any]:
    """A draft of the conclusion table and the coverage block, built only from the records."""
    proj = project_label(project)
    state = get_novelty_state(lib, proj)
    reg = lib.registry
    with reg.read() as c:
        ass = {
            a["claim_id"]: dict(a)
            for a in c.execute(
                "SELECT * FROM novelty_assessments WHERE project=? AND revision=(SELECT MAX(revision) "
                "FROM novelty_assessments x WHERE x.project=novelty_assessments.project AND "
                "x.claim_id=novelty_assessments.claim_id)",
                (proj,),
            )
        }
    lines = [
        f"# Novelty report draft — {proj}",
        "",
        "| Claim | Verdict | Closest paper | Location | Covered | Remaining / unknown |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    warnings: list[str] = []
    for cl in state["claims"]:
        a = ass.get(cl["claim_id"])
        if a is None:
            lines.append(f"| {cl['claim_id']} | (not assessed) | | | | |")
            continue
        paper = reg.get_paper(a["closest_paper_id"]) if a["closest_paper_id"] else None
        loc = ", ".join(f"{k} {v}" for k, v in json.loads(a["locator_json"] or "{}").items())
        cov = "; ".join(json.loads(a["covered_json"]))
        rem = "; ".join(
            [
                *json.loads(a["remaining_json"]),
                *[f"unknown: {u}" for u in json.loads(a["unknown_json"])],
            ]
        )
        lines.append(
            f"| {cl['claim_id']} | {a['verdict']} | {_paper_line(paper) if paper else ''} | {loc} | {cov} | {rem} |"
        )
        for w in json.loads(a["warnings_json"]):
            warnings.append(f"{cl['claim_id']}: {w}")
        if a["claim_revision"] < cl["revision"]:
            warnings.append(
                f"{cl['claim_id']}: the assessment is for claim revision {a['claim_revision']}, now {cl['revision']}"
            )
    lines += ["", "## Coverage"]
    cutoffs = sorted({a["cutoff_date"] for a in ass.values()})
    lines.append(f"- Cut-off date(s): {', '.join(cutoffs) or 'none recorded'}")
    by_claim: dict[Any, list[dict[str, Any]]] = {}
    for q in state["queries"]:
        by_claim.setdefault(q["claim_id"], []).append(q)
    failed_sources: dict[str, set[str]] = {}
    for qs in by_claim.values():
        for q in qs:
            for s in q.get("sources_failed", []):
                failed_sources.setdefault(s, set()).add(q["query"])
    for cl in state["claims"]:
        qs = by_claim.get(cl["claim_id"], [])
        wins = sorted({f"{q['window_from'] or '…'}–{q['window_to'] or '…'}" for q in qs})
        srcs = sorted({s for q in qs for s in q.get("sources_ok", [])})
        lines.append(
            f"- {cl['claim_id']}: {len(qs)} distinct queries; windows {', '.join(wins) or 'none'}; "
            f"sources answered: {', '.join(srcs) or 'none'}"
        )
    if failed_sources:
        lines.append(
            "- Sources that failed on some queries (those queries were NOT searched there): "
            + "; ".join(f"{s} ({len(q)})" for s, q in sorted(failed_sources.items()))
        )
    rv = state["reviews"][0] if state["reviews"] else None
    if rv is None:
        lines.append("- Cross-family review: not recorded")
    elif rv["status"] == "completed":
        lines.append(
            f"- Cross-family review: completed by {rv['reviewer_family']} / {rv['reviewer_model']} "
            f"(effort {rv['reviewer_effort']}); session family {rv['session_family']}"
        )
    else:
        lines.append(f"- Cross-family review: NOT COMPLETED — {rv['reason']}")
    flagged = [e for e in state["evidence"] if e["flags"]]
    if flagged:
        lines.append(
            f"- Evidence rows with flags: {len(flagged)} ("
            + ", ".join(sorted({f for e in flagged for f in e["flags"]}))
            + ")"
        )
    if warnings:
        lines += ["", "## Warnings"] + [f"- {w}" for w in warnings]
    return {"project": proj, "warnings": warnings, "text": "\n".join(lines) + "\n"}


__all__ = [
    "export_novelty_report",
    "export_review_packet",
    "get_novelty_state",
    "save_assessment",
    "save_claims",
    "save_evidence",
    "save_review",
    "verify_evidence_row",
    "verify_pending",
    "verify_pending_for_version",
    "project_label",
    "ledger_fields",
]
