#!/usr/bin/env python3
"""Move what the M3 pilot collected in its test library into another library (production).

    .venv/bin/python scripts/m3_transfer.py plan --tag 261210
    bash -ic '.venv/bin/python scripts/m3_transfer.py papers --tag 261210 --out reports/m3_transfer.json'
    bash -ic '.venv/bin/python scripts/m3_transfer.py versions --tag 261210 --wait 7200 --out reports/m3_transfer.json'
    bash -ic '.venv/bin/python scripts/m3_transfer.py copy --tag 261210 --out reports/m3_transfer.json'

The destination is the library the default config names (production), or ``--dest-config``. The
test registry is only read. What moves:

- every paper's metadata (identifiers, title, authors, abstract, year, venue, dates), through the
  registry's identity rules: a paper the destination already knows by a strong identifier stays
  that paper. Unknown fields and dates are filled; a field or a (source, kind, detail) date the
  destination has is kept. An identity conflict is recorded once, not on every run;
- every archived versioned arXiv PDF in the pilot. The script verifies the archived bytes
  against their source digest, stages them under the destination's first configured import
  directory and submits a file-backed survey item. The destination indexes the PDF and keeps
  its own archive. ``versions`` refuses to introduce a version older than the destination's
  independently archived version. ``versions`` and ``copy`` report unexpected default versions;
- the records that refer to them, with paper and version ids mapped: observations, notes, the
  search ledger (runs and their result lists), novelty records, dossiers and their citations.
  Row ids stay the same, so a second ``copy`` inserts nothing; a row that exists with other
  content stops the copy, which is one transaction. Copied quotes are checked again against the
  destination's own text.

Not moved: jobs, index documents, datasets, the library id, schema bookkeeping, identity
conflicts and citation keys of the source.

Every command reads one consistent snapshot of the source (SQLite's backup API, in memory).
``papers``, ``versions`` and ``copy`` refuse while one of the pilot's runs has not finished, and a
destination registry that the installed code has not migrated yet: this script never migrates a
registry. ``plan`` only reads. ``--out FILE`` keeps each command's result under its name in FILE.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from importlib import resources
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_native_research_library import audit, dossiers, novelty, survey_intake  # noqa: E402
from agent_native_research_library.config import Config, load_config  # noqa: E402
from agent_native_research_library.library import Library  # noqa: E402
from agent_native_research_library.schemas import (  # noqa: E402
    Namespace,
    PaperDate,
    PaperIdentifier,
    PaperRecord,
)
from agent_native_research_library.storage import Archive, hash_file  # noqa: E402

TESTS = Path("~/.local/share/rl-m3-tests").expanduser()
AGENT = "m3-transfer"

# (table, primary key, columns not compared when the row already exists). Order matters: a row
# is inserted after the rows it refers to.
TABLES: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("observations", ("owner_uid", "event_id"), ()),
    ("annotations", ("annotation_id",), ()),
    ("search_runs", ("run_id",), ()),
    ("search_run_papers", ("run_id", "paper_id"), ()),
    ("novelty_proposals", ("owner_uid", "project", "proposal_id", "revision"), ()),
    ("novelty_claims", ("owner_uid", "project", "claim_id", "revision"), ()),
    # the quote state is the destination's own (checked again after the copy)
    (
        "novelty_evidence",
        ("evidence_id",),
        ("quote_state", "quote_checked_at", "quote_detail_json"),
    ),
    ("novelty_assessments", ("assessment_id",), ()),
    ("novelty_reviews", ("review_id",), ()),
    ("dossiers", ("dossier_id",), ()),
    ("dossier_citations", ("dossier_id", "ref"), ()),
    ("dossier_pins", ("dossier_id",), ()),
    ("research_reviews", ("review_id",), ()),
    ("research_review_links", ("review_id", "dossier_id"), ()),
)
PAPER_COLS = {"paper_id", "closest_paper_id"}
# Tables that refer to papers or versions and are not copied row by row, and why. A table added by
# a later migration that is in neither list stops the copy instead of being left behind silently.
NOT_COPIED = {
    "autonomy_v1": "source-local receipts and eligibility stay in the source backup",
    "identifiers": "written by `papers` through upsert_paper",
    "paper_dates": "written by `papers` through record_dates",
    "versions": "made by the destination survey import",
    "text_passages": "made by the destination text index",
    "index_documents": "made by the destination's own index job",
    "identity_conflicts": "the destination records its own",
    "citation_keys": "made by the destination's exports",
}


_ID = re.compile(r"\b[0-9a-f]{32}\b")  # paper and version ids


class TransferError(RuntimeError):
    pass


# -- opening ------------------------------------------------------------------------------------
def read_only(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise TransferError(f"no registry at {path}")
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def snapshot(path: Path) -> sqlite3.Connection:
    """The source at one point in time, in memory, so that every read of a command agrees even
    while the source is being written."""
    live = read_only(path)
    try:
        mem = sqlite3.connect(":memory:")
        live.backup(mem)
    finally:
        live.close()
    mem.row_factory = sqlite3.Row
    return mem


def unfinished_runs(tag: str) -> list[str]:
    state = TESTS / f"pilot-{tag}" / "state.json"
    if not state.is_file():
        return []
    runs = json.loads(state.read_text()).get("runs") or {}
    return sorted(name for name, r in runs.items() if not r.get("finished"))


def latest_migration() -> int:
    pkg = resources.files("agent_native_research_library").joinpath("migrations")
    return max(int(e.name.split("_", 1)[0]) for e in pkg.iterdir() if e.name.endswith(".sql"))


def schema_of(path: Path) -> int:
    with read_only(path) as c:
        try:
            return int(c.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] or 0)
        except sqlite3.OperationalError:
            return 0


def open_destination(cfg: Config) -> Library:
    """The destination library, only if its registry already has the installed schema."""
    path = cfg.registry_file
    have, want = schema_of(path), latest_migration()
    if have != want:
        raise TransferError(
            f"{path} has schema {have}, the installed code {want}: start the destination's own "
            "worker or doctor on this code first (this script does not migrate a registry)"
        )
    return Library(cfg)


def source_path(tag: str) -> Path:
    return TESTS / f"pilot-{tag}" / "home" / "registry.sqlite3"


# -- papers -------------------------------------------------------------------------------------
def source_identifiers(src: sqlite3.Connection) -> dict[str, list[tuple[str, str]]]:
    out: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for r in src.execute("SELECT paper_id, namespace, value FROM identifiers ORDER BY id"):
        out[r["paper_id"]].append((r["namespace"], r["value"]))
    return out


def owner(c: sqlite3.Connection, ns: str, value: str) -> str | None:
    r = c.execute(
        "SELECT paper_id FROM identifiers WHERE namespace=? AND value=?", (ns, value)
    ).fetchone()
    return str(r[0]) if r else None


def paper_map(src: sqlite3.Connection, c: sqlite3.Connection) -> dict[str, str]:
    """Source paper id -> destination paper id, by the first of its identifiers the destination
    knows, in the order the source stored them. ``Registry.upsert_paper`` is the authority for
    this rule; this restates it to read the mapping without writing."""
    out: dict[str, str] = {}
    for pid, idents in source_identifiers(src).items():
        if (o := paper_map_one(c, idents)) is not None:
            out[pid] = o
    return out


def dest_paper_map(src: sqlite3.Connection, dest: Library) -> dict[str, str]:
    with dest.registry.read() as c:
        return paper_map(src, c)


def transfer_papers(src: sqlite3.Connection, dest: Library, provenance: str) -> dict[str, Any]:
    reg = dest.registry
    idents = source_identifiers(src)
    dates: dict[str, dict[str, list[PaperDate]]] = defaultdict(lambda: defaultdict(list))
    for r in src.execute("SELECT * FROM paper_dates ORDER BY paper_id, source, kind, detail"):
        dates[r["paper_id"]][r["source"]].append(
            PaperDate(kind=r["kind"], value=r["date"], detail=r["detail"] or None)
        )
    counts: Counter[str] = Counter()
    for p in src.execute("SELECT * FROM papers ORDER BY created_at, paper_id"):
        pid = p["paper_id"]
        with reg.read() as c:
            mapped = paper_map_one(c, idents[pid])
            # an identifier of another paper is a conflict upsert_paper quarantines: once
            send = [
                (ns, v)
                for ns, v in idents[pid]
                if (o := owner(c, ns, v)) is None
                or o == mapped
                or c.execute(
                    "SELECT 1 FROM identity_conflicts WHERE namespace=? AND value=?"
                    " AND claimed_paper_id=?",
                    (ns, v, mapped),
                ).fetchone()
                is None
            ]
        record = PaperRecord(
            identifiers=[PaperIdentifier(namespace=Namespace(ns), value=v) for ns, v in send],
            title=p["title"],
            authors=json.loads(p["authors_json"] or "[]"),
            abstract=p["abstract"],
            year=p["year"],
            venue=p["venue"],
            source="transfer",
        )
        outcome = reg.upsert_paper(record, provenance)
        dpid = outcome.paper_id
        counts["created" if outcome.created else "existing"] += 1
        counts["identity_conflicts"] += len(outcome.conflicts)
        for source, ds in dates[pid].items():
            with reg.read() as c:
                have = {
                    (r[0], r[1])
                    for r in c.execute(
                        "SELECT kind, detail FROM paper_dates WHERE paper_id=? AND source=?",
                        (dpid, source),
                    )
                }
            new = [d for d in ds if (d.kind, d.detail or "") not in have]
            if new:
                counts["dates_added"] += reg.record_dates(dpid, source, new)
    keys = ("created", "existing", "identity_conflicts", "dates_added")
    return {"source_papers": counts["created"] + counts["existing"], **{k: counts[k] for k in keys}}


def paper_map_one(c: sqlite3.Connection, idents: list[tuple[str, str]]) -> str | None:
    for ns, v in idents:
        if (o := owner(c, ns, v)) is not None:
            return o
    return None


# -- versions -----------------------------------------------------------------------------------
def source_versions(src: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = []
    for v in src.execute("SELECT * FROM versions ORDER BY created_at, version_id"):
        arxiv = src.execute(
            "SELECT value FROM identifiers WHERE paper_id=? AND namespace='arxiv' ORDER BY id",
            (v["paper_id"],),
        ).fetchone()
        if (
            v["source"] != "arxiv"
            or arxiv is None
            or label_number(v["version_label"]) is None
            or not v["digest"]
        ):
            raise TransferError(
                f"version {v['version_id']} is not a versioned arXiv PDF ({v['source']}, "
                f"{v['version_label']}): the M3 pilot transfer requires an archived versioned arXiv PDF"
            )
        rows.append({**dict(v), "identifier": f"arxiv:{arxiv[0]}{v['version_label']}"})
    return rows


def label_number(label: str) -> int | None:
    m = re.fullmatch(r"v(\d+)", label)
    return int(m.group(1)) if m else None


def behind_destination(
    src: sqlite3.Connection, c: sqlite3.Connection, pmap: dict[str, str]
) -> list[dict[str, Any]]:
    """Source versions older than an arXiv version the destination already archived for the same
    paper. Imported now, one would become the version the library reads by default (the newest
    created), and the dossier staleness fact would stop naming the newer one."""
    versions = source_versions(src)
    ours: dict[str, set[str]] = defaultdict(set)  # labels the transfer itself brings, per paper
    for v in versions:
        if v["paper_id"] in pmap:
            ours[pmap[v["paper_id"]]].add(v["version_label"])
    out = []
    for v in versions:
        dpid, n = pmap.get(v["paper_id"]), label_number(v["version_label"])
        if dpid is None or n is None:
            continue
        newer = sorted(
            r[0]
            for r in c.execute(
                "SELECT version_label FROM versions WHERE paper_id=? AND source='arxiv'"
                " AND digest IS NOT NULL",
                (dpid,),
            )
            if (label_number(r[0]) or 0) > n and r[0] not in ours[dpid]
        )
        if newer:
            out.append({"identifier": v["identifier"], "destination_has": newer})
    return out


def default_not_newest(
    src: sqlite3.Connection, c: sqlite3.Connection, pmap: dict[str, str]
) -> list[dict[str, Any]]:
    """Papers of the transfer whose default version (the newest created indexed one, as
    ``get_paper`` orders them) is not their highest arXiv label."""
    out = []
    for dpid in sorted(
        {pmap[v["paper_id"]] for v in source_versions(src) if v["paper_id"] in pmap}
    ):
        rows = c.execute(
            "SELECT version_label FROM versions WHERE paper_id=? AND source='arxiv'"
            " AND state='indexed' ORDER BY created_at, version_label",
            (dpid,),
        ).fetchall()
        labels = [r[0] for r in rows]
        if labels and label_number(labels[-1]) != max(label_number(x) or 0 for x in labels):
            out.append({"paper_id": dpid, "default": labels[-1], "indexed": labels})
    return out


def dest_version(dest: Library, dest_pid: str, label: str) -> dict[str, Any] | None:
    found = [
        v
        for v in dest.registry.versions_of(dest_pid)
        if v["source"] == "arxiv" and v["version_label"] == label
    ]
    return found[-1] if found else None


def version_map(
    src: sqlite3.Connection, dest: Library, pmap: dict[str, str]
) -> tuple[dict[str, str], list[dict[str, Any]], list[dict[str, Any]]]:
    """``(source version id -> destination version id, versions not indexed yet, versions whose
    PDF bytes differ)``. Only an indexed destination version counts."""
    vmap: dict[str, str] = {}
    missing: list[dict[str, Any]] = []
    other_bytes: list[dict[str, Any]] = []
    for v in source_versions(src):
        dpid = pmap.get(v["paper_id"])
        dv = (
            dest.registry.find_version(dpid, v["source"], v["version_label"], v["digest"])
            if dpid
            else None
        )
        entry = {"identifier": v["identifier"], "source_version_id": v["version_id"]}
        if dv is None or dv["state"] != "indexed":
            missing.append({**entry, "state": dv["state"] if dv else None})
            different = dest_version(dest, dpid, v["version_label"]) if dpid else None
            if different and different["digest"] and different["digest"] != v["digest"]:
                other_bytes.append({**entry, "version_id": different["version_id"]})
            continue
        vmap[v["version_id"]] = dv["version_id"]
    return vmap, missing, other_bytes


def transfer_versions(
    src: sqlite3.Connection, dest: Library, wait_s: float, *, source_home: Path
) -> dict[str, Any]:
    pmap = dest_paper_map(src, dest)
    versions = source_versions(src)
    unmapped = [v["identifier"] for v in versions if v["paper_id"] not in pmap]
    if unmapped:
        raise TransferError(
            f"run `papers` first: the papers of {len(unmapped)} versions are not in the destination"
        )
    with dest.registry.read() as c:
        behind = behind_destination(src, c, pmap)
    if behind:
        raise TransferError(
            "the destination already archived a newer arXiv version of these papers; importing the "
            f"older one would make it their default text: {behind}"
        )
    _, missing, _ = version_map(src, dest, pmap)
    missing_ids = {m["source_version_id"] for m in missing}
    versions.sort(key=lambda v: (v["paper_id"], label_number(v["version_label"]), v["created_at"]))
    asked = []
    refused = []
    if missing_ids and not dest.cfg.library.import_dirs:
        raise TransferError("configure a writable library.import_dirs entry for the destination")
    source_archive = Archive(source_home)
    for v in versions:
        vid = v["version_id"]
        if vid not in missing_ids:
            continue
        identifier = v["identifier"]
        expected = v["digest"]
        path = source_archive.pdf_path(expected)
        # Copy once from the immutable source; submit exactly the bytes whose digest we verified.
        try:
            import_dir = dest.cfg.library.import_dirs[0].expanduser()
            import_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix="m3-transfer-", dir=import_dir) as temp:
                staged = Path(temp) / "source.pdf"
                shutil.copyfile(path, staged)
                if hash_file(staged) != expected:
                    raise TransferError(f"archived bytes disagree with registry digest for {vid}")
                receipt = survey_intake.submit_survey(
                    dest,
                    AGENT,
                    AGENT,
                    [
                        {
                            "item_id": vid,
                            "source_kind": "paper",
                            "media_type": "application/pdf",
                            "path": str(staged.resolve()),
                            "source_url": v["source_url"]
                            or "https://arxiv.org/abs/" + identifier.removeprefix("arxiv:"),
                            "identifiers": [identifier],
                            "version_label": v["version_label"],
                            "agent": AGENT,
                        }
                    ],
                )["items"][0]
        except OSError as exc:
            refused.append({"identifier": identifier, "source_version_id": vid, "error": str(exc)})
            continue
        if receipt["status"] != "accepted":
            refused.append({"identifier": identifier, "source_version_id": vid, **receipt})
            continue
        asked.append(
            {"identifier": identifier, "source_version_id": vid, "job_id": receipt["job_id"]}
        )
    deadline = time.monotonic() + wait_s
    while True:
        _, missing, other_bytes = version_map(src, dest, pmap)
        failed = []
        for a in asked:
            job = dest.registry.get_job(a["job_id"]) if a["job_id"] else None
            idx_id = ((job or {}).get("result") or {}).get("index_job_id")
            idx = dest.registry.get_job(idx_id) if idx_id else None
            if (job and job["state"] == "permanent_failure") or (
                idx and idx["state"] == "permanent_failure"
            ):
                failed.append({**a, "error": (idx or job or {}).get("error_code")})
        failed_ids = {f["source_version_id"] for f in failed}
        refused_ids = {r["source_version_id"] for r in refused}
        if (
            not [m for m in missing if m["source_version_id"] not in failed_ids | refused_ids]
            or time.monotonic() >= deadline
        ):
            break
        time.sleep(min(30.0, max(0.0, deadline - time.monotonic())))
    return {
        "source_versions": len(versions),
        "asked": len(asked),
        "refused": refused,
        "indexed": len(versions) - len(missing),
        "not_indexed": missing,
        "failed": failed,
        "other_bytes": other_bytes,
        "default_version_not_newest": default_of(src, dest),
    }


def default_of(src: sqlite3.Connection, dest: Library) -> list[dict[str, Any]]:
    with dest.registry.read() as c:
        return default_not_newest(src, c, paper_map(src, c))


# -- rows ---------------------------------------------------------------------------------------
def _columns(c: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in c.execute(f"PRAGMA table_info({table})")]


def has_table(src: sqlite3.Connection, table: str) -> bool:
    return (
        src.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
        ).fetchone()
        is not None
    )


def count_rows(src: sqlite3.Connection, table: str) -> int:
    if not has_table(src, table):
        return 0
    return int(src.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])  # noqa: S608


def mapped_rows(
    src: sqlite3.Connection,
    table: str,
    pmap: dict[str, str],
    vmap: dict[str, str],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not has_table(src, table):
        return out
    ids = {**pmap, **vmap}
    order = "rowid" if table != "annotations" else "revision, rowid"
    for r in src.execute(f"SELECT * FROM {table} ORDER BY {order}"):  # noqa: S608 - fixed names
        row = dict(r)
        for col in PAPER_COLS & row.keys():
            if row[col] is not None:
                if row[col] not in pmap:
                    raise TransferError(f"{table}: paper {row[col]} is not in the destination")
                row[col] = pmap[row[col]]
        if row.get("version_id") is not None:
            if row["version_id"] not in vmap:
                raise TransferError(f"{table}: version {row['version_id']} has no indexed copy")
            row["version_id"] = vmap[row["version_id"]]
        if table == "annotations" and row.get("basis_detail"):
            for old, new in vmap.items():
                row["basis_detail"] = row["basis_detail"].replace(old, new)
        for col in [k for k in row if k.endswith("_json") and isinstance(row[k], str)]:
            # derived records (audit results, citation details, review inputs) name papers and
            # versions too: they must name the destination's, never the source's
            row[col] = _ID.sub(lambda m: ids.get(m.group(0), m.group(0)), row[col])
        if (
            table == "novelty_evidence"
            and row["form"] == "verbatim"
            and row["quote_state"] in ("verified", "not_found")
        ):
            row.update(quote_state="pending", quote_checked_at=None, quote_detail_json=None)
        out.append(row)
    if table == "search_run_papers":  # two source papers that are one destination paper
        best: dict[tuple[str, str], dict[str, Any]] = {}
        for row in out:
            key = (row["run_id"], row["paper_id"])
            if key not in best or row["rank"] < best[key]["rank"]:
                best[key] = row
        out = list(best.values())
    return out


def _insert(
    c: sqlite3.Connection,
    table: str,
    pk: tuple[str, ...],
    ignore: tuple[str, ...],
    rows: Iterable[dict[str, Any]],
) -> tuple[int, int, list[dict[str, Any]]]:
    cols = set(_columns(c, table))
    inserted = present = 0
    new: list[dict[str, Any]] = []
    for row in rows:
        row = {k: v for k, v in row.items() if k in cols}
        where = " AND ".join(f"{k}=?" for k in pk)
        have = c.execute(
            f"SELECT * FROM {table} WHERE {where}",  # noqa: S608 - fixed names
            [row[k] for k in pk],
        ).fetchone()
        if have is not None:
            diff = sorted(k for k in row if k not in ignore and have[k] != row[k])
            if diff:
                raise TransferError(
                    f"{table} {[row[k] for k in pk]} exists in the destination with other "
                    f"{', '.join(diff)}: nothing was copied"
                )
            present += 1
            continue
        c.execute(
            f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' * len(row))})",  # noqa: S608
            list(row.values()),
        )
        inserted += 1
        new.append(row)
    return inserted, present, new


def pinned_dossiers(src: sqlite3.Connection) -> list[dict[str, Any]]:
    """Dossier revisions whose text pins versions by version_id. Version ids differ in the
    destination, and the reviewed bytes (with their digest and confirmation) cannot be rewritten,
    so these revisions cannot be transferred: the copy is refused before anything is written."""
    if not has_table(src, "dossiers"):
        return []
    out = []
    for r in src.execute("SELECT label, kind, revision, text FROM dossiers ORDER BY label, kind"):
        # the audit's own extraction (sentence punctuation is not part of a pin)
        pins = sorted({x for x in audit._pins(r["text"]) if audit._HEX32.fullmatch(x)})
        if pins:
            out.append(
                {
                    "label": r["label"],
                    "kind": r["kind"],
                    "revision": r["revision"],
                    "pins": pins[:5],
                }
            )
    return out


def copy_rows(src: sqlite3.Connection, dest: Library) -> dict[str, Any]:
    if "owner_uid" not in _columns(src, "observations"):
        raise TransferError("Upgrade a copy of the source with explicit Unix attribution first")
    pinned = pinned_dossiers(src)
    if pinned:
        raise TransferError(
            "dossier revisions pin versions by version_id, which this transfer cannot carry "
            f"(ids change; the reviewed bytes cannot be rewritten): {pinned[:5]}"
        )
    pmap = dest_paper_map(src, dest)
    missing_papers = [r[0] for r in src.execute("SELECT paper_id FROM papers") if r[0] not in pmap]
    if missing_papers:
        raise TransferError(f"run `papers` first: {len(missing_papers)} papers are not there")
    vmap, missing, other_bytes = version_map(src, dest, pmap)
    if missing:
        raise TransferError(
            f"{len(missing)} versions are not indexed in the destination yet (run `versions`): "
            + ", ".join(m["identifier"] for m in missing[:10])
        )
    ours = {r["dossier_id"]: (r["label"], r["kind"]) for r in src.execute("SELECT * FROM dossiers")}
    with dest.registry.read() as c:
        clash = [
            dict(r)
            for r in c.execute("SELECT label, kind, revision, dossier_id FROM dossiers")
            if (r["label"], r["kind"]) in ours.values() and r["dossier_id"] not in ours
        ]
    if clash:
        raise TransferError(f"the destination already has revisions of these dossiers: {clash}")
    fts = {
        r["annotation_id"]: (r["text"], r["kind"])
        for r in src.execute("SELECT annotation_id, text, kind FROM annotations_fts")
    }
    # everything is read and mapped before the destination's write lock is taken
    rows_of = {table: mapped_rows(src, table, pmap, vmap) for table, _, _ in TABLES}
    source_count = {table: count_rows(src, table) for table, _, _ in TABLES}
    note_ids = {row["annotation_id"] for row in rows_of["annotations"]}
    counts: dict[str, dict[str, int]] = {}
    with dest.registry.write() as c:
        check_coverage(c)
        has_fts = (
            c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='annotations_fts'"
            ).fetchone()
            is not None
        )
        for table, pk, ignore in TABLES:
            rows = rows_of[table]
            if table == "annotations":
                for row in rows:
                    other = c.execute(
                        "SELECT annotation_id FROM annotations WHERE owner_uid=? AND idempotency_key=?",
                        (row["owner_uid"], row["idempotency_key"]),
                    ).fetchone()
                    if other is not None and other[0] != row["annotation_id"]:
                        raise TransferError(
                            f"note key {row['idempotency_key']} is another note in the destination"
                        )
                    if other is not None:  # copied before; later revisions there are its own
                        continue
                    # a note of the destination in the same revision chain would make two heads
                    chain = c.execute(
                        "SELECT annotation_id FROM annotations WHERE owner_uid=? AND paper_id=? AND version_id IS ?"
                        " AND kind=? AND agent IS ? AND model IS ?",
                        (
                            row["owner_uid"],
                            row["paper_id"],
                            row["version_id"],
                            row["kind"],
                            row["agent"],
                            row["model"],
                        ),
                    ).fetchall()
                    if any(a[0] not in note_ids for a in chain):
                        raise TransferError(
                            f"the destination has its own notes in the chain of {row['annotation_id']}"
                        )
            inserted, present, new = _insert(c, table, pk, ignore, rows)
            if table == "annotations" and has_fts:
                for row in new:
                    text, kind = fts.get(row["annotation_id"], ("", row["kind"]))
                    c.execute(
                        "INSERT INTO annotations_fts (text, annotation_id, kind) VALUES (?,?,?)",
                        (text, row["annotation_id"], kind),
                    )
            counts[table] = {
                "source": source_count[table],
                "inserted": inserted,
                "present": present,
            }
            if len(rows) != source_count[table]:  # search hits of papers that are one paper here
                counts[table]["merged"] = source_count[table] - len(rows)
    projects = sorted({r[0] for r in src.execute("SELECT DISTINCT project FROM novelty_evidence")})
    for p in projects:  # a row stays pending only for a cause that needs time: see the report
        novelty.verify_pending(dest, project=p, limit=1000)
    return {
        "papers_mapped": len(pmap),
        "versions_mapped": len(vmap),
        "versions_with_other_bytes": other_bytes,
        "rows": counts,
        "default_version_not_newest": default_of(src, dest),
        "evidence": evidence_states(src, dest),
        "dossiers": dossier_audits(src, dest),
    }


def check_coverage(c: sqlite3.Connection) -> None:
    copied = {t for t, _, _ in TABLES}
    for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        refs = {r[2] for r in c.execute(f"PRAGMA foreign_key_list('{t}')")}
        if refs & {"papers", "versions"} and t not in copied and t not in NOT_COPIED:
            raise TransferError(
                f"table {t} refers to papers or versions and this script ignores it"
            )


# -- checks -------------------------------------------------------------------------------------
def evidence_states(src: sqlite3.Connection, dest: Library) -> dict[str, Any]:
    before = {
        r[0]: r[1] for r in src.execute("SELECT evidence_id, quote_state FROM novelty_evidence")
    }
    with dest.registry.read() as c:
        after = (
            {
                r[0]: r[1]
                for r in c.execute(
                    f"SELECT evidence_id, quote_state FROM novelty_evidence WHERE evidence_id IN "  # noqa: S608
                    f"({','.join('?' * len(before))})",
                    list(before),
                )
            }
            if before
            else {}
        )
    return {
        "source": dict(Counter(before.values())),
        "destination": dict(Counter(after.values())),
        "changed": [
            {"evidence_id": k, "source": v, "destination": after.get(k)}
            for k, v in before.items()
            if after.get(k) != v
        ],
    }


def dossier_audits(src: sqlite3.Connection, dest: Library) -> list[dict[str, Any]]:
    out = []
    for r in src.execute(
        "SELECT label, kind, revision, confirmed, audit_json FROM dossiers ORDER BY label, kind, revision"
    ):
        d = dossiers.get_dossier(dest, r["label"], r["kind"], r["revision"], with_text=False)
        item = {
            "label": r["label"],
            "kind": r["kind"],
            "revision": r["revision"],
            "confirmed": bool(r["confirmed"]),
            "at_save_in_source": json.loads(r["audit_json"])["summary"],
            "now_in_destination": d["audit_now"],
        }
        if "pair_state" in d:
            item["pair_state_in_destination"] = d["pair_state"]
        out.append(item)
    return out


def plan(src: sqlite3.Connection, dest_path: Path) -> dict[str, Any]:
    """What would move, read-only on both sides (the destination may still be on an old schema)."""
    out: dict[str, Any] = {
        "destination": str(dest_path),
        "destination_schema": schema_of(dest_path),
        "installed_schema": latest_migration(),
    }
    out["source_rows"] = {
        t: count_rows(src, t)
        for t in ("papers", "paper_dates", "versions", *(t for t, _, _ in TABLES))
    }
    out["dossiers_with_version_id_pins"] = pinned_dossiers(src)  # `copy` refuses these
    with read_only(dest_path) as d:
        tables = {r[0] for r in d.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        pmap = paper_map(src, d)
        out["papers_the_destination_knows"] = len(pmap)
        out["versions_behind_the_destination"] = behind_destination(src, d, pmap)
        states: dict[str, list[str]] = defaultdict(list)
        for v in source_versions(src):
            have = (
                d.execute(
                    "SELECT state, digest FROM versions WHERE paper_id=? AND source='arxiv'"
                    " AND version_label=? ORDER BY (digest=?) DESC, created_at DESC",
                    (pmap[v["paper_id"]], v["version_label"], v["digest"]),
                ).fetchone()
                if v["paper_id"] in pmap
                else None
            )
            if have is None:
                states["to_import"].append(v["identifier"])
            elif have["state"] != "indexed":
                states[f"there_but_{have['state']}"].append(v["identifier"])
            else:
                key = "indexed" if have["digest"] == v["digest"] else "indexed_other_bytes"
                states[key].append(v["identifier"])
        out["versions"] = dict(states)
        out["identity_splits"] = [  # source papers whose identifiers are two destination papers
            {"source_paper_id": pid, "destination_papers": sorted(owners)}
            for pid, idents in source_identifiers(src).items()
            if len(owners := {o for ns, v in idents if (o := owner(d, ns, v))}) > 1
        ]
        present: dict[str, int | str] = {}
        for table, pk, _ in TABLES:
            if table not in tables:
                present[table] = "no such table yet"
                continue
            if not has_table(src, table):
                present[table] = 0
                continue
            if len(pk) == 1:
                ids = [r[0] for r in src.execute(f"SELECT {pk[0]} FROM {table}")]  # noqa: S608
                present[table] = sum(
                    1
                    for i in ids
                    if d.execute(f"SELECT 1 FROM {table} WHERE {pk[0]}=?", (i,)).fetchone()  # noqa: S608
                )
        out["rows_already_in_destination"] = present
        if "dossiers" in tables:
            out["dossier_labels_in_destination"] = [
                dict(r)
                for r in d.execute(
                    "SELECT label, kind, MAX(revision) AS revision FROM dossiers GROUP BY label, kind"
                )
            ]
        if "novelty_claims" in tables:
            projects = [r[0] for r in src.execute("SELECT DISTINCT project FROM novelty_claims")]
            out["novelty_projects_in_destination"] = {
                p: d.execute(
                    "SELECT COUNT(*) FROM novelty_claims WHERE project=?", (p,)
                ).fetchone()[0]
                for p in projects
            }
    return out


# -- command line -------------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("command", choices=("plan", "papers", "versions", "copy"))
    ap.add_argument("--tag", required=True, help="the pilot's tag: pilot-<tag> under rl-m3-tests")
    ap.add_argument("--dest-config", type=Path, help="default: the config the library would use")
    ap.add_argument(
        "--wait", type=float, default=0.0, help="versions: seconds to wait for indexing"
    )
    ap.add_argument("--out", type=Path, help="keep the result under the command's name here")
    a = ap.parse_args()
    src_path = source_path(a.tag)
    cfg = load_config(a.dest_config)
    if cfg.registry_file.resolve() == src_path.resolve():
        raise TransferError("the destination is the source")
    if a.command != "plan" and (busy := unfinished_runs(a.tag)):
        raise TransferError(
            f"the pilot's runs {busy} have not finished (state.json has no `finished` for them;"
            " a run that was killed never writes it)"
        )
    src = snapshot(src_path)
    if a.command == "plan":
        result: dict[str, Any] = plan(src, cfg.registry_file)
    else:
        dest = open_destination(cfg)
        if a.command == "papers":
            result = transfer_papers(src, dest, f"transfer:pilot-{a.tag}")
        elif a.command == "versions":
            result = transfer_versions(src, dest, a.wait, source_home=src_path.parent)
        else:
            result = copy_rows(src, dest)
    result = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "source": str(src_path),
              "destination": str(cfg.registry_file), **result}  # fmt: skip
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if a.out:
        report = json.loads(a.out.read_text()) if a.out.is_file() else {}
        report[a.command] = result
        tmp = a.out.with_name(a.out.name + ".tmp")
        tmp.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
        os.replace(tmp, a.out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except TransferError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
