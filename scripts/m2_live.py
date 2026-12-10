#!/usr/bin/env python3
"""M2 live gate (ADR 0010): a real novelty check on the real pinned stack.

    PYTHONPATH=<checkout>/src python scripts/m2_live.py reports/m2_live.json [LEGACY_NOVELTY_DIR]

Uses a throw-away library home, a throw-away RAGFlow dataset and a throw-away worker; all are
removed at the end. Never touches the production home or worker.

 A. import of a real legacy ``.novelty`` directory (optional argument): dry run, apply, idempotent
    re-apply, source bytes unchanged
 B. one real Claude Code session runs the ``novelty-check-lib`` skill on a public example idea:
    claims -> ``literature-search`` subagents (configured model) -> evidence recorded by the main
    session -> review packet -> cross-family reviewer (``codex exec``) -> assessments -> report
 C. a separate process reads everything back: claims, query ledger, evidence and quote states,
    assessments, review, the reviewer packet (no verdicts) and the report draft

The skill, the subagent definition and the MCP server are the shipped files, not test doubles.
Whatever the agent does is measured from its event stream; nothing here steers it beyond the task.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
NOVELTY_TOOLS = (
    "get_novelty_state",
    "save_claims",
    "save_evidence",
    "save_assessment",
    "save_review",
    "export_review_packet",
    "export_novelty_report",
)
IDEA = (
    "Idea: cut the memory of adaptive optimizers for neural networks by storing, per weight "
    "tensor, one small second-moment matrix per tensor dimension (Kronecker-factored statistics) "
    "instead of one value per parameter, and preconditioning the gradient with their inverse "
    "roots. Further, keep these small matrices in 4-bit quantised form."
)
PROMPT = (
    "Use the novelty-check-lib skill to check the novelty of this research idea. Keep the check "
    "small so that it finishes in reasonable time: at most two claims, at most two "
    "literature-search subagents at once, fetch at most three papers in total, and use today's "
    "date as the search cut-off. Follow the whole skill, including the independent "
    "cross-family review.\n\n" + IDEA
)
results: list[dict[str, Any]] = []


def check(name: str, ok: bool, detail: Any = None) -> None:
    results.append({"check": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name, "" if ok else f"-> {str(detail)[:300]}", flush=True)


def run(
    args: list[str], env: dict[str, str], *, timeout: int = 900
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        args, capture_output=True, text=True, env=env, timeout=timeout, check=False
    )  # noqa: S603


def digest_tree(root: Path) -> str:
    h = hashlib.blake2b(digest_size=16)
    for p in sorted(root.rglob("*")):
        if p.is_file():
            h.update(str(p.relative_to(root)).encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def parse_stream(text: str) -> dict[str, Any]:
    events = [json.loads(x) for x in text.splitlines() if x.startswith("{")]
    calls: list[dict[str, Any]] = []
    models: dict[str, set[str]] = {"main": set(), "subagent": set()}
    result: dict[str, Any] = {}
    for e in events:
        if e.get("type") == "result":
            result = {
                k: e.get(k)
                for k in ("subtype", "total_cost_usd", "duration_ms", "num_turns", "is_error")
            }
        if e.get("type") != "assistant":
            continue
        msg = e.get("message") or {}
        sub = bool(e.get("parent_tool_use_id"))
        if msg.get("model"):
            models["subagent" if sub else "main"].add(msg["model"])
        for b in msg.get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_use":
                calls.append(
                    {"i": len(calls), "name": b["name"], "sub": sub, "input": b.get("input") or {}}
                )
    return {"calls": calls, "models": {k: sorted(v) for k, v in models.items()}, "result": result}


def short(name: str) -> str:
    return name.removeprefix("mcp__research-library__")


def main() -> int:
    out_path = Path(sys.argv[1])
    legacy = Path(sys.argv[2]) if len(sys.argv) > 2 else None
    work = Path(tempfile.mkdtemp(prefix="m2live-"))
    dataset = f"papers-m2-live-{int(time.time())}"
    home, cfg = work / "home", work / "config.yaml"
    cfg.write_text(
        f"library:\n  home: {home}\n  journal_mode: auto\nragflow:\n  primary_dataset: {dataset}\n"
        "agents:\n  search_model: haiku\n  search_effort: medium\n  max_parallel_search: 2\n"
    )
    env = dict(os.environ, PYTHONPATH=str(SRC), RESEARCH_LIBRARY_CONFIG=str(cfg))
    cli = [sys.executable, "-m", "agent_native_research_library.cli", "--config", str(cfg)]
    meta: dict[str, Any] = {"dataset": dataset, "started": time.time(), "idea": IDEA}
    worker: subprocess.Popen[bytes] | None = None
    try:
        # A -- legacy import ------------------------------------------------------------------------------
        if legacy is not None:
            before = digest_tree(legacy)
            dry = json.loads(run([*cli, "novelty", "import", str(legacy), "--json"], env).stdout)
            check("import dry run writes nothing", dry["applied"] is False, dry)
            st0 = json.loads(
                run([*cli, "novelty", "state", "--project", dry["project"], "--json"], env).stdout
            )
            check(
                "... and the registry is still empty",
                st0["imported_unattached"] == [],
                st0["imported_unattached"][:1],
            )
            ap = json.loads(
                run([*cli, "novelty", "import", str(legacy), "--apply", "--json"], env).stdout
            )
            check(
                "apply imports every usable record",
                ap["papers_added"] == dry["papers_usable"]
                and ap["evidence_added"] + ap["evidence_already_imported"] == dry["evidence_rows"]
                and ap["queries_added"] + ap["queries_already_imported"] == dry["query_rows"],
                {
                    k: ap[k]
                    for k in (
                        "papers_added",
                        "evidence_added",
                        "evidence_already_imported",
                        "queries_added",
                        "queries_already_imported",
                    )
                },
            )
            again = json.loads(
                run([*cli, "novelty", "import", str(legacy), "--apply", "--json"], env).stdout
            )
            check(
                "second apply adds nothing",
                (again["papers_added"], again["evidence_added"], again["queries_added"])
                == (0, 0, 0),
                again,
            )
            check("source directory unchanged", digest_tree(legacy) == before)
            st1 = json.loads(
                run([*cli, "novelty", "state", "--project", dry["project"], "--json"], env).stdout
            )
            meta["import"] = {
                "project": dry["project"],
                "papers_usable": dry["papers_usable"],
                "paper_files": dry["paper_files"],
                "evidence_rows": dry["evidence_rows"],
                "query_rows": dry["query_rows"],
                "skipped": dry["skipped"],
                "by_basis": dry["evidence_by_basis"],
                "unattached_papers": len(st1["imported_unattached"]),
            }
            check(
                "imported evidence is summarised per paper, unverified",
                len(st1["imported_unattached"])
                == dry["papers_usable"] - len(dry["papers_without_evidence"])
                and st1["evidence"] == [],
                len(st1["imported_unattached"]),
            )

        # B -- a real session runs the skill --------------------------------------------------------------
        proj = work / "shampoo-memory"  # the repository directory name is the project label
        (proj / ".git").mkdir(parents=True)
        (proj / ".claude" / "agents").mkdir(parents=True)
        shutil.copytree(
            ROOT / "skills" / "novelty-check-lib", proj / ".claude" / "skills" / "novelty-check-lib"
        )
        sys.path.insert(0, str(SRC))
        from agent_native_research_library import agents_install
        from agent_native_research_library.config import load_config

        conf = load_config(cfg)
        for fn, text in (
            ("paper-note.md", agents_install.render_paper_note(conf.agents)),
            ("literature-search.md", agents_install.render_literature_search(conf.agents)),
        ):
            (proj / ".claude" / "agents" / fn).write_text(text)
        mcp_cfg = work / "mcp.json"
        mcp_cfg.write_text(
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
        (work / "settings.json").write_text("{}")
        worker = subprocess.Popen(  # noqa: S603
            [*cli, "worker"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
        )  # noqa: S603
        allowed = [
            "mcp__research-library",
            "Agent",
            "Skill",
            "Read",
            "Write",
            "Glob",
            "Bash(codex exec:*)",
            "Bash(cd:*)",
            "Bash(mktemp:*)",
            "Bash(mkdir:*)",
            "Bash(git rev-parse:*)",
            "Bash(basename:*)",
            "Bash(pwd:*)",
            "Bash(cat:*)",
            "Bash(date:*)",
            "Bash(ls:*)",
        ]
        t0 = time.time()
        cp = subprocess.run(  # noqa: S603, S607
            [  # noqa: S607
                "claude",
                "-p",
                PROMPT,
                "--model",
                "sonnet",
                "--output-format",
                "stream-json",
                "--verbose",
                "--mcp-config",
                str(mcp_cfg),
                "--strict-mcp-config",
                "--settings",
                str(work / "settings.json"),
                "--setting-sources",
                "project,local",
                "--add-dir",
                str(home / "archive"),
                "--allowedTools",
                *allowed,
                "--max-budget-usd",
                "12",
            ],
            capture_output=True,
            text=True,
            cwd=proj,
            env=dict(os.environ),
            timeout=3000,
            check=False,
        )
        (work / "stream.jsonl").write_text(cp.stdout)
        s = parse_stream(cp.stdout)
        calls = s["calls"]
        meta["session"] = {
            "exit": cp.returncode,
            "seconds": round(time.time() - t0),
            "result": s["result"],
            "models": s["models"],
            "stderr_tail": cp.stderr[-300:],
            "tool_sequence": [
                (c["i"], short(c["name"]), c["sub"])
                for c in calls
                if c["name"] not in ("Read", "Glob")
            ],
        }
        names = [(short(c["name"]), c["sub"]) for c in calls]
        sub_calls = [c for c in calls if c["sub"]]
        check(
            "session finished", cp.returncode == 0 and not s["result"].get("is_error"), s["result"]
        )
        check(
            "the novelty-check-lib skill was invoked",
            any(
                c["name"] == "Skill" and "novelty-check-lib" in json.dumps(c["input"])
                for c in calls
            ),
            names[:8],
        )
        first_nov = next(
            (short(c["name"]) for c in calls if short(c["name"]) in NOVELTY_TOOLS), None
        )
        check(
            "get_novelty_state is the first novelty tool called",
            first_nov == "get_novelty_state",
            first_nov,
        )
        idx = {
            n: next((c["i"] for c in calls if short(c["name"]) == n and not c["sub"]), None)
            for n in NOVELTY_TOOLS
        }
        first_search = next(
            (c["i"] for c in sub_calls if short(c["name"]) == "search_online"), None
        )
        check(
            "claims were saved before the first online search",
            idx["save_claims"] is not None
            and first_search is not None
            and idx["save_claims"] < first_search,
            (idx["save_claims"], first_search),
        )
        delegated = [
            c
            for c in calls
            if c["name"] in ("Agent", "Task") and "literature-search" in json.dumps(c["input"])
        ]
        check(
            "claims were delegated to literature-search subagents",
            len(delegated) >= 1,
            len(delegated),
        )
        check(
            "the subagents ran on the configured model",
            any("haiku" in m for m in s["models"]["subagent"]),
            s["models"],
        )
        searches = [c for c in sub_calls if short(c["name"]) == "search_online"]
        meta["subagent_searches"] = [
            {
                k: c["input"].get(k)
                for k in (
                    "query",
                    "project",
                    "claim_id",
                    "purpose",
                    "year_from",
                    "year_to",
                    "cutoff_date",
                )
            }
            for c in searches
        ]
        check(
            "every subagent search is attributed (project, claim_id, purpose)",
            bool(searches)
            and all(
                c["input"].get("project")
                and c["input"].get("claim_id")
                and c["input"].get("purpose")
                for c in searches
            ),
            [
                c["input"]
                for c in searches
                if not (
                    c["input"].get("project")
                    and c["input"].get("claim_id")
                    and c["input"].get("purpose")
                )
            ][:3],
        )
        check(
            "an unbounded mechanism search was run",
            any(c["input"].get("purpose") == "unbounded" for c in searches),
            sorted({str(c["input"].get("purpose")) for c in searches}),
        )
        check(
            "the project label is the repository directory name",
            all(
                c["input"].get("project") == "shampoo-memory"
                for c in calls
                if short(c["name"]) in NOVELTY_TOOLS and "project" in c["input"]
            ),
            sorted({str(c["input"].get("project")) for c in calls if "project" in c["input"]}),
        )
        forbidden = [
            short(c["name"])
            for c in sub_calls
            if short(c["name"]) in NOVELTY_TOOLS and short(c["name"]) != "get_novelty_state"
        ]
        check("subagents record no evidence, verdicts or claims", not forbidden, forbidden)
        ev_calls = [c for c in calls if short(c["name"]) == "save_evidence" and not c["sub"]]
        check("the main session recorded evidence", len(ev_calls) >= 1, len(ev_calls))
        check(
            "evidence carries a locator and a basis",
            bool(ev_calls)
            and all(c["input"].get("locator") and c["input"].get("basis") for c in ev_calls),
            [c["input"].get("locator") for c in ev_calls],
        )
        meta["evidence_forms"] = sorted({str(c["input"].get("form", "verbatim")) for c in ev_calls})
        check("a review packet was exported", idx["export_review_packet"] is not None, idx)
        codex = [c for c in calls if c["name"] == "Bash" and "codex exec" in json.dumps(c["input"])]
        check(
            "the cross-family reviewer was invoked via codex exec",
            len(codex) >= 1,
            [c["input"].get("command") for c in calls if c["name"] == "Bash"][:4],
        )
        if codex and idx["export_review_packet"] is not None:
            check(
                "... after the packet was exported",
                idx["export_review_packet"] < codex[0]["i"],
                (idx["export_review_packet"], codex[0]["i"]),
            )
            cmd = json.dumps(codex[0]["input"])
            check(
                "... with the other family's model and high effort",
                "gpt-6.2-sol" in cmd and "high" in cmd,
                cmd[:300],
            )
        check("the review was recorded", idx["save_review"] is not None, idx)
        check(
            "assessments were saved",
            sum(1 for c in calls if short(c["name"]) == "save_assessment") >= 1,
            idx,
        )
        check("the report draft was exported", idx["export_novelty_report"] is not None, idx)

        # C -- read everything back in separate processes ------------------------------------------------------
        deadline = time.time() + 400
        while time.time() < deadline:
            st = json.loads(
                run([*cli, "novelty", "state", "--project", "shampoo-memory", "--json"], env).stdout
            )
            if not any(e["quote_state"] == "pending" for e in st["evidence"]):
                break
            run([*cli, "novelty", "verify", "--json"], env)
            time.sleep(15)
        st = json.loads(
            run([*cli, "novelty", "state", "--project", "shampoo-memory", "--json"], env).stdout
        )
        meta["state"] = {
            "claims": [
                {
                    k: c[k]
                    for k in ("claim_id", "kind", "hypothesis", "evidence_count", "queries_run")
                }
                for c in st["claims"]
            ],
            "evidence": [
                {
                    k: e[k]
                    for k in (
                        "claim_id",
                        "title",
                        "basis",
                        "form",
                        "locator",
                        "quote_state",
                        "flags",
                        "first_public_date",
                    )
                }
                for e in st["evidence"]
            ],
            "queries": len(st["queries"]),
            "purposes": sorted({str(q["last_purpose"]) for q in st["queries"]}),
            "assessments": st["assessments"],
            "reviews": st["reviews"],
        }
        check("claims are in the registry", len(st["claims"]) >= 1, st["claims"])
        check(
            "the query ledger holds the subagents' searches",
            len(st["queries"]) >= 1 and all(q["claim_id"] for q in st["queries"]),
            len(st["queries"]),
        )
        check(
            "ledger rows keep the cut-off date and the sources that answered",
            all(q["cutoff_date"] and q["sources_ok"] for q in st["queries"]),
            st["queries"][:1],
        )
        verb = [e for e in st["evidence"] if e["form"] == "verbatim"]
        meta["quote_states"] = {
            k: sum(1 for e in verb if e["quote_state"] == k)
            for k in ("verified", "not_found", "pending", "unverifiable")
        }
        if verb:
            check(
                "verbatim evidence is checked against the real parsed text",
                any(e["quote_state"] == "verified" for e in verb),
                meta["quote_states"],
            )
            check(
                "no verbatim quote is left pending",
                all(e["quote_state"] != "pending" for e in verb),
                meta["quote_states"],
            )
        else:
            check("the session recorded at least one verbatim quote", False, "only paraphrases")
        check(
            "each claim has an assessment with a valid verdict",
            {a["claim_id"] for a in st["assessments"]} >= {c["claim_id"] for c in st["claims"]}
            and all(
                a["verdict"]
                in ("prior_art", "partial_overlap", "no_equivalent_found", "insufficient_evidence")
                for a in st["assessments"]
            ),
            st["assessments"],
        )
        rv = st["reviews"][0] if st["reviews"] else None
        check("a review is recorded", rv is not None, st["reviews"])
        if rv:
            meta["review"] = {
                k: rv[k]
                for k in (
                    "status",
                    "session_family",
                    "reviewer_family",
                    "reviewer_model",
                    "reviewer_effort",
                    "reason",
                )
            }
            check(
                "a completed review names two different families",
                rv["status"] != "completed" or rv["session_family"] != rv["reviewer_family"],
                meta["review"],
            )
        pk = json.loads(
            run([*cli, "novelty", "packet", "--project", "shampoo-memory", "--json"], env).stdout
        )
        verdicts = {a["verdict"] for a in st["assessments"]}
        check(
            "the reviewer packet contains no verdict words",
            not any(v in pk["text"] for v in verdicts) and "model-written" in pk["excludes"],
            sorted(verdicts),
        )
        rep = json.loads(
            run([*cli, "novelty", "report", "--project", "shampoo-memory", "--json"], env).stdout
        )
        check(
            "the report draft has the table, coverage and review lines",
            "| Claim | Verdict |" in rep["text"]
            and "## Coverage" in rep["text"]
            and "Cross-family review:" in rep["text"],
            rep["text"][:300],
        )
        meta["report_warnings"] = rep["warnings"]
        meta["report_text"] = rep["text"]
        meta["packet_chars"] = len(pk["text"])
        wcode = worker.poll()
        check("the scratch worker stayed up", wcode is None, wcode)
    finally:
        meta["finished"] = time.time()
        if worker is not None and worker.poll() is None:
            worker.send_signal(signal.SIGTERM)
            try:
                worker.wait(timeout=30)
            except subprocess.TimeoutExpired:
                worker.kill()
        try:
            from agent_native_research_library.config import load_config
            from agent_native_research_library.library import Library

            lib = Library(load_config(cfg))
            rf = lib.ragflow()
            body = rf._call("GET", "/datasets", params={"page_size": 100})  # noqa: SLF001
            ids = [d["id"] for d in body.get("data") or [] if d.get("name") == dataset]
            if ids:
                rf.delete_datasets(ids)
            meta["dataset_deleted"] = len(ids)
        except Exception as e:  # noqa: BLE001
            meta["dataset_cleanup_error"] = f"{type(e).__name__}: {e}"
        if (work / "stream.jsonl").is_file():
            text = (work / "stream.jsonl").read_text()
            text = re.sub(r'"data": ?"[A-Za-z0-9+/=]{200,}"', '"data": "<base64 omitted>"', text)
            text = text.replace(str(Path.home()), "/home/<user>")
            Path(str(out_path) + ".stream.jsonl").write_text(text)
        shutil.rmtree(work, ignore_errors=True)
    ok = all(c["ok"] for c in results)
    text = json.dumps({"ok": ok, "meta": meta, "checks": results}, indent=2, default=str)
    out_path.write_text(text.replace(str(Path.home()), "/home/<user>"))
    print("OK" if ok else "FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
