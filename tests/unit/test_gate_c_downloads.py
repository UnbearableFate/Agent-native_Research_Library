"""Gate C, library side: racing duplicate downloads and conflicting bytes.

Three Scouts download the same arXiv version at once into their own staging paths and a fourth
one gets different bytes for the same label. The library must keep one archived version per
source version and digest, keep each Scout's attribution, surface the byte conflict through
both status reads, and the download measurement must count redundant downloads separately from
deduplicated storage.
"""

from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from agent_native_research_library import progress, service, survey_intake
from agent_native_research_library.library import Library
from agent_native_research_library.worker import Worker
from tests.conftest import make_pdf

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import gate_c_downloads  # noqa: E402

ARXIV = "arxiv:2509.02046v3"


def scout_item(lib: Library, scout: str, body: bytes) -> dict[str, Any]:
    stage = lib.cfg.library.import_dirs[0] / scout  # each Scout has its own staging path
    stage.mkdir(parents=True, exist_ok=True)
    path = stage / "2509.02046v3.pdf"
    path.write_bytes(body)
    return {
        "item_id": "paper",
        "source_kind": "paper",
        "identifiers": [ARXIV],
        "version_label": "v3",
        "source_url": "https://arxiv.org/abs/2509.02046v3",
        "title": "Fantastic Pretraining Optimizers",
        "path": str(path),
        "media_type": "application/pdf",
        "task_id": f"R1/RQ1/{scout}",
        "agent": scout,
    }


def test_racing_scouts_keep_one_version_per_digest_and_surface_the_conflict(
    lib: Library,
) -> None:
    same, other = make_pdf("same bytes"), make_pdf("different bytes, same label")
    bodies = {"scout-a": same, "scout-b": same, "scout-c": same, "scout-d": other}
    items = {s: scout_item(lib, s, b) for s, b in bodies.items()}
    start = threading.Barrier(len(items))

    def submit(scout: str) -> dict[str, Any]:
        start.wait()
        return survey_intake.submit_survey(lib, f"sub-{scout}", "domain-b.gate-c", [items[scout]])

    with ThreadPoolExecutor(len(items)) as pool:
        receipts = list(pool.map(submit, items))
    assert all(r["items"][0]["status"] == "accepted" for r in receipts)

    # two local workers bind concurrently
    def drain() -> None:
        w = Worker(lib, types=["survey_import", "native_extract"])
        while w.run_once():
            pass

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda _: drain(), range(2)))

    status = {s: survey_intake.get_survey_status(lib, f"sub-{s}")["items"][0] for s in items}
    paper = {st["paper_id"] for st in status.values()}
    assert len(paper) == 1
    shared = {status[s]["version_id"] for s in ("scout-a", "scout-b", "scout-c")}
    assert len(shared) == 1  # one archived version for the source version and digest
    other_vid = status["scout-d"]["version_id"]
    assert other_vid not in shared
    # whichever bytes bound first are "ok"; the other copy of the same label is the conflict
    integrity = {st["version_id"]: st["integrity"] for st in status.values()}
    assert sorted(integrity.values()) == ["byte_conflict", "ok"]
    assert len({st["integrity"] for s, st in status.items() if s != "scout-d"}) == 1
    (conflict_vid,) = [v for v, i in integrity.items() if i == "byte_conflict"]
    versions = service.get_paper(lib, paper.pop())["versions"]
    assert len([v for v in versions if v.get("digest")]) == 2  # no duplicate version rows

    snap = progress.get_progress(lib, "domain-b.gate-c", submission_ids=[f"sub-{s}" for s in items])
    by_sub = {it["submission_id"]: it for it in snap["items"]}
    assert {it["integrity"] for it in by_sub.values() if it["version_id"] == conflict_vid} == {
        "byte_conflict"
    }
    expected = 1 if conflict_vid == other_vid else 3
    assert snap["totals_in_page"]["integrity"] == {"ok": 4 - expected, "byte_conflict": expected}

    metric = gate_c_downloads.measure(lib.cfg.registry_file)
    assert metric["successful_downloads"] == 4
    assert metric["distinct_source_versions"] == 1 and metric["stored_versions"] == 2
    assert metric["redundant_downloads"] == 2  # two downloads delivered bytes already archived
    assert [c["version_id"] for c in metric["byte_conflicts"]] == [conflict_vid]
    (group,) = metric["per_source_version"]
    assert group["attributed_to"] == [f"domain-b.gate-c/R1/RQ1/{s}" for s in sorted(items)]
    assert not metric["lease_threshold_met"] and not metric["enough_attempts"]
    excluded = gate_c_downloads.measure(lib.cfg.registry_file, exclude_tasks=("R1/RQ1/scout-b",))
    assert excluded["successful_downloads"] == 3 and excluded["redundant_downloads"] == 1


def test_local_imports_are_not_downloads_and_conflicts_follow_the_measured_scope(
    lib: Library,
) -> None:
    stage = lib.cfg.library.import_dirs[0] / "local"
    stage.mkdir(parents=True, exist_ok=True)
    path = stage / "own.pdf"
    path.write_bytes(make_pdf("a file the user already had"))
    service.import_pdf(lib, str(path), project="domain-b.gate-c", task_id="R1/RQ1/local")
    item = scout_item(lib, "scout-a", make_pdf("one download"))
    survey_intake.submit_survey(lib, "sub-a", "domain-b.gate-c", [item])
    w = Worker(lib, types=["survey_import", "native_extract"])
    while w.run_once():
        pass
    metric = gate_c_downloads.measure(lib.cfg.registry_file, project="domain-b.gate-c")
    assert metric["successful_downloads"] == 1  # the local import is not a download
    assert metric["measure"].startswith("receipt-based proxy")
    with lib.registry.write() as c:  # a conflict of a paper outside the measured downloads
        c.execute(
            "UPDATE versions SET integrity='byte_conflict' WHERE version_id IN (SELECT version_id "
            "FROM observations WHERE event_id LIKE 'fetched:import:%')"
        )
    metric = gate_c_downloads.measure(lib.cfg.registry_file, project="domain-b.gate-c")
    assert metric["byte_conflicts"] == [] and metric["byte_conflicts_in_registry"] == 1
