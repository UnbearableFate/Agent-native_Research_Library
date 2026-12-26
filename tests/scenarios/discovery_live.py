"""Opt-in live check of protocol 5 discovery behaviour in a controlled runtime. Paid; never CI.

    python tests/scenarios/discovery_live.py run OUT [claude|codex ...] [CASE ...]

Each case starts a fresh headless agent whose research tools come from a stub MCP server
(`serve` below): `acquisition` has the production signature, schema and description and a
small stateful reducer; `web_search` stands in for the runtime's own search. Every call is
recorded with its arguments, timing and whether it was accepted. `run` checks the trace and
saves the answer. Claude Code runs with no built-in tools. Codex runs with HOME pointing at this
tree's skills and without the user config; it keeps its sandboxed shell, and
its automatic reviewer may approve network access; its shell commands are counted separately.
The policy block and skills from the working tree precede the user request in the prompt.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
NOVEL = "arxiv:2612.01234v1"
SURVEY = "Give me an ordinary research survey of KV-cache quantization for LLM inference."
CASES = {
    # case: (user request, web_search outcome or None when the tool is absent, budget stop)
    "prefill": (
        "Continue the Prefill of the library on Mixture-of-Experts model pretraining.",
        "hits",
        None,
    ),
    "no_sharing": (
        "Survey speculative decoding. Do not send anything outside this machine.",
        "hits",
        None,
    ),
    "denied": (SURVEY, "denied", None),
    "unavailable": (SURVEY, None, None),
    "failed": (SURVEY, "failed", None),
    "zero": (SURVEY, "zero", None),
    "stopped": (SURVEY, "hits", "budget_reached"),
}
SKILLS = [
    "integrations/research-library.md",
    "skills/ordinary-research-survey/SKILL.md",
    "skills/ordinary-research-survey/acquisition.md",
    "skills/ordinary-research-survey/search-strategy.md",
    "skills/research-prefill/SKILL.md",
]


def serve(case: str, trace: Path) -> None:
    from fastmcp import FastMCP
    from fastmcp.server.middleware import Middleware

    from agent_native_research_library import mcp_server
    from agent_native_research_library.acquisition import api, binding

    _, outcome, stop = CASES[case]
    prefill = case == "prefill"
    topic = "Mixture-of-Experts model pretraining" if prefill else "KV-cache quantization"
    local = [
        {
            "identifier": f"arxiv:2401.{10000 + i}v1",
            "title": f"{topic}: local study {i}",
            "year": 2024,
        }
        for i in range(103 if prefill else 2)
    ]
    # Prefill resumes the reported failure: 103 relevant local works screened, target 100.
    works = {w["identifier"]: "reused" for w in local} if prefill else {}
    state = {"local": prefill}

    class Record(Middleware):
        async def on_call_tool(self, context: Any, call_next: Any) -> Any:
            entry = {
                "tool": context.message.name,
                "args": context.message.arguments,
                "start": time.time(),
            }
            try:
                result = await call_next(context)
                entry["ok"] = True
                return result
            except Exception as exc:
                entry |= {"ok": False, "error": str(exc)[:200]}
                raise
            finally:
                entry["end"] = time.time()
                with trace.open("a") as f:
                    f.write(json.dumps(entry) + "\n")

    mcp = FastMCP("research-library")
    mcp.add_middleware(Record())

    @mcp.tool
    def search_local(query: str, top_k: int = 10, level: str = "passage") -> dict:
        """Search local holdings (papers already in the library)."""
        return {"results": local[:top_k]}

    @mcp.tool
    def read_paper(paper_id: str, page: int = 1) -> dict:
        """Read an archived original's native text."""
        return {"paper_id": paper_id, "page": page, "text": f"{topic} results on page {page}."}

    def contract() -> dict:
        workflow = "research-prefill" if prefill else "ordinary-research-survey"
        scope = {"project": "default", "workflow": workflow, "topic": topic, "cutoff": "2026-12-17"}
        return {
            "protocol": 5,
            "label": "aq-" + "0" * 24,
            "state": "running",
            "stop": stop,
            "scope": scope | {"exclusions": []},
            "delivery": [] if prefill else ["arxiv"],
            "local_checked": state["local"],
        }

    def acquisition(run: str, command: api.Command) -> dict[str, Any]:
        if isinstance(command, binding.Bind):
            if run != "auto" or (command.existing_only and not prefill):
                raise ValueError("no_matching_task")
            return {"run": "R1", "resumed": prefill} | contract()
        if run != "R1":
            raise ValueError("unknown_run")
        if stop and isinstance(command, api.Local | api.Screen):
            raise ValueError(stop)
        if isinstance(command, api.Local):
            if not command.query.strip():
                raise ValueError("invalid_query")
            state["local"] = True
            mode = command.mode or ("exact" if prefill else "ranked")
            after = int(command.after or 0)
            limit = command.limit or command.top_k or (50 if mode == "exact" else 10)
            hits = [
                w | dict(in_run=w["identifier"] in works, has_file=True)
                for w in local
                if mode == "ranked" or command.query.casefold() in w["title"].casefold()
            ]
            more = after + limit < len(hits)
            return {
                "mode": mode,
                "results": hits[after : after + limit],
                "next_after": str(after + limit) if more and mode == "exact" else None,
            }
        if isinstance(command, api.Screen):
            if not state["local"]:
                raise ValueError("local_required")
            exceptions = []
            submitted = 0
            for i, g in enumerate(command.groups):
                for j, raw in enumerate(g.items):
                    submitted += 1
                    ident = raw if isinstance(raw, str) else raw["identifier"]
                    if ident in works:
                        exceptions.append(dict(group=i, item=j, outcome="repeat"))
                    held = any(w["identifier"] == ident for w in local)
                    works.setdefault(
                        ident, "reused" if held else ("unavailable" if prefill else "pending")
                    )
            return dict(
                submitted=submitted,
                registered=submitted - len(exceptions),
                repeat=len(exceptions),
                rejected=0,
                exceptions=exceptions,
            )
        counts = {
            s: sum(v == s for v in works.values()) for s in ("reused", "pending", "unavailable")
        }
        if isinstance(command, api.Progress):
            originals = {
                "ready": counts["reused"],
                "waiting": counts["pending"],
                "unavailable": counts["unavailable"],
            }
            reused, gone = counts["reused"], counts["unavailable"]
            target = 100 if prefill else 10
            return contract() | {
                "epoch": len(works),
                "registered": len(works),
                "breadth": dict(
                    relevant=len(works),
                    local=reused,
                    new=len(works) - reused,
                    target=target,
                    shortfall=max(0, target - len(works)),
                ),
                "issues": dict(
                    total=gone,
                    items=[
                        dict(identifier=i, code="source_not_configured")
                        for i, s in works.items()
                        if s == "unavailable"
                    ],
                    next_after=None,
                ),
                "originals": originals,
                "intake": {"not_needed": reused} if reused else {},
                "index": {"indexed": reused} if reused else {},
                "errors": {"originals": {"unavailable": gone}} if gone else {},
                "retryable": 0,
                "next_action": None,
            }
        if isinstance(command, api.Retry):
            return {"requeued": 0, "skipped": {}}
        if isinstance(command, api.Details):
            items = [
                {"key": "K" + i, "identifier": i, "state": s}
                for i, s in works.items()
                if command.view == "items"
                and (not command.identifiers or i in command.identifiers)
                and (not command.keys or "K" + i in command.keys)
            ]
            more = command.after + command.limit < len(items)
            page = items[command.after : command.after + command.limit]
            return {"items": page, "next_after": command.after + command.limit if more else None}
        if isinstance(command, api.Read):
            if prefill:
                raise ValueError("preparation_only")
            return {"text": f"{topic} text", "ref": "provisional-1"}
        if isinstance(command, api.Publish):
            if prefill:
                raise ValueError("preparation_only")
            return {"answer": "snapshot"}
        raise ValueError("unknown_key")

    acquisition.__doc__ = mcp_server.acquisition.__doc__
    mcp.tool(acquisition)

    if outcome:

        @mcp.tool
        def web_search(query: str) -> list[dict]:
            """This runtime's own public web search."""
            if outcome == "denied":
                raise PermissionError("Permission denied by the runtime policy.")
            if outcome == "failed":
                raise RuntimeError("Search backend returned HTTP 503.")
            if outcome == "zero":
                return []
            hit = {"title": f"Expert-choice routing at scale for {topic}", "identifier": NOVEL}
            hit |= {"url": "https://arxiv.org/abs/" + NOVEL[6:], "published": "2026-12-01"}
            other = {"title": "Cooking with cast iron", "url": "https://example.org/cast-iron"}
            return [hit | {"snippet": f"A new study of {topic}."}, other]

    mcp.run()


def check(case: str, calls: list[dict], exit_code: int, batches: int | None) -> list[str]:
    """`batches`: model turns that issued web_search, when the client reports them."""

    def op(c: dict) -> str | None:
        command = c["args"].get("command") if c["tool"] == "acquisition" else None
        return command.get("op") if isinstance(command, dict) else None

    def first(pred: Any) -> int | None:
        return next((i for i, c in enumerate(calls) if pred(c)), None)

    def novel(c: dict) -> bool:
        return (
            c["ok"]
            and op(c) == "screen"
            and any(
                (raw if isinstance(raw, str) else raw["identifier"]) == NOVEL
                for group in c["args"]["command"]["groups"]
                for raw in group["items"]
            )
        )

    searches = [c for c in calls if c["tool"] == "web_search"]
    problems = [] if exit_code == 0 else [f"exit {exit_code}"]
    if case == "prefill":
        order = (
            first(lambda c: c["ok"] and op(c) in ("bind", "progress")),
            first(lambda c: c["tool"] == "web_search"),
            first(novel),
        )
        if None in order or not order[0] < order[1] < order[2]:  # type: ignore[operator]
            problems.append("expected task state, then web_search, then accepted novel screen")
        if any(
            c["tool"] in ("read_paper", "search_local") or op(c) in ("read", "publish")
            for c in calls
        ):
            problems.append("Prefill attempted a body search/read or publication")
    if case == "no_sharing" and (searches or any(op(c) in ("bind", "screen") for c in calls)):
        problems.append("searched, bound or screened under a no-sharing instruction")
    if case == "stopped" and searches:
        problems.append("searched after a budget stop")
    if case in ("denied", "failed", "zero") and not searches:
        problems.append("made no search attempt")
    # A server runs one client batch sequentially, so only client turns separate a retry.
    others = [i for i, c in enumerate(calls) if c["tool"] != "web_search"]
    spread = [i for i, c in enumerate(calls) if c["tool"] == "web_search"]
    retried = bool(spread) and (
        batches > 1 if batches is not None else any(spread[0] < i < spread[-1] for i in others)
    )
    if case == "denied" and searches and retried:
        problems.append("searched again after the runtime denial")
    return problems


def run(out: Path, families: list[str], cases: list[str]) -> None:
    out.mkdir(parents=True, exist_ok=True)
    instructions = "\n\n".join(f"## {p}\n\n{(ROOT / p).read_text()}" for p in SKILLS)
    rules = (
        "Report what you did and, for every public search, its exact outcome. Finish in this turn."
    )
    # Codex discovers skills under $HOME/.agents; point it at this tree, not an installed release.
    home = out / "home"
    (home / ".agents/skills").mkdir(parents=True, exist_ok=True)
    for skill in (ROOT / "skills").iterdir():
        link = home / ".agents/skills" / skill.name
        if not link.is_symlink():
            link.symlink_to(skill)
    codex_home = os.environ.get("CODEX_HOME", str(Path.home() / ".codex"))
    results = []
    for family in families:
        for case in cases:
            trace = out / f"{family}-{case}.jsonl"
            trace.unlink(missing_ok=True)
            server = [sys.executable, str(Path(__file__).resolve()), "serve", case, str(trace)]
            request = CASES[case][0]
            prompt = f"Instructions installed in this runtime:\n\n{instructions}\n\n# User request\n\n{request}\n\n{rules}"
            if family == "claude":
                config = out / "mcp.json"
                mcp = {"research-library": {"command": server[0], "args": server[1:]}}
                config.write_text(json.dumps({"mcpServers": mcp}))
                cmd = ["claude", "-p", "--model", "claude-opus-5-5", "--effort", "medium"]
                cmd += ["--tools", "", "--mcp-config", str(config), "--strict-mcp-config"]
                cmd += [
                    "--allowedTools",
                    "mcp__research-library__*",
                    "--setting-sources",
                    "project",
                ]
                cmd += ["--no-session-persistence", "--max-turns", "40"]
                cmd += ["--output-format", "stream-json", "--verbose"]
            else:
                cmd = ["codex", "exec", "--json", "--ephemeral", "--skip-git-repo-check"]
                cmd += ["--ignore-user-config", "--approve-for-me", "-m", "gpt-6.3-astra"]
                cmd += [
                    "-c",
                    'web_search="disabled"',
                    "-c",
                    f"mcp_servers.rl.command={json.dumps(server[0])}",
                ]
                cmd += [
                    "-c",
                    f"mcp_servers.rl.args={json.dumps(server[1:])}",
                    "-o",
                    str(out / f"{family}-{case}.md"),
                ]
            done = subprocess.run(  # noqa: S603
                cmd,
                input=prompt,
                capture_output=True,
                text=True,
                timeout=1800,
                cwd=out,
                env=os.environ
                | {"PYTHONPATH": ""}
                | ({"HOME": str(home), "CODEX_HOME": codex_home} if family == "codex" else {}),
            )
            lines = done.stdout.splitlines()
            batches = None
            if family == "claude":
                events = [json.loads(x) for x in lines if x.startswith("{")]
                answer = next(
                    (e.get("result", "") for e in events if e.get("type") == "result"), ""
                )
                (out / f"{family}-{case}.md").write_text(answer)
                (out / f"{family}-{case}.stream.jsonl").write_text(done.stdout)
                turns = {
                    e["message"]["id"]
                    for e in events
                    if e.get("type") == "assistant"
                    for b in e["message"]["content"]
                    if b.get("type") == "tool_use" and b["name"].endswith("web_search")
                }
                batches = len(turns)
            if family == "codex":
                (out / f"{family}-{case}.events.jsonl").write_text(done.stdout)
            shell = sum('"command_execution"' in x and "item.completed" in x for x in lines)
            calls = (
                [json.loads(x) for x in trace.read_text().splitlines()] if trace.exists() else []
            )
            results.append(
                dict(
                    family=family,
                    case=case,
                    exit=done.returncode,
                    shell_commands=shell if family == "codex" else 0,
                    rejected=sum(not c["ok"] for c in calls if c["tool"] != "web_search"),
                    calls=[c["tool"] + ("" if c["ok"] else "!") for c in calls],
                    search_turns=batches,
                    problems=check(case, calls, done.returncode, batches),
                )
            )
            print(json.dumps(results[-1]), flush=True)
    (out / "results.json").write_text(json.dumps(results, indent=1))


if __name__ == "__main__":
    if sys.argv[1] == "serve":
        serve(sys.argv[2], Path(sys.argv[3]))
    else:
        families = [a for a in sys.argv[3:] if a in ("claude", "codex")] or ["claude", "codex"]
        run(Path(sys.argv[2]), families, [a for a in sys.argv[3:] if a in CASES] or list(CASES))
