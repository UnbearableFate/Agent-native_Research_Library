#!/usr/bin/env python3
"""ADR 0011 phase A gate (wiring), run in a throw-away test library.

    bash -ic 'cd <checkout> && .venv/bin/python scripts/m3_gate_a.py reports/m3_gate_a.json'

Start it from a shell that read ``~/.bashrc``: the Semantic Scholar key is exported there only.
The test library has its own config file, home and a dataset name never used before; the
production home, registry, dataset and worker are not touched (the production registry is only
opened read-only, to check that the dataset name is unused).

Checks: a Claude Code session started like an ordinary one finds ``novelty-check-lib``,
``literature-search`` and ``paper-note``; ``doctor`` reports no failure; the session's MCP server
and the worker both have ``S2_API_KEY`` in their environment, and Semantic Scholar answers through
each of them at least once (a search through the MCP server, a paper resolved by an ``s2:`` id in
the worker). Semantic Scholar traffic stays in one process at a time.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
TAG = time.strftime("%y%m%d")
results: list[dict[str, Any]] = []


def check(name: str, ok: bool, detail: Any = None) -> None:
    results.append({"check": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name, "" if ok else f"-> {str(detail)[:300]}", flush=True)


def has_key(pid: int) -> bool | None:
    """Whether a process has a non-empty S2_API_KEY (the value is never read out)."""
    try:
        env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return None
    return any(e.startswith(b"S2_API_KEY=") and len(e) > len(b"S2_API_KEY=") for e in env)


def children_matching(needle: str) -> list[int]:
    out = []
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            cmd = (p / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
        except OSError:
            continue
        if needle in cmd and "m3_gate_a" not in cmd:
            out.append(int(p.name))
    return out


def main() -> int:
    out_path = Path(sys.argv[1])
    base = Path(os.path.expanduser(f"~/.local/share/rl-m3-tests/gatea-{TAG}-{int(time.time())}"))
    home, cfg = base / "home", base / "config.yaml"
    dataset = f"papers-m3-gatea-{TAG}-{int(time.time()) % 100000}"
    base.mkdir(parents=True)
    cfg.write_text(
        f"library:\n  home: {home}\nragflow:\n  primary_dataset: {dataset}\n"
        "agents:\n  search_model: haiku\n  search_effort: medium\n"
    )
    env = dict(os.environ, PYTHONPATH=str(SRC), RESEARCH_LIBRARY_CONFIG=str(cfg))
    cli = [sys.executable, "-m", "agent_native_research_library.cli", "--config", str(cfg)]
    meta: dict[str, Any] = {"base": str(base), "dataset": dataset, "started": time.time()}
    worker: subprocess.Popen[bytes] | None = None
    check(
        "this process has S2_API_KEY (started from a shell that read ~/.bashrc)",
        has_key(os.getpid()),
    )
    try:
        # the dataset name is new: not in the production registry (read-only) nor in RAGFlow
        prod = Path(os.path.expanduser("~/.local/share/research-library/registry.sqlite3"))
        con = sqlite3.connect(f"file:{prod}?mode=ro", uri=True)
        try:
            prod_names = [r[0] for r in con.execute("SELECT name FROM datasets")]
        finally:
            con.close()
        sys.path.insert(0, str(SRC))
        from agent_native_research_library.config import load_config
        from agent_native_research_library.library import Library

        lib = Library(load_config(cfg))
        remote = lib.ragflow().find_dataset(dataset)
        check(
            "dataset name unused (production registry, RAGFlow)",
            dataset not in prod_names and remote is None,
        )

        doc = json.loads(
            subprocess.run(  # noqa: S603
                [*cli, "doctor", "--json"], env=env, capture_output=True, text=True, check=False
            ).stdout
        )  # noqa: S603
        meta["doctor_before"] = {c["check"]: c["level"] for c in doc["checks"]}
        check("doctor reports no failure", doc["status"] != "fail", meta["doctor_before"])

        # -- session: skills, agents, and Semantic Scholar through its MCP server -------------------
        work = base / "work"
        work.mkdir()
        mcp = base / "mcp.json"
        mcp.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "research-library": {
                            "command": sys.executable,
                            "args": ["-m", "agent_native_research_library.mcp_server"],
                            "env": {"PYTHONPATH": str(SRC), "RESEARCH_LIBRARY_CONFIG": str(cfg)},
                        }
                    }
                }
            )
        )
        prompt = (
            "Call the research-library tool search_online exactly with query "
            '"video diffusion world model training optimizer", sources ["semantic_scholar"], '
            "limit 5. If the semantic_scholar source in the result does not have status ok, call it "
            "again with the same arguments, at most 4 calls in total. Then reply with one line per "
            "call: the status and the error of the semantic_scholar source."
        )
        t0 = time.time()
        sess = subprocess.Popen(  # noqa: S603
            [  # noqa: S607
                "claude",
                "-p",
                prompt,
                "--model",
                "sonnet",
                "--output-format",
                "stream-json",
                "--verbose",
                "--mcp-config",
                str(mcp),
                "--strict-mcp-config",
                "--allowedTools",
                "mcp__research-library__search_online",
                "--max-budget-usd",
                "2",
            ],
            cwd=work,
            env=dict(os.environ),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        server_key: bool | None = None
        while sess.poll() is None and server_key is None:
            pids = [
                p
                for p in children_matching("agent_native_research_library.mcp_server")
                if has_key(p) is not None
            ]
            mine = [p for p in pids if str(cfg).encode() in Path(f"/proc/{p}/environ").read_bytes()]
            if mine:
                server_key = has_key(mine[0])
                meta["mcp_server_pid"] = mine[0]
            time.sleep(0.2)
        stdout, stderr = sess.communicate(timeout=900)
        meta["session_seconds"] = round(time.time() - t0)
        (base / "session.jsonl").write_text(stdout)
        events = [json.loads(x) for x in stdout.splitlines() if x.startswith("{")]
        init = next(
            (e for e in events if e.get("type") == "system" and e.get("subtype") == "init"), {}
        )
        final = next((e for e in events if e.get("type") == "result"), {})
        meta["session"] = {
            "exit": sess.returncode,
            "cost_usd": final.get("total_cost_usd"),
            "result": (final.get("result") or "")[:600],
            "stderr_tail": stderr[-300:],
        }
        check(
            "the session finds the novelty-check-lib skill",
            "novelty-check-lib" in (init.get("skills") or []),
            init.get("skills"),
        )
        check(
            "the session finds literature-search and paper-note",
            {"literature-search", "paper-note"} <= set(init.get("agents") or []),
            init.get("agents"),
        )
        check(
            "the session's MCP server is the test library's and connected",
            any(
                s.get("name") == "research-library" and s.get("status") == "connected"
                for s in init.get("mcp_servers") or []
            ),
            init.get("mcp_servers"),
        )
        check("the session's MCP server has S2_API_KEY", server_key is True, server_key)
        reg = home / "registry.sqlite3"
        con = sqlite3.connect(reg)
        try:
            runs = [
                json.loads(r[0])
                for r in con.execute(
                    "SELECT sources_json FROM search_runs WHERE mode='online' ORDER BY created_at"
                )
            ]
            s2_ids = [
                r[0]
                for r in con.execute(
                    "SELECT i.value FROM identifiers i JOIN identifiers a ON a.paper_id=i.paper_id "
                    "WHERE i.namespace='s2' AND a.namespace='arxiv'"
                )
            ]
        finally:
            con.close()
        s2 = [s for run in runs for s in run if s.get("source") == "semantic_scholar"]
        meta["mcp_s2_attempts"] = [{"status": s.get("status"), "error": s.get("error")} for s in s2]
        check(
            "Semantic Scholar answered through the MCP server",
            any(s.get("status") == "ok" for s in s2),
            meta["mcp_s2_attempts"],
        )

        # -- worker: a paper resolved by its s2: id ------------------------------------------------
        logf = (base / "worker.log").open("wb")
        worker = subprocess.Popen(  # noqa: S603
            [*cli, "worker"],
            env=env,
            stdout=logf,
            stderr=subprocess.STDOUT,  # noqa: S603
            start_new_session=True,
        )
        time.sleep(2)
        check("the worker has S2_API_KEY", has_key(worker.pid) is True, has_key(worker.pid))
        if not s2_ids:
            check("an s2 id with an arXiv alias came back from the search", False, len(s2_ids))
        else:
            ident = f"s2:{s2_ids[0]}"
            r = json.loads(
                subprocess.run(  # noqa: S603
                    [*cli, "fetch", ident, "--json"],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                ).stdout
            )  # noqa: S603
            job_id = r["job_id"]
            meta["fetch"] = {"identifier": ident, "job_id": job_id}
            deadline = time.time() + 1500
            st: dict[str, Any] = {}
            while time.time() < deadline:
                st = json.loads(
                    subprocess.run(  # noqa: S603
                        [*cli, "status", job_id, "--json"],
                        env=env,
                        capture_output=True,
                        text=True,
                        check=False,
                    ).stdout
                )  # noqa: S603
                idx = (st.get("index") or {}).get("state")
                if st["state"] == "permanent_failure" or idx in ("succeeded", "permanent_failure"):
                    break
                time.sleep(10)
            meta["fetch"]["status"] = {
                k: st.get(k)
                for k in ("state", "attempts", "error_code", "error", "version_state", "index")
            }
            con = sqlite3.connect(reg)
            try:
                prov = [
                    r[0]
                    for r in con.execute(
                        "SELECT provenance FROM identifiers WHERE paper_id=(SELECT paper_id FROM identifiers WHERE namespace='s2' AND value=?)",
                        (s2_ids[0],),
                    )
                ]
                attempts = con.execute(
                    "SELECT attempts FROM jobs WHERE job_id=?", (job_id,)
                ).fetchone()[0]
            finally:
                con.close()
            meta["fetch"]["provenance"] = prov
            meta["fetch"]["attempts"] = attempts
            check(
                "Semantic Scholar answered through the worker (fetch by s2 id succeeded)",
                st.get("state") == "succeeded",
                meta["fetch"]["status"],
            )
            check(
                "... and the paper was indexed in the test dataset",
                (st.get("index") or {}).get("state") == "succeeded",
                st.get("index"),
            )
        doc = json.loads(
            subprocess.run(  # noqa: S603
                [*cli, "doctor", "--json"], env=env, capture_output=True, text=True, check=False
            ).stdout
        )  # noqa: S603
        meta["doctor_after"] = {c["check"]: [c["level"], c["detail"][:160]] for c in doc["checks"]}
        check("doctor reports no failure afterwards", doc["status"] != "fail", meta["doctor_after"])
    finally:
        meta["finished"] = time.time()
        if worker is not None and worker.poll() is None:
            os.killpg(worker.pid, signal.SIGTERM)
            try:
                worker.wait(timeout=60)
            except subprocess.TimeoutExpired:
                os.killpg(worker.pid, signal.SIGKILL)
        try:
            from agent_native_research_library.config import load_config
            from agent_native_research_library.library import Library

            rf = Library(load_config(cfg)).ragflow()
            ds = rf.find_dataset(dataset)
            if ds is not None:
                rf.delete_datasets([ds["id"]])
            meta["dataset_deleted"] = ds is not None
        except Exception as e:  # noqa: BLE001
            meta["dataset_cleanup_error"] = f"{type(e).__name__}: {e}"
    ok = all(c["ok"] for c in results)
    text = json.dumps({"ok": ok, "meta": meta, "checks": results}, indent=2, default=str)
    out_path.write_text(text.replace(str(Path.home()), "/home/<user>"))
    shutil.copy(out_path, base / "result.json")
    print("OK" if ok else "FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
