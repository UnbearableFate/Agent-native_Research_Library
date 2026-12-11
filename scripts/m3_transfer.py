#!/usr/bin/env python3
"""Move what the M3 pilot collected in its test library into another library (production).

    .venv/bin/python scripts/m3_transfer.py plan --tag 261210
    bash -ic '.venv/bin/python scripts/m3_transfer.py papers --tag 261210'
    bash -ic '.venv/bin/python scripts/m3_transfer.py fetch --tag 261210 --wait 7200'
    bash -ic '.venv/bin/python scripts/m3_transfer.py copy --tag 261210 --out reports/m3_transfer.json'

The destination is the library the default config names (production), or ``--dest-config``. The
test registry is only read. What moves:

- every paper's metadata (identifiers, title, authors, abstract, year, venue, dates), through the
  registry's identity rules: a paper the destination already knows by a strong identifier stays
  that paper (unknown fields are filled, nothing is overwritten);
- every archived version, fetched again by its arXiv id and version label through the
  destination's own worker: the archive and the index are the destination's, not copies;
- the records that refer to them, with paper and version ids mapped: observations, notes, the
  search ledger (runs and their result lists), novelty records, dossiers and their citations.
  Row ids stay the same, so a second ``copy`` inserts nothing; a row that exists with other
  content stops the copy, which is one transaction. Copied quotes are checked again against the
  destination's own text.

Not moved: jobs, index documents, datasets, the library id, schema bookkeeping.

``papers``, ``fetch`` and ``copy`` refuse a destination registry that the installed code has not
migrated yet: this script never migrates a registry. ``plan`` only reads.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable
from importlib import resources
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agent_native_research_library import dossiers, novelty, service  # noqa: E402
from agent_native_research_library.config import Config, load_config  # noqa: E402
from agent_native_research_library.library import Library  # noqa: E402
from agent_native_research_library.schemas import (  # noqa: E402
    Namespace,
    PaperDate,
    PaperIdentifier,
    PaperRecord,
)

TESTS = Path("~/.local/share/rl-m3-tests").expanduser()
AGENT = "m3-transfer"  # the agent label of the fetches this script asks for

# (table, primary key, columns not compared when the row already exists). Order matters: a row
# is inserted after the rows it refers to.
TABLES: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("observations", ("event_id",), ()),
    ("annotations", ("annotation_id",), ()),
    ("search_runs", ("run_id",), ()),
    ("search_run_papers", ("run_id", "paper_id"), ()),
    ("novelty_proposals", ("project", "proposal_id", "revision"), ()),
    ("novelty_claims", ("project", "claim_id", "revision"), ()),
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
)
PAPER_COLS = {"paper_id", "closest_paper_id"}


class TransferError(RuntimeError):
    pass


# -- opening ------------------------------------------------------------------------------------
def read_only(path: Path) -> sqlite3.Connection:
    if not path.is_file():
        raise TransferError(f"no registry at {path}")
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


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


def paper_map(src: sqlite3.Connection, dest: Library) -> dict[str, str]:
    """Source paper id -> destination paper id, by the first of its identifiers the destination
    knows (the order the source stored them in, as ``upsert_paper`` resolves a record)."""
    out: dict[str, str] = {}
    with dest.registry.read() as c:
        for pid, idents in source_identifiers(src).items():
            for ns, value in idents:
                r = c.execute(
                    "SELECT paper_id FROM identifiers WHERE namespace=? AND value=?", (ns, value)
                ).fetchone()
                if r:
                    out[pid] = r[0]
                    break
    return out


def transfer_papers(src: sqlite3.Connection, dest: Library, provenance: str) -> dict[str, Any]:
    reg = dest.registry
    idents = source_identifiers(src)
    dates: dict[str, dict[str, list[PaperDate]]] = defaultdict(lambda: defaultdict(list))
    for r in src.execute("SELECT * FROM paper_dates ORDER BY paper_id, source, kind, detail"):
        dates[r["paper_id"]][r["source"]].append(
            PaperDate(kind=r["kind"], value=r["date"], detail=r["detail"] or None)
        )
    known = paper_map(src, dest)
    counts: Counter[str] = Counter()
    complete = set()  # every identifier already names the mapped paper: nothing to write
    with dest.registry.read() as c:
        for pid, dpid in known.items():
            owners = [
                c.execute(
                    "SELECT paper_id FROM identifiers WHERE namespace=? AND value=?", (ns, v)
                ).fetchone()
                for ns, v in idents[pid]
            ]
            if all(o is not None and o[0] == dpid for o in owners):
                complete.add(pid)
    for p in src.execute("SELECT * FROM papers ORDER BY created_at, paper_id"):
        pid = p["paper_id"]
        if pid in complete:
            dpid = known[pid]
            counts["already_there"] += 1
        else:
            record = PaperRecord(
                identifiers=[
                    PaperIdentifier(namespace=Namespace(ns), value=v) for ns, v in idents[pid]
                ],
                title=p["title"],
                authors=json.loads(p["authors_json"] or "[]"),
                abstract=p["abstract"],
                year=p["year"],
                venue=p["venue"],
                source="transfer",
            )
            outcome = reg.upsert_paper(record, provenance)
            dpid = outcome.paper_id
            counts["created" if outcome.created else "merged_into_existing"] += 1
            counts["identity_conflicts"] += len(outcome.conflicts)
        for source, ds in dates[pid].items():
            reg.record_dates(dpid, source, ds)
    return {
        "source_papers": sum(
            counts[k] for k in ("already_there", "created", "merged_into_existing")
        ),
        **counts,
    }


# -- versions -----------------------------------------------------------------------------------
def source_versions(src: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = []
    for v in src.execute("SELECT * FROM versions ORDER BY created_at, version_id"):
        arxiv = src.execute(
            "SELECT value FROM identifiers WHERE paper_id=? AND namespace='arxiv' ORDER BY id",
            (v["paper_id"],),
        ).fetchone()
        if v["source"] != "arxiv" or arxiv is None or v["version_label"] == "unversioned":
            raise TransferError(
                f"version {v['version_id']} is not a versioned arXiv PDF ({v['source']}, "
                f"{v['version_label']}): this script fetches only those again"
            )
        rows.append({**dict(v), "fetch_id": f"arxiv:{arxiv[0]}{v['version_label']}"})
    return rows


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
        dv = dest_version(dest, dpid, v["version_label"]) if dpid else None
        if dv is None or dv["state"] != "indexed":
            missing.append({"fetch_id": v["fetch_id"], "state": dv["state"] if dv else None})
            continue
        vmap[v["version_id"]] = dv["version_id"]
        if dv["digest"] != v["digest"]:
            other_bytes.append({"fetch_id": v["fetch_id"], "version_id": dv["version_id"]})
    return vmap, missing, other_bytes


def transfer_fetch(src: sqlite3.Connection, dest: Library, wait_s: float) -> dict[str, Any]:
    pmap = paper_map(src, dest)
    versions = source_versions(src)
    unmapped = [v["fetch_id"] for v in versions if v["paper_id"] not in pmap]
    if unmapped:
        raise TransferError(
            f"run `papers` first: {len(unmapped)} papers are not in the destination"
        )
    _, missing, _ = version_map(src, dest, pmap)
    asked = []
    for m in missing:
        r = service.fetch_paper(dest, m["fetch_id"], agent=AGENT)
        asked.append(
            {"fetch_id": m["fetch_id"], "job_id": r.get("job_id"), "state": r.get("state")}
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
        failed_ids = {f["fetch_id"] for f in failed}
        if (
            not [m for m in missing if m["fetch_id"] not in failed_ids]
            or time.monotonic() >= deadline
        ):
            break
        time.sleep(30)
    return {
        "source_versions": len(versions),
        "asked": len(asked),
        "indexed": len(versions) - len(missing),
        "not_indexed": missing,
        "failed": failed,
        "other_bytes": other_bytes,
    }


# -- rows ---------------------------------------------------------------------------------------
def _columns(c: sqlite3.Connection, table: str) -> list[str]:
    return [r[1] for r in c.execute(f"PRAGMA table_info({table})")]


def mapped_rows(
    src: sqlite3.Connection,
    table: str,
    pmap: dict[str, str],
    vmap: dict[str, str],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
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


def copy_rows(src: sqlite3.Connection, dest: Library) -> dict[str, Any]:
    pmap = paper_map(src, dest)
    missing_papers = [r[0] for r in src.execute("SELECT paper_id FROM papers") if r[0] not in pmap]
    if missing_papers:
        raise TransferError(f"run `papers` first: {len(missing_papers)} papers are not there")
    vmap, missing, other_bytes = version_map(src, dest, pmap)
    if missing:
        raise TransferError(
            f"{len(missing)} versions are not indexed in the destination yet (run `fetch`): "
            + ", ".join(m["fetch_id"] for m in missing[:10])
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
    counts: dict[str, dict[str, int]] = {}
    with dest.registry.write() as c:
        has_fts = (
            c.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='annotations_fts'"
            ).fetchone()
            is not None
        )
        for table, pk, ignore in TABLES:
            rows = mapped_rows(src, table, pmap, vmap)
            if table == "annotations":
                for row in rows:
                    other = c.execute(
                        "SELECT annotation_id FROM annotations WHERE idempotency_key=?",
                        (row["idempotency_key"],),
                    ).fetchone()
                    if other is not None and other[0] != row["annotation_id"]:
                        raise TransferError(
                            f"note key {row['idempotency_key']} is another note in the destination"
                        )
            inserted, present, new = _insert(c, table, pk, ignore, rows)
            if table == "annotations" and has_fts:
                for row in new:
                    text, kind = fts.get(row["annotation_id"], ("", row["kind"]))
                    c.execute(
                        "INSERT INTO annotations_fts (text, annotation_id, kind) VALUES (?,?,?)",
                        (text, row["annotation_id"], kind),
                    )
            counts[table] = {"source": len(rows), "inserted": inserted, "present": present}
    projects = sorted({r[0] for r in src.execute("SELECT DISTINCT project FROM novelty_evidence")})
    for p in projects:
        for _ in range(5):  # a pass leaves a row pending only for a cause that can pass
            if not novelty.verify_pending(dest, project=p, limit=1000)["states"].get("pending"):
                break
    return {
        "papers_mapped": len(pmap),
        "versions_mapped": len(vmap),
        "versions_with_other_bytes": other_bytes,
        "rows": counts,
        "evidence": evidence_states(src, dest),
        "dossiers": dossier_audits(src, dest),
    }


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
        out.append(
            {
                "label": r["label"],
                "kind": r["kind"],
                "revision": r["revision"],
                "confirmed": bool(r["confirmed"]),
                "at_save_in_source": json.loads(r["audit_json"])["summary"],
                "now_in_destination": d["audit_now"],
            }
        )
    return out


def plan(src: sqlite3.Connection, dest_path: Path) -> dict[str, Any]:
    """What would move, read-only on both sides (the destination may still be on an old schema)."""
    out: dict[str, Any] = {
        "destination": str(dest_path),
        "destination_schema": schema_of(dest_path),
        "installed_schema": latest_migration(),
    }
    out["source_rows"] = {
        t: src.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608 - fixed names
        for t in ("papers", "paper_dates", "versions", *(t for t, _, _ in TABLES))
    }
    with read_only(dest_path) as d:
        tables = {r[0] for r in d.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        known = 0
        for idents in source_identifiers(src).values():
            if any(
                d.execute(
                    "SELECT 1 FROM identifiers WHERE namespace=? AND value=?", (ns, v)
                ).fetchone()
                for ns, v in idents
            ):
                known += 1
        out["papers_the_destination_knows"] = known
        present: dict[str, int | str] = {}
        for table, pk, _ in TABLES:
            if table not in tables:
                present[table] = "no such table yet"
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
    out["versions_to_fetch"] = [v["fetch_id"] for v in source_versions(src)]
    return out


# -- command line -------------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("command", choices=("plan", "papers", "fetch", "copy"))
    ap.add_argument("--tag", required=True, help="the pilot's tag: pilot-<tag> under rl-m3-tests")
    ap.add_argument("--dest-config", type=Path, help="default: the config the library would use")
    ap.add_argument("--wait", type=float, default=0.0, help="fetch: seconds to wait for indexing")
    ap.add_argument("--out", type=Path, help="copy: also write the report here")
    a = ap.parse_args()
    src_path = source_path(a.tag)
    cfg = load_config(a.dest_config)
    if cfg.registry_file.resolve() == src_path.resolve():
        raise TransferError("the destination is the source")
    src = read_only(src_path)
    if a.command == "plan":
        result: dict[str, Any] = plan(src, cfg.registry_file)
    else:
        dest = open_destination(cfg)
        if a.command == "papers":
            result = transfer_papers(src, dest, f"transfer:pilot-{a.tag}")
        elif a.command == "fetch":
            result = transfer_fetch(src, dest, a.wait)
        else:
            result = {
                "source": str(src_path),
                "destination": str(cfg.registry_file),
                **copy_rows(src, dest),
            }
            if a.out:
                a.out.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except TransferError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(1)
