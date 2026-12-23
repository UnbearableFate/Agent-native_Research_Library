"""P1 gate against real RAGFlow, MinerU and SPECTER3, using caller-supplied PDFs.

P1_GATE_PDF_DIR=/absolute/corpus uv run pytest -m live tests/e2e/test_p1_live.py
Prepare <arxiv-id>.pdf for all papers and the kill-test ID in tests/fixtures/p1_corpus.json,
and 1706.03762v1.pdf for the historical version test. Use a fresh RESEARCH_LIBRARY_GATE_HOME
and P1_GATE_DATASET for each full run. Measurements go to reports/p1_live_results.json.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_native_research_library import service
from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library
from agent_native_research_library.retrieval import read_paper, search_local
from agent_native_research_library.survey_intake import get_survey_status, submit_survey
from agent_native_research_library.worker import Worker

pytestmark = pytest.mark.live
ROOT = Path(__file__).resolve().parents[2]
CORPUS = json.loads((ROOT / "tests/fixtures/p1_corpus.json").read_text())
GATE_HOME = Path(
    os.environ.get("RESEARCH_LIBRARY_GATE_HOME", "~/.local/share/research-library-gate")
).expanduser()
DATASET = os.environ.get("P1_GATE_DATASET", "papers-gate-p1")
RESULTS = ROOT / "reports" / "p1_live_results.json"
results: dict[str, Any] = {}


def _git(*args: str) -> str:
    import subprocess

    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", *args], cwd=ROOT, capture_output=True, text=True, check=False
    ).stdout.strip()


def _save() -> None:
    # evidence must say which code produced it
    results["_meta"] = {
        "commit": _git("rev-parse", "HEAD"),
        "uncommitted_changes": bool(_git("status", "--porcelain", "src", "compose", "scripts")),
        "dataset": DATASET,
        "gate_home": str(GATE_HOME),
        "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    RESULTS.write_text(json.dumps(results, indent=1, default=str))


@pytest.fixture(scope="module")
def pdf_dir() -> Path:
    location = os.environ.get("P1_GATE_PDF_DIR")
    if not location:
        pytest.skip("set P1_GATE_PDF_DIR to the prepared P1 corpus to run the live PDF gate")
    return Path(location).expanduser().resolve()


@pytest.fixture(scope="module")
def gate_config(pdf_dir: Path) -> Path:
    ids = [*CORPUS["papers"], CORPUS["kill_test_paper"], "1706.03762v1"]
    missing = [aid for aid in ids if not (pdf_dir / f"{aid}.pdf").is_file()]
    assert not missing, f"missing caller-supplied PDFs in {pdf_dir}: {missing}"

    GATE_HOME.mkdir(parents=True, exist_ok=True)
    generated = GATE_HOME / "inputs"
    generated.mkdir(exist_ok=True)
    cfg = {
        "library": {
            "home": str(GATE_HOME),
            "lease_seconds": 25,
            "max_attempts": 6,
            "import_dirs": [str(pdf_dir), str(generated)],
        },
        "ragflow": {"primary_dataset": DATASET, "poll_interval_s": 5},
    }
    p = GATE_HOME / "p1-config.yaml"
    p.write_text(yaml.safe_dump(cfg))
    return p


@pytest.fixture(scope="module")
def lib(gate_config: Path) -> Library:
    return Library(load_config(gate_config))


def _pdf_item(pdf_dir: Path, aid: str, *, version: str = "") -> dict[str, Any]:
    ref = aid + version
    return {
        "item_id": ref,
        "title": CORPUS["papers"].get(aid, aid),
        "identifiers": [f"arxiv:{ref}"],
        "source_kind": "paper",
        "source_url": f"https://arxiv.org/abs/{ref}",
        "path": str(pdf_dir / f"{ref}.pdf"),
        "media_type": "application/pdf",
    }


def _accept(lib: Library, batch: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    receipts = submit_survey(lib, batch, "gate", items)["items"]
    assert len(receipts) == len(items) and all(r["status"] == "accepted" for r in receipts), (
        receipts
    )
    return receipts


def _remote_docs(lib: Library, name_prefix: str = "v-") -> list[str]:
    ds = lib.registry.get_dataset(DATASET)
    assert ds
    rf = lib.ragflow()
    body = rf._call("GET", f"/datasets/{ds['ragflow_id']}/documents", params={"page_size": 100})
    return [d["name"] for d in body["data"]["docs"] if d["name"].startswith(name_prefix)]


def test_00_stack_is_healthy(lib: Library) -> None:
    r = service.doctor(lib)
    results["doctor"] = r
    assert r["status"] != "fail", r


def test_10_concurrent_identical_requests_collapse(lib: Library, pdf_dir: Path) -> None:
    item = _pdf_item(pdf_dir, "1802.09568")

    def go(_: int) -> dict[str, Any]:
        return _accept(lib, "p1-concurrency", [item])[0]

    with ThreadPoolExecutor(max_workers=10) as executor:
        receipts = list(executor.map(go, range(10)))
    jobs = {r["job_id"] for r in receipts}
    assert len(jobs) == 1 and sum(1 for r in receipts if not r["duplicate"]) == 1
    Worker(lib).run_until(list(jobs), timeout_s=900, poll_s=3)
    p = service.get_paper(lib, "arxiv:1802.09568")
    with lib.registry.read() as c:
        n_ver = c.execute(
            "SELECT COUNT(*) FROM versions WHERE paper_id=?", (p["paper_id"],)
        ).fetchone()[0]
        n_idx = c.execute("SELECT COUNT(*) FROM index_documents").fetchone()[0]
    assert n_ver == 1 and n_idx == 1
    remote = _remote_docs(lib)
    assert len(remote) == 1
    assert p["versions"][0]["state"] == "indexed"
    results["concurrency"] = {
        "requests": 10,
        "jobs": len(jobs),
        "versions": n_ver,
        "index_documents": n_idx,
        "remote_documents": len(remote),
    }
    _save()


def test_20_corpus_ingest(lib: Library, pdf_dir: Path) -> None:
    items = [_pdf_item(pdf_dir, aid) for aid in CORPUS["papers"]]
    t0 = time.perf_counter()
    receipts = _accept(lib, "p1-corpus", items)
    accepted_s = time.perf_counter() - t0
    rows = Worker(lib).run_until([r["job_id"] for r in receipts], timeout_s=3 * 3600, poll_s=3)
    elapsed = time.perf_counter() - t0
    summary: dict[str, Any] = {}
    for aid in CORPUS["papers"]:
        p = service.get_paper(lib, f"arxiv:{aid}")
        v = p["versions"][-1] if p["versions"] else {}
        idx = (v.get("index") or [{}])[0]
        summary[aid] = {
            "version_state": v.get("state"),
            "index_state": idx.get("state"),
            "chunks": idx.get("chunk_count"),
            "error": idx.get("error"),
            "title_ok": (p.get("title") or "").lower()[:25] == CORPUS["papers"][aid].lower()[:25],
        }
    ok = [a for a, s in summary.items() if s["index_state"] == "indexed"]
    results["corpus"] = {
        "papers": len(CORPUS["papers"]),
        "indexed": len(ok),
        "receipt_s": round(accepted_s, 3),
        "elapsed_s": round(elapsed),
        "per_paper": summary,
        "jobs_unsettled": [
            j for j, r in rows.items() if r and r["state"] not in ("succeeded", "permanent_failure")
        ],
    }
    _save()
    assert len(ok) / len(CORPUS["papers"]) >= 0.95, summary


def test_30_known_answer_queries(lib: Library) -> None:
    rows = []
    hits = 0
    for q in CORPUS["known_answer_queries"]:
        t = time.perf_counter()
        out = search_local(lib, q["q"], top_k=10, level="paper")
        ms = (time.perf_counter() - t) * 1000
        got = []
        for r in out["results"]:
            got += (r["identifiers"] or {}).get("arxiv", [])
        rank = next((i + 1 for i, a in enumerate(got) if a in q["expect"]), None)
        hits += rank is not None
        rows.append(
            {
                "q": q["q"],
                "kind": q["kind"],
                "expect": q["expect"],
                "rank": rank,
                "latency_ms": round(ms),
                "top3": got[:3],
            }
        )
        # evidence must carry stable IDs and bounded excerpts
        for r in out["results"][:1]:
            if not r["matches"]:  # found by title and abstract: the abstract is the evidence
                assert r["paper_id"] and r["abstract"]
                continue
            m = r["matches"][0]
            assert m["chunk_id"] and m["paper_id"] and len(m["text"]) <= 710
    lat = sorted(r["latency_ms"] for r in rows)
    results["known_answer"] = {
        "queries": len(rows),
        "recall_at_10": hits / len(rows),
        "p50_ms": lat[len(lat) // 2],
        "max_ms": lat[-1],
        "rows": rows,
    }
    _save()
    assert hits / len(rows) >= 0.8, rows


def test_40_read_never_overclaims(lib: Library) -> None:
    p = service.get_paper(lib, "arxiv:1802.09568")
    r = read_paper(lib, p["paper_id"], max_chars=500, agent="gate")
    assert r["read_scope"] == "sections" and r["coverage"]["truncated"]
    assert r["text"] and r["pdf_path"]
    full = read_paper(lib, p["paper_id"], max_chars=50_000, agent="gate")
    assert full["read_scope"] in ("full_text", "sections")
    fetched_only = service.get_paper(lib, "arxiv:1706.03762")
    # a paper that was only fetched has no 'read' observation until read_paper is called
    assert not [o for o in fetched_only["observations"] if o["action"] == "read"]
    results["read_scope"] = {"window": r["read_scope"], "full": full["read_scope"]}
    _save()


def test_50_invalid_and_hostile_inputs_are_rejected(lib: Library, pdf_dir: Path) -> None:
    template = _pdf_item(pdf_dir, "1802.09568")
    cases = {
        "local_url": {"source_url": "file:///etc/passwd"},
        "credentials": {"source_url": "https://user:pw@arxiv.org/abs/1802.09568"},
        "outside_root": {"path": "/etc/passwd"},
        "traversal": {"path": "../outside.pdf"},
        "absent": {"path": str(pdf_dir / "missing-p1.pdf")},
        "wrong_type": {"media_type": "text/plain"},
    }
    batch = "p1-invalid"
    items = [{**template, **overrides, "item_id": key} for key, overrides in cases.items()]
    receipts = submit_survey(lib, batch, "gate", items)["items"]
    assert len(receipts) == len(cases)
    assert all(r["status"] == "rejected" and r["error_code"] for r in receipts), receipts
    assert not get_survey_status(lib, batch)["items"]
    results["invalid_inputs"] = {r["item_id"]: r["error_code"] for r in receipts}
    _save()


def test_60_garbage_pdf_fails_cleanly_preserves_original_and_retries(lib: Library) -> None:
    bad = GATE_HOME / "inputs" / "garbage.pdf"
    bad.write_bytes(b"%PDF-1.4\n" + os.urandom(2000) + b"\n%%EOF\n")
    item = {
        "item_id": "garbage",
        "source_url": "https://example.org/p1-garbage.pdf",
        "source_kind": "paper",
        "media_type": "application/pdf",
        "path": str(bad),
    }
    receipt = _accept(lib, "p1-garbage", [item])[0]
    rows = Worker(lib).run_until([receipt["job_id"]], timeout_s=900, poll_s=3)
    imp = get_survey_status(lib, "p1-garbage")["items"][0]
    assert imp["import_state"] == "succeeded", imp
    job = rows[imp["index_job_id"]]
    v = lib.registry.get_version(imp["version_id"])
    results["garbage_pdf"] = {
        "job_state": job["state"],
        "error_code": job["error_code"],
        "version_state": v["state"],
    }
    _save()
    assert job["state"] == "permanent_failure"
    assert v["state"] == "parse_failed" and Path(v["path"]).is_file()  # original preserved
    # retry path is available (it will fail again: the file is garbage), no crash, no duplicates
    service.retry_job(lib, imp["index_job_id"])
    assert len(_remote_docs(lib)) <= len(CORPUS["papers"]) + 1


def test_70_worker_kill_resumes_without_duplicate_remote_document(
    lib: Library, gate_config: Path, pdf_dir: Path
) -> None:
    aid = CORPUS["kill_test_paper"]
    r = _accept(lib, "p1-kill", [_pdf_item(pdf_dir, aid)])[0]
    env = {**os.environ, "RESEARCH_LIBRARY_CONFIG": str(gate_config)}
    cmd = ["uv", "run", "--project", str(ROOT), "research-library", "worker"]
    proc = subprocess.Popen(
        cmd,
        env=env,
        cwd=ROOT,
        start_new_session=True,  # noqa: S603
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    killed_at = None
    deadline = time.time() + 600
    try:
        while time.time() < deadline:
            time.sleep(1)
            p = lib.registry.resolve_paper("arxiv", aid)
            if not p:
                continue
            for v in lib.registry.versions_of(p):
                for d in lib.registry.index_documents_for_version(v["version_id"]):
                    if d["ragflow_doc_id"] and d["state"] in ("uploaded", "parsing"):
                        killed_at = d["state"]
                        break
                if killed_at:
                    break
            if killed_at:
                break
        assert killed_at, "never observed an uploaded document"
        os.killpg(proc.pid, signal.SIGKILL)  # hard kill, no cleanup
        proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait(timeout=30)
    before = len([n for n in _remote_docs(lib)])
    # restart: lease (25 s) expires, a fresh worker converges
    proc2 = subprocess.Popen(
        cmd,
        env=env,
        cwd=ROOT,
        start_new_session=True,  # noqa: S603
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.time() + 900
        state = None
        while time.time() < deadline:
            time.sleep(3)
            p = service.get_paper(lib, f"arxiv:{aid}")
            state = p["versions"][-1]["state"] if p["versions"] else None
            if state in ("indexed", "parse_failed"):
                break
    finally:
        if proc2.poll() is None:
            os.killpg(proc2.pid, signal.SIGKILL)
        proc2.wait(timeout=30)
    after = _remote_docs(lib)
    names = [n for n in after if n.startswith("v-")]
    results["worker_kill"] = {
        "killed_in_state": killed_at,
        "final_state": state,
        "remote_docs_before_restart": before,
        "remote_docs_after": len(after),
        "duplicate_names": len(names) - len(set(names)),
    }
    _save()
    assert state == "indexed"
    assert len(names) == len(set(names))  # no duplicate / auto-renamed "(1)" documents
    assert not [n for n in names if "(" in n]
    assert len(after) == before  # restart did not upload a second copy
    assert r["job_id"]


def test_65_explicit_version_update_keeps_both_versions(lib: Library, pdf_dir: Path) -> None:
    """A later explicit version request adds a version; nothing is overwritten or merged away."""
    latest = service.get_paper(lib, "arxiv:1706.03762")
    before = {v["version_id"]: v["digest"] for v in latest["versions"]}
    assert before, "stage 20 must have archived the paper's latest version"
    receipt = _accept(lib, "p1-historical", [_pdf_item(pdf_dir, "1706.03762", version="v1")])[0]
    Worker(lib).run_until([receipt["job_id"]], timeout_s=900, poll_s=3)
    status = get_survey_status(lib, "p1-historical")["items"][0]
    assert status["import_state"] == status["index_state"] == "succeeded", status
    after = service.get_paper(lib, "arxiv:1706.03762")
    versions = {v["version_id"]: v for v in after["versions"]}
    assert set(before) < set(versions), "the original version must still be there"
    assert all(versions[vid]["digest"] == d for vid, d in before.items())  # bytes untouched
    new = [v for vid, v in versions.items() if vid not in before]
    assert len(new) == 1 and new[0]["digest"] not in before.values()
    assert new[0]["state"] == "indexed", new[0]
    assert all(Path(v["path"]).is_file() for v in versions.values() if v.get("path"))
    results["version_update"] = {
        "versions_before": len(before),
        "versions_after": len(versions),
        "new_version_state": new[0]["state"],
        "new_version_label": new[0].get("version_label"),
    }
    _save()
