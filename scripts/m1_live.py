#!/usr/bin/env python3
"""M1 live check (ADR 0009) on the real pinned stack: real arXiv + RAGFlow/MinerU/SPECTER3 and a
real Claude Code session that follows the fetch receipt's ``note_request``.

    PYTHONPATH=<checkout>/src python scripts/m1_live.py reports/m1_live.json

Uses a throw-away library home and a throw-away RAGFlow dataset (``papers-m1-live-<ts>``); both
are deleted at the end. Never touches the production home. Stages and what each proves:

 1. fetch a real arXiv paper                      -> archive, receipt with ``note_request`` (needed)
 2. ``get``                                       -> first public date + per-version dates from arXiv
 3. ``claude -p`` (cheap main model) with the library MCP server, the rendered ``paper-note``
    subagent and the ``note-hint`` hook          -> fetch_paper, delegation, save_annotation
 4. a second, separate process                    -> sees the note (search + get), labelled generated
 5. ``capture-report``                            -> the paper no longer counts as "without a note"
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

SRC = Path(__file__).resolve().parents[1] / "src"
PAPER = "arxiv:1802.09568"  # Shampoo, two versions (v1 2018-02-26, v2 2018-03-02)
results: list[dict[str, Any]] = []


def check(name: str, ok: bool, detail: Any = None) -> None:
    results.append({"check": name, "ok": bool(ok), "detail": detail})
    print(("PASS " if ok else "FAIL ") + name, "" if ok else f"-> {detail}", flush=True)


def run(args: list[str], env: dict[str, str], *, input_: str | None = None, timeout: int = 900):
    return subprocess.run(  # noqa: S603
        args, capture_output=True, text=True, env=env, input=input_, timeout=timeout, check=False
    )


def claude_session(
    work: Path,
    name: str,
    cfg: Path,
    conf: Any,
    env: dict[str, str],
    prompt: str,
    *,
    hook: bool,
    policy: bool,
    model: str,
) -> dict[str, Any]:
    """One headless Claude Code session with the library MCP server and the rendered subagent."""
    from agent_native_research_library import agents_install

    proj = work / f"proj-{name}"
    (proj / ".claude" / "agents").mkdir(parents=True)
    (proj / ".claude" / "agents" / "paper-note.md").write_text(
        agents_install.render_paper_note(conf.agents)
    )
    if policy:
        shutil.copy(SRC.parent / "integrations/claude/CLAUDE.example.md", proj / "CLAUDE.md")
    mcp_cfg = work / f"mcp-{name}.json"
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
    hooks: dict[str, Any] = {}
    if hook:
        cmd = (
            f"env PYTHONPATH={SRC} {sys.executable} -m agent_native_research_library.cli note-hint"
        )
        hooks = {
            "PostToolUse": [
                {
                    "matcher": "mcp__research-library__(fetch_paper|get_ingestion_status)",
                    "hooks": [{"type": "command", "command": cmd, "timeout": 10}],
                }
            ]
        }
    settings = work / f"settings-{name}.json"
    settings.write_text(json.dumps({"hooks": hooks}))
    archive = str(Path(conf.library.home) / "archive")
    cp = subprocess.run(  # noqa: S603, S607
        [  # noqa: S607
            "claude",  # noqa: S607
            "-p",
            prompt,
            "--model",
            model,
            "--output-format",
            "stream-json",
            "--verbose",
            "--include-hook-events",
            "--mcp-config",
            str(mcp_cfg),
            "--strict-mcp-config",
            "--settings",
            str(settings),
            "--setting-sources",
            "project,local",
            "--add-dir",
            archive,
            "--allowedTools",
            "mcp__research-library__fetch_paper",
            "mcp__research-library__get_ingestion_status",
            "mcp__research-library__get_paper",
            "mcp__research-library__read_paper",
            "mcp__research-library__save_annotation",
            "Agent",
            "Read",
            "--max-budget-usd",
            "1.5",
        ],
        capture_output=True,
        text=True,
        cwd=proj,
        env=dict(os.environ),
        timeout=600,
        check=False,
    )
    (work / f"claude_stream_{name}.jsonl").write_text(cp.stdout)
    events = [json.loads(x) for x in cp.stdout.splitlines() if x.startswith("{")]
    tool_uses: list[dict[str, Any]] = []
    models: dict[str, set[str]] = {"main": set(), "subagent": set()}
    hook_events = 0
    reminder_events = 0
    for e in events:
        if e.get("type") == "system" and "hook" in str(e.get("subtype")):
            hook_events += 1
            if "no summary note" in json.dumps(e):
                reminder_events += 1
        msg = e.get("message") or {}
        sub = bool(e.get("parent_tool_use_id"))
        if e.get("type") == "assistant":
            if msg.get("model"):
                models["subagent" if sub else "main"].add(msg["model"])
            for b in msg.get("content") or []:
                if isinstance(b, dict) and b.get("type") == "tool_use":
                    tool_uses.append(
                        {"name": b["name"], "in_subagent": sub, "input": b.get("input")}
                    )
    delegated = any(
        t["name"] in ("Agent", "Task") and "paper-note" in json.dumps(t["input"]) for t in tool_uses
    )
    return {
        "name": name,
        "main_model": model,
        "hook": hook,
        "policy_text": policy,
        "exit": cp.returncode,
        "tool_calls": [(t["name"], t["in_subagent"]) for t in tool_uses],
        "models": {k: sorted(v) for k, v in models.items()},
        "delegated": delegated,
        "subagent_saved": any(
            t["name"] == "mcp__research-library__save_annotation" and t["in_subagent"]
            for t in tool_uses
        ),
        "hook_events": hook_events,
        "hook_reminder_events": reminder_events,
        "stderr_tail": cp.stderr[-300:],
    }


def main() -> int:
    out_path = Path(sys.argv[1])
    work = Path(tempfile.mkdtemp(prefix="m1live-"))
    dataset = f"papers-m1-live-{int(time.time())}"
    home = work / "home"
    cfg = work / "config.yaml"
    cfg.write_text(
        f"library:\n  home: {home}\n  journal_mode: auto\nragflow:\n  primary_dataset: {dataset}\n"
        "agents:\n  search_model: haiku\n  search_effort: medium\n"
    )
    env = dict(os.environ, PYTHONPATH=str(SRC), RESEARCH_LIBRARY_CONFIG=str(cfg))
    cli = [sys.executable, "-m", "agent_native_research_library.cli", "--config", str(cfg)]
    meta: dict[str, Any] = {"dataset": dataset, "paper": PAPER, "started": time.time()}
    try:
        # 1 -- fetch ------------------------------------------------------------------------------
        r = run(
            [*cli, "fetch", PAPER, "--wait", "--timeout", "280", "--project", "m1-live", "--json"],
            env,
        )
        receipt = json.loads(r.stdout) if r.stdout.strip().startswith("{") else {}
        check(
            "fetch succeeded",
            receipt.get("state") == "succeeded",
            r.stdout[-400:] + r.stderr[-400:],
        )
        nr = receipt.get("note_request") or {}
        check("receipt asks for a note", nr.get("needed") is True, nr)
        check(
            "note_request names the configured model",
            (nr.get("subagent") or {}).get("model") == "haiku",
            nr.get("subagent"),
        )
        check(
            "pdf_path exists",
            Path(nr.get("pdf_path", "/nonexistent")).is_file(),
            nr.get("pdf_path"),
        )
        paper_id = receipt.get("paper_id")

        # 2 -- dates --------------------------------------------------------------------------------
        g = json.loads(run([*cli, "get", paper_id, "--json"], env).stdout)
        meta["dates"] = {
            "first_public": [
                g.get("first_public_date"),
                g.get("first_public_precision"),
                g.get("first_public_source"),
            ],
            "all": g.get("dates"),
            "versions": [(v["version_label"], v.get("version_date")) for v in g["versions"]],
        }
        check(
            "first public date is arXiv v1's day",
            g.get("first_public_date") == "2018-02-26",
            meta["dates"],
        )
        vd = {v["version_label"]: (v.get("version_date") or {}).get("date") for v in g["versions"]}
        check("archived version has its own date", vd.get("v2") == "2018-03-02", vd)
        check(
            "every arXiv version date is stored",
            {d["detail"] for d in g["dates"] if d["kind"] == "arxiv_version"} >= {"v1", "v2"},
            g["dates"],
        )

        # 3 -- a real Claude Code session follows the hint ----------------------------------------------
        sys.path.insert(0, str(SRC))
        from agent_native_research_library.config import load_config

        conf = load_config(cfg)
        base_dir = work
        explicit = (
            f"Call the research-library MCP tool fetch_paper for {PAPER} (project m1-live, no wait). "
            "Then do what the receipt's note_request says if it says a note is needed. "
            "Finish with one line saying what you did."
        )
        res = claude_session(
            base_dir, "explicit", cfg, conf, env, explicit, hook=True, policy=False, model="haiku"
        )
        meta["claude"] = res
        names = [t[0] for t in res["tool_calls"]]
        check("session called fetch_paper", "mcp__research-library__fetch_paper" in names, names)
        check("session delegated to the paper-note subagent", res["delegated"], names)
        check("the subagent called save_annotation", res["subagent_saved"], names)
        check(
            "a subagent ran on a haiku model",
            any("haiku" in m for m in res["models"]["subagent"]),
            res["models"],
        )
        check(
            "hook reminder reached the session (hook event output)",
            res["hook_reminder_events"] > 0,
            res["hook_events"],
        )

        # 4 -- a second process sees the note ------------------------------------------------------------
        s = json.loads(
            run([*cli, "annotation", "search", "preconditioner", "--json"], env).stdout or "{}"
        )
        hits = s.get("hits") or []
        check("a separate process finds the note by keyword", len(hits) >= 1, s)
        if hits:
            h = hits[0]
            meta["note"] = {
                k: h[k]
                for k in ("basis", "basis_detail", "model", "agent", "generated", "revision")
            }
            meta["note"]["one_line"] = h["content"].get("one_line")
            meta["note"]["claims"] = len(h["content"].get("key_claims", []))
            check(
                "note is labelled generated with basis fulltext",
                h["generated"] and h["basis"] == "fulltext",
                meta["note"],
            )
            check("note declares a model", bool(h["model"]), h["model"])
        g2 = json.loads(run([*cli, "get", paper_id, "--json"], env).stdout)
        check(
            "get_paper lists the note under annotations",
            len(g2["annotations"]["items"]) >= 1,
            g2["annotations"]["notice"],
        )

        # 5 -- coverage report ------------------------------------------------------------------------------
        cr = json.loads(run([*cli, "capture-report", "--json"], env).stdout)
        gap = cr.get("papers_without_summary_note", {})
        check("capture-report no longer lists the paper", gap.get("count") == 0, gap)
        rc2 = json.loads(run([*cli, "fetch", PAPER, "--json"], env).stdout)
        check(
            "asking again: no second note requested",
            (rc2.get("note_request") or {}).get("needed") is False,
            rc2.get("note_request"),
        )
        # 3b -- how often does a main agent follow the hint WITHOUT being told to? (advisory by design)
        natural = (
            "Use the research-library MCP server to fetch the paper {ident} (project m1-live). "
            "When it is done, reply with one short line."
        )
        meta["variants"] = {}
        for name, ident, hook, policy in (
            ("none", "arxiv:1412.6980", False, False),
            ("hook", "arxiv:1711.05101", True, False),
            ("hook+policy", "arxiv:1502.03167", True, True),
        ):
            fr = run(
                [
                    *cli,
                    "fetch",
                    ident,
                    "--wait",
                    "--timeout",
                    "280",
                    "--project",
                    "m1-live",
                    "--json",
                ],
                env,
            )
            rcpt = json.loads(fr.stdout) if fr.stdout.strip().startswith("{") else {}
            if rcpt.get("state") != "succeeded":
                meta["variants"][name] = {
                    "skipped": "pre-fetch failed",
                    "detail": (fr.stdout + fr.stderr)[-300:],
                }
                continue
            v = claude_session(
                base_dir,
                name,
                cfg,
                conf,
                env,
                natural.format(ident=ident),
                hook=hook,
                policy=policy,
                model="sonnet",
            )
            gg = json.loads(run([*cli, "get", rcpt["paper_id"], "--json"], env).stdout)
            v["note_saved"] = len(gg["annotations"]["items"])
            meta["variants"][name] = v
            print(
                f"VARIANT {name}: delegated={v['delegated']} note_saved={v['note_saved']} hook_events={v['hook_reminder_events']}",
                flush=True,
            )
        # (variants are reported, not pass/fail: whether an agent follows an advisory hint is a measurement)
    finally:
        meta["finished"] = time.time()
        try:
            sys.path.insert(0, str(SRC))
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
        for f in work.glob("claude_stream_*.jsonl"):
            shutil.copy(
                f,
                Path(str(out_path) + "." + f.stem.replace("claude_stream_", "stream_") + ".jsonl"),
            )
        shutil.rmtree(work, ignore_errors=True)
    ok = all(c["ok"] for c in results)
    out_path.write_text(
        json.dumps({"ok": ok, "meta": meta, "checks": results}, indent=2, default=str)
    )
    print("OK" if ok else "FAILED", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
