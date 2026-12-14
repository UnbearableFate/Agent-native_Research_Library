"""Gate C download measurement, read-only on a library registry.

A receipt-based proxy: it counts accepted survey intake items that delivered bytes (their
``fetched`` observations bound to an archived version; local file imports through
``import_pdf`` are left out, they are not downloads) per canonical source version (paper and
version label), separately from deduplicated storage:
``redundant`` is the number of downloads of bytes that an earlier download of the same source
version already delivered; ``byte_conflicts`` lists versions whose bytes differ from another
archived copy of the same source version. The design admits acquisition leases only when
redundant downloads exceed 10% of successful downloads over at least 30 attempts in
representative runs (injected races and recovery retries excluded by the caller: pass their
task prefixes with ``--exclude-task``).

    uv run python scripts/gate_c_downloads.py --registry HOME/registry.sqlite3 [--project P]
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

LEASE_RATIO = 0.10
LEASE_MIN_ATTEMPTS = 30


def measure(
    registry: Path, project: str | None = None, exclude_tasks: tuple[str, ...] = ()
) -> dict[str, Any]:
    c = sqlite3.connect(f"file:{registry}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    try:
        c.execute("BEGIN")
        rows = c.execute(
            "SELECT o.event_id, o.project, o.task_id, o.agent, v.paper_id, v.version_id, "
            "v.version_label, v.source, v.digest, v.integrity FROM observations o "
            "JOIN versions v ON v.version_id=o.version_id "
            "WHERE o.action='fetched' AND v.digest IS NOT NULL AND (? IS NULL OR o.project=?) "
            "AND substr(o.event_id,1,15) != 'fetched:import:'",
            (project, project),
        ).fetchall()
        all_conflicts = [
            dict(r)
            for r in c.execute(
                "SELECT paper_id, version_id, version_label, source, digest FROM versions "
                "WHERE integrity='byte_conflict'"
            )
        ]
        c.execute("ROLLBACK")
    finally:
        c.close()
    rows = [r for r in rows if not any((r["task_id"] or "").startswith(t) for t in exclude_tasks)]
    measured = {r["paper_id"] for r in rows}
    conflicts = [x for x in all_conflicts if x["paper_id"] in measured]
    groups: dict[tuple[str, str], list[sqlite3.Row]] = defaultdict(list)
    for r in rows:
        groups[(r["paper_id"], r["version_label"] or r["version_id"])].append(r)
    per_source = []
    redundant = 0
    for (paper, label), rs in sorted(groups.items()):
        by_digest = Counter(r["digest"] for r in rs)
        extra = sum(n - 1 for n in by_digest.values())
        redundant += extra
        per_source.append(
            {
                "paper_id": paper,
                "version_label": label,
                "downloads": len(rs),
                "distinct_digests": len(by_digest),
                "redundant": extra,
                "attributed_to": sorted({f"{r['project']}/{r['task_id'] or '-'}" for r in rs}),
            }
        )
    total = len(rows)
    ratio = redundant / total if total else None
    return {
        "measure": "receipt-based proxy: accepted intake items that delivered bytes",
        "successful_downloads": total,
        "distinct_source_versions": len(groups),
        "stored_versions": len({r["version_id"] for r in rows}),
        "redundant_downloads": redundant,
        "redundant_ratio": round(ratio, 4) if ratio is not None else None,
        "byte_conflicts": conflicts,  # among the measured papers
        "byte_conflicts_in_registry": len(all_conflicts),
        "lease_threshold_met": bool(
            total >= LEASE_MIN_ATTEMPTS and ratio is not None and ratio > LEASE_RATIO
        ),
        "enough_attempts": total >= LEASE_MIN_ATTEMPTS,
        "per_source_version": [g for g in per_source if g["downloads"] > 1],
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--registry", type=Path, required=True)
    ap.add_argument("--project")
    ap.add_argument("--exclude-task", action="append", default=[])
    args = ap.parse_args(argv)
    print(json.dumps(measure(args.registry, args.project, tuple(args.exclude_task)), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
