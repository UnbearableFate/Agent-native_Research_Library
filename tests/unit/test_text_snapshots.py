import contextlib
import sqlite3
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from agent_native_research_library import (
    maintenance,
    quotes,
    retrieval,
    service,
    survey_intake,
    text_index,
)
from agent_native_research_library.config import Config
from agent_native_research_library.export.pdfs import _pick_version
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.schemas import PaperDate
from agent_native_research_library.worker import Worker
from tests.conftest import FakeRagflow, make_pdf


def import_snapshot(
    lib: Library,
    folder: Path,
    content: str,
    revision: str,
    url: str = "https://example.org/implementation",
) -> tuple[str, str]:
    folder.mkdir(exist_ok=True)
    lib.cfg.library.import_dirs = [folder]
    path = folder / "doc.md"
    path.write_text(content)
    response = survey_intake.submit_survey(
        lib,
        revision,
        "survey",
        [
            {
                "item_id": "readme",
                "source_kind": "web_doc",
                "source_url": url,
                "version_label": revision,
                "path": str(path),
                "media_type": "text/markdown",
            }
        ],
    )
    assert response["items"][0]["status"] == "accepted"
    path.unlink()
    rows = Worker(lib).run_until([response["items"][0]["job_id"]], timeout_s=5)
    job = next(iter(rows.values()))
    assert job and job["state"] == "succeeded", job
    return job["result"]["paper_id"], job["result"]["version_id"]


@pytest.mark.parametrize("use_fts", [True, False], ids=["fts", "literal-fallback"])
def test_snapshot_locator_survives_update_backup_and_rebuild(
    lib: Library, fake_rf: FakeRagflow, tmp_path: Path, use_fts: bool
) -> None:
    if not use_fts:
        with lib.registry.write() as c:
            c.execute("DROP TABLE IF EXISTS text_passages_fts")
    original = "# README\n\noptimizer_state_dtype reduces memory.\n可以降低显存占用。\n"
    pid, vid = import_snapshot(lib, tmp_path / "inbox", original, "previous")
    import_snapshot(lib, tmp_path / "inbox", "Renamed the option to opt_dtype.\n", "current")
    assert retrieval.read_paper(lib, pid)["version_label"] == "current"
    for query, line in (("optimizer_state_dtype", 3), ("什么条件下能降低显存占用？", 4)):
        [hit] = retrieval.search_local(
            lib, query, filters={"project": "survey", "source_kind": "web_doc"}
        )["results"]
        assert (hit["version_id"], hit["line_start"], hit["line_end"]) == (vid, line, line)
        read = retrieval.read_paper(lib, pid, version_id=vid, line_start=line, line_end=line)
        assert read["text"].strip() == hit["text"] and read["read_scope"] == "sections"
    assert (
        retrieval.search_local(lib, "optimizer_state_dtype", filters={"source_kind": "repo_doc"})[
            "results"
        ]
        == []
    )
    assert (
        retrieval.search_local(lib, "optimizer_state_dtype", filters={"project": "different"})[
            "results"
        ]
        == []
    )
    with pytest.raises(LibraryError, match="one-based"):
        retrieval.read_paper(lib, pid, version_id=vid, line_start=0)
    state, info = quotes.check_in_version(
        quotes.IndexCache(lib), vid, "optimizer_state_dtype reduces memory.", None
    )
    assert state == "verified" and info["lines_found"] == [3]
    assert _pick_version(service.get_paper(lib, pid)) is None
    saved = maintenance.backup(lib, tmp_path / "backups", include_archive=True)
    new_home = tmp_path / "restored"
    maintenance.restore(Path(saved["path"]), new_home)
    restored = Library(Config.model_validate({"library": {"home": new_home}}), ragflow=fake_rf)
    assert retrieval.read_paper(restored, pid, version_id=vid)["text"] == original
    assert maintenance.verify_archive(restored)["ok"]
    with restored.registry.write() as c:
        if c.execute("SELECT 1 FROM sqlite_master WHERE name='text_passages_fts'").fetchone():
            c.execute("DELETE FROM text_passages_fts")
            c.execute("DELETE FROM text_passages WHERE version_id=?", (vid,))
        else:
            c.execute("DELETE FROM text_passages")
    report = maintenance.reindex(restored)
    assert report["text_rebuilt"] == 2 and report["newly_queued"] == 0
    assert retrieval.search_local(restored, "opt_dtype")["results"][0]["version_label"] == "current"
    assert (fake_rf.upload_calls, fake_rf.parse_calls) == (0, 0)


def test_restore_resumes_an_accepted_snapshot_before_worker_import(
    lib: Library, tmp_path: Path
) -> None:
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    source = inbox / "posted.md"
    source.write_text("A pending snapshot has durable content.")
    item = {
        "item_id": "post",
        "source_url": "https://example.org/post",
        "source_kind": "blog",
        "media_type": "text/markdown",
        "path": str(source),
    }
    receipt = survey_intake.submit_survey(lib, "pending", "survey", [item])["items"][0]
    source.unlink()
    assert receipt["status"] == "accepted"
    saved = maintenance.backup(lib, tmp_path / "backups", include_archive=True)
    new_home = tmp_path / "restored"
    maintenance.restore(Path(saved["path"]), new_home)
    restored = Library(Config.model_validate({"library": {"home": new_home}}))
    job = Worker(restored).run_until([receipt["job_id"]], timeout_s=5)[receipt["job_id"]]
    assert job["state"] == "succeeded", job
    assert (
        retrieval.read_paper(restored, job["result"]["paper_id"])["text"]
        == "A pending snapshot has durable content."
    )


def test_mixed_results_survive_pdf_service_outage(
    lib: Library, fake_rf: FakeRagflow, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, _ = import_snapshot(
        lib, tmp_path / "inbox", "optimizer_state_dtype from an independent text source", "r1"
    )
    paper = tmp_path / "inbox" / "paper.pdf"
    paper.write_bytes(make_pdf())
    result = service.import_pdf(lib, str(paper), project="survey")
    rows = Worker(lib).run_until([result["index_job_id"]], timeout_s=10)
    assert rows[result["index_job_id"]]["state"] == "succeeded"
    doc = next(iter(fake_rf.docs))
    fake_rf.retrieve_results = [
        {
            "id": "source-chunk",
            "document_id": doc,
            "content": "PDF optimizer_state_dtype",
            "positions": [[2, 0, 0, 0, 0]],
        }
    ]
    hits = retrieval.search_local(lib, "optimizer_state_dtype")["results"]
    assert {r["source_kind"] for r in hits} == {"paper", "web_doc"}

    def down(*args, **kwargs):
        raise RagflowError("offline", retryable=True)

    monkeypatch.setattr(fake_rf, "retrieve", down)
    result = retrieval.search_local(lib, "optimizer_state_dtype", filters={"project": "survey"})
    assert [r["paper_id"] for r in result["results"]] == [pid]
    assert result["legs"]["dense"]["status"] == "error"


def test_a_long_text_does_not_hide_the_others(lib: Library, tmp_path: Path) -> None:
    """Passages of one snapshot are capped, and a cut-off removes papers before the limit."""
    ids = {}
    for name, body in {
        "long": "\n".join(f"The optimizer state of layer {n} is large." for n in range(400)),
        "short": "We compress the optimizer state by half.",
    }.items():
        url = f"https://example.org/{name}"
        ids[name], _ = import_snapshot(lib, tmp_path / "inbox", body, name, url)
    found = retrieval.search_local(lib, "What is the optimizer state?", level="paper", top_k=5)
    assert {r["paper_id"] for r in found["results"]} == set(ids.values())
    for name, day in (("short", "2020-01-01"), ("long", "2026-01-01")):
        lib.registry.record_dates(ids[name], "test", [PaperDate(kind="preprint_v1", value=day)])
    early = retrieval.search_local(
        lib, "optimizer state", filters={"cutoff": "2021-01-01"}, top_k=1
    )
    assert [r["paper_id"] for r in early["results"]] == [ids["short"]]


def unfinished(lib: Library, vid: str) -> None:
    """As an import leaves a snapshot that was stopped before its index was complete."""
    with lib.registry.write() as c:
        c.execute("UPDATE versions SET state='archived' WHERE version_id=?", (vid,))


def test_a_text_is_indexed_in_short_transactions(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(text_index, "BATCH", 3)
    held = []
    monkeypatch.setattr(
        text_index.time, "sleep", lambda s: held.append(lib.registry.set_meta("other", str(s)))
    )
    lines = [f"line number {n} about optimizers" for n in range(7)]
    _, vid = import_snapshot(lib, tmp_path / "inbox", "\n".join(lines), "one")
    assert len(held) == 2  # another writer had its turn between the parts
    with lib.registry.read() as c:
        rows = c.execute(
            "SELECT line_number, body FROM text_passages WHERE version_id=? ORDER BY id", (vid,)
        ).fetchall()
    assert [tuple(r) for r in rows] == list(enumerate(lines, 1))


def test_a_half_indexed_text_is_not_searched_and_starts_over(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = "\n".join(f"line number {n} about optimizers" for n in range(7))
    pid, vid = import_snapshot(lib, tmp_path / "inbox", text, "one")
    monkeypatch.setattr(text_index, "BATCH", 3)

    def killed(s: float) -> None:
        raise KeyboardInterrupt

    unfinished(lib, vid)
    with monkeypatch.context() as patch:
        patch.setattr(text_index.time, "sleep", killed)
        with pytest.raises(KeyboardInterrupt):
            text_index.index_version(lib, vid)
    assert lib.registry.get_version(vid)["state"] == "archived"
    assert vid in [r["version_id"] for r in text_index.missing_versions(lib)]
    assert text_index.matches(lib, ["optimizers"], {}, 5, per_version=3) == ([], "fts5")
    with lib.registry.read() as c:
        assert c.execute("SELECT count(*) FROM text_passages").fetchone()[0] == 3
        assert not text_index.in_scope(c, {})
    with monkeypatch.context() as m:
        m.setattr(text_index, "has_table", lambda c, name: False)
        assert text_index.matches(lib, ["optimizers"], {}, 5, per_version=3) == ([], "literal")
    text_index.index_version(lib, vid)
    assert [r["paper_id"] for r in retrieval.search_local(lib, "optimizers")["results"]][0] == pid
    with lib.registry.read() as c:
        assert c.execute("SELECT count(*) FROM text_passages").fetchone()[0] == 7


@pytest.mark.parametrize("killed", [False, True])
def test_a_second_indexer_waits_for_the_first(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, killed: bool
) -> None:
    lines = [f"line number {n} about optimizers" for n in range(7)]
    _, vid = import_snapshot(lib, tmp_path / "inbox", "\n".join(lines), "one")
    unfinished(lib, vid)
    monkeypatch.setattr(text_index, "BATCH", 3)
    second = threading.Thread(target=text_index.index_version, args=(lib, vid))

    def pause(s: float) -> None:
        if threading.current_thread() is second:
            return
        if second.ident is None:
            second.start()
            second.join(0.3)
            assert second.is_alive()  # it neither starts over nor reports success
            if killed:
                raise KeyboardInterrupt

    monkeypatch.setattr(text_index.time, "sleep", pause)
    with pytest.raises(KeyboardInterrupt) if killed else contextlib.nullcontext():
        text_index.index_version(lib, vid)
    second.join(20)
    assert lib.registry.get_version(vid)["state"] == "indexed"
    with lib.registry.read() as c:
        rows = c.execute("SELECT body FROM text_passages ORDER BY id").fetchall()
    assert [r["body"] for r in rows] == lines
    monkeypatch.setattr(text_index, "_terms", lambda text: pytest.fail("built again"))
    text_index.index_version(lib, vid)


@pytest.mark.parametrize("use_fts", [True, False], ids=["fts", "literal-fallback"])
def test_a_search_keeps_to_its_paper_while_texts_are_indexed(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use_fts: bool
) -> None:
    inbox = tmp_path / "inbox"
    pid, _ = import_snapshot(lib, inbox, "about optimizers", "one", "https://example.org/a")
    if not use_fts:
        monkeypatch.setattr(text_index, "has_table", lambda c, name: False)
    read, turns = lib.registry.read, []

    class Interrupted:
        def __init__(self, conn: sqlite3.Connection) -> None:
            self.conn = conn

        def execute(self, sql: str, *args: Any) -> sqlite3.Cursor:
            if "WHERE t.id=?" in sql and not turns:  # the passages are chosen, not read yet
                turns.append(sql)
                # A new build removes the passage, and the next import takes its number.
                with lib.registry.write() as c:
                    c.execute("DELETE FROM text_passages")
                    c.execute("DELETE FROM text_passages_fts")
                    c.execute("UPDATE versions SET state='archived'")
                import_snapshot(lib, inbox, "about oranges", "two", "https://example.org/b")
            return self.conn.execute(sql, *args)

    @contextlib.contextmanager
    def interrupted(*owner: int) -> Iterator[Interrupted]:
        with read(*owner) as conn:
            yield Interrupted(conn)

    with monkeypatch.context() as patch:
        patch.setattr(lib.registry, "read", interrupted)
        hits, _ = text_index.matches(lib, ["about"], {"paper_ids": [pid]}, 5, per_version=3)
    assert turns and [(h["paper_id"], h["text"]) for h in hits] == [(pid, "about optimizers")]
