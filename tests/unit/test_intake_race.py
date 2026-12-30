"""Racing duplicate downloads and conflicting bytes.

Three Scouts download the same arXiv version at once into their own staging paths and a fourth
one gets different bytes for the same label. The library must keep one archived version per
source version and digest, keep each Scout's attribution, and surface the byte conflict through
both status reads.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from agent_native_research_library import progress, service, survey_intake
from agent_native_research_library.library import Library
from agent_native_research_library.worker import Worker
from tests.conftest import make_pdf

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

    with lib.registry.read() as c:
        fetched = c.execute(
            "SELECT o.project, o.task_id, v.version_id FROM observations o JOIN versions v "
            "USING(version_id) WHERE o.action='fetched' AND v.digest IS NOT NULL"
        ).fetchall()
    assert sorted(map(tuple, fetched)) == [
        ("domain-b.gate-c", f"R1/RQ1/{s}", status[s]["version_id"]) for s in sorted(items)
    ]
