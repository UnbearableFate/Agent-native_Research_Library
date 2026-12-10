"""Agent-authored paper notes (ADR 0009): storage, validation, basis rules, search, hint, hook."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from typer.testing import CliRunner

from agent_native_research_library import agents_install, annotations, hints, mcp_server, service
from agent_native_research_library.cli import app
from agent_native_research_library.config import AgentsConfig, Config
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.schemas import JobState, Namespace, PaperIdentifier, PaperRecord

runner = CliRunner()


def note(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "one_line": "Shampoo preconditions with Kronecker-factored statistics.",
        "problem": "Full-matrix Adagrad is too costly for tensors.",
        "main_method": "Per-mode preconditioners from gradient statistics, applied by matrix roots.",
        "key_claims": [
            {"text": "Converges for convex problems", "kind": "result", "locator": "Thm 1"},
            {"text": "Needs matrix roots", "kind": "limitation", "quote": "the p-th root"},
        ],
        "datasets_metrics": ["CIFAR-10 accuracy"],
        "limitations": "Cost of matrix roots.",
        "language": "en",
    }
    base.update(over)
    return base


def make_paper(
    lib: Library,
    ident: str = "1802.09568",
    *,
    source: str = "arxiv",
    label: str = "v1",
    archived: bool = True,
    digest: str | None = None,
    title: str = "Shampoo: Preconditioned Stochastic Tensor Optimization",
) -> tuple[str, str]:
    reg = lib.registry
    ns = Namespace.ARXIV if source == "arxiv" else Namespace.URL
    rec = PaperRecord(
        identifiers=[PaperIdentifier(namespace=ns, value=ident)],
        source=source,
        title=title,
        abstract="An abstract.",
    )
    pid = reg.upsert_paper(rec, "t").paper_id
    vid = reg.ensure_pending_version(pid, source, label, None, {})
    if archived:
        d = digest or (ident.replace(".", "").ljust(64, "a"))[:64]
        vid, _ = reg.attach_artifact(
            vid,
            digest=d,
            path="x",
            size=1,
            final_url="u",
            retrieved_at="2026-01-01T00:00:00Z",
            warnings=[],
            license_=None,
        )
    return pid, vid


def save(lib: Library, pid: str, **over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "paper_id": pid,
        "kind": "summary",
        "content": note(),
        "basis": "fulltext",
        "model": "claude-haiku-5-5",
        "agent": "paper-note",
    }
    args.update(over)
    return annotations.save_annotation(lib, **args)


def code_of(exc: pytest.ExceptionInfo[LibraryError]) -> str:
    return exc.value.code


# -- storage ------------------------------------------------------------------------------------
def test_save_is_append_only_idempotent_and_revisioned(lib: Library) -> None:
    pid, vid = make_paper(lib)
    first = save(lib, pid)
    assert first["revision"] == 1 and first["generated"] is True and first["duplicate"] is False
    assert first["version_id"] == vid  # fulltext picks the archived version

    again = save(lib, pid)
    assert again["duplicate"] is True and again["annotation_id"] == first["annotation_id"]

    changed = save(lib, pid, content=note(one_line="A different summary."))
    assert changed["revision"] == 2 and changed["duplicate"] is False

    rows = lib.registry.annotations_for_paper(pid, include_history=True)
    assert [r["revision"] for r in rows] == [1, 2]
    assert rows[1]["supersedes"] == rows[0]["annotation_id"]
    # the default view shows only the newest revision of an author
    assert [r["revision"] for r in lib.registry.annotations_for_paper(pid)] == [2]
    # another model's note coexists instead of superseding
    other = save(lib, pid, model="gpt-6.2-mini")
    assert other["revision"] == 1
    assert len(lib.registry.annotations_for_paper(pid)) == 2


def test_rows_cannot_be_marked_as_evidence(lib: Library) -> None:
    pid, _ = make_paper(lib)
    save(lib, pid)
    import sqlite3

    with lib.registry.write() as c, pytest.raises(sqlite3.IntegrityError):
        c.execute("UPDATE annotations SET generated=0")


def test_explicit_idempotency_key(lib: Library) -> None:
    pid, _ = make_paper(lib)
    a = save(lib, pid, idempotency_key="k1")
    assert save(lib, pid, idempotency_key="k1")["annotation_id"] == a["annotation_id"]
    with pytest.raises(LibraryError) as e:
        save(lib, pid, idempotency_key="k1", content=note(one_line="changed"))
    assert code_of(e) == "idempotency_conflict"


# -- validation -----------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "bad",
    [
        {"one_line": "x" * 201},
        {"problem": ""},
        {"extra_field": "no"},
        {"key_claims": [{"text": "t", "kind": "opinion"}]},
        {"key_claims": [{"text": "t", "kind": "result"}] * 13},
        {"datasets_metrics": ["d"] * 9},
        {"datasets_metrics": ["d" * 121]},
        {"key_claims": [{"text": "t", "kind": "result", "extra": 1}]},
    ],
)
def test_content_limits_are_enforced(lib: Library, bad: dict[str, Any]) -> None:
    pid, _ = make_paper(lib)
    with pytest.raises(LibraryError) as e:
        save(lib, pid, content=note(**bad))
    assert code_of(e) == "content_invalid"
    assert lib.registry.annotations_for_paper(pid) == []


def test_control_characters_are_removed(lib: Library) -> None:
    pid, _ = make_paper(lib)
    save(lib, pid, content=note(one_line="clean\x00 text\x1b[31m"))
    stored = lib.registry.annotations_for_paper(pid)[0]["content"]["one_line"]
    assert "\x00" not in stored and "\x1b" not in stored


def test_bad_arguments(lib: Library) -> None:
    pid, _ = make_paper(lib)
    with pytest.raises(LibraryError) as e:
        save(lib, pid, kind="essay")
    assert code_of(e) == "invalid_argument"
    with pytest.raises(LibraryError) as e:
        save(lib, pid, basis="vibes")
    assert code_of(e) == "invalid_argument"
    for model in ("", "haiku; rm -rf /", "x" * 100):
        with pytest.raises(LibraryError) as e:
            save(lib, pid, model=model)
        assert code_of(e) == "invalid_argument"
    with pytest.raises(LibraryError) as e:
        save(lib, "arxiv:2402.99999")  # well-formed but unknown
    assert code_of(e) == "not_found"
    with pytest.raises(LibraryError) as e:
        save(lib, "no-such-paper")  # not an identifier at all
    assert code_of(e) == "invalid_identifier"
    with pytest.raises(LibraryError) as e:
        save(lib, pid, content="not an object")  # type: ignore[arg-type]
    assert code_of(e) == "content_invalid"


# -- basis rules ------------------------------------------------------------------------------------
def test_fulltext_needs_an_archived_pdf(lib: Library) -> None:
    pid, vid = make_paper(lib, archived=False)
    with pytest.raises(LibraryError) as e:
        save(lib, pid)  # no archived version at all
    assert code_of(e) == "basis_unsupported"
    with pytest.raises(LibraryError) as e:
        save(lib, pid, version_id=vid)  # the version exists but holds no PDF
    assert code_of(e) == "basis_unsupported"
    # the honest alternatives are accepted
    assert save(lib, pid, basis="abstract")["basis"] == "abstract"
    assert save(lib, pid, basis="metadata_only", content=note(one_line="m"))["version_id"] is None


def test_version_must_belong_to_the_paper(lib: Library) -> None:
    pid, _ = make_paper(lib)
    _, other_vid = make_paper(lib, "1706.03762")
    with pytest.raises(LibraryError) as e:
        save(lib, pid, version_id=other_vid)
    assert code_of(e) == "not_found"


def test_metadata_only_note_ignores_a_version(lib: Library) -> None:
    pid, vid = make_paper(lib)
    out = save(lib, pid, basis="metadata_only", version_id=vid)
    assert out["version_id"] is None


# -- search -----------------------------------------------------------------------------------------
def test_search_finds_notes_by_keyword_and_filters(lib: Library) -> None:
    pid, _ = make_paper(lib)
    pid2, _ = make_paper(lib, "1706.03762", title="Attention Is All You Need")
    save(lib, pid, project="nl")
    save(
        lib,
        pid2,
        basis="abstract",
        project="other",
        content=note(one_line="Self-attention replaces recurrence.", main_method="Transformer."),
    )
    r = annotations.search_annotations(lib, "Kronecker")
    assert r["method"] == "fts5" and [h["paper_id"] for h in r["hits"]] == [pid]
    hit = r["hits"][0]
    assert hit["generated"] is True and hit["basis"] == "fulltext" and hit["model"]
    assert hit["paper_title"].startswith("Shampoo")
    assert "not evidence" in r["notice"]
    # a title word finds the note, filters narrow it
    assert [h["paper_id"] for h in annotations.search_annotations(lib, "Attention")["hits"]] == [
        pid2
    ]
    assert annotations.search_annotations(lib, "attention", basis="fulltext")["count"] == 0
    assert annotations.search_annotations(lib, "attention", basis="abstract")["count"] == 1
    assert annotations.search_annotations(lib, "Kronecker", project="other")["count"] == 0
    assert annotations.search_annotations(lib, "Kronecker", project="nl")["count"] == 1


def test_search_handles_japanese_and_short_terms(lib: Library) -> None:
    pid, _ = make_paper(lib, title="入れ子学習")
    save(lib, pid, content=note(one_line="入れ子構造の連続学習を提案する", language="ja"))
    ja = annotations.search_annotations(lib, "連続学習")
    assert ja["method"] == "fts5" and ja["count"] == 1
    short = annotations.search_annotations(lib, "入れ")  # two characters: trigram cannot index it
    assert short["method"] == "like" and short["count"] == 1


@pytest.mark.parametrize("query", ['"unterminated', "a AND OR NOT", "foo*", "x:y", "(", "%_"])
def test_search_syntax_is_never_interpreted(lib: Library, query: str) -> None:
    pid, _ = make_paper(lib)
    save(lib, pid)
    annotations.search_annotations(lib, query)  # must not raise an FTS syntax error


def test_superseded_revisions_are_not_returned_by_search(lib: Library) -> None:
    pid, _ = make_paper(lib)
    save(lib, pid, content=note(one_line="alpha-unique-token first revision"))
    save(lib, pid, content=note(one_line="beta-unique-token second revision"))
    assert annotations.search_annotations(lib, "alpha-unique-token")["count"] == 0
    assert annotations.search_annotations(lib, "beta-unique-token")["count"] == 1


def test_search_argument_checks(lib: Library) -> None:
    with pytest.raises(LibraryError):
        annotations.search_annotations(lib, "   ")
    with pytest.raises(LibraryError):
        annotations.search_annotations(lib, "x", kind="essay")
    with pytest.raises(LibraryError):
        annotations.search_annotations(lib, "x", basis="vibes")


def test_search_falls_back_to_like_without_fts(lib: Library) -> None:
    pid, _ = make_paper(lib)
    save(lib, pid)
    with lib.registry.write() as c:
        c.execute("DROP TABLE annotations_fts")
    r = annotations.search_annotations(lib, "Kronecker")
    assert r["method"] == "like" and r["count"] == 1
    save(lib, pid, content=note(one_line="second revision without fts"))  # saving still works
    assert annotations.search_annotations(lib, "second revision")["count"] == 1


# -- get_paper / receipts -------------------------------------------------------------------------
def test_get_paper_returns_labelled_notes_and_dates(lib: Library) -> None:
    pid, _ = make_paper(lib)
    save(lib, pid)
    p = service.get_paper(lib, pid)
    assert "not evidence" in p["annotations"]["notice"]
    (item,) = p["annotations"]["items"]
    assert item["generated"] is True and item["basis"] == "fulltext"
    assert "first_public_date" in p and "dates" in p


def test_note_request_lifecycle(lib: Library) -> None:
    pid, vid = make_paper(lib)
    req = annotations.note_request(lib, pid, vid)
    assert req is not None and req["needed"] is True
    assert req["subagent"] == {"agent": "paper-note", "model": "haiku", "effort": "medium"}
    assert req["pdf_path"].endswith(".pdf") and req["version_id"] == vid
    assert req["abstract_available"] is True
    saved = save(lib, pid)
    again = annotations.note_request(lib, pid, vid)
    assert again == {
        "needed": False,
        "reason": "note_exists",
        "annotation_id": saved["annotation_id"],
    }


def test_note_request_follows_configuration(lib: Library) -> None:
    pid, vid = make_paper(lib)
    lib.cfg.agents.search_model = "claude-sonnet-5-5"
    lib.cfg.agents.search_effort = "high"
    req = annotations.note_request(lib, pid, vid)
    assert req is not None
    assert (req["subagent"]["model"], req["subagent"]["effort"]) == ("claude-sonnet-5-5", "high")
    assert "claude-sonnet-5-5" in req["how"]
    lib.cfg.agents.notes_enabled = False
    assert annotations.note_request(lib, pid, vid) is None


def test_no_request_for_private_or_pdfless_papers(lib: Library) -> None:
    pid, vid = make_paper(lib, "private-1", source="local", label="unversioned")
    assert annotations.note_request(lib, pid, vid) == {
        "needed": False,
        "reason": "imported_private",
    }
    pid2, vid2 = make_paper(lib, "1706.03762", archived=False)
    assert annotations.note_request(lib, pid2, vid2) == {
        "needed": False,
        "reason": "no_archived_pdf",
    }
    assert annotations.note_request(lib, pid2, None) == {
        "needed": False,
        "reason": "no_archived_pdf",
    }


def test_receipt_carries_the_request_and_capture_report_the_gap(lib: Library) -> None:
    from agent_native_research_library import capture

    pid, vid = make_paper(lib)
    job, _ = lib.registry.enqueue_job(
        "fetch", "key-1", {"identifier": {"namespace": "arxiv", "value": "1802.09568"}}
    )
    assert lib.registry.lease_job("w", 60) is not None
    lib.registry.finish_job(
        job["job_id"], "w", JobState.SUCCEEDED, result={"paper_id": pid, "version_id": vid}
    )
    receipt = service.status(lib, job["job_id"])
    assert receipt["note_request"]["needed"] is True
    gap = capture.coverage_report(lib)["papers_without_summary_note"]
    assert gap["enabled"] is True and gap["count"] == 1 and gap["examples"][0]["paper_id"] == pid
    save(lib, pid)
    assert capture.coverage_report(lib)["papers_without_summary_note"]["count"] == 0
    assert service.status(lib, job["job_id"])["note_request"]["needed"] is False


# -- hook -----------------------------------------------------------------------------------------
def _event(response: Any, tool: str = "mcp__research-library__fetch_paper") -> dict[str, Any]:
    return {"tool_name": tool, "tool_response": response}


REQ = {
    "needed": True,
    "paper_id": "P1",
    "version_id": "V1",
    "pdf_path": "/archive/x.pdf",
    "subagent": {"agent": "paper-note", "model": "haiku", "effort": "medium"},
}


def test_reminder_reads_text_blocks_and_structured_responses() -> None:
    as_text = [{"type": "text", "text": json.dumps({"state": "succeeded", "note_request": REQ})}]
    for response in (as_text, {"structuredContent": {"note_request": REQ}}, {"note_request": REQ}):
        out = hints.reminder_for(_event(response))
        assert out is not None
        spec = out["hookSpecificOutput"]
        assert spec["hookEventName"] == "PostToolUse"
        assert (
            "paper_id=P1" in spec["additionalContext"]
            and "model=haiku" in spec["additionalContext"]
        )
    assert hints.reminder_for(_event(as_text, "mcp__lib__get_ingestion_status")) is not None


def test_reminder_is_silent_when_not_needed_or_unrelated() -> None:
    off = {"note_request": {"needed": False, "reason": "note_exists"}}
    assert hints.reminder_for(_event(off)) is None
    assert hints.reminder_for(_event({"state": "queued"})) is None
    assert (
        hints.reminder_for(_event({"note_request": REQ}, "mcp__research-library__search_local"))
        is None
    )
    assert hints.reminder_for({"tool_name": "Bash", "tool_response": "{}"}) is None
    assert hints.reminder_for({"tool_name": "mcp__x__fetch_paper"}) is None


def test_note_hint_command_is_fail_open() -> None:
    ok = runner.invoke(app, ["note-hint"], input=json.dumps(_event({"note_request": REQ})))
    assert ok.exit_code == 0 and "additionalContext" in ok.stdout
    for junk in ("", "not json", "[]", "null", '{"tool_name": 3}'):
        res = runner.invoke(app, ["note-hint"], input=junk)
        assert res.exit_code == 0 and res.stdout.strip() == ""


# -- install-agents -------------------------------------------------------------------------------
def test_install_agents_renders_the_configured_model(tmp_path: Path) -> None:
    agents = AgentsConfig(search_model="claude-haiku-5-5", search_effort="high")
    out = agents_install.install(agents, tmp_path / "agents")
    assert out[0]["action"] == "written"
    text = (tmp_path / "agents" / "paper-note.md").read_text()
    assert "model: claude-haiku-5-5\neffort: high\n" in text
    assert "mcp__research-library__save_annotation" in text
    assert "Bash" not in text.split("---")[1]  # least privilege: no shell, no web in `tools`
    assert agents_install.install(agents, tmp_path / "agents")[0]["action"] == "unchanged"
    changed = AgentsConfig(search_model="sonnet")
    assert agents_install.install(changed, tmp_path / "agents")[0]["action"] == "written"
    assert "model: sonnet\n" in (tmp_path / "agents" / "paper-note.md").read_text()


def test_install_agents_never_overwrites_a_foreign_file(tmp_path: Path) -> None:
    target = tmp_path / "agents"
    target.mkdir()
    mine = target / "paper-note.md"
    mine.write_text("my own agent")
    cfg = AgentsConfig()
    assert agents_install.install(cfg, target)[0]["action"].startswith("skipped")
    assert mine.read_text() == "my own agent"
    assert (
        agents_install.install(cfg, target, dry_run=True, force=True)[0]["action"] == "would write"
    )
    assert mine.read_text() == "my own agent"
    assert agents_install.install(cfg, target, force=True)[0]["action"] == "written"


def test_shipped_example_matches_the_renderer() -> None:
    shipped = Path(__file__).resolve().parents[2] / "integrations/claude/agents/paper-note.md"
    assert shipped.read_text() == agents_install.render_paper_note(Config().agents)


@pytest.mark.parametrize("bad", ["haiku; rm -rf /", "", "a b", "../x", "x" * 80])
def test_agents_config_rejects_odd_values(bad: str) -> None:
    with pytest.raises(ValueError):
        AgentsConfig(search_model=bad)
    with pytest.raises(ValueError):
        AgentsConfig(search_effort=bad)


# -- MCP ------------------------------------------------------------------------------------------
@pytest.fixture
def server(lib: Library, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(mcp_server, "_lib", lib)
    return mcp_server.mcp


async def test_mcp_tools_roundtrip(lib: Library, server) -> None:
    pid, _ = make_paper(lib)
    async with Client(server) as c:
        names = {t.name for t in await c.list_tools()}
        assert {"save_annotation", "search_annotations"} <= names
        saved = await c.call_tool(
            "save_annotation",
            {
                "paper_id": pid,
                "kind": "summary",
                "content": note(),
                "basis": "fulltext",
                "model": "claude-haiku-5-5",
            },
        )
        assert saved.data["generated"] is True and saved.data["revision"] == 1
        found = await c.call_tool("search_annotations", {"query": "Kronecker"})
        assert found.data["count"] == 1
        with pytest.raises(ToolError, match="content_invalid"):
            await c.call_tool(
                "save_annotation",
                {
                    "paper_id": pid,
                    "kind": "summary",
                    "content": {"one_line": "x"},
                    "basis": "fulltext",
                    "model": "m",
                },
            )
        with pytest.raises(ToolError, match="basis_unsupported"):
            other, _ = make_paper(lib, "1706.03762", archived=False)
            await c.call_tool(
                "save_annotation",
                {
                    "paper_id": other,
                    "kind": "summary",
                    "content": note(),
                    "basis": "fulltext",
                    "model": "m",
                },
            )


# -- CLI ---------------------------------------------------------------------------------------------
def test_annotation_cli_roundtrip(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_native_research_library import cli

    monkeypatch.setattr(cli, "_lib", lambda: lib)
    pid, _ = make_paper(lib)
    f = tmp_path / "note.json"
    f.write_text(json.dumps(note()))
    r = runner.invoke(
        app,
        [
            "annotation",
            "save",
            pid,
            "--model",
            "claude-haiku-5-5",
            "--content-file",
            str(f),
            "--json",
        ],
    )
    assert r.exit_code == 0, r.output
    assert json.loads(r.stdout)["revision"] == 1
    s = runner.invoke(app, ["annotation", "search", "Kronecker", "--json"])
    assert json.loads(s.stdout)["count"] == 1
    bad = runner.invoke(
        app,
        ["annotation", "save", pid, "--model", "m", "--content-file", "-", "--json"],
        input="{oops",
    )
    assert bad.exit_code == 1 and "content_invalid" in bad.stderr


# -- migration ----------------------------------------------------------------------------------------
def test_migration_0006_on_a_populated_registry(tmp_path: Path) -> None:
    from agent_native_research_library.registry import Registry

    path = tmp_path / "r.sqlite3"
    reg = Registry(path)
    rec = PaperRecord(
        identifiers=[PaperIdentifier(namespace=Namespace.ARXIV, value="2402.12345")],
        source="arxiv",
        title="T",
        abstract="A",
    )
    pid = reg.upsert_paper(rec, "t").paper_id
    # undo 0006 to get a registry as it was at version 5, with data in it
    with reg.write() as c:
        c.execute("DROP TABLE annotations_fts")
        c.execute("DROP TABLE annotations")
        c.execute("DROP TABLE paper_dates")
        for col in ("first_public_date", "first_public_source", "first_public_precision"):
            c.execute(f"ALTER TABLE papers DROP COLUMN {col}")
        c.execute("DELETE FROM schema_migrations WHERE version=6")
    again = Registry(path)  # re-applies 0006
    p = again.get_paper(pid)
    assert p is not None and p["title"] == "T" and p["first_public_date"] is None
    assert again.annotations_for_paper(pid) == []
    with again.read() as c:
        assert (
            c.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 8
        )  # 0001..0008: 0007 and 0008 were already there
        assert c.execute("SELECT 1 FROM sqlite_master WHERE name='annotations_fts'").fetchone()
