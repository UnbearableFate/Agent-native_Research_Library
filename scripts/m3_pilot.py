#!/usr/bin/env python3
"""ADR 0011 phase D: the pilot (a live gate in a test library) and the refresh run.

    bash -ic '.venv/bin/python scripts/m3_pilot.py setup --tag 261210'
    bash -ic '.venv/bin/python scripts/m3_pilot.py run --tag 261210 --name pilot \
        --run-tag R261210 --run-dir docs/ideation/pilot --brief BRIEF.md'
    bash -ic '.venv/bin/python scripts/m3_pilot.py worker --tag 261210'   # after a code change
    .venv/bin/python scripts/m3_pilot.py collect --tag 261210 --out reports/m3_pilot.json
    .venv/bin/python scripts/m3_pilot.py cleanup --tag 261210 --delete-dataset

Start ``setup`` and ``run`` from a shell that read ``~/.bashrc``: the Semantic Scholar key is
exported there only, and the worker and the session's MCP server inherit it. Everything happens in
a test library under ``~/.local/share/rl-m3-tests/pilot-<tag>/`` with its own config file, home and
a dataset name never used before. The production registry is only opened read-only (to check the
name); the production home, dataset and worker are never touched.

The session is headless (``claude -p``) and loads skills and agents only from the test
repository's ``.claude/`` (``--setting-sources project,local``): ``cross-domain-ideation`` and the
vendored skills from the skill worktree, ``novelty-check-lib`` and ``research-library`` from this
checkout, and the subagents rendered for the test library. Its MCP server and the
``research-library`` command on its PATH run this checkout's code against the test config.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import sqlite3
import subprocess
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
SKILL_REPO = Path("~/agents/skill-m3").expanduser()
PROD_REGISTRY = Path("~/.local/share/research-library/registry.sqlite3").expanduser()
TESTS = Path("~/.local/share/rl-m3-tests").expanduser()
PROJECT = "m3-pilot"  # the test repository's directory name: the skill's default PROJECT
DOMAIN_LABELS = ("domain-a.modern-optimizers", "domain-b.video-world-models")


def audit_label(name: str) -> str:
    """The label a deliverable is audited under, as the skill's library.md maps it."""
    if name in ("survey_b.md", "problem_inventory.md"):
        return DOMAIN_LABELS[1]
    if name in ("survey_a.md", "survey_a_rq1.md"):
        return DOMAIN_LABELS[0]
    return PROJECT


SKILLS = {
    "cross-domain-ideation": SKILL_REPO / "cross-domain-ideation",
    "deep-research": SKILL_REPO / "vendor/supervisor-skills/deep-research",
    "creative-thinking-for-research": SKILL_REPO
    / "vendor/orchestra-ai-research-skills/creative-thinking-for-research",
    "brainstorming-research-ideas": SKILL_REPO
    / "vendor/orchestra-ai-research-skills/brainstorming-research-ideas",
    "novelty-check-lib": ROOT / "skills/novelty-check-lib",
    "research-library": ROOT / "skills/research-library",
}
# What the session may run without asking. A headless session refuses everything else, and also
# any Bash command that sets a shell variable (checked 2026-12-10).
ALLOWED = [
    "mcp__research-library",
    "Agent",
    "Task",
    "Skill",
    "Read",
    "Write",
    "Edit",
    "Glob",
    "Grep",
    "TodoWrite",
    "WebSearch",
    "WebFetch",
    "Bash(research-library:*)",
    "Bash(codex exec:*)",
    "Bash(git:*)",
    "Bash(diff:*)",
    "Bash(cd:*)",
    "Bash(mktemp:*)",
    "Bash(mkdir:*)",
    "Bash(cp:*)",
    "Bash(mv:*)",
    "Bash(ls:*)",
    "Bash(cat:*)",
    "Bash(head:*)",
    "Bash(tail:*)",
    "Bash(wc:*)",
    "Bash(grep:*)",
    "Bash(date:*)",
    "Bash(echo:*)",
    "Bash(pwd:*)",
    "Bash(basename:*)",
    "Bash(sleep:*)",
]
PROMPT = """用 cross-domain-ideation 技能完成一次运行。这是无人值守的试跑：下面的简报设了 `AUTONOMY`，\
不要向用户提问；缺的字段按技能规则从项目材料里取，仍然缺的按默认值处理并在 overview.md 里写明。

{brief}

为了记录试跑数据（这不是技能的一部分，不写进任何文件）：每一步开始和结束时各用 Bash 运行一次
`echo PILOT-STEP start 2`（把 start 换成 end、2 换成当前步骤号；步骤号 1–8，第 5 步的子步骤记为
5a–5e），原样照写，不加别的命令，也不重定向到文件。"""


def base_of(tag: str) -> Path:
    return TESTS / f"pilot-{tag}"


def state_of(tag: str) -> dict[str, Any]:
    return json.loads((base_of(tag) / "state.json").read_text())


def save_state(tag: str, st: dict[str, Any]) -> None:
    (base_of(tag) / "state.json").write_text(json.dumps(st, indent=1, default=str) + "\n")


def has_key(pid: int) -> bool | None:
    """Whether a process has a non-empty S2_API_KEY (the value is never read out)."""
    try:
        env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
    except OSError:
        return None
    return any(e.startswith(b"S2_API_KEY=") and len(e) > len(b"S2_API_KEY=") for e in env)


def cli(st: dict[str, Any], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        [
            sys.executable,
            "-m",
            "agent_native_research_library.cli",
            "--config",
            st["config"],
            *args,
        ],
        env=dict(os.environ, PYTHONPATH=str(SRC)),
        capture_output=True,
        text=True,
        check=False,
    )


def library(st: dict[str, Any]) -> Any:
    sys.path.insert(0, str(SRC))
    from agent_native_research_library.config import load_config
    from agent_native_research_library.library import Library

    return Library(load_config(Path(st["config"])))


def git_head() -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()


# -- setup ---------------------------------------------------------------------------------------
def setup(tag: str, search_model: str, search_effort: str) -> None:
    base = base_of(tag)
    if base.exists():
        raise SystemExit(f"{base} exists: choose another tag")
    if not has_key(os.getpid()):
        raise SystemExit("S2_API_KEY is not set: start this from bash -ic")
    for name, target in SKILLS.items():
        if not (target / "SKILL.md").is_file():
            raise SystemExit(f"skill {name} missing at {target}")
    dataset = f"papers-m3-pilot-{tag}"
    con = sqlite3.connect(f"file:{PROD_REGISTRY}?mode=ro", uri=True)
    try:
        if con.execute("SELECT 1 FROM datasets WHERE name=?", (dataset,)).fetchone():
            raise SystemExit(f"{dataset} is in the production registry")
    finally:
        con.close()
    base.mkdir(parents=True)
    home, cfg = base / "home", base / "config.yaml"
    cfg.write_text(
        f"library:\n  home: {home}\nragflow:\n  primary_dataset: {dataset}\n"
        f"agents:\n  search_model: {search_model}\n  search_effort: {search_effort}\n"
    )
    st: dict[str, Any] = {"tag": tag, "base": str(base), "config": str(cfg), "home": str(home)}
    st |= {"dataset": dataset, "runs": {}, "created": time.time(), "commit": git_head()}
    lib = library(st)
    if lib.ragflow().find_dataset(dataset) is not None:
        raise SystemExit(f"{dataset} exists in RAGFlow")
    from agent_native_research_library import agents_install

    repo = base / PROJECT
    (repo / ".claude" / "skills").mkdir(parents=True)
    (repo / ".claude" / "agents").mkdir()
    for name, target in SKILLS.items():
        (repo / ".claude" / "skills" / name).symlink_to(target)
    for fn, render in (
        ("paper-note.md", agents_install.render_paper_note),
        ("literature-search.md", agents_install.render_literature_search),
        ("literature-scout.md", agents_install.render_literature_scout),
    ):
        (repo / ".claude" / "agents" / fn).write_text(render(lib.cfg.agents))
    (repo / "README.md").write_text(
        "# m3-pilot\n\nTest repository of the ADR 0011 pilot (cross-domain-ideation). It holds no "
        "code and runs no experiment: the run directories under docs/ideation/ are the output.\n"
    )
    for argv in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "pilot repository"]):
        subprocess.run(["git", *argv], cwd=repo, check=True)  # noqa: S603, S607
    binp = base / "bin"
    binp.mkdir()
    (binp / "research-library").write_text(
        f"#!/bin/sh\nPYTHONPATH={SRC} exec {sys.executable} -m agent_native_research_library.cli "
        f'--config {cfg} "$@"\n'
    )
    (binp / "research-library").chmod(0o755)
    server = {
        "command": sys.executable,
        "args": ["-m", "agent_native_research_library.mcp_server"],
        "env": {"PYTHONPATH": str(SRC), "RESEARCH_LIBRARY_CONFIG": str(cfg)},
    }
    (base / "mcp.json").write_text(json.dumps({"mcpServers": {"research-library": server}}))
    (base / "settings.json").write_text("{}")
    start_worker(st)
    doc = json.loads(cli(st, "doctor", "--json").stdout)
    st |= {
        "repo": str(repo),
        "library_id": lib.registry.library_id(),
        "doctor": {c["check"]: c["level"] for c in doc["checks"]},
        "doctor_status": doc["status"],
    }
    save_state(tag, st)
    print(json.dumps(st, indent=1))


def start_worker(st: dict[str, Any]) -> None:
    """Start the test library's worker on the code checked out now, and record it in ``st``."""
    log = (Path(st["base"]) / "worker.log").open("ab")
    worker = subprocess.Popen(  # noqa: S603
        [
            sys.executable,
            *("-m", "agent_native_research_library.cli", "--config", st["config"], "worker"),
        ],
        env=dict(os.environ, PYTHONPATH=str(SRC)),
        stdout=log,
        stderr=log,
        start_new_session=True,
    )
    time.sleep(3)
    st |= {
        "worker_pid": worker.pid,
        "worker_has_key": has_key(worker.pid),
        "worker_commit": git_head(),
    }


def stop_worker(st: dict[str, Any]) -> None:
    pid = st.get("worker_pid")
    if pid and has_key(pid) is not None:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
        if st["config"].encode() in cmd:  # still our worker, not a reused pid
            os.kill(pid, signal.SIGTERM)
            for _ in range(60):
                if has_key(pid) is None:
                    return
                time.sleep(0.5)
            raise SystemExit(f"worker {pid} did not stop")


def restart_worker(tag: str) -> None:
    """Between runs: the worker imported the library's code when it started; a run on newer code
    needs a worker on that code too."""
    if not has_key(os.getpid()):
        raise SystemExit("S2_API_KEY is not set: start this from bash -ic")
    st = state_of(tag)
    stop_worker(st)
    start_worker(st)
    save_state(tag, st)
    print(json.dumps({k: st[k] for k in ("worker_pid", "worker_has_key", "worker_commit")}))


# -- run -----------------------------------------------------------------------------------------
def run(
    tag: str,
    name: str,
    brief: Path,
    model: str,
    effort: str,
    run_tag: str,
    run_dir: str,
    budget: float | None,
) -> int:
    st = state_of(tag)
    if not has_key(os.getpid()):
        raise SystemExit("S2_API_KEY is not set: start this from bash -ic")
    if not has_key(st["worker_pid"]):
        raise SystemExit("the test library's worker is not running (or has no S2_API_KEY)")
    if (st.get("worker_commit") or st["commit"]) != git_head():  # setup started the first one
        raise SystemExit("the worker runs older code: restart it (m3_pilot.py worker --tag ...)")
    base = Path(st["base"])
    out_dir = base / "runs" / name
    out_dir.mkdir(parents=True)
    prompt = PROMPT.format(brief=brief.read_text().strip(), run_dir=run_dir)
    (out_dir / "prompt.txt").write_text(prompt)
    env = dict(
        os.environ,
        PATH=f"{base / 'bin'}:{os.environ['PATH']}",
        RESEARCH_LIBRARY_CONFIG=st["config"],
    )
    argv = ["claude", "-p", prompt, "--model", model, "--effort", effort]
    argv += ["--output-format", "stream-json"]
    argv += ["--verbose", "--mcp-config", str(base / "mcp.json"), "--strict-mcp-config"]
    argv += ["--settings", str(base / "settings.json"), "--setting-sources", "project,local"]
    argv += ["--add-dir", str(Path(st["home"]) / "archive"), "--allowedTools", *ALLOWED]
    if budget:
        argv += ["--max-budget-usd", str(budget)]
    rec: dict[str, Any] = {"model": model, "effort": effort, "run_tag": run_tag, "run_dir": run_dir}
    rec |= {"commit": git_head(), "started": time.time()}
    st["runs"][name] = rec
    save_state(tag, st)
    with (out_dir / "stream.tsv").open("w") as out, (out_dir / "stderr.txt").open("w") as err:
        sess = subprocess.Popen(  # noqa: S603
            argv,
            cwd=st["repo"],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=err,
            text=True,
        )
        assert sess.stdout is not None
        for line in sess.stdout:  # each event with the time it arrived, for the per-step split
            out.write(f"{time.time():.3f}\t{line}")
            out.flush()
        sess.wait()
    rec |= {"finished": time.time(), "exit": sess.returncode}
    rec["seconds"] = round(rec["finished"] - rec["started"])
    st["runs"][name] = rec
    save_state(tag, st)
    print(json.dumps(rec, indent=1))
    return sess.returncode


# -- collect -------------------------------------------------------------------------------------
def parse_stream(path: Path) -> dict[str, Any]:
    calls: Counter[str] = Counter()
    sub_calls: Counter[str] = Counter()
    usage: list[tuple[float, str, dict[str, int]]] = []
    bash: list[str] = []
    result: dict[str, Any] = {}
    init: dict[str, Any] = {}
    models: dict[str, set[str]] = {"main": set(), "subagent": set()}
    marks: list[tuple[float, str, str]] = []
    for raw in path.read_text().splitlines():
        t_s, _, line = raw.partition("\t")
        if not line.startswith("{"):
            continue
        e = json.loads(line)
        if e.get("type") == "system" and e.get("subtype") == "init":
            init = {k: e.get(k) for k in ("model", "skills", "agents", "mcp_servers")}
        if e.get("type") == "result":
            # One result per turn: a session woken by its background tasks writes several. Cost
            # and model usage are running totals; turns, duration and denials count per result.
            prev = result
            result = {k: e.get(k) for k in ("subtype", "total_cost_usd", "modelUsage")}
            result["results"] = prev.get("results", 0) + 1
            result["is_error"] = bool(prev.get("is_error")) or bool(e.get("is_error"))
            for k in ("num_turns", "duration_ms"):
                result[k] = prev.get(k, 0) + (e.get(k) or 0)
            denials = e.get("permission_denials") or []
            result["permission_denials"] = prev.get("permission_denials", []) + denials
        if e.get("type") != "assistant":
            continue
        msg = e.get("message") or {}
        sub = bool(e.get("parent_tool_use_id"))
        model = msg.get("model") or "?"
        models["subagent" if sub else "main"].add(model)
        if msg.get("usage"):
            usage.append((float(t_s), model, msg["usage"]))
        for b in msg.get("content") or []:
            if isinstance(b, dict) and b.get("type") == "tool_use":
                (sub_calls if sub else calls)[b["name"]] += 1
                if b["name"] == "Bash":
                    cmd = str((b.get("input") or {}).get("command", ""))
                    bash.append(cmd[:300])
                    m = _MARK.match(cmd)
                    if m and not sub:
                        marks.append((float(t_s), m[1], m[2]))
    return {
        "init": init,
        "result": result,
        "models": {k: sorted(v) for k, v in models.items()},
        "tool_calls_main": dict(calls.most_common()),
        "tool_calls_subagents": dict(sub_calls.most_common()),
        "bash": bash,
        "usage": usage,
        "marks": marks,
    }


_WEIGHTS = {  # relative price of each token kind, to spread a model's cost over the steps
    "input_tokens": 1.0,
    "cache_creation_input_tokens": 1.25,
    "cache_read_input_tokens": 0.1,
    "output_tokens": 5.0,
}


_MARK = re.compile(r"^\s*echo\s+PILOT-STEP\s+(start|end)\s+(\S+)\s*$")


def per_step(stream: dict[str, Any]) -> list[dict[str, Any]]:
    """Wall clock per step from the session's step marks (``echo PILOT-STEP start 2`` calls, timed
    by the stream), and an estimated cost: each model's reported cost spread over its messages by
    weighted tokens. A step marked twice keeps its first start and its last end."""
    marks: dict[str, dict[str, float]] = defaultdict(dict)
    for t, kind, step in stream["marks"]:
        if kind == "start":
            marks[step].setdefault("start", t)
        else:
            marks[step]["end"] = t

    def weight(u: dict[str, int]) -> float:
        return sum(u.get(k, 0) * w for k, w in _WEIGHTS.items())

    total: dict[str, float] = defaultdict(float)
    for _, model, u in stream["usage"]:
        total[model] += weight(u)
    cost = {
        m: (v or {}).get("costUSD", 0.0)
        for m, v in (stream["result"].get("modelUsage") or {}).items()
    }
    out = []
    for step, m in sorted(marks.items(), key=lambda kv: kv[1].get("start", 0.0)):
        a, b = m.get("start"), m.get("end")
        row: dict[str, Any] = {"step": step, "seconds": round(b - a) if a and b else None}
        if a and b:
            est = sum(
                cost.get(model, 0.0) * weight(u) / total[model]
                for t, model, u in stream["usage"]
                if a <= t <= b and total[model]
            )
            row["cost_usd_estimate"] = round(est, 3)
            row["messages"] = sum(1 for t, _, _ in stream["usage"] if a <= t <= b)
        out.append(row)
    return out


def collect(tag: str, out_path: Path) -> int:
    st = state_of(tag)
    lib = library(st)
    from agent_native_research_library import dossiers, novelty, service

    checks: list[dict[str, Any]] = []

    def check(name: str, ok: bool, detail: Any = None) -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})
        print(("PASS " if ok else "FAIL ") + name, flush=True)

    runs: dict[str, Any] = {}
    for name, rec in st["runs"].items():
        stream = parse_stream(Path(st["base"]) / "runs" / name / "stream.tsv")
        run_dir = Path(st["repo"]) / rec["run_dir"]
        files = sorted(
            p for p in run_dir.glob("*.md") if not p.name.startswith("problem_inventory.r")
        )
        audit: dict[str, Any] = {"strict_problems": 0, "files": [], "error": None}
        for label in sorted({audit_label(p.name) for p in files}):
            group = [str(p) for p in files if audit_label(p.name) == label]
            res = cli(st, "audit", *group, "--project", label, "--json")
            if not res.stdout.strip():
                audit["error"] = (audit["error"] or "") + res.stderr[-500:]
                continue
            part = json.loads(res.stdout)
            audit["strict_problems"] += part.get("strict_problems") or 0
            audit["files"] += part.get("files", [])
        runs[name] = {
            **rec,
            "session": {k: v for k, v in stream.items() if k not in ("usage", "bash")},
            "bash_commands": stream["bash"],
            "steps": per_step(stream),
            "deliverables": [p.name for p in files],
            "audit": {
                "strict_problems": audit.get("strict_problems"),
                "files": {
                    Path(f["file"]).name: f["summary"]
                    for f in audit.get("files", [])
                    if "file" in f
                },
                "error": audit.get("error"),
            },
        }
    state = novelty.get_novelty_state(lib, PROJECT)
    proposals = [p for p in state.get("proposals") or [] if p["proposal_id"]]
    ledger = {
        lab: service.get_search_ledger(lib, lab, summary=True)["summary"]
        for lab in (PROJECT, *DOMAIN_LABELS)
    }
    with lib.registry.read() as c:
        papers = {
            "papers": c.execute("SELECT COUNT(*) FROM papers").fetchone()[0],
            "archived_versions": c.execute(
                "SELECT COUNT(*) FROM versions WHERE digest IS NOT NULL"
            ).fetchone()[0],
            "index_documents": dict(
                c.execute("SELECT state, COUNT(*) FROM index_documents GROUP BY state").fetchall()
            ),
            "jobs": dict(c.execute("SELECT state, COUNT(*) FROM jobs GROUP BY state").fetchall()),
            "read_paper_reads": c.execute(
                "SELECT COUNT(*) FROM observations WHERE action='read' AND version_id IS NOT NULL"
            ).fetchone()[0],
        }
        sources: dict[str, Counter[str]] = defaultdict(Counter)
        for (sj,) in c.execute("SELECT sources_json FROM search_runs WHERE mode='online'"):
            for s in json.loads(sj):
                sources[s.get("source", "?")][s.get("status", "?")] += 1
    s2 = sources.get("semantic_scholar", Counter())
    inventory: dict[str, Any]
    try:
        d = dossiers.get_dossier(lib, DOMAIN_LABELS[1], "problem_inventory")
        inventory = {k: d.get(k) for k in ("revision", "confirmed", "cutoff_date", "revisions")}
        inventory |= {"audit_now": d.get("audit_now"), "staleness": d.get("staleness")}
    except Exception as e:  # noqa: BLE001 - reported, not raised
        inventory = {"error": str(e)}

    # -- the phase D gate (ADR 0011, "Phases and gates") --
    pilot = st["runs"].get("pilot")
    if pilot:
        mine = [p for p in proposals if p["proposal_id"].startswith(f"{pilot['run_tag']}-")]
        check(
            "pilot: at least two proposals, each with its own claims and a completed review",
            len(mine) >= 2 and all(p["claims"] and p["review"] == "completed" for p in mine),
            mine,
        )
        check(
            "pilot: no claim id collides across proposals",
            all(cid.startswith(f"{p['proposal_id']}.") for p in mine for cid in p["claim_ids"]),
        )
        report = Path(st["repo"]) / pilot["run_dir"] / "claims_and_prior_work.md"
        text = report.read_text() if report.is_file() else ""
        check(
            "pilot: the report covers every proposal",
            bool(mine) and all(p["proposal_id"] in text for p in mine),
        )
    for name, r in runs.items():
        check(
            f"{name}: the audit is clean on every deliverable",
            r["audit"]["strict_problems"] == 0 and bool(r["deliverables"]),
            r["audit"],
        )
    tasks = {lab: ledger[lab]["tasks"] for lab in DOMAIN_LABELS}
    check(
        "the ledger shows each task's sources",
        bool(tasks[DOMAIN_LABELS[1]]) and all(t["sources"] for ts in tasks.values() for t in ts),
        {lab: [t["task"] for t in ts] for lab, ts in tasks.items()},
    )
    check(
        "the problem inventory is a dossier revision with its audit facts",
        "revision" in inventory and inventory.get("audit_now") is not None,
        {k: inventory.get(k) for k in ("revision", "confirmed", "cutoff_date", "error")},
    )
    refresh = st["runs"].get("refresh")
    if refresh:
        revs = inventory.get("revisions") or []
        check(
            "refresh: saved the next revision of the problem inventory with a later cut-off",
            len(revs) >= 2 and revs[-1]["cutoff_date"] > revs[-2]["cutoff_date"],
            revs,
        )
        bash = runs["refresh"]["bash_commands"]
        check(
            "refresh: compared the new inventory with the saved one",
            any("dossier export" in b for b in bash) and any(b.startswith("diff") for b in bash),
            [b for b in bash if "dossier" in b or b.startswith("diff")],
        )
    report_out = {
        "gate": "m3-phase-d-pilot",
        "ok": all(c["ok"] for c in checks),
        "state": st,
        "runs": runs,
        "searches_by_source_status": {k: dict(v) for k, v in sources.items()},
        "semantic_scholar_answer_rate": round(s2["ok"] / sum(s2.values()), 3) if s2 else None,
        "papers": papers,
        "ledger_summary": ledger,
        "proposals": proposals,
        "problem_inventory": inventory,
        "checks": checks,
    }
    out_path.write_text(json.dumps(report_out, indent=1, default=str, ensure_ascii=False) + "\n")
    print(
        ("OK " if report_out["ok"] else "FAILED ") + f"{sum(c['ok'] for c in checks)}/{len(checks)}"
    )
    return 0 if report_out["ok"] else 1


# -- cleanup -------------------------------------------------------------------------------------
def cleanup(tag: str, delete_dataset: bool) -> None:
    st = state_of(tag)
    stop_worker(st)
    if delete_dataset:
        lib = library(st)
        row = lib.registry.get_dataset(st["dataset"])
        if row:
            lib.ragflow().delete_datasets([row["ragflow_id"]])
        st["dataset_deleted"] = lib.ragflow().find_dataset(st["dataset"]) is None
    st["cleaned"] = time.time()
    save_state(tag, st)
    print(json.dumps({k: st.get(k) for k in ("dataset", "dataset_deleted", "cleaned")}))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    parsers = {c: sub.add_parser(c) for c in ("setup", "worker", "run", "collect", "cleanup")}
    for p in parsers.values():
        p.add_argument("--tag", required=True)
    parsers["setup"].add_argument("--search-model", default="haiku")
    parsers["setup"].add_argument("--search-effort", default="xhigh")  # owner, 2026-12-10
    r = parsers["run"]
    r.add_argument("--name", required=True, choices=["pilot", "refresh"])
    r.add_argument("--brief", type=Path, required=True)
    r.add_argument("--model", default="sonnet")  # owner, 2026-12-10: sonnet at xhigh
    r.add_argument("--effort", default="xhigh")
    r.add_argument("--run-tag", required=True)
    r.add_argument("--run-dir", required=True, help="relative to the test repository")
    r.add_argument("--budget", type=float)
    parsers["collect"].add_argument("--out", type=Path, required=True)
    parsers["cleanup"].add_argument("--delete-dataset", action="store_true")
    a = ap.parse_args()
    if a.cmd == "setup":
        setup(a.tag, a.search_model, a.search_effort)
        return 0
    if a.cmd == "worker":
        restart_worker(a.tag)
        return 0
    if a.cmd == "run":
        return run(a.tag, a.name, a.brief, a.model, a.effort, a.run_tag, a.run_dir, a.budget)
    if a.cmd == "collect":
        return collect(a.tag, a.out)
    cleanup(a.tag, a.delete_dataset)
    return 0


if __name__ == "__main__":
    sys.exit(main())
