"""Records of a novelty check (ADR 0010): claims, evidence, assessments, reviews, review packet.

Everything here is project-scoped and append-only. The library stores, validates, verifies and
exports; it never judges novelty and never calls an LLM. Verdicts and the reviewer's identity are
the calling session's, stored with the coverage that supports them so they can be audited.

``project`` is an organisational label, not an access control: any agent on this machine that
names the project can read it. Nothing here is exported by ``passport``, ``pdfs`` or BibTeX.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import UTC, date, datetime
from typing import Any

from .dates import PUBLIC_KINDS, latest_possible
from .identifiers import edition_order
from .ledger import qkey, query_ledger
from .library import Library, LibraryError
from .quotes import CHECKPOINT_DEADLINE_S, IndexCache, check_in_version, check_mode, find_in_text
from .registry import new_id
from .schemas import utcnow

log = logging.getLogger(__name__)

CLAIM_KINDS = ("mechanism", "setup", "finding")
VERDICTS = ("prior_art", "partial_overlap", "no_equivalent_found", "insufficient_evidence")
BASES = ("fulltext", "abstract")
FORMS = ("verbatim", "paraphrase")
REVIEW_STATUS = ("completed", "not_completed")
FAMILIES = ("claude", "gpt", "gemini", "other")
LOCATOR_KEYS = ("section", "page", "equation", "table", "figure", "algorithm", "note")
MAX_EXCERPT = 1500
# Reasons a pending row can only leave by asking RAGFlow again: reads re-ask at most this often.
NETWORK_REASONS = (
    "ragflow_unavailable",
    "chunk_list_incomplete",
    "index_unavailable",
    "deadline_exhausted",
    "verification_error",
)
RECHECK_BACKOFF_S = 30

_LABEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")
_CLAIM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,23}$")
_PROPOSAL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,19}$")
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


def proposal_label(proposal_id: str | None) -> str:
    """A proposal id (ADR 0011 D1), at most 20 characters so that ``<proposal_id>.C<n>`` fits a
    claim id; ``None`` or empty is the default proposal ``""``."""
    p = _clean(str(proposal_id or ""))
    if p and not _PROPOSAL.match(p):
        raise LibraryError(
            "invalid_argument",
            "proposal_id must be a short label (at most 20 letters, digits, . _ -)",
        )
    return p


def _proposal_name(pid: str) -> str:
    return pid or "(default)"


def check_claim_id(claim_id: str) -> str:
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


# -- claims & proposal ---------------------------------------------------------------------------
def save_claims(
    lib: Library,
    project: str,
    claims: list[dict[str, Any]],
    *,
    proposal: str | None = None,
    proposal_id: str | None = None,
    agent: str | None = None,
    model: str | None = None,
) -> dict[str, Any]:
    """Store numbered claims (and optionally the proposal text) as new revisions.

    A claim whose text, kind, hypothesis flag and conditions are unchanged stays as it is; a
    changed claim gets the next revision. Evidence and assessments refer to a claim revision, so
    a revised claim marks them stale in ``get_novelty_state``. Claims are never deleted.

    ``proposal_id`` names one proposal of the project (one hypothesis of a run, ADR 0011 D1); the
    default is ``""``. Claim ids stay unique within the project: a claim id that belongs to another
    proposal is refused (nothing of the call is stored), it is never silently revised.
    """
    proj = project_label(project)
    pid = proposal_label(proposal_id)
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
        cid = check_claim_id(item.get("claim_id", ""))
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
                "SELECT revision, kind, hypothesis, text, conditions_json, proposal_id "
                "FROM novelty_claims WHERE owner_uid=anrl_uid() AND project=? AND claim_id=? ORDER BY revision DESC LIMIT 1",
                (proj, p["claim_id"]),
            ).fetchone()
            if row is not None and row["proposal_id"] != pid:
                raise LibraryError(
                    "claim_in_other_proposal",
                    f"claim {p['claim_id']} belongs to proposal "
                    f"{_proposal_name(row['proposal_id'])}; use another claim id (with a proposal: "
                    f"<proposal_id>.C<n>)",
                )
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
                "conditions_json,agent,model,created_at,proposal_id) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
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
                    pid,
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
                "SELECT revision, text FROM novelty_proposals WHERE owner_uid=anrl_uid() AND project=? AND proposal_id=? "
                "ORDER BY revision DESC LIMIT 1",
                (proj, pid),
            ).fetchone()
            if last is not None and last["text"] == prop:
                proposal_rev = last["revision"]
            else:
                proposal_rev = (last["revision"] + 1) if last else 1
                c.execute(
                    "INSERT INTO novelty_proposals (project,proposal_id,revision,text,agent,model,"
                    "created_at) VALUES (?,?,?,?,?,?,?)",
                    (proj, pid, proposal_rev, prop, agent_l, model_l, now),
                )
    return {
        "project": proj,
        "proposal_id": pid,
        "claims": results,
        "proposal_revision": proposal_rev,
    }


def _latest_claims(
    c: Any, project: str, proposal_id: str | None = None
) -> dict[str, dict[str, Any]]:
    """The latest revision of each claim of the project, or of one proposal."""
    sql = (
        "SELECT * FROM novelty_claims WHERE owner_uid=anrl_uid() AND project=? AND revision="
        "(SELECT MAX(revision) FROM novelty_claims x WHERE x.owner_uid=novelty_claims.owner_uid AND x.project=novelty_claims.project "
        "AND x.claim_id=novelty_claims.claim_id)"
    )
    args: list[Any] = [project]
    if proposal_id is not None:
        sql += " AND proposal_id=?"
        args.append(proposal_id)
    rows = c.execute(sql + " ORDER BY claim_id", args).fetchall()
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = dict(r)
        d["conditions"] = json.loads(d.pop("conditions_json"))
        d["hypothesis"] = bool(d["hypothesis"])
        out[d["claim_id"]] = d
    return out


def _check_claim_revision(c: Any, project: str, claim_id: str, expected: int) -> None:
    """Fail fast before quote checks, then fence the write (including duplicate lookup)."""
    if type(expected) is not int or expected < 1:
        raise LibraryError("invalid_argument", "expected_claim_revision must be a positive integer")
    current = c.execute(
        "SELECT MAX(revision) FROM novelty_claims WHERE owner_uid=anrl_uid() AND project=? AND claim_id=?",
        (project, claim_id),
    ).fetchone()[0]
    if current is None:
        raise LibraryError(
            "not_found", f"project {project} has no claim {claim_id}; save_claims first"
        )
    if expected != current:
        raise LibraryError(
            "conflict", "stale claim revision; reread get_novelty_state and redo the affected work"
        )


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


def _fulltext_version(
    lib: Library, paper: dict[str, Any], version_id: str | None
) -> tuple[str, str]:
    """The version a ``fulltext`` excerpt belongs to, with the reason: the one given
    (``pinned``), else the one an unpinned ``read_paper`` reads (the newest archived edition)."""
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
        return version_id, "pinned"
    if not archived:
        raise LibraryError(
            "basis_unsupported",
            "basis=fulltext needs an archived PDF of this paper (submit the source file first); "
            "use basis=abstract for 'abstract only' evidence",
        )
    return str(edition_order(archived)[-1]["version_id"]), "latest_archived"


def save_evidence(
    lib: Library,
    *,
    project: str,
    claim_id: str,
    expected_claim_revision: int,
    paper_id: str,
    excerpt: str,
    locator: dict[str, Any] | None,
    basis: str,
    form: str = "verbatim",
    version_id: str | None = None,
    verified_on: str | None = None,
    agent: str | None = None,
    model: str | None = None,
    evidence_mode: str = "available_index",
) -> dict[str, Any]:
    """Store what a paper says about a claim, and where. No judgement belongs here.

    ``basis`` = ``fulltext`` (the original was read; needs an archived PDF and a locator) or
    ``abstract`` ("abstract only"). ``form`` = ``verbatim`` (copied from the paper; the library
    looks for it in the parsed text, or in the stored abstract) or ``paraphrase`` (the author's
    statement of what the paper shows at that place; never machine-checked). Saving the same
    excerpt again for the same claim revision, paper, version and place returns the stored row.

    ``evidence_mode`` = ``local_only`` checks the quote against the native text (and text
    snapshots) without contacting RAGFlow; ``available_index`` also reads the index of an indexed
    version."""
    proj = project_label(project)
    cid = check_claim_id(claim_id)
    mode = check_mode(evidence_mode)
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
        _check_claim_revision(c, proj, cid, expected_claim_revision)
    if version_id is not None and version_id not in {v["version_id"] for v in paper["versions"]}:
        raise LibraryError("not_found", f"version {version_id} does not belong to paper {pid}")
    vid, selection = (
        _fulltext_version(lib, paper, version_id) if basis == "fulltext" else (None, None)
    )

    state = "not_applicable" if form == "paraphrase" else "pending"
    with reg.write() as c:  # find-or-insert in one transaction: a retry never duplicates the row
        _check_claim_revision(c, proj, cid, expected_claim_revision)
        dup = c.execute(
            "SELECT evidence_id FROM novelty_evidence WHERE owner_uid=anrl_uid() AND project=? AND claim_id=? AND "
            "claim_revision=? AND paper_id=? AND version_id IS ? AND basis=? AND form=? AND "
            "excerpt=? AND locator_json=? AND legacy_key IS NULL",
            (proj, cid, expected_claim_revision, pid, vid, basis, form, text, _dumps(loc)),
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
                    expected_claim_revision,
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
    if form == "verbatim":  # never raises: a failed check leaves it pending
        cache = IndexCache(
            lib, mode=mode, deadline_s=None if mode == "local_only" else CHECKPOINT_DEADLINE_S
        )
        verify_evidence_row(lib, evidence_id, cache=cache)
    row = _evidence_row(lib, evidence_id)
    out = {
        "evidence_id": evidence_id,
        "duplicate": duplicate,
        "project": proj,
        "claim_id": cid,
        "claim_revision": expected_claim_revision,
        "paper_id": pid,
        "version_id": row["version_id"],
        "basis": basis,
        "form": form,
        "quote_state": row["quote_state"],
        "quote_detail": row["quote_detail"],
        "note": _STATE_NOTES[row["quote_state"]],
    }
    if selection is not None:
        out["selection_reason"] = selection
        if selection != "pinned":
            out["warnings"] = [
                "version_unpinned: taken as the newest archived edition; pass version_id"
            ]
    return out


_STATE_NOTES = {
    "verified": "the excerpt was found in the text of this version (quote_detail.source: native "
    "PDF text, the parsed index text or a text snapshot; formulas and tables may differ from the "
    "rendered PDF). A match is not equivalence",
    "not_found": "the complete parsed text of this version does not contain the excerpt (in that "
    "extraction only): a quote error, or a formula/OCR/layout difference; check the PDF. A later "
    "native match replaces it",
    "pending": "not settled yet (see quote_detail.reason and next_action): no text yet, a native "
    "miss (never proof of absence) or an index that was not read. It is re-checked when native "
    "text is published or the version is indexed, whenever get_novelty_state or an export is "
    "called, or by `research-library novelty verify`",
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


def _check(lib: Library, row: dict[str, Any], cache: IndexCache) -> tuple[str, dict[str, Any]]:
    """The quote state and detail of one verbatim evidence row."""
    if row["basis"] == "abstract":
        abstract = (lib.registry.get_paper(row["paper_id"]) or {}).get("abstract")
        if not abstract:  # one may arrive with a later metadata update
            return "pending", {"reason": "no_stored_abstract"}
        return find_in_text(row["excerpt"], abstract)
    if not row["version_id"]:
        return "unverifiable", {"reason": "no_version"}
    return check_in_version(cache, row["version_id"], row["excerpt"], row["locator"].get("page"))


_RANK = {"verified": 2, "not_found": 1}  # anything else (pending, unverifiable) ranks 0


def _network(detail: dict[str, Any] | None) -> bool:
    """Whether the check needed the remote index and could not read it (what the read-path
    back-off times), whatever reason is displayed first (e.g. ``native_miss``)."""
    d = detail or {}
    if d.get("reason") in NETWORK_REASONS:
        return True
    return any(
        x.get("source") == "index" and x.get("result") in NETWORK_REASONS
        for x in d.get("sources") or []
    )


def verify_evidence_row(
    lib: Library, evidence_id: str, *, cache: IndexCache | None = None, positive_only: bool = False
) -> str:
    """Check one verbatim evidence row against the text the library holds. Returns its state.

    ``abstract`` evidence is checked against the stored abstract; ``fulltext`` evidence against
    the text of its version. A cause that can pass leaves the row ``pending`` with the reason,
    never a failure. The write merges by precedence inside one transaction, against the row as
    it is then: ``verified`` > ``not_found`` > anything else. A stronger result always replaces a
    weaker one (a positive is never lost to a concurrent negative); a weaker one never replaces a
    stronger one; an equally strong one replaces it only when nobody wrote meanwhile; a verified
    row is never written again. A result equal to the stored one is not written again (except a
    check that failed to read the remote index: its timestamp is what the read-path back-off
    uses). With ``positive_only`` only a ``verified`` result is written. A failed check never
    raises; a database that cannot be written does."""
    row = _evidence_row(lib, evidence_id)
    if row["form"] != "verbatim":
        return str(row["quote_state"])
    if row["quote_state"] == "verified":  # monotone: a verified row is never checked again
        return "verified"
    try:
        state, detail = _check(lib, row, cache or IndexCache(lib))
    except Exception as e:  # noqa: BLE001 - a check must never fail the caller or the index job
        log.warning("evidence verification failed for %s", evidence_id, exc_info=True)
        state, detail = "pending", {"reason": "verification_error", "error": type(e).__name__}
    if positive_only and state != "verified":
        return str(row["quote_state"])
    if _RANK.get(state, 0) < _RANK.get(row["quote_state"], 0):
        return str(row["quote_state"])  # e.g. a later miss never replaces a conclusive negative
    if state == row["quote_state"] and detail == row["quote_detail"] and not _network(detail):
        return state
    with lib.registry.write() as c:
        cur = c.execute(
            "SELECT quote_state, quote_checked_at, quote_detail_json, version_id, excerpt, basis "
            "FROM novelty_evidence WHERE evidence_id=?",
            (evidence_id,),
        ).fetchone()
        if cur is None:
            return str(row["quote_state"])
        now_state = str(cur["quote_state"])
        if (cur["version_id"], cur["excerpt"], cur["basis"]) != (
            row["version_id"],
            row["excerpt"],
            row["basis"],
        ):
            return now_state  # not the evidence that was checked
        if now_state == "verified":
            return now_state
        new_rank, cur_rank = _RANK.get(state, 0), _RANK.get(now_state, 0)
        if new_rank < cur_rank:
            return now_state
        unchanged = (
            now_state == row["quote_state"]
            and cur["quote_checked_at"] == row["quote_checked_at"]
            # timestamps have second precision: the stored detail tells two writes apart
            and json.loads(cur["quote_detail_json"] or "null") == row["quote_detail"]
        )
        if new_rank == cur_rank and not unchanged:
            return now_state  # another writer stored an equally strong result meanwhile
        if state == "verified" and now_state == "not_found":
            prev = json.loads(cur["quote_detail_json"] or "null") or {}
            detail = {
                **detail,
                "previous": {
                    "state": "not_found",
                    "source": prev.get("source", "index"),
                    "against": prev.get("against"),
                },
            }
        c.execute(
            "UPDATE novelty_evidence SET quote_state=?, quote_checked_at=?, quote_detail_json=? "
            "WHERE evidence_id=? AND quote_state IS NOT 'verified'",
            (state, utcnow(), _dumps(detail), evidence_id),
        )
    return state


BATCH = 200


def verify_pending(
    lib: Library,
    *,
    project: str | None = None,
    version_id: str | None = None,
    claim_ids: list[str] | None = None,
    limit: int | None = 200,
    backoff_s: int = 0,
    states: tuple[str, ...] = ("pending",),
    evidence_mode: str = "available_index",
    deadline_s: float | None = None,
    after: str | None = None,
) -> dict[str, Any]:
    """Re-check evidence still ``pending`` (optionally of one project or version), in stable
    keyset batches (version, creation, id), so rows that stay unsettled never hide later ones.
    ``limit`` caps the rows checked by this call (None: all of them); ``next_after`` continues
    where it stopped (null when every candidate was reached). Each version's text is listed once
    per call, and the call stops asking RAGFlow after its first failure. With ``backoff_s`` a row
    whose last check could not read the remote index less than that many seconds ago is checked
    locally only (only a native match changes it), so a hung RAGFlow is not asked on every read.

    ``states`` may add ``not_found``: full-text rows whose index found nothing are checked again
    (after native text is published) and only a match changes them. ``evidence_mode`` and
    ``deadline_s`` are those of ``IndexCache``. Verified rows are never checked again."""
    mode = check_mode(evidence_mode)
    wanted = [st for st in states if st in ("pending", "not_found")] or ["pending"]
    sql = (
        "SELECT evidence_id, COALESCE(version_id,'') AS vkey, created_at, quote_checked_at, "  # noqa: S608 -- placeholders only
        f"quote_detail_json FROM novelty_evidence WHERE quote_state IN ({','.join('?' * len(wanted))}) "
        "AND form='verbatim' AND (quote_state='pending' OR basis='fulltext')"
    )
    args: list[Any] = list(wanted)
    if project:
        sql += " AND owner_uid=anrl_uid() AND project=?"
        args.append(project_label(project))
    if version_id:
        sql += " AND version_id=?"
        args.append(version_id)
    if claim_ids is not None:
        sql += f" AND claim_id IN ({','.join('?' * len(claim_ids))})" if claim_ids else " AND 0"
        args += list(claim_ids)
    cursor = _cursor(after)
    cap = None if limit is None else max(1, min(int(limit), 100_000))
    counts: dict[str, int] = {}
    checked = 0
    cache = IndexCache(lib, mode=mode, deadline_s=deadline_s)
    local = IndexCache(lib, mode="local_only")
    now = datetime.now(UTC)
    more = True
    while more and (cap is None or checked < cap):
        q, qa = sql, list(args)
        if cursor is not None:
            q += " AND (COALESCE(version_id,''), created_at, evidence_id) > (?,?,?)"
            qa += list(cursor)
        size = BATCH if cap is None else min(BATCH, cap - checked)
        with lib.registry.read() as c:
            rows = c.execute(
                q + " ORDER BY COALESCE(version_id,''), created_at, evidence_id LIMIT ?",
                [*qa, size],
            ).fetchall()
        more = len(rows) == size
        for r in rows:
            cursor = (r["vkey"], r["created_at"], r["evidence_id"])
            if _backed_off(r, now, backoff_s):
                st = verify_evidence_row(lib, r["evidence_id"], cache=local, positive_only=True)
            else:
                st = verify_evidence_row(lib, r["evidence_id"], cache=cache)
            counts[st] = counts.get(st, 0) + 1
            checked += 1
    return {
        "checked": checked,
        "states": counts,
        "next_after": json.dumps(list(cursor)) if (more and cursor is not None) else None,
    }


def _cursor(after: str | None) -> tuple[str, str, str] | None:
    if after is None:
        return None
    try:
        v = json.loads(after)
        if isinstance(v, list) and len(v) == 3 and all(isinstance(x, str) for x in v):
            return v[0], v[1], v[2]
    except ValueError:
        pass
    raise LibraryError("invalid_argument", "after is the next_after value of a previous call")


def _backed_off(row: Any, now: datetime, backoff_s: int) -> bool:
    if backoff_s <= 0 or not row["quote_checked_at"]:
        return False
    if not _network(json.loads(row["quote_detail_json"] or "null")):
        return False
    try:
        at = datetime.fromisoformat(row["quote_checked_at"].replace("Z", "+00:00"))
    except ValueError:
        return False
    return (now - at).total_seconds() < backoff_s


def verify_pending_for_version(lib: Library, version_id: str) -> None:
    """Called when a version finishes indexing (on the index lane, which may read RAGFlow); never
    raises (it must not fail the index job)."""
    try:
        verify_pending(lib, version_id=version_id, limit=None)  # every row of the version
    except Exception:  # noqa: BLE001
        log.warning("evidence verification after indexing failed", exc_info=True)


def _recheck(
    lib: Library, project: str, claim_ids: list[str] | None = None, mode: str = "available_index"
) -> None:
    """Re-check this project's (or these claims') pending rows before they are read; best effort.
    A local-only read never contacts RAGFlow; otherwise the index reads share one deadline."""
    try:
        verify_pending(
            lib,
            project=project,
            claim_ids=claim_ids,
            backoff_s=RECHECK_BACKOFF_S,
            evidence_mode=mode,
            deadline_s=None if mode == "local_only" else CHECKPOINT_DEADLINE_S,
        )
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
    claim_revision: int,
    verdict: str,
    closest: str | None,
    cutoff: str,
    owner_uid: int | None = None,
) -> list[str]:
    """What the facts recorded by the owner of the assessment do not support for this verdict.
    Computed from the records (windows, source status, claim revision, quote checks, dates),
    never from labels."""
    reg = lib.registry
    with reg.read(owner_uid) as c:
        ev = c.execute(
            "SELECT basis, form, quote_state, quote_detail_json, paper_id, claim_revision, "
            "legacy_key FROM novelty_evidence WHERE owner_uid=anrl_uid() AND project=? AND claim_id=?",
            (proj, cid),
        ).fetchall()
        runs = (
            [
                q
                for q in query_ledger(c, proj, claim_id=cid)
                if (
                    q["mode"] == "host"
                    and q["claim_revision"] == claim_revision
                    and q["cutoff_date"] == cutoff
                )
            ]
            if verdict == "no_equivalent_found"
            else []
        )
    # imported rows are unverified paraphrases and rows of an older revision describe another claim
    mine_all = [e for e in ev if e["paper_id"] == closest] if closest else []
    current = [e for e in ev if e["legacy_key"] is None and e["claim_revision"] == claim_revision]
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
        if reason := reg.withdrawn(closest):
            warnings.append(f"the closest paper is withdrawn: {reason}")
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
        answered = [r for r in runs if r["sources_ok"]]
        host = [r for r in runs if r["mode"] == "host"]
        if host:
            answered = [r for r in host if r["sources_ok"]]
            if any(r["sources_failed"] for r in host):
                warnings.append(
                    "host search failed or not run for one or more sources; check receipts"
                )
            year = int(cutoff[:4])
            if not any(
                r["last_purpose"] == "window"
                and r["window_from"] is not None
                and r["window_from"] <= year - 1
                and (r["window_to"] or year) == year
                for r in answered
            ):
                warnings.append("no answered recent two-year window reaching the cut-off")
        if not answered:
            warnings.append(
                "no online search in which at least one source answered is recorded for this claim"
            )
        elif not any(
            (r["mode"] != "host" or r["last_purpose"] == "unbounded")
            and r["window_from"] is None
            and (r["window_to"] is None or r["window_to"] >= int(cutoff[:4]))
            for r in answered
        ):
            warnings.append(
                "no unbounded search (no start-year filter, reaching the cut-off year) that a "
                "source answered is recorded for this claim"
            )
    if claim_revision > 1 and not current:
        warnings.append("the claim was revised and has no evidence recorded for its current text")
    return warnings


def save_assessment(
    lib: Library,
    *,
    project: str,
    claim_id: str,
    expected_claim_revision: int,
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
    evidence_mode: str = "available_index",
) -> dict[str, Any]:
    """Store the session's conclusion for one claim. The library does not decide it; it stores
    it with ``warnings`` for what the recorded evidence and searches do not support. The warnings
    are kept as ``warnings_at_save``; state and report recompute them from the current records."""
    proj = project_label(project)
    cid = check_claim_id(claim_id)
    mode = check_mode(evidence_mode)
    if verdict not in VERDICTS:
        raise LibraryError("invalid_argument", f"verdict must be one of {list(VERDICTS)}")
    reg = lib.registry
    with reg.read() as c:
        _check_claim_revision(c, proj, cid, expected_claim_revision)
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

    _recheck(lib, proj, [cid], mode)  # quotes that were waiting for text are checked first
    warnings = _assessment_warnings(
        lib, proj, cid, expected_claim_revision, verdict, closest, cutoff
    )

    aid = new_id()
    with reg.write() as c:
        _check_claim_revision(c, proj, cid, expected_claim_revision)
        rev = (
            (
                c.execute(
                    "SELECT COALESCE(MAX(revision),0) FROM novelty_assessments WHERE owner_uid=anrl_uid() AND project=? AND claim_id=?",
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
                expected_claim_revision,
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
        "claim_revision": expected_claim_revision,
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


def _review_scope(c: Any, project: str, pid: str, target_uid: int | None = None) -> dict[str, Any]:
    rev = c.execute(
        "SELECT MAX(revision) FROM novelty_proposals WHERE owner_uid=coalesce(?,anrl_uid()) AND project=? AND proposal_id=?",
        (target_uid, project, pid),
    ).fetchone()[0]
    claims = c.execute(
        "SELECT claim_id, MAX(revision) FROM novelty_claims WHERE owner_uid=coalesce(?,anrl_uid()) AND project=? AND proposal_id=? "
        "GROUP BY claim_id ORDER BY claim_id",
        (target_uid, project, pid),
    )
    return {"proposal_revision": rev or 0, "claim_revisions": dict(claims)}


def _review_binding(saved: dict[str, Any], current: dict[str, Any]) -> str:
    if saved == current:
        return "current"
    revisions = saved.get("claim_revisions")
    if (
        saved.get("proposal_revision") == current["proposal_revision"]
        and revisions
        and revisions.items() < current["claim_revisions"].items()
    ):
        return "partial"
    return "stale"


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
    proposal_id: str | None = None,
    claim_revisions: dict[str, int] | None = None,
    proposal_revision: int | None = None,
    target_uid: int | None = None,
) -> dict[str, Any]:
    """Record the cross-family review of one proposal (default ``""``). A review by the session's
    own family cannot be ``completed`` (same-family reviewers share blind spots); say
    ``not_completed`` and why."""
    proj = project_label(project)
    pid = proposal_label(proposal_id)
    if pid or target_uid is not None:
        with lib.registry.read(target_uid) as c:
            known = c.execute(
                "SELECT 1 FROM novelty_claims WHERE owner_uid=anrl_uid() AND project=? AND proposal_id=? UNION ALL "
                "SELECT 1 FROM novelty_proposals WHERE owner_uid=anrl_uid() AND project=? AND proposal_id=? LIMIT 1",
                (proj, pid, proj, pid),
            ).fetchone()
        if known is None:
            raise LibraryError("not_found", f"project {proj} has no proposal {pid}")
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
        scope = _review_scope(c, proj, pid, target_uid)
        if status == "completed" and (not claim_revisions or proposal_revision is None):
            raise LibraryError(
                "invalid_argument",
                "completed review needs packet claim_revisions and proposal_revision",
            )
        if claim_revisions is not None or proposal_revision is not None:
            saved = {"claim_revisions": claim_revisions, "proposal_revision": proposal_revision}
            if _review_binding(saved, scope) == "stale":
                raise LibraryError(
                    "conflict", "review packet no longer matches current claims or proposal"
                )
            scope = saved
        c.execute(
            "INSERT INTO novelty_reviews (target_uid,review_id,project,proposal_id,session_family,"
            "reviewer_family,reviewer_model,reviewer_effort,status,reason,unresolved_json,"
            "created_at,scope_json) VALUES (coalesce(?,anrl_uid()),?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                target_uid,
                rid,
                proj,
                pid,
                sf,
                rf,
                model,
                effort,
                status,
                why,
                _dumps(items),
                utcnow(),
                _dumps(scope),
            ),
        )
    return {"review_id": rid, "project": proj, "proposal_id": pid, "status": status}


# -- state ----------------------------------------------------------------------------------------------------
def _review_history(
    c: Any, project: str, pid: str, scope: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """The reviews of a proposal, newest first, and the issues they leave open in the records as
    they are now (``scope``). One of them ``stands``: the latest completed review of these
    records, whatever a later attempt came to, or else the latest attempt. What a completed
    review and the attempts after it name is open; without one, what any attempt names."""
    reviews = [
        dict(r)
        for r in c.execute(
            "SELECT * FROM novelty_reviews WHERE target_uid=anrl_uid() AND project=? AND proposal_id=? "
            "ORDER BY created_at DESC, rowid DESC",
            (project, pid),
        )
    ]
    for r in reviews:
        r["scope"] = json.loads(r["scope_json"] or "{}")
        r["binding"] = _review_binding(r["scope"], scope)
    done = next(
        (
            n
            for n, r in enumerate(reviews)
            if (r["status"], r["binding"]) == ("completed", "current")
        ),
        None,
    )
    for n, r in enumerate(reviews):
        r["stands"] = n == (done or 0)
    since = reviews if done is None else reviews[: done + 1]
    issues = [
        issue
        for r in since
        if r["binding"] != "stale"
        for issue in json.loads(r["unresolved_json"])
    ]
    return reviews, list(dict.fromkeys(issues))


def _proposal_index(c: Any, project: str) -> list[dict[str, Any]]:
    """One line per proposal of the project: latest proposal revision, claims, latest verdicts,
    latest review status."""
    ids = {
        r[0]
        for r in c.execute(
            "SELECT proposal_id FROM novelty_claims WHERE owner_uid=anrl_uid() AND project=? UNION "
            "SELECT proposal_id FROM novelty_proposals WHERE owner_uid=anrl_uid() AND project=? UNION "
            "SELECT proposal_id FROM novelty_reviews WHERE target_uid=anrl_uid() AND project=?",
            (project, project, project),
        )
    }
    out: list[dict[str, Any]] = []
    for pid in sorted(ids):
        scope = _review_scope(c, project, pid)
        rev = scope["proposal_revision"] or None
        claim_ids = list(scope["claim_revisions"])
        verdicts = {
            r["claim_id"]: r["verdict"]
            for r in c.execute(
                "SELECT a.claim_id, a.verdict, a.claim_revision FROM novelty_assessments a WHERE a.owner_uid=anrl_uid() AND a.project=? AND "
                "a.claim_id IN (SELECT claim_id FROM novelty_claims WHERE owner_uid=anrl_uid() AND project=? AND "
                "proposal_id=?) AND a.revision=(SELECT MAX(revision) FROM novelty_assessments x "
                "WHERE x.owner_uid=a.owner_uid AND x.project=a.project AND x.claim_id=a.claim_id)",
                (project, project, pid),
            )
            if r["claim_revision"] == scope["claim_revisions"].get(r["claim_id"])
        }
        reviews, _ = _review_history(c, project, pid, scope)
        review = next((r for r in reviews if r["stands"]), None)
        out.append(
            {
                "proposal_id": pid,
                "revision": rev,
                "claims": len(claim_ids),
                "claim_ids": claim_ids,
                "verdicts": verdicts,
                "review": review
                and review["status" if review["binding"] == "current" else "binding"],
            }
        )
    return out


def get_novelty_state(
    lib: Library,
    project: str,
    proposal_id: str | None = None,
    *,
    evidence_mode: str = "available_index",
    owner_uid: int | None = None,
) -> dict[str, Any]:
    """Everything a new run needs before it starts: claims, evidence with staleness, queries
    already run (with last execution date), judgements and reviews.

    The records are those of one proposal (default ``""``, ADR 0011 D1); ``proposals`` indexes
    every proposal of the project. The query ledger holds the entries of this proposal's claims
    (and, for the default proposal, the project's searches that name no claim and no task)."""
    proj = project_label(project)
    pid = proposal_label(proposal_id)
    mode = check_mode(evidence_mode)
    reg = lib.registry
    if owner_uid is None or owner_uid == lib.actor_uid:
        with reg.read() as c:
            own_ids = list(_latest_claims(c, proj, pid))
        _recheck(lib, proj, own_ids, mode)
    with reg.read(owner_uid) as c:
        authors = [
            r[0]
            for r in c.execute(
                "SELECT owner_uid FROM novelty_claims WHERE project=? UNION SELECT owner_uid FROM novelty_proposals WHERE project=? UNION SELECT owner_uid FROM novelty_evidence WHERE project=? ORDER BY 1",
                (proj, proj, proj),
            )
        ]
        claims = _latest_claims(c, proj, pid)
        ids = sorted(claims)
        marks = ",".join("?" * len(ids))
        in_claims = f"claim_id IN ({marks})" if ids else "0"
        prop = c.execute(
            "SELECT revision, text, created_at FROM novelty_proposals WHERE owner_uid=anrl_uid() AND project=? "
            "AND proposal_id=? ORDER BY revision DESC LIMIT 1",
            (proj, pid),
        ).fetchone()
        ev_rows = [
            dict(r)
            for r in c.execute(
                f"SELECT * FROM novelty_evidence WHERE owner_uid=anrl_uid() AND project=? AND ({in_claims} OR "  # noqa: S608
                "(claim_id IS NULL AND ?='')) ORDER BY created_at, rowid",
                (proj, *ids, pid),
            )
        ]
        ass = [
            dict(r)
            for r in c.execute(
                f"SELECT * FROM novelty_assessments WHERE owner_uid=anrl_uid() AND project=? AND {in_claims} AND revision=("  # noqa: S608
                "SELECT MAX(revision) FROM novelty_assessments x WHERE x.owner_uid=anrl_uid() AND x.project=novelty_assessments.project "
                "AND x.claim_id=novelty_assessments.claim_id) ORDER BY claim_id",
                (proj, *ids),
            )
        ]
        queries = query_ledger(c, proj, claim_ids=set(ids), include_unattributed=pid == "")
        index = _proposal_index(c, proj)
        reviews, review_issues = _review_history(c, proj, pid, _review_scope(c, proj, pid))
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
        archived = edition_order([v for v in paper.get("versions", []) if v.get("digest")])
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
                "quote_source": detail.get("source"),
                "imported": bool(e["legacy_key"]),
                "verified_on": e["verified_on"],
                "flags": flags,
                "excerpt": e["excerpt"][:300],
            }
        )
    per_claim: list[dict[str, Any]] = []
    for cid, cl in claims.items():
        mine = [e for e in evidence if e["claim_id"] == cid]
        qs = []
        for q in queries:
            if q["claim_id"] != cid:
                continue
            q["stale"] = (q["claim_revision"] or 1) != cl["revision"]
            if not q["stale"] and (
                q["mode"] != "host" or any(s["latest"] != "not_run" for s in q["sources"].values())
            ):
                qs.append(q)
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
                "queries_run": len({qkey(q["query"]) for q in qs}),
                "last_query_date": max((q["last_run"] for q in qs), default=None),
            }
        )
    return {
        "project": proj,
        "proposal_id": pid,
        "today": today(),
        "evidence_mode": mode,
        "proposals": index,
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
                    a["claim_revision"],
                    a["verdict"],
                    a["closest_paper_id"],
                    a["cutoff_date"],
                    owner_uid,
                )
                if a["claim_id"] in claims
                else json.loads(a["warnings_json"]),
                "warnings_at_save": json.loads(a["warnings_json"]),
                "stale": (claims.get(a["claim_id"]) or {}).get("revision", 0) > a["claim_revision"],
            }
            for a in ass
        ],
        "owner_uid": lib.actor_uid if owner_uid is None else owner_uid,
        "authors": authors,
        "reviews": [
            {
                "owner_uid": r["owner_uid"],
                "target_uid": r["target_uid"],
                **r["scope"],
                "stale": r["binding"] == "stale",
                "partial": r["binding"] == "partial",
                "stands": r["stands"],
                "unresolved": json.loads(r["unresolved_json"]),
                **{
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
                },
            }
            for n, r in enumerate(reviews)
            if n < 3 or r["stands"]
        ],
        "review_issues": review_issues,
        "notes": [
            'records are those of proposal_id ("" = the default proposal); proposals indexes every proposal of the project (latest revision, claims, latest verdicts, review status). Pass proposal_id to read another one.',
            "queries contains historical searches recorded for this proposal.",
            "reviews lists the latest three and the one that stands; review_issues is what all of them leave open in the current records.",
            "imported_unattached = rows imported from a legacy .novelty directory that belong to no claim yet (paraphrases, not machine-verified); re-record what you rely on with save_evidence. "
            "Evidence flags: claim_revised, abstract_only, newer_version_archived, quote_not_found, quote_pending, quote_elided (verified as separate parts of an elided quote), imported_unverified.",
        ],
    }


# -- exports --------------------------------------------------------------------------------------------------------
def _edition(paper: dict[str, Any], version_id: str | None) -> str:
    """Which edition an excerpt is from, so a reviewer opens the right revision: its source and
    label (an arXiv label as a versioned link) and the version id."""
    if not version_id:
        return "edition: paper level (no version)"
    v = next((x for x in paper.get("versions") or [] if x["version_id"] == version_id), None)
    if v is None:
        return f"version_id={version_id}"
    arxiv = (paper.get("identifiers") or {}).get("arxiv")
    label = v.get("version_label")
    if v.get("source") == "arxiv" and arxiv and label and label.startswith("v"):
        where = f"https://arxiv.org/abs/{arxiv[0]}{label}"
    else:
        where = f"{v.get('source')} {label}"
    return f"edition: {where}, version_id={version_id}"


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
    proposal_id: str | None = None,
    evidence_mode: str = "available_index",
) -> dict[str, Any]:
    """The independent reviewer's material for one proposal (default ``""``): proposal, numbered
    claims with their necessary conditions, candidate links and evidence excerpts. No verdicts, no
    generated notes.

    The packet is what leaves this machine when the review is run by another provider's model;
    ``include_proposal=False`` leaves the proposal text out (the claims and excerpts remain)."""
    proj = project_label(project)
    pid = proposal_label(proposal_id)
    mode = check_mode(evidence_mode)
    reg = lib.registry
    with reg.read() as c:
        own_ids = list(_latest_claims(c, proj, pid))
    _recheck(lib, proj, own_ids, mode)
    with reg.read() as c:
        claims = _latest_claims(c, proj, pid)
        prop = c.execute(
            "SELECT text, revision FROM novelty_proposals WHERE owner_uid=anrl_uid() AND project=? AND proposal_id=? "
            "ORDER BY revision DESC LIMIT 1",
            (proj, pid),
        ).fetchone()
        ev = [
            dict(r)
            for r in c.execute(
                "SELECT * FROM novelty_evidence WHERE owner_uid=anrl_uid() AND project=? ORDER BY claim_id, created_at",
                (proj,),
            )
        ]
    if claim_ids:
        want = {check_claim_id(x) for x in claim_ids}
        missing = want - set(claims)
        if missing:
            raise LibraryError(
                "not_found",
                f"unknown claims {sorted(missing)} in proposal {_proposal_name(pid)} of {proj}",
            )
        claims = {k: v for k, v in claims.items() if k in want}
    if not claims:
        raise LibraryError(
            "not_found",
            f"project {proj} has no claims"
            + (f" in proposal {pid}" if pid else " in its default proposal"),
        )
    ev = [
        e
        for e in ev
        if e["claim_id"] in claims
        and (e["claim_revision"] or 1) == claims[e["claim_id"]]["revision"]
    ]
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
            check = _check_label(e)
            lines.append(
                f"- {p.get('title') or e['paper_id']} [{what}; {kind}; {loc}; "
                f"{_edition(p, e.get('version_id'))}; "
                f"checked {e['verified_on'] or 'date unknown'}; text check: {check}]"
            )
            if e["legacy_key"]:
                lines.append("  Imported, unverified lead only; consult the original.")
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
        "proposal_id": pid,
        "claims": len(claims),
        "papers": len(papers),
        "evidence": sum(1 for e in ev if e["claim_id"] in claims),
        "excludes": "verdicts, session conclusions and model-written notes"
        + ("" if include_proposal else "; the proposal text"),
        "contains_proposal": bool(prop) and include_proposal,
        "text": text,
        "evidence_mode": mode,
        "proposal_revision": prop["revision"] if prop else 0,
        "claim_revisions": {k: v["revision"] for k, v in claims.items()},
    }


_SOURCE_LABEL = {
    "native": "native PDF text",
    "index": "parsed index text",
    "text_snapshot": "archived text snapshot",
}


def _check_label(e: dict[str, Any]) -> str:
    """How the packet states a quote check: the state, the text it was checked against and what
    is still open."""
    detail = json.loads(e["quote_detail_json"] or "null") or {}
    state = e["quote_state"]
    if state == "verified":
        where = (
            _SOURCE_LABEL.get(detail.get("source") or "")
            or detail.get("against")
            or "the stored text"
        )
        out = "verified"
        if detail.get("elided_parts"):
            out += " (elided: separate parts of the quote were found close together)"
        out += f" in the {where}"
        if detail.get("disagreement") or detail.get("previous"):
            out += "; the parsed index text did not contain it"
        return out
    if state == "not_found":
        return "not found in the complete parsed index text of this version (that extraction only)"
    if state == "pending":
        return f"pending ({detail.get('reason') or 'not checked yet'})"
    return str(state)


def _report_part(lib: Library, proj: str, pid: str, mode: str) -> dict[str, Any]:
    """Table rows, coverage lines and warnings of one proposal, from the records only."""
    state = get_novelty_state(lib, proj, pid, evidence_mode=mode)
    reg = lib.registry
    ids = [cl["claim_id"] for cl in state["claims"]]
    with reg.read() as c:
        ass = {
            a["claim_id"]: dict(a)
            for a in c.execute(
                f"SELECT * FROM novelty_assessments WHERE owner_uid=anrl_uid() AND project=? AND claim_id IN "  # noqa: S608
                f"({','.join('?' * len(ids))}) AND revision=(SELECT MAX(revision) "
                "FROM novelty_assessments x WHERE x.owner_uid=anrl_uid() AND x.project=novelty_assessments.project AND "
                "x.claim_id=novelty_assessments.claim_id)",
                (proj, *ids),
            )
        }
    rows: list[list[str]] = []
    warnings: list[str] = []
    for cl in state["claims"]:
        a = ass.get(cl["claim_id"])
        if a is None or a["claim_revision"] != cl["revision"]:
            if a:
                warnings.append(
                    f"{cl['claim_id']}: the assessment is for claim revision {a['claim_revision']}, now {cl['revision']}"
                )
            rows.append([cl["claim_id"], "(not assessed)", "", "", "", ""])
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
        rows.append(
            [cl["claim_id"], a["verdict"], _paper_line(paper) if paper else "", loc, cov, rem]
        )
        current = next((x for x in state["assessments"] if x["claim_id"] == cl["claim_id"]), None)
        for w in current["warnings"] if current else json.loads(a["warnings_json"]):
            warnings.append(f"{cl['claim_id']}: {w}")
    revisions = {cl["claim_id"]: cl["revision"] for cl in state["claims"]}
    ass = {k: a for k, a in ass.items() if a["claim_revision"] == revisions[k]}
    lines: list[str] = []
    cutoffs = sorted({a["cutoff_date"] for a in ass.values()})
    lines.append(f"- Cut-off date(s): {', '.join(cutoffs) or 'none recorded'}")
    by_claim: dict[Any, list[dict[str, Any]]] = {}
    for q in state["queries"]:
        if q.get("stale"):
            continue
        a = ass.get(q["claim_id"])
        if q["mode"] == "host":
            if a and q["cutoff_date"] != a["cutoff_date"]:
                lines.append(
                    f"- {q['claim_id']}: {q['runs']} host attempt(s) at {q['cutoff_date']} excluded (different cut-off)"
                )
                continue
            for name, s in q["sources"].items():
                lines.append(
                    f"- Host-reported {q['claim_id']} r{q['claim_revision']} {q['cutoff_date']} {q['window']} {name}: {s['latest']} (count={s['count']})"
                )
        by_claim.setdefault(q["claim_id"], []).append(q)
    failed: list[str] = []
    for cl in state["claims"]:
        qs = by_claim.get(cl["claim_id"], [])
        distinct = len({qkey(q["query"]) for q in qs})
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
        rephrased = sorted({q["query"] for q in qs if "rephrase" in q["purposes"]})
        if rephrased:  # the caller's extra phrasings (e.g. the target domain's canonical form)
            lines.append(
                f"  - rephrasings ({len(rephrased)}): " + "; ".join(f'"{x}"' for x in rephrased)
            )
    if failed:
        lines.append(
            "- Searches where a source failed (those windows were NOT searched there): "
            + str(len(failed))
        )
    rv = next((r for r in state["reviews"] if r["stands"]), None)
    if rv is None:
        lines.append("- Cross-family review: not recorded")
    elif rv["stale"]:
        lines.append("- Cross-family review: stale or unbound; repeat review")
    elif rv["partial"]:
        lines.append("- Cross-family review: partial packet only; repeat for the full proposal")
    elif rv["status"] == "completed":
        lines.append(
            f"- Cross-family review: completed by {rv['reviewer_family']} / {rv['reviewer_model']} "
            f"(effort {rv['reviewer_effort']}); session family {rv['session_family']}"
        )
    else:
        lines.append(f"- Cross-family review: NOT COMPLETED — {rv['reason']}")
    warnings.extend(f"Unresolved review issue: {issue}" for issue in state["review_issues"])
    flagged = [e for e in state["evidence"] if e["flags"]]
    if flagged:
        lines.append(
            f"- Evidence rows with flags: {len(flagged)} ("
            + ", ".join(sorted({f for e in flagged for f in e["flags"]}))
            + ")"
        )
    warnings += [f"search failed, not searched there: {f}" for f in failed]
    return {"rows": rows, "coverage": lines, "warnings": warnings, "index": state["proposals"]}


def _cell(text: str) -> str:
    """Text inside one cell of a Markdown table: a pipe or a line break would end the cell."""
    return re.sub(r"(\\*)\|", r"\1\1\\|", " ".join(text.split()))


def export_novelty_report(
    lib: Library,
    project: str,
    proposal_id: str | None = None,
    *,
    evidence_mode: str = "available_index",
) -> dict[str, Any]:
    """A draft of the conclusion table and the coverage block, built only from the records.

    Without ``proposal_id`` it covers every proposal of the project (the run-level overview: one
    summary table, then the coverage of each proposal); with one, that proposal only."""
    proj = project_label(project)
    mode = check_mode(evidence_mode)
    if proposal_id is not None:
        pids = [proposal_label(proposal_id)]
    else:
        with lib.registry.read() as c:
            pids = [p["proposal_id"] for p in _proposal_index(c, proj)] or [""]
    parts = {pid: _report_part(lib, proj, pid, mode) for pid in pids}
    many = len(pids) > 1
    title = f"# Novelty report draft — {proj}" + (
        f" / proposal {pids[0]}" if not many and pids[0] else ""
    )
    head = ["Claim", "Verdict", "Closest paper", "Location", "Covered", "Remaining / unknown"]
    if many:
        head = ["Proposal", *head]
    lines = [title, "", "| " + " | ".join(head) + " |", "|" + " --- |" * len(head)]
    for pid, part in parts.items():
        for row in part["rows"]:
            cells = [_proposal_name(pid), *row] if many else row
            lines.append("| " + " | ".join(map(_cell, cells)) + " |")
    warnings: list[str] = []
    for pid, part in parts.items():
        lines += ["", f"## Proposal {_proposal_name(pid)}" if many else "## Coverage"]
        lines += part["coverage"]
        warnings += [f"{_proposal_name(pid)}: {w}" if many else w for w in part["warnings"]]
    if warnings:
        lines += ["", "## Warnings"] + [f"- {w}" for w in warnings]
    return {
        "project": proj,
        "proposals": pids,
        "evidence_mode": mode,
        "warnings": warnings,
        "text": "\n".join(lines) + "\n",
    }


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
    "proposal_label",
]
