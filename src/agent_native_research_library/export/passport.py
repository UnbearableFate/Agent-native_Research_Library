"""ARS Material Passport ``literature_corpus[]`` exporter (a snapshot of library papers).

Contract implemented (ARS ``academic-pipeline/references/adapters/overview.md``):

* ``passport.yaml``         top-level ``literature_corpus`` array, sorted by ``citation_key``
* ``rejection_log.yaml``    always emitted (empty when nothing was rejected)
* ``export_manifest.json``  ours, not part of the ARS contract: query, dataset/fingerprint,
                            candidates, omissions, upstream commit(s), validator results

The export is a *candidate selection*, not a screening result. ARS treats the passport as
read-only. Required fields are never fabricated: a paper without them goes to the rejection
log with a reason from the upstream closed enum.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from agent_native_research_library.library import Library
from agent_native_research_library.schemas import utcnow

from .bibtex import render_bibtex
from .fileio import blake2b_hex, write_text_atomic
from .model import (
    Candidate,
    ExportError,
    Omission,
    Selection,
    SelectionParams,
    archived_pdf,
    assign_citation_keys,
    clean_line,
    evaluate,
    normalize_doi,
    observation_summary,
    public_pointer,
    select_candidates,
    valid_arxiv,
)
from .validate import DEFAULT_TIMEOUT_S, run_validator

ADAPTER_NAME = "agent-native-research-library"
ADAPTER_VERSION = "0.1.0"
MANIFEST_VERSION = 1


class ExportValidationError(ExportError):
    """The upstream validator rejected the export (kept on disk under ``kept_at``)."""

    def __init__(self, message: str, kept_at: Path, validation: dict[str, Any]) -> None:
        super().__init__("validation_failed", message)
        self.kept_at = kept_at
        self.validation = validation


@dataclass
class Records:
    entries: list[dict[str, Any]]
    rejected: list[Omission]
    candidate_meta: list[dict[str, Any]]
    keys: dict[str, str]
    warnings: list[str] = field(default_factory=list)


def build_records(
    lib: Library,
    sel: Selection,
    *,
    exported_at: str,
    include_abstract: bool = True,
) -> Records:
    """Turn the selected papers into schema-shaped entries; collect rejections."""
    keys = assign_citation_keys(lib)
    entries: list[dict[str, Any]] = []
    rejected: list[Omission] = []
    meta: list[dict[str, Any]] = []
    warnings: list[str] = []

    for cand in sorted(sel.candidates, key=lambda c: c.paper_id):
        paper = cand.paper
        pid = cand.paper_id
        base: dict[str, Any] = {
            "paper_id": pid,
            "source": cand.source,
            "requested_as": cand.requested_as,
            "rank": cand.rank,
            "score": cand.score,
            "observations": observation_summary(cand.observations),
        }
        basis = evaluate(paper.get("title"), paper.get("authors") or [], paper.get("year"))
        if not basis.eligible or pid not in keys:
            raw: dict[str, Any] = {"paper_id": pid}
            for k in ("title", "year"):
                if paper.get(k) is not None:
                    raw[k] = paper[k]
            if paper.get("authors"):
                raw["authors"] = paper["authors"]
            rejected.append(
                Omission(
                    stage="rejected",
                    reason=basis.reason or "adapter_error",
                    paper_id=pid,
                    detail=basis.detail or "no citation key could be assigned",
                    missing_fields=basis.missing,
                    raw=raw,
                )
            )
            meta.append({**base, "included": False, "citation_key": None})
            continue

        entry, entry_warnings = _build_entry(
            lib, cand, basis, keys[pid], exported_at, include_abstract
        )
        entries.append(entry)
        warnings += [f"{pid}: {w}" for w in entry_warnings]
        meta.append(
            {
                **base,
                "included": True,
                "citation_key": keys[pid],
                "metadata_only": entry["source_acquired"] is False,
                "source_pointer_kind": _pointer_kind(entry["source_pointer"]),
                "metadata_updated_at": paper.get("updated_at"),
            }
        )
    entries.sort(key=lambda e: e["citation_key"])
    rejected.sort(key=lambda o: o.paper_id or o.requested_id or "")
    return Records(entries, rejected, meta, keys, warnings)


def _pointer_kind(pointer: str) -> str:
    if pointer.startswith("file://"):
        return "file"
    if pointer.startswith("research-library://"):
        return "library"
    return "public_uri"


def _build_entry(
    lib: Library,
    cand: Candidate,
    basis: Any,
    key: str,
    exported_at: str,
    include_abstract: bool,
) -> tuple[dict[str, Any], list[str]]:
    paper = cand.paper
    ids: dict[str, list[str]] = paper.get("identifiers") or {}
    warnings: list[str] = []
    if basis.et_al:
        warnings.append("author list contained 'et al.'; only named authors are exported")

    entry: dict[str, Any] = {
        "citation_key": key,
        "title": basis.title,
        "authors": basis.authors,
        "year": basis.year,
    }

    version, arch_warnings = archived_pdf(lib, paper)
    warnings += arch_warnings
    if version is not None:
        entry["source_pointer"] = version["_resolved"].as_uri()
        entry["source_acquired"] = True
        entry["source_acquisition_path"] = str(version["_resolved"])
        if version.get("retrieved_at"):
            entry["source_acquisition_date"] = version["retrieved_at"]
        if version.get("integrity") != "ok":
            warnings.append(f"archived file integrity is {version.get('integrity')!r}")
    else:
        entry["source_pointer"] = public_pointer(paper)[0]
        entry["source_acquired"] = False

    venue = clean_line(paper.get("venue"))
    if venue:
        entry["venue"] = venue
    if ids.get("doi"):
        doi = normalize_doi(ids["doi"][0])
        if doi:
            entry["doi"] = doi
        else:
            warnings.append(f"DOI {ids['doi'][0]!r} is not schema-valid; omitted")
    if ids.get("arxiv"):
        axv = valid_arxiv(ids["arxiv"][0])
        if axv:
            entry["arxiv_id"] = axv
        else:
            warnings.append(f"arXiv id {ids['arxiv'][0]!r} is not schema-valid; omitted")
    abstract = (paper.get("abstract") or "").strip()
    if include_abstract and abstract:
        entry["abstract"] = abstract
    tags = observation_summary(cand.observations)["projects"]
    if tags:
        entry["tags"] = tags

    # Provenance, using only values the schema supports. `other` + adapter_name is the
    # documented convention for user-written adapters.
    entry["obtained_via"] = "other"
    entry["obtained_at"] = exported_at
    entry["adapter_name"] = ADAPTER_NAME
    entry["adapter_version"] = ADAPTER_VERSION
    # The registry has no structured item type: say so instead of inferring one.
    entry["venue_type"] = "unknown"
    entry["venue_type_provenance"] = "unknown"
    # Trust-chain: we never verified anything against the original, and say exactly that.
    entry["source_verified_against_original"] = False
    entry["source_verification_method"] = "none"
    entry["description_last_audit"] = "none"
    return entry, warnings


# ----------------------------------------------------------------------------- documents
def render_yaml(data: Any) -> str:
    return yaml.safe_dump(
        data, sort_keys=True, allow_unicode=True, default_flow_style=False, width=1000
    )


def passport_document(entries: list[dict[str, Any]]) -> dict[str, Any]:
    return {"literature_corpus": entries}


def rejection_document(
    rejected: list[Omission], *, exported_at: str, total_input: int, accepted: int, source: str
) -> dict[str, Any]:
    log_items = [o for o in rejected if o.in_rejection_log]
    rows: list[dict[str, Any]] = []
    for o in sorted(log_items, key=lambda o: o.paper_id or o.requested_id or ""):
        row: dict[str, Any] = {"source": o.paper_id or o.requested_id, "reason": o.reason}
        if o.detail:
            row["detail"] = o.detail
        if o.missing_fields:
            row["missing_fields"] = o.missing_fields
        if o.raw is not None:
            row["raw"] = o.raw
        rows.append(row)
    return {
        "adapter_name": ADAPTER_NAME,
        "adapter_version": ADAPTER_VERSION,
        "generated_at": exported_at,
        "input_source": source,
        "rejected": rows,
        "summary": {
            "total_input": total_input,
            "total_accepted": accepted,
            "total_rejected": len(rows),
        },
    }


@dataclass
class ExportResult:
    directory: Path
    manifest: dict[str, Any]
    files: dict[str, Path]


def _reserve_dir(root: Path) -> Path:
    """A fresh private staging directory next to the final location."""
    root.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=root, prefix=".staging-"))


def _free_name(root: Path, stem: str) -> str:
    """First directory name under ``root`` that does not exist (``stem``, ``stem-2``...)."""
    n = 1
    while True:
        name = stem if n == 1 else f"{stem}-{n}"
        if not (root / name).exists() and not (root / f"{name}-INVALID").exists():
            return name
        n += 1


def _publish(staging: Path, final: Path) -> Path:
    """Move the finished staging dir into place. Never replaces anything that exists."""
    if final.exists():
        raise ExportError("export_exists", f"{final} already exists; refusing to overwrite")
    os.rename(staging, final)
    return final


def export_passport(
    lib: Library,
    params: SelectionParams,
    out_root: Path,
    *,
    ars_roots: list[Path] | None = None,
    validator_python: str | None = None,
    validate: bool = True,
    include_abstract: bool = True,
    bibtex: bool = False,
    timeout_s: float = DEFAULT_TIMEOUT_S,
) -> ExportResult:
    """Select, build, validate and atomically publish one snapshot export.

    The output is written into a new timestamped subdirectory of ``out_root``; existing
    exports are never touched. The directory only appears (via ``rename``) after the upstream
    validator passed; on failure it is kept as ``<name>-INVALID`` and an
    ``ExportValidationError`` is raised.
    """
    if validate and not ars_roots:
        raise ExportError(
            "validator_required",
            "pass --ars-root (an upstream ARS checkout) or explicitly disable validation",
        )
    sel = select_candidates(lib, params)
    exported_at = utcnow()
    rec = build_records(lib, sel, exported_at=exported_at, include_abstract=include_abstract)
    omissions = sel.omissions + rec.rejected
    # explicit ids that were not found were never candidates; they only appear as omissions
    not_found = [o for o in omissions if o.stage == "not_found"]
    total_input = len(sel.candidates) + len(not_found)
    input_source = f"agent-native-research-library registry snapshot ({params.mode})"

    root = out_root.expanduser()
    stem = re.sub(r"[^A-Za-z0-9_]+", "-", exported_at.replace(":", "").replace("-", "")) + (
        "-" + re.sub(r"[^A-Za-z0-9_]+", "-", params.mode)
    )
    staging = _reserve_dir(root)
    export_id = _free_name(root, stem)
    files = {
        "passport": staging / "passport.yaml",
        "rejection_log": staging / "rejection_log.yaml",
        "manifest": staging / "export_manifest.json",
    }
    try:
        write_text_atomic(files["passport"], render_yaml(passport_document(rec.entries)))
        write_text_atomic(
            files["rejection_log"],
            render_yaml(
                rejection_document(
                    omissions,
                    exported_at=exported_at,
                    total_input=total_input,
                    accepted=len(rec.entries),
                    source=input_source,
                )
            ),
        )
        if bibtex:
            bib_path = staging / "references.bib"
            write_text_atomic(bib_path, render_bibtex(lib, sel, rec.keys)[0])
            files["bibtex"] = bib_path

        validation: dict[str, Any]
        if validate:
            results = [
                run_validator(
                    r,
                    files["passport"],
                    files["rejection_log"],
                    python=validator_python,
                    timeout=timeout_s,
                )
                for r in (ars_roots or [])
            ]
            validation = {
                "status": "passed" if all(r["ok"] for r in results) else "failed",
                "results": results,
            }
        else:
            validation = {
                "status": "not_run",
                "reason": "validation explicitly disabled by the caller",
            }

        warnings = [*sel.warnings, *rec.warnings]
        if validation["status"] == "passed" and any(
            not r["environment"].get("date_time_format_checked") for r in validation["results"]
        ):
            warnings.append(
                "validator python lacks rfc3339-validator: date-time fields were not "
                "format-checked by the upstream validator"
            )
        if not rec.entries:
            warnings.append("the passport is empty (no eligible papers)")

        manifest = _manifest(
            lib, params, sel, rec, omissions, exported_at, include_abstract, warnings, validation
        )
        manifest["files"] = {
            name: {"name": p.name, "blake2b": blake2b_hex(p.read_bytes())}
            for name, p in files.items()
            if name != "manifest"
        }
        manifest["export_id"] = export_id
        write_text_atomic(
            files["manifest"],
            json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        )
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    if validation["status"] == "failed":
        kept = _publish(staging, root / f"{export_id}-INVALID")
        detail = "; ".join(
            (r.get("stderr") or r.get("error") or "no output").strip().splitlines()[0]
            for r in validation["results"]
            if not r["ok"]
        )
        raise ExportValidationError(
            f"upstream validator rejected the export (kept at {kept}): {detail}", kept, validation
        )
    final = _publish(staging, root / export_id)
    return ExportResult(final, manifest, {k: final / p.name for k, p in files.items()})


def _manifest(
    lib: Library,
    params: SelectionParams,
    sel: Selection,
    rec: Records,
    omissions: list[Omission],
    exported_at: str,
    include_abstract: bool,
    warnings: list[str],
    validation: dict[str, Any],
) -> dict[str, Any]:
    included = sorted(e["paper_id"] for e in rec.candidate_meta if e["included"])
    return {
        "manifest_version": MANIFEST_VERSION,
        "exported_at": exported_at,
        "adapter": {"name": ADAPTER_NAME, "version": ADAPTER_VERSION},
        "query": {
            "question": params.question,
            "explicit_ids": params.paper_ids,
            "project": params.project,
            "year_from": params.year_from,
            "year_to": params.year_to,
            "observed_since": params.observed_since,
            "observed_until": params.observed_until,
            "candidate_cap": params.cap,
            "effective_cap": sel.effective_cap,
            "include_abstract": include_abstract,
        },
        "selection": {
            "mode": params.mode,
            "complete_enumeration": sel.complete_enumeration,
            "note": (
                "complete over the given ids/project observations; not a recall claim"
                if sel.complete_enumeration
                else "top-N semantic retrieval: candidate selection only, recall unknown"
            ),
            "retrieval": sel.retrieval,
        },
        "dataset": sel.dataset,
        "registry": {"home": str(lib.cfg.home)},
        "candidates": rec.candidate_meta,
        "included_paper_ids": included,
        "omitted": [o.as_manifest() for o in omissions],
        "citation_keys": {pid: k for pid, k in sorted(rec.keys.items()) if pid in set(included)},
        "warnings": warnings,
        "validation": validation,
        "notes": [
            "Snapshot only: ARS consumers treat the passport as read-only.",
            "Metadata-only entries carry source_acquired=false; no verification is claimed.",
            "Metadata match is not claim verification.",
        ],
    }
