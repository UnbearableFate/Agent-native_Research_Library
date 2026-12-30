"""Candidate selection and metadata normalisation shared by the passport and BibTeX exporters.

Everything here reads the registry (authoritative) and, for a research question, the public
retrieval facade. Nothing is fabricated: a paper that lacks a required bibliographic field is
reported as *ineligible* with a reason, never given a placeholder.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from itertools import product
from pathlib import Path
from string import ascii_lowercase
from typing import Any
from urllib.parse import quote, urlsplit

from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.retrieval import search_local
from agent_native_research_library.schemas import utcnow

# search_local clamps top_k to this value; we report the effective cap instead of hiding it.
MAX_SEARCH_CAP = 50

YEAR_MIN, YEAR_MAX = 1000, 2100  # literature_corpus_entry.schema.json bounds

_DOI_RE = re.compile(r"^10\.[0-9]{4,9}/[^\s]+$")
_DOI_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.|www\.)?doi\.org/|doi:)", re.IGNORECASE)
_ARXIV_RE = re.compile(
    r"^([A-Za-z][A-Za-z0-9-]*(\.[A-Za-z0-9-]+)*/\d{7}(v[1-9]\d*)?|\d{4}\.\d{4,5}(v[1-9]\d*)?)$"
)
_KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_:-]*$")

_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "the",
        "of",
        "in",
        "on",
        "at",
        "by",
        "for",
        "to",
        "with",
        "and",
        "or",
        "but",
        "is",
        "are",
        "was",
        "were",
        "from",
        "into",
    ]
)
_PARTICLES = frozenset(
    [
        "van",
        "von",
        "de",
        "der",
        "den",
        "del",
        "della",
        "di",
        "da",
        "du",
        "la",
        "le",
        "ter",
        "ten",
        "bin",
        "ibn",
        "al",
        "el",
        "dos",
        "das",
        "do",
        "y",
    ]
)
_NAME_SUFFIXES = frozenset({"jr", "jr.", "sr", "sr.", "ii", "iii", "iv"})
# Whole-word markers of a corporate/institutional author: kept as a CSL ``literal`` name
# instead of being split into given/family (a display string carries no other signal).
_INSTITUTION_WORDS = frozenset(
    [
        "organization",
        "organisation",
        "university",
        "institute",
        "laboratory",
        "laboratories",
        "lab",
        "labs",
        "group",
        "team",
        "consortium",
        "association",
        "council",
        "committee",
        "society",
        "company",
        "inc",
        "inc.",
        "ltd",
        "corporation",
        "corp",
        "foundation",
        "department",
        "center",
        "centre",
        "collaboration",
        "research",
        "project",
        "agency",
        "ministry",
        "bureau",
        "commission",
        "school",
        "college",
        "academy",
    ]
)
_ET_AL = re.compile(r"^et\.?\s*al\.?$", re.IGNORECASE)


class ExportError(Exception):
    """A failure with a stable machine-readable ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


# ----------------------------------------------------------------------------- parameters
@dataclass
class SelectionParams:
    question: str | None = None
    paper_ids: list[str] = field(default_factory=list)
    project: str | None = None
    year_from: int | None = None
    year_to: int | None = None
    observed_since: str | None = None  # YYYY-MM-DD, inclusive
    observed_until: str | None = None  # YYYY-MM-DD, inclusive
    cap: int = 20  # candidate cap; applies to question retrieval only
    dataset: str | None = None

    def validate(self) -> None:
        if (
            not (self.question and self.question.strip())
            and not self.paper_ids
            and not (self.project and self.project.strip())
        ):
            raise ExportError(
                "invalid_selection",
                "give a research question, explicit paper ids, or a project to enumerate",
            )
        for name in ("observed_since", "observed_until"):
            v = getattr(self, name)
            if v is not None and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                raise ExportError("invalid_selection", f"{name} must be YYYY-MM-DD")
        if self.cap < 1:
            raise ExportError("invalid_selection", "candidate cap must be >= 1")

    @property
    def mode(self) -> str:
        parts = []
        if self.question and self.question.strip():
            parts.append("question")
        if self.paper_ids:
            parts.append("explicit_list")
        if not parts:
            parts.append("project")
        return "+".join(parts)


@dataclass
class Candidate:
    paper_id: str
    source: str  # "explicit" | "search" | "project"
    requested_as: list[str] = field(default_factory=list)
    rank: int | None = None
    score: float | None = None
    paper: dict[str, Any] = field(default_factory=dict)
    observations: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class Omission:
    """A requested/retrieved record that is not in the passport, with the reason."""

    stage: str  # "not_found" | "filter" | "rejected"
    reason: str
    paper_id: str | None = None
    requested_id: str | None = None
    detail: str | None = None
    missing_fields: list[str] = field(default_factory=list)
    raw: dict[str, Any] | str | None = None

    @property
    def in_rejection_log(self) -> bool:
        return self.stage in ("not_found", "rejected")

    def as_manifest(self) -> dict[str, Any]:
        d: dict[str, Any] = {"stage": self.stage, "reason": self.reason}
        if self.paper_id:
            d["paper_id"] = self.paper_id
        if self.requested_id:
            d["requested_id"] = self.requested_id
        if self.detail:
            d["detail"] = self.detail
        if self.missing_fields:
            d["missing_fields"] = self.missing_fields
        return d


@dataclass
class Selection:
    params: SelectionParams
    candidates: list[Candidate]
    omissions: list[Omission]
    dataset: dict[str, Any]
    retrieval: dict[str, Any] | None
    effective_cap: int | None
    complete_enumeration: bool
    warnings: list[str] = field(default_factory=list)


# ----------------------------------------------------------------------------- text helpers
def fold_ascii(text: str) -> str:
    """Lower-case ASCII letters/digits only (NFKD fold; characters with no ASCII form drop)."""
    norm = unicodedata.normalize("NFKD", text)
    return re.sub(r"[^a-z0-9]+", "", norm.encode("ascii", "ignore").decode().lower())


def clean_line(text: str | None) -> str | None:
    """Collapse whitespace; ``None`` for blank. Pure normalisation, never adds content."""
    if text is None:
        return None
    s = re.sub(r"\s+", " ", text).strip()
    return s or None


def normalize_doi(raw: str | None) -> str | None:
    """Bare DOI or ``None`` when absent/not schema-valid."""
    s = clean_line(raw)
    if not s:
        return None
    while m := _DOI_PREFIX_RE.match(s):
        s = s[m.end() :].strip()
    return s if _DOI_RE.fullmatch(s) else None


def valid_arxiv(raw: str | None) -> str | None:
    return raw if raw and _ARXIV_RE.fullmatch(raw) else None


# ----------------------------------------------------------------------------- authors
def parse_author(raw: str) -> dict[str, str] | None:
    """Turn a registry display name into a CSL-JSON name, or ``None`` if there is no name.

    ``"Family, Given"`` is split at the comma. Otherwise the last token is the family name
    (preceded by lower-case particles such as ``van``/``de``) and the rest is ``given``. A
    single token, or a name containing an institutional word (``University``, ``Organization``,
    ``Group``...), cannot be split reliably and is kept whole as ``literal``. This is a
    heuristic over a display string (the registry stores no structured names).
    """
    s = clean_line(raw)
    if not s or _ET_AL.match(s):
        return None
    if "," in s:
        family, _, given = s.partition(",")
        family, given = family.strip(), given.strip()
        if family:
            out = {"family": family}
            if given:
                out["given"] = given
            return out
        s = given or ""
        if not s:
            return None
    tokens = s.split(" ")
    if len(tokens) == 1 or any(t.lower() in _INSTITUTION_WORDS for t in tokens):
        return {"literal": s}
    suffix = None
    if tokens[-1].lower() in _NAME_SUFFIXES and len(tokens) > 2:
        suffix = tokens.pop()
    i = len(tokens) - 1
    while i > 1 and tokens[i - 1].lower() in _PARTICLES:
        i -= 1
    out = {"family": " ".join(tokens[i:])}
    if tokens[:i]:
        out["given"] = " ".join(tokens[:i])
    if suffix:
        out["suffix"] = suffix
    return out


def parse_authors(raw: list[str]) -> tuple[list[dict[str, str]], bool]:
    """Return (parsed names, dropped_et_al)."""
    names: list[dict[str, str]] = []
    dropped = False
    for a in raw:
        if isinstance(a, str) and _ET_AL.match(a.strip()):
            dropped = True
            continue
        p = parse_author(a) if isinstance(a, str) else None
        if p:
            names.append(p)
    return names, dropped


# ----------------------------------------------------------------------------- eligibility
@dataclass
class Basis:
    """The required bibliographic fields, or why they are unavailable."""

    title: str | None
    authors: list[dict[str, str]]
    year: int | None
    reason: str | None = None  # schema rejection reason when ineligible
    missing: list[str] = field(default_factory=list)
    detail: str | None = None
    et_al: bool = False

    @property
    def eligible(self) -> bool:
        return self.reason is None


def evaluate(title: str | None, authors_raw: list[str], year: Any) -> Basis:
    """Decide eligibility using the reason codes of the upstream rejection-log schema.

    Mirrors the upstream reference adapters: exactly one missing field maps to the specific
    code (authors -> ``authors_unparseable``, year -> ``year_unparseable``), several missing
    fields (or a missing title) to ``missing_required_field``.
    """
    t = clean_line(title)
    authors, et_al = parse_authors(authors_raw)
    is_number = isinstance(year, int) and not isinstance(year, bool)
    y = year if is_number and YEAR_MIN <= year <= YEAR_MAX else None
    absent = {"title": not t, "authors": not authors, "year": year is None}
    missing = [name for name, gone in absent.items() if gone]
    b = Basis(title=t, authors=authors, year=y, missing=missing, et_al=et_al)
    if missing:
        b.reason = "missing_required_field"
        if missing in (["authors"], ["year"]):
            b.reason = f"{missing[0]}_unparseable"
        b.detail = "registry metadata has no usable " + ", ".join(missing)
    elif y is None:
        b.reason = "invalid_field_format"
        b.detail = f"year {year!r} is outside {YEAR_MIN}-{YEAR_MAX} or not an integer"
    return b


# ----------------------------------------------------------------------------- citation keys
def _first_title_word(title: str | None) -> str:
    if not title:
        return ""
    norm = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    for w in re.findall(r"[A-Za-z]+", norm):
        if w.lower() not in _STOPWORDS:
            return w.lower()
    return ""


def base_key(basis: Basis) -> str:
    """``firstauthorfamily + year + first-title-word``, ASCII, schema-pattern safe."""
    first = basis.authors[0]
    family = fold_ascii(first.get("family") or first.get("literal") or "")[:30]
    base = f"{family or 'ref'}{basis.year}{_first_title_word(basis.title)}"
    return base if _KEY_RE.fullmatch(base) else f"ref{base}"


def _suffixes() -> Iterator[str]:
    """No suffix, then ``a`` to ``zzz``."""
    for length in range(4):
        for letters in product(ascii_lowercase, repeat=length):
            yield "".join(letters)


def assign_citation_keys(lib: Library) -> dict[str, str]:
    """``paper_id -> citation_key`` for every eligible paper; keys are **persisted**.

    A paper gets its key the first time it is eligible and keeps it forever (registry table
    ``citation_keys``), so a key never silently moves to another paper between exports, even if
    an older paper's metadata is filled in later. New papers claim the base key
    (``firstauthorfamily + year + first-title-word``) or the first free ``a``, ``b``, ...
    suffix. Assignment runs in one write transaction, so concurrent exports cannot collide.
    """
    with lib.registry.write() as c:
        keys = {
            r["paper_id"]: r["citation_key"]
            for r in c.execute("SELECT paper_id, citation_key FROM citation_keys")
        }
        taken: set[str] = set(keys.values())
        rows = c.execute(
            "SELECT paper_id,title,authors_json,year FROM papers ORDER BY created_at, paper_id"
        ).fetchall()
        for r in rows:
            if r["paper_id"] in keys:
                continue
            try:
                authors = json.loads(r["authors_json"] or "[]")
            except ValueError:
                authors = []
            basis = evaluate(r["title"], authors, r["year"])
            if not basis.eligible:
                continue
            base = base_key(basis)
            key = next((k for s in _suffixes() if (k := base + s) not in taken), None)
            if key is None:  # pragma: no cover - 18k+ identical bases
                raise ExportError("key_space_exhausted", f"cannot disambiguate {base}")
            taken.add(key)
            keys[r["paper_id"]] = key
            c.execute(
                "INSERT INTO citation_keys (paper_id, citation_key, created_at) VALUES (?,?,?)",
                (r["paper_id"], key, utcnow()),
            )
    return keys


# ----------------------------------------------------------------------------- selection
def _observed_in_range(obs: list[dict[str, Any]], since: str | None, until: str | None) -> bool:
    if since is None and until is None:
        return True
    hi = f"{until}T23:59:59Z" if until else None
    times = [o.get("observed_at") or "" for o in obs]
    return any((since is None or at >= since) and (hi is None or at <= hi) for at in times)


def _load(lib: Library, ident: str, source: str) -> Candidate | None:
    """The paper an identifier names, or None when the registry does not know it."""
    try:
        pid = lib.resolve_paper_id(ident)
    except LibraryError as e:
        if e.code in ("not_found", "invalid_identifier"):
            return None
        raise
    paper = lib.registry.get_paper(pid) or {}
    return Candidate(pid, source, paper=paper, observations=lib.registry.observations_for(pid))


def select_candidates(lib: Library, params: SelectionParams) -> Selection:
    """Resolve the request into candidate papers (and omissions) without building entries."""
    params.validate()
    cands: dict[str, Candidate] = {}
    omissions: list[Omission] = []
    warnings: list[str] = []
    retrieval: dict[str, Any] | None = None
    effective_cap: int | None = None
    dataset_name = params.dataset or lib.cfg.ragflow.primary_dataset
    dataset_row = lib.registry.get_dataset(dataset_name)
    fingerprint_id = dataset_row["fingerprint_id"] if dataset_row else None
    model: str | None = None

    # 1. explicit list: complete, never truncated or filtered
    for requested in params.paper_ids:
        cand = _load(lib, requested, "explicit")
        if cand is None:
            omissions.append(
                Omission(
                    stage="not_found",
                    reason="other",
                    requested_id=requested,
                    detail="identifier is not in the library registry",
                    raw=requested,
                )
            )
            continue
        cand = cands.setdefault(cand.paper_id, cand)
        if requested not in cand.requested_as:
            cand.requested_as.append(requested)

    # 2. research question: top-N papers, grouped by paper, then post-filters
    if params.question and params.question.strip():
        effective_cap = min(params.cap, MAX_SEARCH_CAP)
        if params.cap > MAX_SEARCH_CAP:
            warnings.append(
                f"candidate cap {params.cap} exceeds the retrieval maximum; using {MAX_SEARCH_CAP}"
            )
        flt = {"project": params.project} if params.project else None
        env = search_local(
            lib,
            params.question,
            top_k=effective_cap,
            level="paper",
            filters=flt,
            dataset=params.dataset,
        )
        dataset_name = env["dataset"]
        fingerprint_id = env["fingerprint_id"]
        model = env.get("model")
        retrieval = {
            "level": env["level"],
            "method": env["method"],
            "legs": env["legs"],
            "note": env.get("note"),
            "result_count": len(env["results"]),
        }
        down = sorted(k for k, v in env["legs"].items() if v.get("status") != "ok")
        if down:
            left = sorted(k for k, v in env["legs"].items() if v.get("status") == "ok")
            warnings.append(
                "retrieval legs not answering: "
                + ", ".join(f"{k} ({env['legs'][k].get('status')})" for k in down)
                + "; results come from "
                + (", ".join(left) if left else "no leg")
            )
        for rank, res in enumerate(env["results"], start=1):
            cand = cands.get(res["paper_id"]) or _load(lib, res["paper_id"], "search")
            if cand is not None:
                cand.rank, cand.score = rank, res["score"]
                cands[cand.paper_id] = cand
        if not env["results"]:
            warnings.append("retrieval returned no papers for the question")

    # 3. project-only enumeration: every paper observed in the project (complete)
    if params.project and not (params.question and params.question.strip()):
        if params.paper_ids:
            warnings.append(
                "project is not applied to an explicit paper list (the list is taken as given)"
            )
        else:
            with lib.registry.read() as c:
                rows = c.execute(
                    "SELECT DISTINCT paper_id FROM observations WHERE project=? AND "
                    "paper_id IS NOT NULL ORDER BY paper_id",
                    (params.project,),
                ).fetchall()
            for r in rows:
                cand = _load(lib, r["paper_id"], "project")
                if cand is not None:
                    cands[cand.paper_id] = cand
            if not rows:
                warnings.append(f"no papers are observed in project {params.project!r}")

    # 4. year/date filters apply to retrieved/enumerated candidates, never to explicit ids
    kept: list[Candidate] = []
    for cand in cands.values():
        if cand.source != "explicit":
            y = cand.paper.get("year")
            reason = None
            if params.year_from is not None or params.year_to is not None:
                if not isinstance(y, int):
                    reason = "year unknown; cannot apply the year filter"
                elif params.year_from is not None and y < params.year_from:
                    reason = f"year {y} < year_from {params.year_from}"
                elif params.year_to is not None and y > params.year_to:
                    reason = f"year {y} > year_to {params.year_to}"
            if reason is None and not _observed_in_range(
                cand.observations, params.observed_since, params.observed_until
            ):
                reason = "no observation inside the observed_since/observed_until window"
            if reason is not None:
                omissions.append(
                    Omission(
                        stage="filter", reason="filtered", paper_id=cand.paper_id, detail=reason
                    )
                )
                continue
        kept.append(cand)
        if cand.paper.get("withdrawn"):  # exported all the same: say so
            warnings.append(f"{cand.paper_id}: {cand.paper['withdrawn']}")

    explicit_only = params.mode == "explicit_list"
    complete = explicit_only or params.mode == "project"
    return Selection(
        params=params,
        candidates=kept,
        omissions=omissions,
        dataset={"name": dataset_name, "fingerprint_id": fingerprint_id, "model": model},
        retrieval=retrieval,
        effective_cap=effective_cap,
        complete_enumeration=complete,
        warnings=warnings,
    )


# ----------------------------------------------------------------------------- provenance
def observation_summary(obs: list[dict[str, Any]]) -> dict[str, Any]:
    """Compact, honest account of what agents did with the paper (never upgraded)."""
    actions = Counter(o["action"] for o in obs)
    scopes = sorted({o["read_scope"] for o in obs if o["action"] == "read"})
    projects = sorted({o["project"] for o in obs if o.get("project")})
    return {
        "actions": dict(sorted(actions.items())),
        "read_scopes": scopes,
        "projects": projects,
    }


# ----------------------------------------------------------------------------- source pointer
def archived_pdf(lib: Library, paper: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
    """The archived version to point at, if its file really exists inside the archive."""
    warnings: list[str] = []
    root = lib.cfg.archive_dir.expanduser().resolve()
    best: dict[str, Any] | None = None
    best_key: tuple[int, str, str] = (-1, "", "")
    for v in paper.get("versions", []):
        if not v.get("digest") or not v.get("path"):
            continue
        p = Path(v["path"])
        try:
            rp = p.resolve()
        except OSError:
            continue
        if not rp.is_relative_to(root):
            warnings.append(f"version {v['version_id']}: archive path is outside the archive dir")
            continue
        if not rp.is_file():
            warnings.append(f"version {v['version_id']}: archived file is missing on disk")
            continue
        key = (1 if v.get("integrity") == "ok" else 0, v.get("retrieved_at") or "", v["version_id"])
        if key > best_key:
            best, best_key = {**v, "_resolved": rp}, key
    return best, warnings


def public_pointer(paper: dict[str, Any]) -> str:
    """Stable public URI for a metadata-only paper, falling back to a library URI."""
    ids: dict[str, list[str]] = paper.get("identifiers") or {}
    if ids.get("doi"):
        doi = normalize_doi(ids["doi"][0])
        if doi:
            return "https://doi.org/" + quote(doi, safe="/:;()<>@,._-~%")
    if ids.get("arxiv"):
        a = valid_arxiv(ids["arxiv"][0])
        if a:
            return f"https://arxiv.org/abs/{a}"
    if ids.get("openreview"):
        return "https://openreview.net/forum?id=" + quote(ids["openreview"][0], safe="")
    if ids.get("s2"):
        return "https://www.semanticscholar.org/paper/" + quote(ids["s2"][0], safe="")
    if ids.get("openalex"):
        return "https://openalex.org/" + quote(ids["openalex"][0], safe="")
    for u in ids.get("url", []):
        parts = urlsplit(u)
        if parts.scheme in ("http", "https") and parts.hostname and not parts.username:
            return u
    return f"research-library://paper/{paper['paper_id']}"
