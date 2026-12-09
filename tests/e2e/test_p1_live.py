"""P1 gate against the REAL stack (RAGFlow + MinerU + SPECTER3 + arXiv). Opt in: ``-m live``.

Uses its own library home and dataset so production data is untouched:
    RESEARCH_LIBRARY_GATE_HOME (default ~/.local/share/research-library-gate)
    dataset ``papers-gate-p1``
The corpus is fetched from arXiv at test time (PDFs are never committed). Results are written
to reports/p1_live_results.json for reports/P1.md.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_native_research_library import service
from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library
from agent_native_research_library.retrieval import read_paper, search_local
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
def gate_config(tmp_path_factory: pytest.TempPathFactory) -> Path:
    GATE_HOME.mkdir(parents=True, exist_ok=True)
    cfg = {
        "library": {"home": str(GATE_HOME), "lease_seconds": 25, "max_attempts": 6},
        "ragflow": {"primary_dataset": DATASET, "poll_interval_s": 5},
    }
    p = GATE_HOME / "config.yaml"
    p.write_text(yaml.safe_dump(cfg))
    return p


@pytest.fixture(scope="module")
def lib(gate_config: Path) -> Library:
    os.environ["RESEARCH_LIBRARY_CONFIG"] = str(gate_config)
    return Library(load_config())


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


def test_10_concurrent_identical_requests_collapse(lib: Library) -> None:
    receipts: list[dict[str, Any]] = []
    url = "https://arxiv.org/abs/1802.09568"

    def go() -> None:
        receipts.append(service.fetch_paper(lib, url, project="gate", agent="gate-concurrency"))

    ts = [threading.Thread(target=go) for _ in range(10)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    jobs = {r["job_id"] for r in receipts}
    assert len(jobs) == 1 and sum(1 for r in receipts if not r["deduplicated"]) == 1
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


def test_20_corpus_ingest(lib: Library) -> None:
    jobs: dict[str, str] = {}
    for aid in CORPUS["papers"]:
        r = service.fetch_paper(lib, f"arxiv:{aid}", project="gate", agent="gate-corpus")
        jobs[aid] = r["job_id"]
    t0 = time.time()
    rows = Worker(lib).run_until(list(jobs.values()), timeout_s=3 * 3600, poll_s=3)
    elapsed = time.time() - t0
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


def test_50_invalid_and_hostile_inputs_are_rejected(lib: Library) -> None:
    rejected = {}
    for bad in (
        "file:///etc/passwd",
        "http://169.254.169.254/latest/meta-data",
        "https://127.0.0.1:8610/healthz",
        "https://user:pw@arxiv.org/abs/1802.09568",
    ):
        try:
            r = service.fetch_paper(lib, bad, wait=True, wait_timeout_s=30)
            rejected[bad] = r["state"]
            assert r["state"] == "permanent_failure"
        except Exception as e:  # noqa: BLE001
            rejected[bad] = getattr(e, "code", type(e).__name__)
    results["hostile_inputs"] = rejected
    # deliberately inaccessible fixture: a valid-looking arXiv id that does not exist
    r = service.fetch_paper(lib, "arxiv:2612.99999", wait=True, wait_timeout_s=60)
    results["missing_paper"] = {"state": r["state"], "error_code": r.get("error_code")}
    assert r["state"] == "permanent_failure" and r["error_code"] == "not_found"
    _save()


def test_60_garbage_pdf_fails_cleanly_preserves_original_and_retries(
    lib: Library, tmp_path: Path
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    bad = inbox / "garbage.pdf"
    bad.write_bytes(b"%PDF-1.4\n" + os.urandom(2000) + b"\n%%EOF\n")
    lib.cfg.library.import_dirs = [inbox]
    imp = service.import_pdf(lib, str(bad), project="gate", title=None)
    rows = Worker(lib).run_until([imp["index_job_id"]], timeout_s=900, poll_s=3)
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
    lib: Library, gate_config: Path
) -> None:
    aid = CORPUS["kill_test_paper"]
    r = service.fetch_paper(lib, f"arxiv:{aid}", project="gate", agent="gate-kill")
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
        os.killpg(proc2.pid, signal.SIGKILL)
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


def test_65_explicit_version_update_keeps_both_versions(lib: Library) -> None:
    """A later explicit version request adds a version; nothing is overwritten or merged away."""
    latest = service.get_paper(lib, "arxiv:1706.03762")
    before = {v["version_id"]: v["digest"] for v in latest["versions"]}
    assert before, "stage 20 must have archived the paper's latest version"
    r = service.fetch_paper(
        lib, "arxiv:1706.03762v1", project="gate", wait=True, wait_timeout_s=900
    )
    assert r["state"] == "succeeded", r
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
