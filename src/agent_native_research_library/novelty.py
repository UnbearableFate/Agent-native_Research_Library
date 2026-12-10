"""Records of a novelty check (ADR 0010): claims, evidence, assessments, reviews, review packet.

Everything here is project-scoped and append-only. The library stores, validates, verifies and
exports; it never judges novelty and never calls an LLM. Verdicts and the reviewer's identity are
the calling session's, stored with the coverage that supports them so they can be audited.

``project`` is an organisational label, not an access control: any agent on this machine that
names the project can read it. Nothing here is exported by ``passport``, ``pdfs`` or BibTeX.
"""

from __future__ import annotations

import bisect
import json
import logging
import re
import unicodedata
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from . import retrieval
from .dates import PUBLIC_KINDS, latest_possible
from .library import Library, LibraryError
from .ragflow import RagflowError
from .registry import new_id
from .schemas import utcnow

log = logging.getLogger(__name__)

CLAIM_KINDS = ("mechanism", "setup", "finding")
VERDICTS = ("prior_art", "partial_overlap", "no_equivalent_found", "insufficient_evidence")
BASES = ("fulltext", "abstract")
FORMS = ("verbatim", "paraphrase")
PURPOSES = ("window", "unbounded", "citation", "rephrase")
REVIEW_STATUS = ("completed", "not_completed")
FAMILIES = ("claude", "gpt", "gemini", "other")
LOCATOR_KEYS = ("section", "page", "equation", "table", "figure", "algorithm", "note")
MAX_EXCERPT = 1500
MIN_VERIFIABLE = 15  # normalised characters; a shorter excerpt cannot be told from a coincidence
MIN_PIECE = 10  # the same, for each part of an excerpt that was elided with an ellipsis
MAX_ELISION_TOKENS = 60  # the parts of an elided quote must lie this close together in the text
# Reasons a pending row can only leave by asking RAGFlow again: reads re-ask at most this often.
NETWORK_REASONS = (
    "ragflow_unavailable",
    "chunk_list_incomplete",
    "index_unavailable",
    "verification_error",
)
RECHECK_BACKOFF_S = 30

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
    if not claim_label or not claim_label.strip():
        raise LibraryError("invalid_argument", "claim_label must name the old claim label")
    with lib.registry.write() as c:
        claim = _latest_claims(c, proj).get(cid)
        if claim is None:
            raise LibraryError("not_found", f"project {proj} has no claim {cid}")
        cur = c.execute(
            "UPDATE novelty_evidence SET claim_id=?, claim_revision=? WHERE project=? AND "
            "claim_label=? AND claim_id IS NULL AND legacy_key IS NOT NULL",
            (cid, claim["revision"], proj, claim_label[:200]),
        )
    return {"project": proj, "claim_id": cid, "claim_label": claim_label, "attached": cur.rowcount}


def ledger_fields(
    lib: Library,
    *,
    project: str | None,
    claim_id: str | None,
    purpose: str | None,
    cutoff_date: str | None,
    year_from: int | None = None,
    year_to: int | None = None,
) -> dict[str, Any]:
    """Validate the novelty-check attribution of a search and return its ``search_runs`` fields
    (empty for a plain search). A search labelled ``unbounded`` must not carry a start year, nor
    an end year before the cut-off year."""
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
    if purpose == "unbounded" and year_from is not None:
        raise LibraryError(
            "invalid_argument",
            "purpose=unbounded means no start-year filter; drop year_from or use purpose=window",
        )
    cutoff = _day("cutoff_date", cutoff_date)
    if purpose == "unbounded" and year_to is not None and year_to < int(cutoff[:4]):
        raise LibraryError(
            "invalid_argument",
            f"purpose=unbounded must reach the cut-off year ({cutoff[:4]}); year_to={year_to} "
            "ends earlier. Drop year_to or use purpose=window",
        )
    return {"project": proj, "claim_id": cid, "purpose": purpose, "cutoff_date": cutoff}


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
            if isinstance(v, bool) or (isinstance(v, float) and v != int(v)):
                raise LibraryError("invalid_argument", "locator.page must be a page number")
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


def _fulltext_version(lib: Library, paper: dict[str, Any], version_id: str | None) -> str:
    """The version a ``fulltext`` excerpt belongs to: the one given, else the one ``read_paper``
    reads (the latest indexed version, else the latest archived one), so the quote is checked
    against the text the agent actually saw."""
    versions = {v["version_id"]: v for v in paper["versions"]}
    archived = [v for v in paper["versions"] if v.get("digest")]
    if version_id is not None:
        if version_id not in versions:
            raise LibraryError(
                "not_found", f"version {version_id} does not belong to paper {paper['paper_id']}"
            )
        if not versions[version_id].get("digest"):
            raise LibraryError(
                "basis_unsupported",
                f"version {version_id} has no archived PDF; basis=fulltext is not possible",
            )
        return version_id
    if not archived:
        raise LibraryError(
            "basis_unsupported",
            "basis=fulltext needs an archived PDF of this paper (fetch_paper first); "
            "use basis=abstract for 'abstract only' evidence",
        )
    indexed = retrieval.indexed_documents(lib, archived)
    return str((indexed[-1][0] if indexed else archived[-1])["version_id"])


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
    statement of what the paper shows at that place; never machine-checked). Saving the same
    excerpt again for the same claim revision, paper, version and place returns the stored row.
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
    if version_id is not None and version_id not in {v["version_id"] for v in paper["versions"]}:
        raise LibraryError("not_found", f"version {version_id} does not belong to paper {pid}")
    vid = _fulltext_version(lib, paper, version_id) if basis == "fulltext" else None

    state = "not_applicable" if form == "paraphrase" else "pending"
    with reg.write() as c:  # find-or-insert in one transaction: a retry never duplicates the row
        dup = c.execute(
            "SELECT evidence_id FROM novelty_evidence WHERE project=? AND claim_id=? AND "
            "claim_revision=? AND paper_id=? AND version_id IS ? AND basis=? AND form=? AND "
            "excerpt=? AND locator_json=? AND legacy_key IS NULL",
            (proj, cid, claim["revision"], pid, vid, basis, form, text, _dumps(loc)),
        ).fetchone()
        duplicate = dup is not None
        evidence_id = dup["evidence_id"] if dup else new_id()
        if not duplicate:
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
        verify_evidence_row(lib, evidence_id)  # never raises: a failed check leaves it pending
    row = _evidence_row(lib, evidence_id)
    return {
        "evidence_id": evidence_id,
        "duplicate": duplicate,
        "project": proj,
        "claim_id": cid,
        "claim_revision": claim["revision"],
        "paper_id": pid,
        "version_id": row["version_id"],
        "basis": basis,
        "form": form,
        "quote_state": row["quote_state"],
        "quote_detail": row["quote_detail"],
        "note": _STATE_NOTES[row["quote_state"]],
    }


_STATE_NOTES = {
    "verified": "the excerpt was found in the parsed text (MinerU output; formulas may differ from the PDF)",
    "not_found": "indexed text exists but the excerpt was not found: a quote error, or a formula/OCR difference; check the PDF",
    "pending": "not checked yet (see quote_detail.reason); it is re-checked when the version finishes "
    "indexing and whenever get_novelty_state or an export is called, or by `research-library novelty verify`",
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


# -- quote matching ---------------------------------------------------------------------------------
# A quote is compared with the parsed text as a sequence of word tokens, so it must start and end
# on token boundaries ("by 3" is not found in "by 37%"). Whitespace, case, ligatures, quote marks
# and layout line breaks do not matter; signs and comparison symbols do ("p < 0.05" is not "p > 0.05"). A hyphen at the end of a line is tried both ways, joined
# ("optimi-\nzation") and kept ("state-of-the-\nart"), for the text and for the quote.
_FOLD = {0x2010: "-", 0x2011: "-", 0x2212: "-", 0x00AD: None}  # hyphens, minus sign; soft hyphen
_CJK = "぀-ヿ㐀-䶿一-鿿豈-﫿"
# Word runs, decimal numbers and CJK characters are tokens; so are the signs and comparison
# symbols that change what a number says (a leading + or -, < > = ≤ ≥ ≠ ± × % ...).
_TOKEN = re.compile(rf"\d+(?:[.,]\d+)+|(?<!\w)[+\-](?=\d)|[<>=≤≥≠≈±×÷%]|[{_CJK}]|[^\W_{_CJK}]+")
_LINE_HYPHEN = re.compile(r"-[ \t]*\r?\n[ \t]*")
_ELLIPSIS = re.compile(r"\s*(?:\[\s*(?:\.{3}|…)\s*\]|\(\s*(?:\.{3}|…)\s*\)|\.(?:\s*\.){2,}|…)\s*")


def _streams(texts: list[str]) -> tuple[list[tuple[str, int, int]], list[tuple[str, int, int]]]:
    """Token streams of ``texts`` (one per chunk, read in the given order) as
    ``(token, first_chunk, last_chunk)``: with line-end hyphens kept, and with them joined."""
    folded = [unicodedata.normalize("NFKC", t).translate(_FOLD).casefold() for t in texts]
    starts: list[int] = []
    pos = 0
    for f in folded:
        starts.append(pos)
        pos += len(f) + 1
    text = "\n".join(folded)
    ms = list(_TOKEN.finditer(text))
    chunk = [bisect.bisect_right(starts, m.start()) - 1 for m in ms]
    kept = [(m.group(), chunk[i], chunk[i]) for i, m in enumerate(ms)]
    joined: list[tuple[str, int, int]] = []
    i = 0
    while i < len(ms):
        tok, first, last = ms[i].group(), chunk[i], chunk[i]
        while i + 1 < len(ms) and _LINE_HYPHEN.fullmatch(text[ms[i].end() : ms[i + 1].start()]):
            i += 1
            tok += ms[i].group()
            last = chunk[i]
        joined.append((tok, first, last))
        i += 1
    return kept, joined


def normalise_for_match(text: str) -> str:
    """The token form of ``text`` used for matching (line-end hyphens kept), space-separated."""
    return " ".join(t for t, _, _ in _streams([text])[0])


class _Hay:
    """A token stream searchable for a token sequence (matches start and end on token borders)."""

    def __init__(self, stream: list[tuple[str, int, int]]) -> None:
        self.stream = stream
        self.s = " " + " ".join(t for t, _, _ in stream) + " "
        self.offs: list[int] = []
        p = 1
        for t, _, _ in stream:
            self.offs.append(p)
            p += len(t) + 1

    def find(self, needle: list[str], from_tok: int = 0) -> int | None:
        if from_tok >= len(self.offs):
            return None
        at = self.s.find(" " + " ".join(needle) + " ", self.offs[from_tok] - 1)
        return None if at < 0 else bisect.bisect_left(self.offs, at + 1)


def _pieces(excerpt: str) -> list[str]:
    """The parts of an excerpt between ellipses (``...``, ``…``, ``[...]``), in order."""
    return [p for p in _ELLIPSIS.split(excerpt) if p.strip()]


def _needle_pieces(excerpt: str) -> tuple[list[list[str]], list[list[str]]] | None:
    """``(pieces_kept, pieces_joined)``, or None when the excerpt is too short to verify."""
    parts = _pieces(excerpt)
    kept: list[list[str]] = []
    joined: list[list[str]] = []
    for part in parts:
        k, j = _streams([part])
        kept.append([t for t, _, _ in k])
        joined.append([t for t, _, _ in j])
    sizes = [sum(len(t) for t in toks) for toks in kept]
    if not sizes or sum(sizes) < MIN_VERIFIABLE or (len(parts) > 1 and min(sizes) < MIN_PIECE):
        return None
    return kept, joined


def _match(haystacks: list[_Hay], excerpt: str) -> tuple[bool, set[int], int, int] | None:
    """Look for ``excerpt`` in the token streams. Returns ``(found, chunks, occurrences, pieces)``
    or ``None`` when the excerpt is too short."""
    pieces = _needle_pieces(excerpt)
    if pieces is None:
        return None
    kept, joined = pieces
    for hay, needles in (
        (haystacks[0], kept),
        (haystacks[1], joined),
        (haystacks[0], joined),
        (haystacks[1], kept),
    ):
        chunks: set[int] = set()
        if len(needles) == 1:  # every occurrence counts, so every page it is on is reported
            toks = needles[0]
            i = hay.find(toks)
            hits = 0
            while i is not None:
                hits += 1
                for _, c0, c1 in hay.stream[i : i + len(toks)]:
                    chunks.update(range(c0, c1 + 1))
                i = hay.find(toks, i + 1)
            if hits:
                return True, chunks, hits, 1
            continue
        spans = _chain(hay, needles)  # elided quote: every part, in order, close together
        if spans:
            for i, n in spans:
                for _, c0, c1 in hay.stream[i : i + n]:
                    chunks.update(range(c0, c1 + 1))
            return True, chunks, 1, len(needles)
    return False, set(), 0, len(kept)


def _chain(hay: _Hay, needles: list[list[str]]) -> list[tuple[int, int]] | None:
    """``(start, length)`` of each part of an elided quote, or None. Each part must start within
    ``MAX_ELISION_TOKENS`` tokens after the end of the previous one: an ellipsis hides a few
    words, not a distance of pages."""
    first = needles[0]
    i = hay.find(first)
    while i is not None:
        spans = [(i, len(first))]
        end = i + len(first)
        for toks in needles[1:]:
            j = hay.find(toks, end)
            if j is None or j - end > MAX_ELISION_TOKENS:
                break
            spans.append((j, len(toks)))
            end = j + len(toks)
        else:
            return spans
        i = hay.find(first, i + 1)
    return None


def _orderings(chunks: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Plausible reading orders of a document's chunks: by page then top (what RAGFlow and
    ``read_paper`` give), and by page, then column, then top (two-column papers)."""
    by_top = sorted(chunks, key=_chunk_order)
    cols = sorted(chunks, key=_chunk_order_columns(chunks))
    return [by_top] if cols == by_top else [by_top, cols]


def _box(c: dict[str, Any]) -> tuple[int, float, float, float] | None:
    pos = c.get("positions") or []
    try:
        p = pos[0]
        return int(p[0]), float(p[1]), float(p[2]), float(p[3])
    except (TypeError, ValueError, IndexError, KeyError):
        return None


def _chunk_order(c: dict[str, Any]) -> tuple[int, int, float]:
    b = _box(c)
    return (0, b[0], b[3]) if b else (1, 0, 0.0)


def _chunk_order_columns(chunks: list[dict[str, Any]]) -> Any:
    width: dict[int, float] = {}
    left: dict[int, float] = {}
    for c in chunks:
        b = _box(c)
        if b:
            width[b[0]] = max(width.get(b[0], 0.0), b[2])
            left[b[0]] = min(left.get(b[0], b[1]), b[1])

    def key(c: dict[str, Any]) -> tuple[int, int, int, float]:
        b = _box(c)
        if not b:
            return (1, 0, 0, 0.0)
        mid = (left[b[0]] + width[b[0]]) / 2
        return (0, b[0], 0 if b[1] < mid else 1, b[3])

    return key


def _find_in_chunks(
    excerpt: str,
    chunks: list[dict[str, Any]],
    complete: bool,
    want_page: int | None,
    memo: dict[Any, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Look for ``excerpt`` in the parsed chunks. Returns the quote state and detail.

    A quote may cross a chunk boundary, so the search runs over the chunks joined in reading
    order (two plausible orders are tried); the pages of the chunks it overlaps are where it was
    found. ``memo`` keeps the reading orders and their token streams of this document, so a run
    over many rows tokenises it once."""
    memo = {} if memo is None else memo
    orders = memo.get("orders")
    if orders is None:
        orders = memo["orders"] = _orderings(chunks)
    found: tuple[set[int], int, int, list[dict[str, Any]]] | None = None
    for k, ordered in enumerate(orders):
        hays = memo.get(k)
        if hays is None:
            hays = memo[k] = [_Hay(s) for s in _streams([c.get("content", "") for c in ordered])]
        m = _match(hays, excerpt)
        if m is None:
            return "unverifiable", {"reason": "excerpt_too_short"}
        if m[0]:
            found = (m[1], m[2], m[3], ordered)
            break
    if found is None:
        if not complete:
            # the list RAGFlow returned is shorter than the indexed chunk count: absence proves nothing
            return "pending", {"reason": "chunk_list_incomplete"}
        return "not_found", {"against": "parsed text"}
    idx, hits, pieces, ordered = found
    pages = sorted({int(p[0]) for i in idx for p in (ordered[i].get("positions") or []) if p})
    detail: dict[str, Any] = {
        "against": "parsed text",
        "occurrences": hits,
        "pages_found": pages or None,
        "locator_page_matches": (want_page in pages) if (want_page and pages) else None,
    }
    if pieces > 1:
        detail["elided_parts"] = pieces  # verified, but an ellipsis hides words
    return "verified", detail


def _find_in_text(excerpt: str, text: str) -> tuple[str, dict[str, Any]]:
    m = _match([_Hay(s) for s in _streams([text])], excerpt)
    if m is None:
        return "unverifiable", {"reason": "excerpt_too_short"}
    return ("verified" if m[0] else "not_found"), {"against": "stored abstract"}


class _IndexCache:
    """Parsed text of versions for one verification run: each version is listed once, and after
    the first RAGFlow failure no further listing is attempted."""

    def __init__(self, lib: Library) -> None:
        self.lib = lib
        self.down: str | None = None
        self._seen: dict[str, tuple[str, Any]] = {}
        self.memo: dict[str, dict[Any, Any]] = {}  # per version: reading orders and token streams

    def lookup(self, version_id: str) -> tuple[str, Any]:
        """``("chunks", (chunks, complete))``, ``("not_indexed", None)``, ``("parse_failed",
        None)``, ``("error", message)`` (this version cannot be read) or ``("down", message)``."""
        if version_id in self._seen:
            return self._seen[version_id]
        docs = self.lib.registry.index_documents_for_version(version_id)
        indexed = [d for d in docs if d["state"] == "indexed"]
        out: tuple[str, Any]
        if indexed:
            if self.down is not None:
                return "down", self.down
            try:
                out = "chunks", retrieval.fetch_chunks(self.lib, indexed[-1])
            except RagflowError as e:
                if getattr(e, "retryable", True):
                    self.down = str(e)[:120]
                    return "down", self.down
                out = "error", str(e)[:120]  # this document only (e.g. its dataset is unknown)
            except LibraryError as e:  # e.g. the API key is missing: nothing can be read
                self.down = str(e)[:120]
                return "down", self.down
        elif docs and all(d["state"] == "parse_failed" for d in docs):
            out = "parse_failed", None
        else:
            out = "not_indexed", None
        self._seen[version_id] = out
        return out


def _check(lib: Library, row: dict[str, Any], cache: _IndexCache) -> tuple[str, dict[str, Any]]:
    """The quote state and detail of one verbatim evidence row."""
    if row["basis"] == "abstract":
        abstract = (lib.registry.get_paper(row["paper_id"]) or {}).get("abstract")
        if not abstract:  # one may arrive with a later metadata update
            return "pending", {"reason": "no_stored_abstract"}
        return _find_in_text(row["excerpt"], abstract)
    if not row["version_id"]:
        return "unverifiable", {"reason": "no_version"}
    kind, payload = cache.lookup(row["version_id"])
    if kind == "down":
        return "pending", {"reason": "ragflow_unavailable", "error": payload}
    if kind == "error":
        return "pending", {"reason": "index_unavailable", "error": payload}
    if kind == "parse_failed":
        return "pending", {"reason": "parse_failed"}
    if kind == "not_indexed":
        return "pending", {"reason": "not_indexed_yet"}
    chunks, complete = payload
    memo = cache.memo.setdefault(row["version_id"], {})
    return _find_in_chunks(row["excerpt"], chunks, complete, row["locator"].get("page"), memo)


def verify_evidence_row(lib: Library, evidence_id: str, *, cache: _IndexCache | None = None) -> str:
    """Check one verbatim evidence row against the text the library holds. Returns its state.

    ``abstract`` evidence is checked against the stored abstract; ``fulltext`` evidence against the
    parsed chunks of its version. A cause that can pass (no parsed text yet, a failed parse, a
    RAGFlow outage, an incomplete chunk list) leaves the row ``pending`` with the reason, never a
    failure. The write is conditional on the row not having changed since it was read, a
    ``pending`` result never replaces a ``verified`` or ``not_found`` one, and a result equal to the
    stored one is not written again (except a retry that needs RAGFlow: its timestamp is what the
    read-path back-off uses). A failed check never raises; a database that cannot be written does."""
    row = _evidence_row(lib, evidence_id)
    if row["form"] != "verbatim":
        return str(row["quote_state"])
    try:
        state, detail = _check(lib, row, cache or _IndexCache(lib))
    except Exception as e:  # noqa: BLE001 - a check must never fail the caller or the index job
        log.warning("evidence verification failed for %s", evidence_id, exc_info=True)
        state, detail = "pending", {"reason": "verification_error", "error": type(e).__name__}
    if state == "pending" and row["quote_state"] in ("verified", "not_found"):
        return str(row["quote_state"])
    if (
        state == row["quote_state"]
        and detail == row["quote_detail"]
        and detail.get("reason") not in NETWORK_REASONS
    ):
        return state
    with lib.registry.write() as c:
        cur = c.execute(
            "UPDATE novelty_evidence SET quote_state=?, quote_checked_at=?, quote_detail_json=? "
            "WHERE evidence_id=? AND quote_state IS ? AND quote_checked_at IS ?",
            (
                state,
                utcnow(),
                _dumps(detail),
                evidence_id,
                row["quote_state"],
                row["quote_checked_at"],
            ),
        )
        if cur.rowcount == 0:  # someone else wrote meanwhile (the worker hook): theirs stands
            r = c.execute(
                "SELECT quote_state FROM novelty_evidence WHERE evidence_id=?", (evidence_id,)
            ).fetchone()
            return str(r["quote_state"])
    return state


def verify_pending(
    lib: Library,
    *,
    project: str | None = None,
    version_id: str | None = None,
    limit: int = 200,
    backoff_s: int = 0,
) -> dict[str, Any]:
    """Re-check evidence still ``pending`` (optionally of one project or version). Each version's
    text is listed once, and the run stops asking RAGFlow after its first failure. With
    ``backoff_s`` a row whose last check needed RAGFlow and failed less than that many seconds ago
    is left alone (reads must not wait for a hung RAGFlow on every call)."""
    sql = (
        "SELECT evidence_id, quote_checked_at, quote_detail_json FROM novelty_evidence "
        "WHERE quote_state='pending'"
    )
    args: list[Any] = []
    if project:
        sql += " AND project=?"
        args.append(project_label(project))
    if version_id:
        sql += " AND version_id=?"
        args.append(version_id)
    sql += " ORDER BY version_id, created_at"
    with lib.registry.read() as c:
        rows = c.execute(sql, args).fetchall()
    now = datetime.now(UTC)
    ids = [r["evidence_id"] for r in rows if not _backed_off(r, now, backoff_s)]
    ids = ids[: max(1, min(limit, 1000))]
    counts: dict[str, int] = {}
    cache = _IndexCache(lib)
    for eid in ids:
        st = verify_evidence_row(lib, eid, cache=cache)
        counts[st] = counts.get(st, 0) + 1
    return {"checked": len(ids), "states": counts}


def _backed_off(row: Any, now: datetime, backoff_s: int) -> bool:
    if backoff_s <= 0 or not row["quote_checked_at"]:
        return False
    reason = (json.loads(row["quote_detail_json"] or "null") or {}).get("reason")
    if reason not in NETWORK_REASONS:
        return False
    try:
        at = datetime.fromisoformat(row["quote_checked_at"].replace("Z", "+00:00"))
    except ValueError:
        return False
    return (now - at).total_seconds() < backoff_s


def verify_pending_for_version(lib: Library, version_id: str) -> None:
    """Called when a version finishes indexing; never raises (it must not fail the index job)."""
    try:
        verify_pending(lib, version_id=version_id)
    except Exception:  # noqa: BLE001
        log.warning("evidence verification after indexing failed", exc_info=True)


def _recheck(lib: Library, project: str) -> None:
    """Re-check this project's pending rows before they are read; best effort."""
    try:
        verify_pending(lib, project=project, backoff_s=RECHECK_BACKOFF_S)
    except Exception:  # noqa: BLE001
        log.warning("re-check of pending evidence failed", exc_info=True)


# -- assessments & reviews -------------------------------------------------------------------------------
def _bounds(value: str, precision: str) -> tuple[str, str]:
    """The first and last day a (possibly partial) date can stand for."""
    first = {"year": f"{value}-01-01", "month": f"{value}-01"}.get(precision, value)
    return first, latest_possible(value, precision)


def _elided(detail_json: str | None) -> bool:
    """Whether a verified quote matched only as separate parts (it contains an ellipsis)."""
    return bool((json.loads(detail_json or "null") or {}).get("elided_parts"))


def _assessment_warnings(
    lib: Library,
    proj: str,
    cid: str,
    claim: dict[str, Any],
    verdict: str,
    closest: str | None,
    cutoff: str,
) -> list[str]:
    """What the recorded facts do not support for this verdict. Computed from the records
    (windows, source status, claim revision, quote checks, dates), never from labels."""
    reg = lib.registry
    with reg.read() as c:
        ev = c.execute(
            "SELECT basis, form, quote_state, quote_detail_json, paper_id, claim_revision, "
            "legacy_key FROM novelty_evidence WHERE project=? AND claim_id=?",
            (proj, cid),
        ).fetchall()
        runs = c.execute(
            "SELECT window_from, window_to, sources_json FROM search_runs "
            "WHERE project=? AND claim_id=? AND mode='online'",
            (proj, cid),
        ).fetchall()
    # imported rows are unverified paraphrases and rows of an older revision describe another claim
    mine_all = [e for e in ev if e["paper_id"] == closest] if closest else []
    current = [
        e for e in ev if e["legacy_key"] is None and e["claim_revision"] == claim["revision"]
    ]
    warnings: list[str] = []
    if verdict in ("prior_art", "partial_overlap") and closest:
        mine = [e for e in current if e["paper_id"] == closest]
        if not mine:
            warnings.append(
                "no recorded evidence for the closest paper on this claim revision"
                + (" (only imported rows or rows of an earlier revision exist)" if mine_all else "")
            )
        else:
            if all(e["basis"] == "abstract" for e in mine):
                warnings.append("the evidence for the closest paper is abstract-only")
            verified = [
                e for e in mine if e["form"] == "verbatim" and e["quote_state"] == "verified"
            ]
            if not verified:
                warnings.append(
                    "no verbatim excerpt of the closest paper has been verified in its text"
                )
            elif all(_elided(e["quote_detail_json"]) for e in verified):
                warnings.append(
                    "the only verified excerpts of the closest paper are elided quotes (an "
                    "ellipsis can hide words such as a negation); quote one contiguous passage"
                )
            if any(e["quote_state"] == "not_found" for e in mine):
                warnings.append(
                    "some excerpts of the closest paper were not found in its parsed text"
                )
        paper = reg.get_paper(closest) or {}
        fp = paper.get("first_public_date")
        if not fp:
            warnings.append(
                "the closest paper's first public date is unknown; it cannot be shown to precede "
                f"the cut-off {cutoff}"
            )
        else:
            prec = paper.get("first_public_precision") or "day"
            earliest, latest = _bounds(fp, prec)
            if earliest > cutoff:
                warnings.append(
                    f"the closest paper's first public date ({fp}) is after the cut-off {cutoff}"
                )
            elif latest > cutoff:
                warnings.append(
                    f"the closest paper's first public date ({fp}, {prec} precision) may fall "
                    f"after the cut-off {cutoff}"
                )
    if verdict == "no_equivalent_found":
        answered = [
            r for r in runs if _source_names(json.loads(r["sources_json"] or "[]"), ok=True)
        ]
        if not answered:
            warnings.append(
                "no online search in which at least one source answered is recorded for this claim"
            )
        elif not any(
            r["window_from"] is None
            and (r["window_to"] is None or r["window_to"] >= int(cutoff[:4]))
            for r in answered
        ):
            warnings.append(
                "no unbounded search (no start-year filter, reaching the cut-off year) that a "
                "source answered is recorded for this claim"
            )
    if claim["revision"] > 1 and not [e for e in current]:
        warnings.append("the claim was revised and has no evidence recorded for its current text")
    return warnings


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
    it with ``warnings`` for what the recorded evidence and searches do not support. The warnings
    are kept as ``warnings_at_save``; state and report recompute them from the current records."""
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

    _recheck(lib, proj)  # quotes that were waiting for text are checked before they are judged
    warnings = _assessment_warnings(lib, proj, cid, claim, verdict, closest, cutoff)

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


def _qkey(query: str) -> str:
    return " ".join(query.lower().split())


def _window_label(wf: int | None, wt: int | None) -> str:
    if wf is None:
        return f"unbounded (to {wt})" if wt else "unbounded"
    return f"{wf}–{wt or 'now'}"


def _query_ledger(c: Any, project: str) -> list[dict[str, Any]]:
    """One entry per (claim, query text, window); never merges searches that asked different things.

    For each source the entry keeps the latest attempt and the latest answered run.
    ``sources_failed`` are the sources whose latest attempt in this window failed (that window was
    not searched there); ``sources_ok`` those whose latest attempt answered. ``last_full_run`` is
    the date from which every source ever asked in this window has an answered search (the oldest
    of their latest answered runs; ``None`` while one never answered): resume from there."""
    rows = c.execute(
        "SELECT query, mode, purpose, claim_id, window_from, window_to, cutoff_date, "
        "sources_json, created_at FROM search_runs WHERE project=? ORDER BY created_at, rowid",
        (project,),
    ).fetchall()
    ledger: dict[tuple[str | None, str, int | None, int | None, str | None], dict[str, Any]] = {}
    for r in rows:
        sources = json.loads(r["sources_json"] or "[]")
        legacy = (
            str(sources[0].get("window") or "") if r["mode"] == "imported" and sources else None
        )
        key = (r["claim_id"], _qkey(r["query"]), r["window_from"], r["window_to"], legacy)
        day = r["created_at"][:10]
        e = ledger.setdefault(
            key,
            {
                "claim_id": r["claim_id"],
                "query": r["query"],
                "window_from": r["window_from"],
                "window_to": r["window_to"],
                "window": (
                    f"imported: {legacy or 'no window stated'}"
                    if legacy is not None
                    else _window_label(r["window_from"], r["window_to"])
                ),
                "runs": 0,
                "first_run": day,
                "purposes": set(),
                "sources": {},
            },
        )
        e.update(
            runs=e["runs"] + 1,
            last_run=day,
            last_purpose=r["purpose"],
            cutoff_date=r["cutoff_date"],
            imported=r["mode"] == "imported",
        )
        if r["purpose"]:
            e["purposes"].add(r["purpose"])
        ok, failed = _source_names(sources, ok=True), _source_names(sources, ok=False)
        for name in sorted(ok | failed):
            st = e["sources"].setdefault(name, {"latest": None, "last_ok": None})
            st["latest"] = "ok" if name in ok else "failed"
            if name in ok:
                st["last_ok"] = day
    for e in ledger.values():
        srcs = e["sources"]
        e["purposes"] = sorted(e["purposes"])
        e["sources_ok"] = sorted(n for n, st in srcs.items() if st["latest"] == "ok")
        e["sources_failed"] = sorted(n for n, st in srcs.items() if st["latest"] == "failed")
        oks = [st["last_ok"] for st in srcs.values()]
        e["last_full_run"] = min(oks) if oks and None not in oks else None
    return list(ledger.values())


def get_novelty_state(lib: Library, project: str) -> dict[str, Any]:
    """Everything a new run needs before it starts: claims, evidence with staleness, queries
    already run (with last execution date), judgements, reviews, and the configured subagent."""
    proj = project_label(project)
    reg = lib.registry
    _recheck(lib, proj)  # evidence that was waiting for text is checked now, if the text is there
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
                    "title": paper.get("title") or e["legacy_title"],
                    "first_public_date": paper.get("first_public_date"),
                    "claimed_first_public": next(
                        (
                            d["date"]
                            for d in paper.get("dates", [])
                            if d["kind"] == "claimed_first_public"
                        ),
                        None,
                    ),
                    "basis": e["basis"],
                    "claim_labels": set(),
                    "rows": 0,
                },
            )
            u["claim_labels"].add(e["claim_label"] or "(unlabelled)")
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
        if e["quote_state"] == "verified" and _elided(e["quote_detail_json"]):
            flags.append("quote_elided")
        detail = json.loads(e["quote_detail_json"] or "null") or {}
        if e["legacy_key"]:
            flags.append("imported_unverified")
        evidence.append(
            {
                "evidence_id": e["evidence_id"],
                "claim_id": e["claim_id"],
                "claim_label": e["claim_label"],
                "claim_revision": e["claim_revision"],
                "paper_id": e["paper_id"],
                "title": paper.get("title") or e["legacy_title"],
                "first_public_date": paper.get("first_public_date"),
                "version_id": e["version_id"],
                "basis": e["basis"],
                "form": e["form"],
                "locator": json.loads(e["locator_json"]),
                "quote_state": e["quote_state"],
                "quote_reason": detail.get("reason"),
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
                "queries_run": len({_qkey(q["query"]) for q in qs}),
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
                # what the records support NOW (quotes verified since, dates that arrived)
                "warnings": _assessment_warnings(
                    lib,
                    proj,
                    a["claim_id"],
                    {**claims[a["claim_id"]], "revision": a["claim_revision"]},
                    a["verdict"],
                    a["closest_paper_id"],
                    a["cutoff_date"],
                )
                if a["claim_id"] in claims
                else json.loads(a["warnings_json"]),
                "warnings_at_save": json.loads(a["warnings_json"]),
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
            "queries has one entry per (claim, query, window). To continue an entry, search it again with the same window (same year filters); last_full_run is the date from which every source asked in that window has an answered search (null = redo it), not last_run; sources_failed = not searched there in that window. Add at least one unseen phrasing per claim. assessments[].warnings are recomputed from the current records; warnings_at_save are the ones given when it was saved.",
            "imported_unattached = rows imported from a legacy .novelty directory that belong to no claim yet (paraphrases, not machine-verified); re-record what you rely on with save_evidence. "
            "Evidence flags: claim_revised, abstract_only, newer_version_archived, quote_not_found, quote_pending, quote_elided (verified as separate parts of an elided quote), imported_unverified.",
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
    reported = sorted(
        {
            f"{d['source']} {d['kind']} {d['date']}"
            for d in paper.get("dates") or []
            if d["kind"] in PUBLIC_KINDS
        }
    )
    if len(reported) > 1:
        when += " [reported: " + "; ".join(reported) + "]"
    return f"{paper.get('title') or 'untitled'} — {authors} — {link or 'no stable link'} — {when}"


def export_review_packet(
    lib: Library,
    project: str,
    claim_ids: list[str] | None = None,
    *,
    include_proposal: bool = True,
) -> dict[str, Any]:
    """The independent reviewer's material: proposal, numbered claims with their necessary
    conditions, candidate links and evidence excerpts. No verdicts, no generated notes.

    The packet is what leaves this machine when the review is run by another provider's model;
    ``include_proposal=False`` leaves the proposal text out (the claims and excerpts remain)."""
    proj = project_label(project)
    reg = lib.registry
    _recheck(lib, proj)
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
    if prop and include_proposal:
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
            check = e["quote_state"] + (
                " (elided: separate parts of the quote were found close together)"
                if e["quote_state"] == "verified" and _elided(e["quote_detail_json"])
                else ""
            )
            lines.append(
                f"- {p.get('title') or e['paper_id']} [{what}; {kind}; {loc}; "
                f"checked {e['verified_on'] or 'date unknown'}; text check: {check}]"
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
        "excludes": "verdicts, session conclusions and model-written notes"
        + ("" if include_proposal else "; the proposal text"),
        "contains_proposal": bool(prop) and include_proposal,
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
        current = next((x for x in state["assessments"] if x["claim_id"] == cl["claim_id"]), None)
        for w in current["warnings"] if current else json.loads(a["warnings_json"]):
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
    failed: list[str] = []
    for cl in state["claims"]:
        qs = by_claim.get(cl["claim_id"], [])
        distinct = len({_qkey(q["query"]) for q in qs})
        lines.append(f"- {cl['claim_id']}: {distinct} distinct queries")
        for wlabel in sorted({q["window"] for q in qs}):
            wq = [q for q in qs if q["window"] == wlabel]
            if all(q["imported"] for q in wq):
                lines.append(f"  - {wlabel}: {len(wq)} imported queries (source status unknown)")
                continue
            parts = []
            for src in sorted({n for q in wq for n in q["sources"]}):
                asked = [q for q in wq if src in q["sources"]]
                bad = [q for q in asked if src in q["sources_failed"]]
                parts.append(
                    f"{src} answered {len(asked) - len(bad)}/{len(asked)}"
                    + (" — NOT searched there on the rest" if bad else "")
                )
                failed += [f"{cl['claim_id']} {wlabel} {src}: {q['query']}" for q in bad]
            lines.append(f"  - {wlabel}: {len(wq)} queries; " + "; ".join(parts))
    if failed:
        lines.append(
            "- Searches where a source failed (those windows were NOT searched there): "
            + str(len(failed))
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
    if failed:
        warnings += [f"search failed, not searched there: {f}" for f in failed]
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
