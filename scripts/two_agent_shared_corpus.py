#!/usr/bin/env python3
"""Two independent agents (two MCP stdio server processes, different agent/project identities)
share one library: what one archives the other finds, reads and cites, with attributable provenance
and no duplicate downloads, jobs, versions or remote documents.

    uv run python scripts/two_agent_shared_corpus.py WORKDIR OUT.json [GATE3_CONFIG]

Creates a fresh library home under WORKDIR (its own registry/archive and dataset
``papers-two-agent-<stamp>``) on the already-running RAGFlow stack; downloads two public arXiv
papers. The new dataset is left in place for inspection; delete it with the load-test cleanup idea
(only names you created) when finished.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import yaml
from fastmcp import Client
from fastmcp.client.transports import StdioTransport

PAPER_1 = "arxiv:1412.6980"  # Adam
PAPER_2 = "arxiv:1711.05101"  # AdamW (decoupled weight decay)


def server(config: Path) -> Client:  # type: ignore[type-arg]
    exe = str(Path(sys.executable).with_name("research-library-mcp"))
    env = {**os.environ, "RESEARCH_LIBRARY_CONFIG": str(config)}
    return Client(StdioTransport(command=exe, args=[], env=env))


async def call(c: Client, tool: str, **args: Any) -> Any:  # type: ignore[type-arg]
    r = await c.call_tool(tool, args)
    data = r.data if r.data is not None else r.structured_content
    return data


async def main(work: Path, out: Path, base_cfg: Path) -> int:
    base = yaml.safe_load(base_cfg.read_text())  # noqa: ASYNC240 (one-off setup)
    stamp = time.strftime("%Y%m%d%H%M%S")
    cfg = {
        **base,
        "library": {**base["library"], "home": str(work / "home")},
        "ragflow": {**base["ragflow"], "primary_dataset": f"papers-two-agent-{stamp}"},
    }
    work.mkdir(parents=True, exist_ok=True)  # noqa: ASYNC240
    cfg_path = work / "config.yaml"
    cfg_path.write_text(yaml.safe_dump(cfg))  # noqa: ASYNC240
    checks: dict[str, bool] = {}
    evidence: dict[str, Any] = {"dataset": cfg["ragflow"]["primary_dataset"]}

    async with server(cfg_path) as a, server(cfg_path) as b:
        # 1. both agents ask for the SAME paper at the same moment: one job, one version, one doc
        ra, rb = await asyncio.gather(
            call(a, "fetch_paper", identifier_or_url=PAPER_1, project="proj-a", task_id="ta",
                 agent="agent-a", wait=True, wait_timeout_s=280),
            call(b, "fetch_paper", identifier_or_url=PAPER_1, project="proj-b", task_id="tb",
                 agent="agent-b", wait=True, wait_timeout_s=280),
        )  # fmt: skip
        evidence["concurrent_fetch"] = {"a": ra, "b": rb}
        checks["same_job_for_both_agents"] = ra["job_id"] == rb["job_id"]
        checks["indexed_after_concurrent_fetch"] = (
            ra.get("version_state") == "indexed" and rb.get("version_state") == "indexed"
        )

        # 2. agent B finds, reads and cites what agent A archived (different process, same library)
        hits = await call(b, "search_local", query="adaptive moment estimation stochastic gradient",
                          level="paper", top_k=5)  # fmt: skip
        found = [h.get("paper_id") for h in hits.get("results", [])]
        evidence["b_search_top"] = found[:3]
        checks["b_finds_paper_a_archived"] = ra["paper_id"] in found[:3]
        rd = await call(b, "read_paper", paper_id=ra["paper_id"], agent="agent-b", project="proj-b",
                        task_id="tb", max_chars=500)  # fmt: skip
        checks["b_reads_bounded_text"] = bool(rd.get("text")) and len(rd["text"]) <= 600
        evidence["b_read_scope"] = {k: rd.get(k) for k in ("read_scope", "coverage", "scope")}

        # 3. project-scoped views: B's project filter shows what A observed only if B also observed it
        pa = await call(a, "search_local", query="adaptive moment estimation", level="paper",
                        top_k=5, project="proj-a")  # fmt: skip
        pc = await call(a, "search_local", query="adaptive moment estimation", level="paper",
                        top_k=5, project="proj-nobody")  # fmt: skip
        checks["project_filter_includes_observed_paper"] = ra["paper_id"] in [
            h.get("paper_id") for h in pa.get("results", [])
        ]
        checks["project_filter_excludes_unobserved"] = not pc.get("results")

        # 4. a second, different paper archived by B is immediately visible to A
        r2 = await call(b, "fetch_paper", identifier_or_url=PAPER_2, project="proj-b", task_id="tb",
                        agent="agent-b", wait=True, wait_timeout_s=280)  # fmt: skip
        evidence["second_fetch"] = r2
        got = await call(a, "get_paper", id_or_alias=PAPER_2)
        checks["a_sees_paper_b_archived"] = got.get("paper_id") == r2.get("paper_id")
        hits2 = await call(a, "search_local", query="decoupled weight decay regularization Adam",
                           level="paper", top_k=3)  # fmt: skip
        checks["a_finds_paper_b_archived"] = r2["paper_id"] in [
            h.get("paper_id") for h in hits2.get("results", [])[:2]
        ]

        # 5. asking again (any agent) is a free, attributable receipt, not a second download
        again = await call(a, "fetch_paper", identifier_or_url=PAPER_2, project="proj-a",
                           task_id="ta", agent="agent-a")  # fmt: skip
        checks["repeat_fetch_same_job"] = again["job_id"] == r2["job_id"]

    # 6. provenance and no-duplicate checks straight from the registry
    import os

    from agent_native_research_library.config import load_config
    from agent_native_research_library.library import Library

    os.environ["RESEARCH_LIBRARY_CONFIG"] = str(cfg_path)
    lib = Library(load_config())
    with lib.registry.read() as c:
        counts = {
            t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608
            for t in ("papers", "versions", "index_documents")
        }
        fetch_jobs = c.execute("SELECT COUNT(*) FROM jobs WHERE type='fetch'").fetchone()[0]
        obs = [
            tuple(r)
            for r in c.execute(
                "SELECT action, agent, project FROM observations ORDER BY observed_at, rowid"
            )
        ]
        indexed_docs = c.execute(
            "SELECT COUNT(*), COUNT(DISTINCT ragflow_doc_id) FROM index_documents "
            "WHERE state='indexed'"
        ).fetchone()
    evidence.update(counts=counts, fetch_jobs=fetch_jobs, observations=obs)
    checks["two_papers_two_versions_two_docs"] = counts == {
        "papers": 2, "versions": 2, "index_documents": 2,
    }  # fmt: skip
    checks["one_fetch_job_per_paper"] = fetch_jobs == 2
    checks["remote_docs_unique"] = indexed_docs[0] == indexed_docs[1] == 2
    seen = {(a, g, p) for a, g, p in obs}
    checks["fetch_attributed_to_both_agents"] = {
        ("fetched", "agent-a", "proj-a"),
        ("fetched", "agent-b", "proj-b"),
    } <= seen
    checks["read_attributed_to_b_only"] = ("read", "agent-b", "proj-b") in seen and not any(
        a == "read" and g == "agent-a" for a, g, _ in seen
    )
    result = {"checks": checks, "evidence": evidence, "ok": all(checks.values())}
    out.write_text(json.dumps(result, indent=1, default=str))  # noqa: ASYNC240
    print(json.dumps({"checks": checks, "ok": result["ok"], "counts": counts}, indent=1))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    base = (
        Path(sys.argv[3])
        if len(sys.argv) > 3
        else Path.home() / ".local/share/research-library-gate3/config.yaml"
    )
    raise SystemExit(asyncio.run(main(Path(sys.argv[1]), Path(sys.argv[2]), base)))
