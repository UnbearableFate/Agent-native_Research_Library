from pathlib import Path

import pytest

from agent_native_research_library import maintenance, quotes, retrieval, service, survey_intake
from agent_native_research_library.config import Config
from agent_native_research_library.export.pdfs import _pick_version
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from agent_native_research_library.worker import Worker
from tests.conftest import FakeRagflow, make_pdf


def import_snapshot(lib: Library, folder: Path, content: str, revision: str) -> tuple[str, str]:
    folder.mkdir(exist_ok=True)
    lib.cfg.library.import_dirs = [folder]
    path = folder / "doc.md"
    path.write_text(content)
    url = "https://example.org/implementation"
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
    assert [r["paper_id"] for r in result["results"]] == [pid] and result["legs"]["pdf"][
        "status"
    ] == "error"
