"""Domain dossiers (ADR 0011 D8, layer 3): agent-written syntheses of a domain (a problem inventory
or a survey) whose citations and quotes the library checks, not their conclusions.

A dossier is keyed by a domain label (``domain-b.video-world-models``) and a kind; each save that
changes the text, the cut-off or the declared confirmation is a new revision (append-only). The
audit (D3) runs at save time and its facts are stored with the revision; reading a dossier runs it
again against the current records and adds staleness facts. Exports do not include dossiers, and
the label is not access control.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from contextlib import suppress
from datetime import date
from typing import Any

from . import audit, native_text, research_reviews
from .errors import LibraryError
from .identifiers import InvalidIdentifier, edition_order, parse_identifier
from .labels import optional_task_label
from .ledger import query_ledger, summarise
from .library import Library
from .novelty import _label as _plain_label
from .novelty import project_label, today
from .quotes import CHECKPOINT_DEADLINE_S, IndexCache, check_mode
from .registry import new_id
from .schemas import utcnow
from .storage import shared

KINDS = ("problem_inventory", "survey")
MAX_TEXT = 2_000_000  # characters
_ISO_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _label(label: str) -> str:
    """Dossier labels and observations use the same project identifiers."""
    try:
        return project_label(str(label or ""))
    except LibraryError:
        raise LibraryError(
            "invalid_argument",
            "label must be a domain label such as domain-b.video-world-models "
            "(letters, digits, . _ -, at most 64 characters)",
        ) from None


def _kind(kind: str) -> str:
    if kind not in KINDS:
        raise LibraryError("invalid_argument", f"kind must be one of {', '.join(KINDS)}")
    return kind


def _cutoff(value: str) -> str:
    if not _ISO_DAY.match(str(value or "")):
        raise LibraryError("invalid_argument", "cutoff must be YYYY-MM-DD")
    try:
        d = date.fromisoformat(value)
    except ValueError as e:
        raise LibraryError("invalid_argument", "cutoff is not a real date") from e
    if d > date.fromisoformat(today()):
        raise LibraryError("invalid_argument", "cutoff lies in the future")
    return value


def _digest(text: str) -> str:
    return hashlib.blake2b(text.encode("utf-8"), digest_size=32).hexdigest()


def _row(c: Any, label: str, kind: str, revision: str | int) -> dict[str, Any] | None:
    base = "SELECT * FROM dossiers WHERE label=? AND kind=?"
    if revision == "latest":
        r = c.execute(base + " ORDER BY revision DESC LIMIT 1", (label, kind)).fetchone()
    elif revision == "confirmed":
        r = c.execute(
            base + " AND confirmed=1 ORDER BY revision DESC LIMIT 1", (label, kind)
        ).fetchone()
    else:
        try:
            n = int(revision)
        except (TypeError, ValueError) as e:
            raise LibraryError(
                "invalid_argument", "revision is latest, confirmed or a number"
            ) from e
        r = c.execute(base + " AND revision=?", (label, kind, n)).fetchone()
    return dict(r) if r else None


def _citations(result: dict[str, Any]) -> list[dict[str, Any]]:
    """One row per citation selector (``ref`` is the selector as written: paper key, arXiv label
    and ``@version_id`` token). ``version_id`` is the version a quote was checked against, else
    the version the selector names or the newest archived edition, marked as not checked."""
    refs: dict[str, dict[str, Any]] = {}
    for r in result["references"]:
        if r.get("selector"):
            refs.setdefault(r["selector"], r)
    out = []
    for sel in result["selectors"]:
        counts: dict[str, int] = {}
        for o in sel["occurrences"]:
            if o["kind"] == "quote":
                counts[o["state"]] = counts.get(o["state"], 0) + 1
        ref = refs.get(sel["selector"], {})
        checked = sel.get("checked", False)
        out.append(
            {
                "ref": sel["selector"],
                "paper_id": sel.get("paper_id"),
                "version_id": sel.get("version_id"),
                "detail": {
                    "quotes": counts,
                    "title": ref.get("title"),
                    "first_author": ref.get("first_author"),
                    "year_diff": ref.get("year_diff"),
                    "unresolved": sel.get("paper_id") is None,
                    "paper_ref": sel["ref"],
                    "selector": sel["selector"],
                    "pinned": bool(sel.get("pinned")),
                    "pin": sel.get("pin"),
                    "pin_error": sel.get("error"),
                    "selection_reason": sel.get("selection_reason"),
                    "version_label": sel.get("version_label"),
                    "digest": sel.get("digest"),
                    "checked": checked,
                    "read_scope": sel.get("read_scope"),
                    "occurrences": sel["occurrences"],  # all of them: nothing silently dropped
                },
            }
        )
    return out


def _base_survey(value: str | None) -> tuple[int, str] | None:
    """``REVISION:DIGEST`` of the survey an inventory is derived from."""
    if value is None:
        return None
    m = re.fullmatch(r"\s*(\d+)\s*:\s*([0-9a-f]{64})\s*", str(value))
    if not m:
        raise LibraryError(
            "invalid_argument",
            "base_survey is REVISION:DIGEST of the survey (64 hex digits, as get_dossier shows)",
        )
    return int(m.group(1)), m.group(2)


_DECLARATION = re.compile(r"^Base survey:(.*)$", re.MULTILINE)


def _declared_base(text: str, label: str) -> str | None:
    """The survey digest an inventory declares in its one ``Base survey: <label> <digest>``
    line, or None when it has none. Two lines, a malformed one or another label are refused: the
    text and the structured pin must not be able to disagree. The revision is never named in
    the text (the structured pin holds it)."""
    lines = _DECLARATION.findall(text)
    if not lines:
        return None
    if len(lines) > 1:
        raise LibraryError("base_survey_contradicts", "the inventory has several Base survey lines")
    m = re.fullmatch(r"[ \t]*(\S+)[ \t]+([0-9a-f]{64})[ \t]*", lines[0])
    if m is None:
        raise LibraryError(
            "base_survey_contradicts",
            "the Base survey line must be exactly 'Base survey: <label> <64-hex survey digest>' "
            "(no revision)",
        )
    if m.group(1) != label:
        raise LibraryError(
            "base_survey_contradicts",
            f"the inventory declares a survey of {m.group(1)!r}, not of {label!r}",
        )
    return m.group(2)


def _pinned_survey(
    c: Any, label: str, cutoff: str, pin: tuple[int, str], confirmed: bool
) -> dict[str, Any]:
    """The exact survey row an inventory pins, checked inside the write transaction."""
    rev, digest = pin
    row = _row(c, label, "survey", rev)
    if row is None:
        raise LibraryError("base_survey_not_found", f"{label} has no survey revision {rev}")
    if row["digest"] != digest:
        raise LibraryError(
            "base_survey_mismatch",
            f"survey revision {rev} of {label} has digest {row['digest']}, not {digest}",
        )
    if row["cutoff_date"] != cutoff:
        raise LibraryError(
            "base_survey_cutoff_mismatch",
            f"the inventory cut-off {cutoff} differs from the survey's {row['cutoff_date']}",
        )
    if confirmed and not row["confirmed"]:
        raise LibraryError(
            "base_survey_unconfirmed",
            f"survey revision {rev} is not confirmed: a confirmed inventory must pin a confirmed "
            "survey revision (confirm the survey, which may create a new revision, then repin; "
            "identical bytes in another revision do not transfer consent)",
        )
    return row


def _stale_clearance(c: Any, observed: dict[str, list[list[Any]]]) -> list[str]:
    """Versions whose index rows changed since the checkpoint read them."""
    changed = []
    for vid, rows in observed.items():
        now = [
            [r[0], r[1], r[2], r[3]]
            for r in c.execute(
                "SELECT dataset_name, ragflow_doc_id, state, chunk_count FROM index_documents "
                "WHERE version_id=? ORDER BY rowid",
                (vid,),
            )
        ]
        if now != rows:
            changed.append(vid)
    return changed


def save_dossier(
    lib: Library,
    label: str,
    kind: str,
    text: str,
    *,
    cutoff_date: str,
    confirmed: bool = False,
    note: str | None = None,
    agent: str | None = None,
    model: str | None = None,
    project: str | None = None,
    task_id: str | None = None,
    strict: bool = False,
    evidence_mode: str = "available_index",
    checkpoint: bool = False,
    base_survey: str | None = None,
    expected_latest: int | None = None,
    review_id: str | None = None,
) -> dict[str, Any]:
    """Store a revision. The audit runs first (read scope from the label's ``read_paper`` reads);
    with ``strict`` a strict audit failure refuses the save. Saving the same text with the same
    cut-off and survey pin again returns the stored revision, unless it is now declared confirmed
    and the stored one was not.

    ``evidence_mode`` = ``local_only`` saves a draft checked without RAGFlow (``draft_only``).
    ``checkpoint`` runs the strict ``available_index`` checkpoint (bounded, complete same-version
    indexes of quoted indexed versions); it is required with ``confirmed``. A checkpoint whose
    index facts changed before the write is refused (``stale_checkpoint``).

    A problem inventory names its survey with ``base_survey`` = ``REVISION:DIGEST``; label,
    revision, digest and cut-off are checked in the write transaction, and a confirmed inventory
    needs a confirmed survey row. ``expected_latest`` refuses the save when another revision was
    written since (``stale_head``). ``review_id`` links the new revision to a review record."""
    lab, knd, cut = _label(label), _kind(kind), _cutoff(cutoff_date)
    if not isinstance(text, str) or not text.strip():
        raise LibraryError("invalid_argument", "the dossier text is empty")
    if len(text) > MAX_TEXT:
        raise LibraryError("too_large", f"a dossier is at most {MAX_TEXT} characters")
    mode = check_mode(evidence_mode)
    if checkpoint and mode != "available_index":
        raise LibraryError("invalid_argument", "a checkpoint needs evidence_mode=available_index")
    if confirmed and not checkpoint:
        raise LibraryError(
            "checkpoint_required",
            "a confirmed save runs the strict available_index checkpoint (--checkpoint): a "
            "local-only or earlier audit is no clearance",
        )
    strict = strict or checkpoint
    pin = _base_survey(base_survey)
    if knd == "problem_inventory" and pin is None:
        raise LibraryError(
            "base_survey_required",
            "a problem inventory names the survey it is derived from: base_survey "
            "REVISION:DIGEST (get_dossier on the survey shows both)",
        )
    if knd == "survey" and pin is not None:
        raise LibraryError("invalid_argument", "base_survey applies to a problem inventory")
    if pin is not None:
        declared = _declared_base(text, lab)  # legacy text without a declaration is accepted
        if declared is not None and declared != pin[1]:
            raise LibraryError(
                "base_survey_contradicts",
                f"the inventory declares base survey digest {declared}, but base_survey pins "
                f"{pin[1]}",
            )
    if expected_latest is not None and (isinstance(expected_latest, bool) or expected_latest < 0):
        raise LibraryError("invalid_argument", "expected_latest is a revision number (0: none)")
    rid = str(review_id).strip() if review_id else None
    task = optional_task_label(task_id)
    proj = project_label(project) if project is not None and str(project).strip() else None
    agent, model = _plain_label("agent", agent), _plain_label("model", model)
    digest = _digest(text)
    want = _strength(mode, checkpoint, strict)
    with lib.registry.read() as c:
        dup = _duplicate(c, lab, knd, digest, cut, confirmed, pin, want)
        if rid is not None:
            research_reviews.review_inputs(c, rid)
    if dup is not None:
        return _replay(lib, dup, rid, lab, knd, digest, cut, confirmed, pin, want)
    result = audit.audit_text(
        lib,
        text,
        name=f"{lab}/{knd}",
        project=lab,
        evidence_mode=mode,
        checkpoint=checkpoint,
    )
    _refuse_strict(result, strict, checkpoint)
    now = utcnow()
    with lib.registry.write() as c:
        dup = _duplicate(c, lab, knd, digest, cut, confirmed, pin, want)
        if dup is not None:
            link = _link(c, rid, dup, now) if rid is not None else None
            return {**_meta(dup), "duplicate": True, **({"review_link": link} if link else {})}
        cur = _head(c, lab, knd)
        if expected_latest is None and shared(lib.cfg.home):
            raise LibraryError(
                "invalid_argument", "Team appends require --expected-latest (0: none)"
            )
        if expected_latest is not None and cur != expected_latest:
            raise _stale_head(knd, lab, cur, expected_latest)
        _fresh(lib, c, result, checkpoint)
        survey = _pinned_survey(c, lab, cut, pin, confirmed) if pin is not None else None
        row = _insert(
            c,
            lab,
            knd,
            cur + 1,
            text,
            digest,
            cut,
            confirmed,
            note,
            agent,
            model,
            proj,
            task,
            result,
            mode,
            checkpoint,
            survey,
            now,
        )
        if rid is not None:
            _link(c, rid, row, now)
    out = {**_meta(row), "duplicate": False, "audit": result["summary"]}
    out["problems"] = result["problems"]
    if survey is not None:
        out["base_survey"] = _pin_view(survey)
    return out


def save_pair(
    lib: Library,
    label: str,
    survey_text: str,
    inventory_text: str,
    *,
    cutoff_date: str,
    expected_survey: int,
    expected_inventory: int,
    note: str | None = None,
    agent: str | None = None,
    model: str | None = None,
    project: str | None = None,
    task_id: str | None = None,
    strict: bool = False,
    evidence_mode: str = "available_index",
    checkpoint: bool = False,
    review_id: str | None = None,
    _commit: Any = None,
) -> dict[str, Any]:
    """Store an unconfirmed survey and the problem inventory derived from it in one write
    transaction: both revisions or neither. The inventory declares its base survey in one line
    ``Base survey: <label> <survey digest>``; the structured pin names the exact survey row.

    A repeat of a stored pair (both latest rows with these bytes, cut-off and pin, at the
    expected heads or one after them, audits at least as strong) returns it without an audit.
    Otherwise both texts are audited with one cache (and one checkpoint deadline), both heads
    must equal the expected ones, both audits must still be fresh, the latest survey row is
    reused when it has these bytes and a strong enough audit, and a new inventory revision is
    pinned to it. Confirmation stays two separate ``save_dossier`` calls."""
    lab, cut = _label(label), _cutoff(cutoff_date)
    for name, text in (("survey", survey_text), ("problem inventory", inventory_text)):
        if not isinstance(text, str) or not text.strip():
            raise LibraryError("invalid_argument", f"the {name} text is empty")
        if len(text) > MAX_TEXT:
            raise LibraryError("too_large", f"a dossier is at most {MAX_TEXT} characters")
    mode = check_mode(evidence_mode)
    if checkpoint and mode != "available_index":
        raise LibraryError("invalid_argument", "a checkpoint needs evidence_mode=available_index")
    heads = {"survey": expected_survey, "problem_inventory": expected_inventory}
    for kind, head in heads.items():
        if not isinstance(head, int) or isinstance(head, bool) or head < 0:
            raise LibraryError(
                "invalid_argument", f"the expected {kind} head is a revision number (0: none)"
            )
    strict = strict or checkpoint
    rid = str(review_id).strip() if review_id else None
    task = optional_task_label(task_id)
    proj = project_label(project) if project is not None and str(project).strip() else None
    agent, model = _plain_label("agent", agent), _plain_label("model", model)
    sd, di = _digest(survey_text), _digest(inventory_text)
    declared = _declared_base(inventory_text, lab)
    if declared is None:
        raise LibraryError(
            "base_survey_undeclared",
            f"the inventory must name its survey in one line 'Base survey: {lab} {sd}'",
        )
    if declared != sd:
        raise LibraryError(
            "base_survey_contradicts",
            f"the inventory declares base survey digest {declared}, but the survey text has {sd}",
        )
    want = _strength(mode, checkpoint, strict)
    with lib.registry.read() as c:
        stored = _stored_pair(c, lab, cut, sd, di, heads, want)
        if rid is not None:
            research_reviews.review_inputs(c, rid)
    if stored is not None:  # a repeat (e.g. a lost acknowledgement): no audit, no new rows
        now = utcnow()
        with lib.registry.write() as c:
            again = _stored_pair(c, lab, cut, sd, di, heads, want)
            if again is None or [r["dossier_id"] for r in again] != [
                r["dossier_id"] for r in stored
            ]:
                raise LibraryError(
                    "stale_head", f"the dossiers of {lab} changed meanwhile: save again"
                )
            links = [_link(c, rid, r, now) for r in again] if rid is not None else None
            state = pair_state(c, again[1])[0]
            out = _pair_out(again[0], again[1], state, True, True, None, None, links)
            return _commit(c, out) if _commit else out
    resolver = audit._Resolver(lib)
    cache = IndexCache(
        lib,
        mode=mode,
        deadline_s=CHECKPOINT_DEADLINE_S if checkpoint else None,
        checkpoint=checkpoint,
    )
    results = [
        audit.audit_text(
            lib,
            text,
            name=f"{lab}/{kind}",
            project=lab,
            resolver=resolver,
            cache=cache,
            evidence_mode=mode,
            checkpoint=checkpoint,
        )
        for kind, text in (("survey", survey_text), ("problem_inventory", inventory_text))
    ]
    for result in results:
        _refuse_strict(result, strict, checkpoint)
    rs, ri = results
    now = utcnow()
    with lib.registry.write() as c:
        for kind, head in heads.items():
            cur = _head(c, lab, kind)
            if cur != head:
                raise _stale_head(kind, lab, cur, head)
        # both audits, also when the survey row is reused: a new inventory is pinned to it
        _fresh(lib, c, rs, checkpoint)
        _fresh(lib, c, ri, checkpoint)
        last = _row(c, lab, "survey", "latest")
        reused = last is not None and _reusable(last, sd, cut, want)
        survey = last if reused else None
        if survey is None:
            survey = _insert(
                c,
                lab,
                "survey",
                heads["survey"] + 1,
                survey_text,
                sd,
                cut,
                False,
                note,
                agent,
                model,
                proj,
                task,
                rs,
                mode,
                checkpoint,
                None,
                now,
            )
        pinned = _pinned_survey(c, lab, cut, (survey["revision"], sd), False)
        inventory = _insert(
            c,
            lab,
            "problem_inventory",
            heads["problem_inventory"] + 1,
            inventory_text,
            di,
            cut,
            False,
            note,
            agent,
            model,
            proj,
            task,
            ri,
            mode,
            checkpoint,
            pinned,
            now,
        )
        links = [_link(c, rid, r, now) for r in (survey, inventory)] if rid is not None else None
        state = pair_state(c, inventory)[0]
        out = _pair_out(survey, inventory, state, False, reused, rs, ri, links)
        return _commit(c, out) if _commit else out


def _reusable(row: dict[str, Any], digest: str, cutoff: str, want: tuple[int, bool]) -> bool:
    """Whether a stored revision answers a request for these bytes with this audit strength."""
    if row["digest"] != digest or row["cutoff_date"] != cutoff:
        return False
    level, clean = _stored_strength(row)
    return level >= want[0] and (clean or not want[1])


def _stored_pair(
    c: Any,
    label: str,
    cutoff: str,
    sd: str,
    di: str,
    heads: dict[str, int],
    want: tuple[int, bool],
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The stored pair a repeated ``save_pair`` returns: both latest rows have these bytes,
    cut-off and audit strength, sit at the expected head or the one after it, and the
    inventory's structured pin names exactly that survey row (by dossier id)."""
    s = _row(c, label, "survey", "latest")
    i = _row(c, label, "problem_inventory", "latest")
    if s is None or i is None:
        return None
    if s["revision"] not in (heads["survey"], heads["survey"] + 1):
        return None
    if i["revision"] not in (heads["problem_inventory"], heads["problem_inventory"] + 1):
        return None
    if not (_reusable(s, sd, cutoff, want) and _reusable(i, di, cutoff, want)):
        return None
    state, base = pair_state(c, i)
    if state == "invalid_pin" or base is None or base["dossier_id"] != s["dossier_id"]:
        return None
    return s, i


def _pair_out(
    survey: dict[str, Any],
    inventory: dict[str, Any],
    state: str,
    duplicate: bool,
    reused: bool,
    rs: dict[str, Any] | None,
    ri: dict[str, Any] | None,
    links: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "label": survey["label"],
        "duplicate": duplicate,
        "survey": {**_meta(survey), "reused": reused},
        "inventory": {**_meta(inventory), "base_survey": _pin_view(survey)},
        "pair_state": state,
    }
    if rs is not None and ri is not None:
        out["survey"]["audit"] = rs["summary"]
        out["inventory"]["audit"] = ri["summary"]
        out["problems"] = {"survey": rs["problems"], "inventory": ri["problems"]}
    else:  # a replay: the audits stored with the rows (nothing was audited now)
        for key, row in (("survey", survey), ("inventory", inventory)):
            saved = json.loads(row.get("audit_json") or "{}")
            out[key]["audit_at_save"] = {
                "summary": saved.get("summary"),
                "evidence_mode": saved.get("evidence_mode"),
                "checkpoint": bool(saved.get("checkpoint")),
            }
    if links is not None:
        out["review_links"] = links
    return out


def _refuse_strict(result: dict[str, Any], strict: bool, checkpoint: bool) -> None:
    summary = result["summary"]
    if strict and summary["strict_problems"]:
        kinds = {p["kind"] for p in result["problems"] if p["strict"]}
        raise LibraryError(
            "checkpoint_incomplete" if kinds == {"checkpoint_incomplete"} else "audit_failed",
            f"the strict audit of {result['file']} failed ({summary['strict_problems']} "
            "problems): "
            + "; ".join(f"line {p['line']} {p['kind']}" for p in result["problems"] if p["strict"])[
                :600
            ]
            + (
                "; the draft is not saved as cleared: retry the checkpoint later"
                if checkpoint
                else ""
            ),
        )


def _head(c: Any, label: str, kind: str) -> int:
    return int(
        c.execute(
            "SELECT COALESCE(MAX(revision), 0) FROM dossiers WHERE label=? AND kind=?",
            (label, kind),
        ).fetchone()[0]
    )


def _stale_head(kind: str, label: str, cur: int, expected: int) -> LibraryError:
    return LibraryError(
        "stale_head",
        f"{kind} {label} is at revision {cur}, not {expected}: read it, rebase the changes and "
        "save again",
    )


def _fresh(lib: Library, c: Any, result: dict[str, Any], checkpoint: bool) -> None:
    """Refuse a save whose audit observed facts that changed before this write transaction: the
    records citations resolved against, and for a checkpoint the index rows it read and every
    native publication it used (revoke holds this write lock)."""
    seen = result["resolution_observed"]
    if audit.resolution_facts(c, seen["keys"]) != {k: seen[k] for k in ("ids", "papers")}:
        # a cited identifier, version, label, digest, index row or abstract changed after
        # the audit started: its outcomes may name another version than the text now does
        raise LibraryError(
            "stale_checkpoint" if checkpoint else "stale_audit",
            "the records the audit resolved its citations against changed while it ran "
            "(a new or conflicting version, an index change); run it again",
        )
    if not checkpoint:
        return
    changed = _stale_clearance(c, result["index_observed"])
    if changed:
        raise LibraryError(
            "stale_checkpoint",
            "the index of " + ", ".join(changed[:5]) + " changed while the checkpoint ran; run it "
            "again",
        )
    withdrawn = [
        e["digest"]
        for e in result.get("native_observed") or []
        if not native_text.served(lib, e["digest"], e["generation"], e["publication"])
    ]
    if withdrawn:  # revoked or republished meanwhile (revoke holds this write lock)
        raise LibraryError(
            "stale_checkpoint",
            "native text the checkpoint used was withdrawn or replaced while it ran: "
            + ", ".join(x[:12] for x in withdrawn[:5])
            + "; run it again",
        )


def _insert(
    c: Any,
    lab: str,
    knd: str,
    rev: int,
    text: str,
    digest: str,
    cut: str,
    confirmed: bool,
    note: str | None,
    agent: str | None,
    model: str | None,
    proj: str | None,
    task: str | None,
    result: dict[str, Any],
    mode: str,
    checkpoint: bool,
    survey: dict[str, Any] | None,
    now: str,
) -> dict[str, Any]:
    """Insert one revision with its stored audit, citations and survey pin (caller's write
    transaction, after its head and freshness checks)."""
    did = new_id()
    stored = {
        "summary": result["summary"],
        "problems": result["problems"],
        "evidence_mode": mode,
        "checkpoint": checkpoint,
    }
    if checkpoint:
        stored["index_observed"] = result["index_observed"]
    c.execute(
        "INSERT INTO dossiers (dossier_id,label,kind,revision,text,digest,cutoff_date,"
        "confirmed,note,agent,model,project,task_id,audit_json,created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            did,
            lab,
            knd,
            rev,
            text,
            digest,
            cut,
            1 if confirmed else 0,
            (note or "").strip()[:2000] or None,
            agent,
            model,
            proj,
            task,
            json.dumps(stored),
            now,
        ),
    )
    for ct in _citations(result):
        c.execute(
            "INSERT INTO dossier_citations (dossier_id,ref,paper_id,version_id,detail_json) "
            "VALUES (?,?,?,?,?)",
            (did, ct["ref"], ct["paper_id"], ct["version_id"], json.dumps(ct["detail"])),
        )
    if survey is not None:
        c.execute(
            "INSERT INTO dossier_pins (dossier_id,survey_id,label,revision,digest,cutoff_date,"
            "created_at) VALUES (?,?,?,?,?,?,?)",
            (
                did,
                survey["dossier_id"],
                lab,
                survey["revision"],
                survey["digest"],
                survey["cutoff_date"],
                now,
            ),
        )
    return dict(c.execute("SELECT * FROM dossiers WHERE dossier_id=?", (did,)).fetchone())


def _strength(mode: str, checkpoint: bool, strict: bool) -> tuple[int, bool]:
    """How much a save's audit establishes: local-only draft (0), available index (1) or strict
    checkpoint (2), and whether strict problems refuse it."""
    return (2 if checkpoint else 1 if mode == "available_index" else 0), strict or checkpoint


def _stored_strength(row: dict[str, Any]) -> tuple[int, bool]:
    saved = json.loads(row["audit_json"] or "{}")
    level = (
        2
        if saved.get("checkpoint")
        else 1
        if saved.get("evidence_mode", "available_index") == "available_index"
        else 0
    )
    return level, not (saved.get("summary") or {}).get("strict_problems")


def _duplicate(
    c: Any,
    label: str,
    kind: str,
    digest: str,
    cutoff: str,
    confirmed: bool,
    pin: tuple[int, str] | None,
    want: tuple[int, bool] = (0, False),
) -> dict[str, Any] | None:
    """The latest revision when this save only repeats it: same bytes, cut-off and survey pin,
    not a confirmation of a draft, and its stored audit at least as strong as the one requested
    (a request for a checkpoint, an indexed audit or a strict save of bytes stored as a weaker
    draft is new work, never answered by the old revision)."""
    last = _row(c, label, kind, "latest")
    if (
        last is None
        or last["digest"] != digest
        or last["cutoff_date"] != cutoff
        or (confirmed and not last["confirmed"])
    ):
        return None
    level, clean = _stored_strength(last)
    if level < want[0] or (want[1] and not clean):
        return None
    if kind == "problem_inventory":
        p = c.execute(
            "SELECT revision, digest FROM dossier_pins WHERE dossier_id=?", (last["dossier_id"],)
        ).fetchone()
        if (tuple(p) if p else None) != pin:
            return None
    return last


def _link(c: Any, rid: str, row: dict[str, Any], now: str) -> dict[str, Any]:
    return {
        "review_id": rid,
        "relation": research_reviews.link_in(c, rid, row["dossier_id"], row["digest"], now),
    }


def _replay(
    lib: Library,
    dup: dict[str, Any],
    rid: str | None,
    lab: str,
    knd: str,
    digest: str,
    cut: str,
    confirmed: bool,
    pin: tuple[int, str] | None,
    want: tuple[int, bool],
) -> dict[str, Any]:
    """The stored revision for a repeated save; a review named in the request is linked to it
    (in a write transaction that checks the revision is still the one to repeat)."""
    if rid is None:
        return {**_meta(dup), "duplicate": True}
    with lib.registry.write() as c:
        again = _duplicate(c, lab, knd, digest, cut, confirmed, pin, want)
        if again is None or again["dossier_id"] != dup["dossier_id"]:
            raise LibraryError("stale_head", f"{knd} {lab} changed meanwhile: save again")
        link = _link(c, rid, again, utcnow())
    return {**_meta(dup), "duplicate": True, "review_link": link}


def _pin_view(survey: dict[str, Any]) -> dict[str, Any]:
    return {
        "dossier_id": survey["dossier_id"],
        "author_uid": survey["author_uid"],
        "revision": survey["revision"],
        "digest": survey["digest"],
        "cutoff_date": survey["cutoff_date"],
        "confirmed": bool(survey["confirmed"]),
    }


def pair_state(c: Any, row: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
    """The inventory -> survey link of one inventory revision: ``confirmed_pair`` (both rows
    confirmed and the pin verified), ``inventory_draft``, ``base_unconfirmed``, ``invalid_pin``
    or ``legacy_unpaired`` (saved without a pin)."""
    p = c.execute("SELECT * FROM dossier_pins WHERE dossier_id=?", (row["dossier_id"],)).fetchone()
    if p is None:
        return "legacy_unpaired", None
    s = c.execute(
        "SELECT * FROM dossiers WHERE dossier_id=? AND kind='survey'", (p["survey_id"],)
    ).fetchone()
    base: dict[str, Any] = {
        "dossier_id": p["survey_id"],
        "revision": p["revision"],
        "digest": p["digest"],
        "cutoff_date": p["cutoff_date"],
    }
    if (
        s is None
        or (p["label"], p["cutoff_date"]) != (row["label"], row["cutoff_date"])
        or (s["label"], s["revision"], s["digest"], s["cutoff_date"])
        != (row["label"], p["revision"], p["digest"], row["cutoff_date"])
    ):
        return "invalid_pin", base  # every stored field must agree with both rows
    base["author_uid"] = s["author_uid"]
    base["confirmed"] = bool(s["confirmed"])
    if not row["confirmed"]:
        return "inventory_draft", base
    if not s["confirmed"]:
        return "base_unconfirmed", base
    return "confirmed_pair", base


def _meta(row: dict[str, Any]) -> dict[str, Any]:
    return {
        k: (bool(row[k]) if k == "confirmed" else row[k])
        for k in (
            "dossier_id",
            "author_uid",
            "label",
            "kind",
            "revision",
            "digest",
            "cutoff_date",
            "confirmed",
            "note",
            "agent",
            "model",
            "project",
            "task_id",
            "created_at",
        )
    }


def get_dossier(
    lib: Library,
    label: str,
    kind: str,
    revision: str | int = "latest",
    *,
    with_text: bool = True,
    evidence_mode: str = "available_index",
) -> dict[str, Any]:
    """Text and metadata of one revision; the audit facts recomputed from the current records next
    to those stored at save time (``audit_now`` is a fresh observation, never a change to the
    saved facts; ``evidence_mode`` = ``local_only`` computes it without RAGFlow); the label's
    search ledger summary; staleness facts. An inventory carries its pinned ``base_survey`` and
    ``pair_state``; review records linked to the revision are listed with their relation."""
    lab, knd = _label(label), _kind(kind)
    mode = check_mode(evidence_mode)
    with lib.registry.read() as c:
        c.execute("BEGIN")  # one snapshot: the row, its pin and its links
        row = _row(c, lab, knd, revision)
        if row is None:
            c.execute("ROLLBACK")
            raise LibraryError("not_found", f"no {revision} revision of {knd} {lab}")
        pair = pair_state(c, row) if knd == "problem_inventory" else None
        reviews = _reviews_of(c, row)
        cites = [
            {**dict(r), "detail": json.loads(r["detail_json"])}
            for r in c.execute(
                "SELECT ref, paper_id, version_id, detail_json FROM dossier_citations "
                "WHERE dossier_id=? ORDER BY ref",
                (row["dossier_id"],),
            )
        ]
        revisions = [
            {"revision": r[0], "confirmed": bool(r[1]), "cutoff_date": r[2], "created_at": r[3]}
            for r in c.execute(
                "SELECT revision, confirmed, cutoff_date, created_at FROM dossiers "
                "WHERE label=? AND kind=? ORDER BY revision",
                (lab, knd),
            )
        ]
        c.execute("ROLLBACK")
    with lib.registry.read(row["author_uid"]) as c:  # searches belong to who made them
        ledger = summarise(query_ledger(c, lab))
    # a fresh observation, bounded like a checkpoint so that a hung index cannot hold a read
    cache = IndexCache(
        lib, mode=mode, deadline_s=None if mode == "local_only" else CHECKPOINT_DEADLINE_S
    )
    now = audit.audit_text(
        lib, row["text"], name=f"{lab}/{knd}", project=lab, evidence_mode=mode, cache=cache
    )
    for ct in cites:
        ct.pop("detail_json", None)
    saved = json.loads(row["audit_json"])
    out = {
        **_meta(row),
        "revisions": revisions,
        "audit_at_save": saved["summary"],
        "audit_at_save_mode": {
            "evidence_mode": saved.get("evidence_mode", "available_index"),
            "checkpoint": bool(saved.get("checkpoint")),
        },
        "audit_now": now["summary"],
        "problems_now": now["problems"],
        "citations": cites,
        "search_ledger": ledger,
        "staleness": _staleness(lib, lab, row, cites),
        "note_on_use": (
            "Agent-written synthesis: the library checked its citations and the quotations that "
            "audit.quotes counts, not its conclusions. Read the cited papers before relying on a "
            "claim; papers newer than the cut-off are not covered."
        ),
    }
    if pair is not None:
        out["pair_state"], out["base_survey"] = pair
    out["reviews"] = reviews
    if with_text:
        out["text"] = row["text"]
    return out


def _reviews_of(c: Any, row: dict[str, Any]) -> dict[str, Any]:
    """Reviews linked to this revision, and whether a completed review saw these bytes:
    ``reviewed_input`` | ``author_resolved`` (changed after review) | ``stale_review`` (only an
    earlier revision of this dossier was reviewed) | ``none``. A review whose inputs are all
    known to be other documents is listed and counts for nothing."""
    links = c.execute(
        "SELECT l.*, r.status, r.identity, r.created_at AS reviewed_at, r.inputs_json, "
        "d.revision FROM research_review_links l "
        "JOIN research_reviews r ON r.review_id=l.review_id "
        "JOIN dossiers d ON d.dossier_id=l.dossier_id "
        "WHERE d.label=? AND d.kind=? AND d.revision<=? ORDER BY r.created_at",
        (row["label"], row["kind"], row["revision"]),
    ).fetchall()
    own = row["dossier_id"]
    done = [x for x in links if x["status"] == "completed"]
    if any(x["dossier_id"] == own and x["relation"] == "reviewed_input" for x in done):
        state = "reviewed_input"
    else:
        done = [x for x in done if _may_cover(c, json.loads(x["inputs_json"]), row)]
        state = "stale_review" if done else "none"
        if any(x["dossier_id"] == own for x in done):
            state = "author_resolved"
    return {
        "state": state,
        "linked": [
            {
                "review_id": x["review_id"],
                "relation": x["relation"],
                "status": x["status"],
                "identity": x["identity"],
                "created_at": x["reviewed_at"],
            }
            for x in links
            if x["dossier_id"] == own
        ],
    }


def _may_cover(c: Any, inputs: list[dict[str, Any]], row: dict[str, Any]) -> bool:
    """Whether a review may have seen an earlier state of this document. An input is known by its
    label and kind or by the digest of a saved revision; a draft that was never saved is not."""
    for x in inputs:
        known = (
            [(x["label"], x["kind"])]
            if x.get("kind")
            else c.execute(
                "SELECT label, kind FROM dossiers WHERE digest=?", (x["digest"],)
            ).fetchall()
        )
        if not known or (row["label"], row["kind"]) in [tuple(k) for k in known]:
            return True
    return False


def _reported_hits(c: Any, label: str) -> list[tuple[str, str, str]]:
    """Namespace, value and time of the papers the host's searches of this label reported."""
    out = []
    for r in c.execute(
        "SELECT h.value, s.created_at FROM search_runs s, json_each(s.top_hits_json,'$.hits') h "
        "WHERE s.project=? AND s.mode='host'",
        (label,),
    ):
        with suppress(InvalidIdentifier, ValueError):  # a host may also report other links
            ident = parse_identifier(r[0])
            out.append((ident.namespace.value, ident.value, r[1]))
    return out


def _staleness(
    lib: Library, label: str, row: dict[str, Any], cites: list[dict[str, Any]]
) -> dict[str, Any]:
    cut = row["cutoff_date"]
    with lib.registry.read() as c:
        # every paper the label's searches returned, or observed under the label (fetched, read,
        # cited), with the first time it appeared there
        seen = c.execute(
            "SELECT x.paper_id, MIN(x.at) AS first_seen, p.title, p.first_public_date FROM ("
            " SELECT paper_id, observed_at AS at FROM observations"
            "  WHERE project=? AND paper_id IS NOT NULL"
            " UNION ALL"
            " SELECT h.paper_id, s.created_at FROM search_run_papers h"
            "  JOIN search_runs s ON s.run_id=h.run_id WHERE s.project=?"
            " UNION ALL"
            " SELECT i.paper_id, json_extract(h.value,'$[2]') FROM json_each(?) h"
            "  JOIN identifiers i ON i.namespace=json_extract(h.value,'$[0]')"
            "  AND i.value=json_extract(h.value,'$[1]')"
            ") x JOIN papers p ON p.paper_id=x.paper_id GROUP BY x.paper_id",
            (label, label, json.dumps(_reported_hits(c, label))),
        ).fetchall()
        newer_versions = []
        for ct in cites:
            if not ct["paper_id"] or not ct["version_id"]:
                continue
            archived = c.execute(
                "SELECT version_id, version_label, source FROM versions WHERE paper_id=? AND "
                "digest IS NOT NULL ORDER BY created_at, rowid",
                (ct["paper_id"],),
            ).fetchall()
            latest = edition_order([dict(r) for r in archived])[-1] if archived else None
            if latest is not None and latest["version_id"] != ct["version_id"]:
                newer_versions.append(
                    {
                        "ref": ct["ref"],
                        "cited_version_id": ct["version_id"],
                        "latest_version_id": latest["version_id"],
                        "latest_label": latest["version_label"],
                    }
                )
    cited = {ct["paper_id"] for ct in cites if ct["paper_id"]}
    published_after = [
        {
            "paper_id": r["paper_id"],
            "title": r["title"],
            "first_public_date": r["first_public_date"],
        }
        for r in seen
        if r["first_public_date"] and r["first_public_date"][:10] > cut
    ]
    return {
        "cutoff_date": cut,
        "days_since_cutoff": (date.fromisoformat(today()) - date.fromisoformat(cut)).days,
        "papers_seen_under_label_after_cutoff": sum(1 for r in seen if r["first_seen"][:10] > cut),
        "papers_published_after_cutoff": len(published_after),
        "published_after_cutoff_not_cited": [
            p for p in published_after if p["paper_id"] not in cited
        ][:50],
        "cited_papers_with_newer_version": newer_versions,
    }


def list_dossiers(lib: Library, prefix: str | None = None) -> dict[str, Any]:
    """Labels and kinds with their latest and latest confirmed revisions and cut-off dates, and
    per label the ``latest_confirmed_pair``: the newest confirmed inventory whose pin verifiably
    names a confirmed survey row (both ids, revisions and digests), or null. All from one
    snapshot; join on the pair, never on the per-kind selectors."""
    sql = (
        "SELECT label, kind, MAX(revision) AS latest, "
        "MAX(CASE WHEN confirmed=1 THEN revision END) AS confirmed FROM dossiers"
    )
    args: list[Any] = []
    if prefix:
        sql += " WHERE substr(label, 1, ?)=?"
        args += [len(prefix), prefix]
    out = []
    pairs: dict[str, dict[str, Any] | None] = {}
    with lib.registry.read() as c:
        c.execute("BEGIN")
        try:
            for r in c.execute(sql + " GROUP BY label, kind ORDER BY label, kind", args).fetchall():
                item: dict[str, Any] = {"label": r["label"], "kind": r["kind"]}
                for name, rev in (("latest", r["latest"]), ("confirmed", r["confirmed"])):
                    d = (
                        c.execute(
                            "SELECT revision, cutoff_date, created_at, author_uid FROM dossiers WHERE label=? "
                            "AND kind=? AND revision=?",
                            (r["label"], r["kind"], rev),
                        ).fetchone()
                        if rev is not None
                        else None
                    )
                    item[name] = dict(d) if d else None
                out.append(item)
                if r["label"] not in pairs:
                    pairs[r["label"]] = _latest_confirmed_pair(c, r["label"])
            for item in out:
                item["latest_confirmed_pair"] = pairs[item["label"]]
        finally:
            c.execute("ROLLBACK")
    return {"dossiers": out}


def _latest_confirmed_pair(c: Any, label: str) -> dict[str, Any] | None:
    rows = c.execute(
        "SELECT dossier_id, label, revision, digest, cutoff_date, confirmed, author_uid FROM dossiers "
        "WHERE label=? AND kind='problem_inventory' AND confirmed=1 ORDER BY revision DESC",
        (label,),
    )
    for r in rows:  # narrow rows (no text or audit), streamed newest first; stops at the first pair
        row = dict(r)
        state, base = pair_state(c, row)
        if state == "confirmed_pair" and base is not None:
            return {
                "inventory": {
                    "dossier_id": row["dossier_id"],
                    "author_uid": row["author_uid"],
                    "revision": row["revision"],
                    "digest": row["digest"],
                },
                "survey": {
                    "dossier_id": base["dossier_id"],
                    "author_uid": base["author_uid"],
                    "revision": base["revision"],
                    "digest": base["digest"],
                },
                "cutoff_date": row["cutoff_date"],
            }
    return None


def dossier_text(lib: Library, label: str, kind: str, revision: str | int = "latest") -> str:
    """The stored text of one revision, without the audit and staleness work of ``get_dossier``
    (which can list RAGFlow chunks for every quoted paper)."""
    lab, knd = _label(label), _kind(kind)
    with lib.registry.read() as c:
        row = _row(c, lab, knd, revision)
    if row is None:
        raise LibraryError("not_found", f"no {revision} revision of {knd} {lab}")
    return str(row["text"])


def diff_dossier(lib: Library, label: str, kind: str, a: str | int, b: str | int) -> str:
    lab, knd = _label(label), _kind(kind)
    with lib.registry.read() as c:
        ra, rb = _row(c, lab, knd, a), _row(c, lab, knd, b)
    if ra is None or rb is None:
        raise LibraryError("not_found", f"{knd} {lab} has no revision {a if ra is None else b}")
    return "".join(
        difflib.unified_diff(
            ra["text"].splitlines(keepends=True),
            rb["text"].splitlines(keepends=True),
            fromfile=f"{lab}/{knd}@{ra['revision']}",
            tofile=f"{lab}/{knd}@{rb['revision']}",
        )
    )


def dossiers_citing(lib: Library, paper_id: str) -> list[dict[str, Any]]:
    """The dossier revisions that cite a paper (as references, never as evidence)."""
    with lib.registry.read() as c:
        return [
            {
                "label": r["label"],
                "kind": r["kind"],
                "revision": r["revision"],
                "confirmed": bool(r["confirmed"]),
                "cutoff_date": r["cutoff_date"],
            }
            for r in c.execute(
                "SELECT d.label, d.kind, d.revision, d.confirmed, d.cutoff_date "
                "FROM dossier_citations x JOIN dossiers d ON d.dossier_id=x.dossier_id "
                "WHERE x.paper_id=? ORDER BY d.label, d.kind, d.revision",
                (paper_id,),
            )
        ]


__all__ = [
    "KINDS",
    "pair_state",
    "diff_dossier",
    "dossiers_citing",
    "get_dossier",
    "list_dossiers",
    "save_dossier",
]
