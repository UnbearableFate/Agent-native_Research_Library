from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from agent_native_research_library import capture, cli, service
from agent_native_research_library.library import Library

runner = CliRunner()


def ev(tool: str, tin: dict, tresp: object = None, use: str = "toolu_1", sid: str = "s1") -> dict:
    return {
        "session_id": sid,
        "hook_event_name": "PostToolUse",
        "tool_name": tool,
        "tool_use_id": use,
        "tool_input": tin,
        "tool_response": tresp,
    }


def jobs(lib: Library) -> int:
    with lib.registry.read() as c:
        return c.execute("SELECT COUNT(*) FROM jobs WHERE type='fetch'").fetchone()[0]


def test_webfetch_of_paper_url_is_recorded_once_and_enqueued(lib: Library) -> None:
    e = ev("WebFetch", {"url": "https://arxiv.org/abs/2402.12345v2", "prompt": "summarise"})
    first = capture.capture_event(lib, e, agent="claude-code")
    again = capture.capture_event(lib, e, agent="claude-code")  # replayed event
    assert first["status"] == "captured" and first["enqueued"] == 1
    assert again["status"] == "duplicate" and again["enqueued"] == 0
    assert jobs(lib) == 1
    with lib.registry.read() as c:
        rows = c.execute("SELECT action, read_scope FROM observations").fetchall()
    assert [tuple(r) for r in rows] == [("fetched", "unknown")]  # never 'read'


def test_websearch_results_are_discovered_not_enqueued(lib: Library) -> None:
    resp = {
        "results": [
            {"title": "Shampoo", "url": "https://arxiv.org/abs/1802.09568"},
            {"title": "blog", "url": "https://example.com/post"},
            {"title": "doi", "content": "see https://doi.org/10.1145/3292500.3330701 for details"},
        ]
    }
    out = capture.capture_event(
        lib, ev("WebSearch", {"query": "shampoo"}, resp), agent="claude-code"
    )
    assert out["status"] == "captured" and out["discovered"] == 2 and out["enqueued"] == 0
    assert jobs(lib) == 0  # search results are never bulk-downloaded
    plain = capture.capture_event(
        lib,
        ev("WebSearch", {"query": "q"}, "Results: arXiv:2305.14342v4 and nothing else", use="t2"),
        agent="claude-code",
    )
    assert plain["discovered"] == 1


def test_own_gateway_other_tools_and_non_paper_urls_are_ignored(lib: Library) -> None:
    cases = [
        ev("mcp__research-library__fetch_paper", {"identifier_or_url": "arxiv:2402.12345"}),
        ev("Bash", {"command": "curl https://arxiv.org/pdf/2402.12345"}, use="b"),
        ev("WebFetch", {"url": "https://example.com/blog"}, use="w"),
        ev("WebFetch", {"url": "file:///etc/passwd"}, use="w2"),
        ev("WebSearch", {"query": "x"}, {"results": []}, use="s"),
    ]
    outs = [capture.capture_event(lib, c, agent="claude-code") for c in cases]
    assert [o["status"] for o in outs] == ["ignored"] * 5
    assert outs[0]["reason"] == "own_gateway" and jobs(lib) == 0


def test_hostile_payloads_do_not_crash_or_execute(lib: Library) -> None:
    evil = ev(
        "WebSearch",
        {"query": "q"},
        {
            "results": [
                {
                    "url": "https://arxiv.org/abs/" + "9" * 5000,
                    "content": "$(touch /tmp/pwned) `id`",
                }
            ]
        },
    )
    out = capture.capture_event(lib, evil, agent="claude-code")
    assert out["status"] in ("ignored", "captured")
    capture.capture_event(lib, {"tool_name": None, "tool_input": 7}, agent="x")  # malformed shape
    capture.capture_event(lib, ev("WebSearch", {}, {"deep": [[[[{"url": 5}]]]]}), agent="x")


def test_event_id_is_stable_distinct_per_agent_and_call() -> None:
    a = capture.event_id_for("claude-code", ev("WebFetch", {}, use="u1"))
    assert a == capture.event_id_for("claude-code", ev("WebFetch", {}, use="u1"))
    assert a != capture.event_id_for("codex", ev("WebFetch", {}, use="u1"))
    assert a != capture.event_id_for("claude-code", ev("WebFetch", {}, use="u2"))
    no_id = {"tool_name": "WebFetch", "tool_input": {"url": "https://arxiv.org/abs/1802.09568"}}
    assert capture.event_id_for("c", no_id) == capture.event_id_for("c", dict(no_id))


def test_capture_never_stores_raw_output_or_prompts(lib: Library) -> None:
    secret = "SECRET-PROMPT-TEXT-12345"
    e = ev("WebFetch", {"url": "https://arxiv.org/abs/2402.12345", "prompt": secret}, secret)
    capture.capture_event(lib, e, agent="claude-code")
    blob = (lib.cfg.logs_dir / "capture.jsonl").read_text()
    with lib.registry.read() as c:
        blob += json.dumps([dict(r) for r in c.execute("SELECT * FROM observations")], default=str)
        blob += json.dumps([dict(r) for r in c.execute("SELECT * FROM jobs")], default=str)
    assert secret not in blob


def test_failure_is_reported_and_logged_not_raised(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*a: object, **k: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(service, "record_access", boom)
    out = capture.capture_event(
        lib, ev("WebFetch", {"url": "https://arxiv.org/abs/2402.12345"}), agent="claude-code"
    )
    assert out["status"] == "failed"
    rep = capture.coverage_report(lib)
    assert rep["failed"] and "unobservable_paths" in rep and "not universal" in rep["claim"]


def test_reconcile_records_citations_without_upgrading_read_scope(lib: Library) -> None:
    text = (
        "References\n[1] Gupta et al. Shampoo. arXiv:1802.09568\n"
        "[2] https://doi.org/10.1145/3292500.3330701\n[3] https://arxiv.org/abs/1802.09568v2\n"
    )
    r1 = capture.reconcile_report(lib, text, agent="codex", task_id="t1")
    r2 = capture.reconcile_report(lib, text, agent="codex", task_id="t1")
    assert r1["identifiers"] == 2 and r1["newly_recorded"] == 2
    assert r2["newly_recorded"] == 0  # replaying the same report is idempotent
    with lib.registry.read() as c:
        scopes = {tuple(r) for r in c.execute("SELECT action, read_scope FROM observations")}
    assert scopes == {("cited", "unknown")}


def test_cli_hook_entrypoint_exit_codes(lib: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    good = json.dumps(ev("WebFetch", {"url": "https://arxiv.org/abs/2402.12345"}))
    assert runner.invoke(cli.app, ["capture", "--agent", "claude-code"], input=good).exit_code == 0
    assert runner.invoke(cli.app, ["capture"], input="not json").exit_code == 1  # explicit warning
    rep = runner.invoke(cli.app, ["capture-report", "--json"])
    assert rep.exit_code == 0 and json.loads(rep.stdout)["events_logged"] == 1
