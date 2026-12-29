"""Agent-authored paper notes (ADR 0009): storage, validation, basis rules, search, hint, hook."""

from __future__ import annotations

import json
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError
from typer.testing import CliRunner

from agent_native_research_library import annotations, mcp_server, service
from agent_native_research_library.cli import app
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.schemas import Namespace, PaperIdentifier, PaperRecord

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


@pytest.mark.parametrize(
    "first,second", [("metadata_only", "fulltext"), ("fulltext", "metadata_only")]
)
def test_explicit_key_cannot_change_evidence(lib: Library, first: str, second: str) -> None:
    pid, _ = make_paper(lib)
    original = save(lib, pid, idempotency_key="key", basis=first)
    for change in ({"basis": second}, {"basis": first, "model": "another-model"}):
        with pytest.raises(LibraryError) as exc:
            save(lib, pid, idempotency_key="key", **change)
        assert code_of(exc) == "idempotency_conflict"
    assert save(lib, pid, idempotency_key="key", basis=first) == {**original, "duplicate": True}


def test_unpinned_note_retry_keeps_original_artifact(lib: Library) -> None:
    pid, first = make_paper(lib)
    original = save(lib, pid, idempotency_key="key")
    _, second = make_paper(lib, label="v2", digest="b" * 64)
    assert first != second and original["version_id"] == first
    assert save(lib, pid, idempotency_key="key") == {**original, "duplicate": True}
    with pytest.raises(LibraryError) as exc:
        save(lib, pid, idempotency_key="key", version_id=second)
    assert code_of(exc) == "idempotency_conflict"


def test_revising_claim_sources_preserves_the_old_attribution(lib: Library) -> None:
    pid, _ = make_paper(lib)
    first = [{"source_url": "https://example.org/a", "locator": "Table 1"}]
    second = [{"source_url": "https://example.org/b", "locator": "Fig 2"}]
    save(lib, pid, evidence_origins=first)
    assert save(lib, pid, evidence_origins=second)["revision"] == 2
    assert save(lib, pid, evidence_origins=first)["revision"] == 3
    revisions = lib.registry.annotations_for_paper(pid, include_history=True)
    assert [r["evidence_origins"] for r in revisions] == [first, second, first]
    save(lib, pid, evidence_origins=first, idempotency_key="fixed")
    with pytest.raises(LibraryError) as e:
        save(lib, pid, evidence_origins=second, idempotency_key="fixed")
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


# -- hook -----------------------------------------------------------------------------------------


# -- install-agents -------------------------------------------------------------------------------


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
    again = Registry(path, upgrade=nullcontext)  # re-applies 0006
    p = again.get_paper(pid)
    assert p is not None and p["title"] == "T" and p["first_public_date"] is None
    assert again.annotations_for_paper(pid) == []
    with again.read() as c:
        assert (
            c.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == 18
        )  # 0001..0009: 0007 to 0009 were already there
        assert c.execute("SELECT 1 FROM sqlite_master WHERE name='annotations_fts'").fetchone()
