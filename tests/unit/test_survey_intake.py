from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from agent_native_research_library import (
    annotations,
    maintenance,
    progress,
    service,
    survey_intake,
)
from agent_native_research_library.library import Library
from agent_native_research_library.worker import Worker
from tests.conftest import FakeRagflow, make_pdf


def item(
    lib: Library, *, name: str = "README.md", body: bytes = b"optimizer_state_dtype\n"
) -> dict[str, Any]:
    inbox = lib.cfg.library.import_dirs[0]
    inbox.mkdir(exist_ok=True)
    path = inbox / name
    path.write_bytes(body)
    return {
        "item_id": "doc",
        "source_kind": "repo_doc",
        "path": str(path),
        "media_type": "text/markdown",
        "source_url": "https://github.com/org/demo/blob/" + "a" * 40 + "/README.md",
        "title": "Optimizer settings",
        "read_scope": "sections",
        "locator": "L1",
        "note": {
            "kind": "summary",
            "basis": "fulltext",
            "basis_detail": "L1",
            "agent": "reader",
            "model": "fixture",
            "content": {
                "one_line": "Optimizer setting",
                "problem": "Memory",
                "main_method": "Configure state dtype",
            },
        },
    }


def test_durable_mixed_batch_partial_rejection_and_no_parse_for_text(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    doc = item(lib)
    doc["task_id"] = "docs/optimizer"
    doc["evidence_origins"] = [
        {"source_url": "https://example.org/experiment", "locator": "Table 4"}
    ]
    pdf_path = Path(doc["path"]).with_suffix(".pdf")
    pdf_path.write_bytes(make_pdf())
    pdf = {
        "item_id": "paper",
        "source_kind": "paper",
        "identifiers": ["arxiv:2402.12345v2"],
        "source_url": "https://arxiv.org/abs/2402.12345v2",
        "path": str(pdf_path),
        "media_type": "application/pdf",
    }
    bad = dict(doc, item_id="bad", path=str(pdf_path.parent / "missing"))
    received = survey_intake.submit_survey(lib, "S1", "project", [doc, bad, pdf])["items"]
    assert [i["status"] for i in received] == ["accepted", "rejected", "accepted"]
    assert survey_intake.get_survey_status(lib, "S1")["items"][0]["import_state"] == "queued"
    assert fake_rf.upload_calls == fake_rf.parse_calls == 0
    Path(doc["path"]).unlink()
    pdf_path.unlink()
    worker = Worker(lib)
    for row in (received[0], received[2]):
        assert worker.run_once([row["job_id"]])
    text, paper = survey_intake.get_survey_status(lib, "S1")["items"]
    assert text["index_state"] == "indexed" and text["import_state"] == "succeeded", text
    assert paper["import_state"] == "succeeded" and paper["index_state"] == "queued", paper
    [snapshot] = progress.get_progress(lib, "project", task_prefix="docs/")["items"]
    assert snapshot["native"] == {"state": "not_applicable"}
    assert snapshot["index"] == {"state": "text_snapshot"}
    mixed = progress.get_progress(lib, "project", submission_ids=["S1"])
    assert mixed["items"][0] == snapshot
    assert mixed["items"][1]["native"]["state"] == "pending"
    assert mixed["totals_in_page"]["native"] == {"not_applicable": 1, "pending": 1}
    assert fake_rf.upload_calls == fake_rf.parse_calls == 0
    assert lib.registry.get_version(text["version_id"])["source_url"] == doc["source_url"]
    hits = annotations.search_annotations(lib, "setting", project="project")["hits"]
    assert len(hits) == 1 and hits[0]["evidence_origins"] == doc["evidence_origins"]
    with lib.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM jobs WHERE type='index'").fetchone()[0] == 1
        assert (
            c.execute(
                "SELECT COUNT(*) FROM observations WHERE action='read' AND version_id=?",
                (text["version_id"],),
            ).fetchone()[0]
            == 1
        )


def test_import_root_alias_does_not_allow_nested_links(lib: Library, tmp_path: Path) -> None:
    doc = item(lib)
    root = lib.cfg.library.import_dirs[0]
    alias = tmp_path / "linked"
    alias.symlink_to(root, target_is_directory=True)
    (root / "nested").symlink_to(root, target_is_directory=True)
    lib.cfg.library.import_dirs = [alias]
    paths = [alias / "README.md", root / "README.md", alias / "nested/README.md", alias / "missing"]
    batch = [dict(doc, path=str(p), item_id=str(i)) for i, p in enumerate(paths)]
    receipts = survey_intake.submit_survey(lib, "alias", "test", batch)["items"]
    assert [r["status"] for r in receipts] == ["accepted", "accepted", "rejected", "rejected"]
    assert all(r["error_code"] == "path_not_allowed" for r in receipts[2:])


def test_racing_duplicate_submissions_and_project_attribution(lib: Library) -> None:
    doc = item(lib)

    def send(_: int) -> dict[str, Any]:
        return survey_intake.submit_survey(lib, "S", "first", [doc])["items"][0]

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(send, range(8)))
    assert {r["status"] for r in receipts} == {"accepted"}
    assert len({r["job_id"] for r in receipts}) == 1
    assert sum(not r["duplicate"] for r in receipts) == 1
    changed = survey_intake.submit_survey(lib, "S", "first", [dict(doc, title="Changed")])["items"][
        0
    ]
    assert changed["error_code"] == "idempotency_conflict"
    second = survey_intake.submit_survey(lib, "T", "second", [doc])["items"][0]

    def run(jid: str) -> bool:
        return Worker(lib).run_once([jid])

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert all(pool.map(run, [receipts[0]["job_id"], second["job_id"]]))
    with lib.registry.read() as c:
        assert (
            c.execute("SELECT COUNT(*) FROM versions WHERE digest IS NOT NULL").fetchone()[0] == 1
        )
        assert {r[0] for r in c.execute("SELECT DISTINCT project FROM observations")} == {
            "first",
            "second",
        }


def test_an_accepted_original_survives_a_submission_within_an_unread_query(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    doc = item(lib)
    later = {k: doc[k] for k in ("source_kind", "source_url", "title")} | {"item_id": "later"}
    with lib.registry.read() as c, ThreadPoolExecutor(1) as pool:
        unread = c.execute("SELECT version FROM schema_migrations")  # shows the state of now
        unread.fetchone()
        accepted = pool.submit(survey_intake.submit_survey, lib, "S1", "p", [doc]).result()
        assert accepted["items"][0]["status"] == "accepted"
        Path(doc["path"]).unlink()
        accepted = survey_intake.submit_survey(lib, "S2", "p", [later])
        assert accepted["items"][0]["status"] == "accepted"
        unread.close()
    assert maintenance.verify_archive(lib)["ok"]


def test_quota_counts_pending_bytes_and_refuses_symlink_escape(
    lib: Library, tmp_path: Path
) -> None:
    doc = item(lib)
    p = Path(doc["path"])
    lib.cfg.library.max_archive_bytes = p.stat().st_size
    assert survey_intake.submit_survey(lib, "Q", "first", [doc])["items"][0]["status"] == "accepted"
    second = dict(doc, item_id="new")
    p.write_text("extra file")
    assert (
        survey_intake.submit_survey(lib, "Q", "first", [second])["items"][0]["error_code"]
        == "quota_exceeded"
    )
    secret = tmp_path / "outside"
    secret.write_text("outside")
    p.unlink()
    p.symlink_to(secret)
    assert (
        survey_intake.submit_survey(lib, "Q", "first", [second])["items"][0]["error_code"]
        == "path_not_allowed"
    )


def test_claimed_identity_conflict_never_writes_note_or_merges(lib: Library) -> None:
    doc = item(lib)
    for n in (1, 2):
        metadata = {
            "item_id": f"meta{n}",
            "source_kind": "paper",
            "source_url": f"https://example.org/p{n}",
            "identifiers": [f"doi:10.1001/example{n}"],
        }
        r = survey_intake.submit_survey(lib, "A", "p", [metadata])["items"][0]
        assert Worker(lib).run_once([r["job_id"]])
    conflicting = dict(
        doc, source_kind="paper", identifiers=["doi:10.1001/example1", "doi:10.1001/example2"]
    )
    r = survey_intake.submit_survey(lib, "B", "p", [conflicting])["items"][0]
    assert Worker(lib).run_once([r["job_id"]])
    status = survey_intake.get_survey_status(lib, "B")["items"][0]
    assert (status["import_state"], status["error_code"]) == (
        "permanent_failure",
        "identity_conflict",
    )
    with lib.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM annotations").fetchone()[0] == 0
        assert c.execute("SELECT COUNT(*) FROM papers").fetchone()[0] == 2


def test_worker_reclaims_interrupted_version_publication(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    doc = item(lib)
    jid = survey_intake.submit_survey(lib, "interrupted", "p", [doc])["items"][0]["job_id"]
    Path(doc["path"]).unlink()

    def interrupt(*args: Any) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(lib.archive, "write_metadata", interrupt)
        with pytest.raises(KeyboardInterrupt):
            Worker(lib).run_once([jid])
    with lib.registry.write() as conn:
        conn.execute("UPDATE jobs SET lease_expires='2000-01-01' WHERE job_id=?", (jid,))
    assert Worker(lib).run_once([jid])
    status = survey_intake.get_survey_status(lib, "interrupted")["items"][0]
    assert (status["import_state"], status["index_state"]) == ("succeeded", "indexed")
    assert (lib.cfg.metadata_dir / status["paper_id"] / (status["version_id"] + ".json")).is_file()
    with lib.registry.read() as conn:
        assert conn.execute("SELECT COUNT(*) FROM versions").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM annotations").fetchone()[0] == 1


def test_version_preflight_accepts_human_arxiv_label_and_explains_bad_fields(lib: Library) -> None:
    paper = {
        "item_id": "original",
        "source_kind": "paper",
        "source_url": "https://arxiv.org/abs/2402.12345v2",
        "identifiers": ["arxiv:2402.12345"],
        "version_label": "arXiv v2",
    }
    bad_version = dict(paper, item_id="version", version_label="arXiv v3")
    bad_id = dict(paper, item_id="identity", identifiers=["arxiv:2402.12346"])
    bad_note = dict(
        paper, item_id="note", note={"model": "fixture", "basis": "metadata_only", "content": {}}
    )
    bad_label = dict(paper, item_id="bad-label", agent="sub agent(!)")
    good, version, identity, note, label = survey_intake.submit_survey(
        lib,
        "preflight",
        "p",
        [paper, bad_version, bad_id, bad_note, bad_label],
    )["items"]
    assert version["error_code"] == "invalid_version"
    assert identity["error_code"] == "identity_conflict"
    assert note["location"] == ["note", "content", "one_line"]
    assert label["location"] == ["agent"]
    assert Worker(lib).run_once([good["job_id"]])
    wrapped = service.get_paper(lib, "arxiv:2402.12345")
    assert [v["version_label"] for v in wrapped["versions"]] == ["v2"]
    assert len(survey_intake.get_survey_status(lib, "preflight")["items"]) == 1


def test_exact_snapshot_provenance_survives_promotion_and_conflicting_bytes(
    lib: Library, tmp_path: Path
) -> None:
    doc = item(lib)
    lib.cfg.library.import_dirs.insert(0, tmp_path / "missing-root")
    doc["path"] = Path(doc["path"]).name  # relative lookup must skip the missing first root
    meta = {
        "item_id": "meta",
        "source_kind": "repo_doc",
        "source_url": doc["source_url"],
        "source_urls": ["https://example.org/catalog"],
        "published_at": "2020",
        "date_source": "catalog record",
    }

    def publish(sid: str, data: dict[str, Any]) -> dict[str, Any]:
        receipt = survey_intake.submit_survey(lib, sid, "p", [data])["items"][0]
        assert Worker(lib).run_once([receipt["job_id"]])
        return survey_intake.get_survey_status(lib, sid)["items"][0]

    placeholder = publish("metadata", meta)
    doc.update(
        updated_at="2024-03",
        date_source="release log",
        retrieved_at="2026-10-10",
        source_urls=["https://example.org/notes"],
    )
    first = publish("file", doc)
    assert first["version_id"] == placeholder["version_id"]
    first_path = lib.cfg.library.import_dirs[1] / doc["path"]
    first_path.write_text("different bytes for the same commit")
    second = publish("conflict", dict(doc, updated_at="2025-11-05", date_source="recheck"))
    assert second["version_id"] != first["version_id"] and second["integrity"] == "byte_conflict"
    versions = {v["version_id"]: v for v in service.get_paper(lib, first["paper_id"])["versions"]}
    a, b = versions[first["version_id"]], versions[second["version_id"]]
    assert a["version_date"] == {"date": "2024-03", "precision": "month", "source": "release log"}
    assert a["published_at"] == "2020" and a["published_at_source"] == "catalog record"
    assert a["retrieved_at"] == "2026-10-10" and a["source_updated_at"] == "2024-03"
    assert set(a["source_urls"]) == {
        doc["source_url"],
        "https://example.org/catalog",
        "https://example.org/notes",
    }
    assert b["version_date"] == {"date": "2025-11-05", "precision": "day", "source": "recheck"}
    assert "metadata" not in a and "metadata" not in b


@pytest.mark.parametrize(
    ("published", "year", "precision"),
    [
        ("2023-01-01", 2023, "day"),
        ("2022-04", 2022, "month"),
        ("2021", 2021, "year"),
        ("2021-01-01T01:00:00+03:00", 2020, "day"),
        (None, None, None),
    ],
)
def test_public_year_and_original_fingerprint(
    lib: Library, published: str | None, year: int | None, precision: str | None
) -> None:
    item = {
        "item_id": "original",
        "source_url": "https://example.org/tag",
        "source_kind": "paper",
        "published_at": published,
        "updated_at": "2024-11-04",
        "date_source": "catalog",
    }
    [receipt] = survey_intake.submit_survey(lib, "legacy", "test", [item])["items"]
    payload = survey_intake.SurveyItem.model_validate(item).model_dump(
        mode="json", exclude_none=True, exclude={"path", "public_date_kind"}
    )
    payload.update(digest=None, size_bytes=0)
    legacy = hashlib.blake2b(
        survey_intake._json(["test", payload]).encode(), digest_size=32
    ).hexdigest()
    with lib.registry.read() as c:
        assert c.execute("SELECT fingerprint FROM survey_items").fetchone()[0] == legacy
    assert Worker(lib).run_once([receipt["job_id"]])
    paper = service.get_paper(lib, item["source_url"])
    assert paper["year"] == year and paper["first_public_precision"] == precision
    assert paper["first_public_source"] == ("catalog:publication" if published else None)
    assert paper["versions"][0]["version_date"]["date"] == "2024-11-04"


def test_metadata_and_file_share_preprint_dates_and_flag_disagreements(lib: Library) -> None:
    data = {
        "item_id": "paper",
        "source_kind": "paper",
        "source_url": "https://arxiv.org/abs/2302.12345v2",
        "title": "Neural example",
        "authors": ["A. First", "B. Second"],
        "published_at": "2023-02-17",
        "public_date_kind": "preprint_v1",
        "updated_at": "2024-01-11",
        "date_source": "arXivRaw",
    }
    [meta] = survey_intake.submit_survey(lib, "meta", "test", [data])["items"]
    assert Worker(lib).run_once([meta["job_id"]])
    original = service.get_paper(lib, "arxiv:2302.12345")
    assert original["year"] == 2023 and original["authors"] == data["authors"]
    assert [(d["kind"], d["date"], d["source"], d["detail"]) for d in original["dates"]] == [
        ("preprint_v1", "2023-02-17", "arXivRaw", ""),
        ("arxiv_version", "2024-01-11", "arXivRaw", "v2"),
    ]
    path = lib.cfg.library.import_dirs[0] / "paper.pdf"
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(make_pdf())
    data.update(media_type="application/pdf", path=str(path), abstract="More information")
    [pdf] = survey_intake.submit_survey(lib, "pdf", "test", [data])["items"]
    assert Worker(lib).run_once([pdf["job_id"]])
    changed = dict(data, title="Other name", published_at="2022-02-02")
    [late] = survey_intake.submit_survey(lib, "late", "test", [changed])["items"]
    assert Worker(lib).run_once([late["job_id"]])
    [status] = survey_intake.get_survey_status(lib, "late")["items"]
    assert status["metadata_conflicts"] == ["title", "year", "preprint_v1"]
    assert lib.registry.get_job(late["job_id"])["payload"]["title"] == "Other name"
    paper = service.get_paper(lib, "arxiv:2302.12345")
    assert paper["dates"] == original["dates"] and paper["abstract"] == data["abstract"]
    assert paper["title"] == data["title"] and paper["year"] == 2023
    [version] = paper["versions"]
    assert version["version_date"]["date"] == "2024-01-11" and version["digest"]
