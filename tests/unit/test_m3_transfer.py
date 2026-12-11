"""scripts/m3_transfer.py: what the pilot's test library collected moves into another library with
paper and version ids mapped, the destination's own archive and index, quotes checked again, and
nothing half-copied."""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import respx

from agent_native_research_library import annotations, dossiers, novelty, service
from agent_native_research_library.config import Config
from agent_native_research_library.library import Library
from agent_native_research_library.schemas import Namespace, PaperIdentifier, PaperRecord
from tests.conftest import FakeRagflow, make_pdf
from tests.unit.test_annotations import note
from tests.unit.test_ingest import drain, mock_arxiv

LABEL = "domain-b.video-world-models"
SENTENCE = "the optimizer state is preconditioned per block"
QUOTE = f'"{SENTENCE}" [arxiv:2402.12345, p. 2]'
TEXT = f"# Inventory\n\nP1. Seen: {QUOTE}.\n"


def parsed_text(fake_rf: FakeRagflow) -> None:
    """The fake parser writes "chunk i text"; give page 2 of every parsed document a sentence."""
    for doc in fake_rf.docs.values():
        for ch in doc["chunks"]:
            if ch["positions"][0][0] == 2:
                ch["content"] = SENTENCE


def load_script() -> ModuleType:
    path = Path(__file__).resolve().parents[2] / "scripts/m3_transfer.py"
    spec = importlib.util.spec_from_file_location("m3_transfer", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


T = load_script()


@pytest.fixture
def source(lib: Library, fake_rf: FakeRagflow) -> Library:
    """A pilot library: one archived arXiv version, a read, a note, a ledger search, a claim with
    verified evidence, and a confirmed dossier citing the paper."""
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345v2", wait=True, wait_timeout_s=30)
    parsed_text(fake_rf)
    pid, vid = r["paper_id"], r["version_id"]
    reg = lib.registry
    reg.record_observation(
        "read:1", action="read", read_scope="full_text", paper_id=pid, version_id=vid,
        project=LABEL, agent="cross-domain-ideation", task_id="R261210/survey-b",
    )  # fmt: skip
    annotations.save_annotation(
        lib, paper_id=pid, kind="summary", content=note(), basis="fulltext", model="m",
        version_id=vid, basis_detail=f"pages 1-3 of version {vid}", agent="literature-scout",
    )  # fmt: skip
    run = reg.record_search_run(
        "video world model optimizer", "online", [], project=LABEL, task_id="R261210/survey-b/x"
    )
    other = reg.upsert_paper(
        PaperRecord(
            identifiers=[PaperIdentifier(namespace=Namespace.DOI, value="10.1/only-found")],
            title="Only found by a search",
            source="openalex",
        ),
        "search:openalex",
    ).paper_id
    reg.record_search_papers(run, [pid, other])
    novelty.save_claims(
        lib,
        "m3-pilot",
        [
            {
                "claim_id": "R261210-H01.C1",
                "kind": "mechanism",
                "text": "A claim.",
                "conditions": ["x"],
            }
        ],
        proposal_id="R261210-H01",
        proposal="A proposal.",
    )
    novelty.save_evidence(
        lib, project="m3-pilot", claim_id="R261210-H01.C1", paper_id=pid,
        excerpt=SENTENCE, locator={"page": 2}, basis="fulltext", form="verbatim",
        agent="main", model="m",
    )  # fmt: skip
    saved = dossiers.save_dossier(
        lib, LABEL, "problem_inventory", TEXT, cutoff_date="2026-11-30", confirmed=True
    )
    assert saved["audit"]["quotes"] == {"verified": 1}
    return lib


@pytest.fixture
def dest(tmp_path: Path, fake_rf: FakeRagflow) -> Library:
    cfg = Config.model_validate(
        {
            "library": {"home": str(tmp_path / "prod"), "journal_mode": "WAL"},
            "ragflow": {"primary_dataset": "prod-papers", "poll_interval_s": 0},
        }
    )
    lib = Library(cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    # production already knows the paper, under another title
    lib.registry.upsert_paper(
        PaperRecord(
            identifiers=[PaperIdentifier(namespace=Namespace.ARXIV, value="2402.12345")],
            title="Production's own title",
            source="arxiv",
        ),
        "search:arxiv",
    )
    return lib


def src_conn(lib: Library) -> sqlite3.Connection:
    return T.read_only(lib.cfg.registry_file)  # type: ignore[no-any-return]


def run_all(src: sqlite3.Connection, dest: Library) -> dict[str, Any]:
    T.transfer_papers(src, dest, "transfer:test")
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        T.transfer_fetch(src, dest, 0)
        drain(dest)
    parsed_text(dest.ragflow())  # type: ignore[arg-type]
    return T.copy_rows(src, dest)  # type: ignore[no-any-return]


def test_everything_moves_with_ids_mapped_and_quotes_checked_again(
    source: Library, dest: Library
) -> None:
    src = src_conn(source)
    report = run_all(src, dest)
    reg = dest.registry
    pid = reg.resolve_paper("arxiv", "2402.12345")
    assert pid is not None and reg.get_paper(pid)["title"] == "Production's own title"
    [v] = [v for v in reg.versions_of(pid) if v["state"] == "indexed"]
    assert v["version_label"] == "v2" and report["versions_with_other_bytes"] == []
    with reg.read() as c:
        obs = c.execute("SELECT * FROM observations WHERE event_id='read:1'").fetchone()
        [ann] = c.execute("SELECT * FROM annotations").fetchall()
        hits = c.execute("SELECT paper_id FROM search_run_papers ORDER BY rank").fetchall()
    assert (obs["paper_id"], obs["version_id"]) == (pid, v["version_id"])
    assert ann["version_id"] == v["version_id"] and v["version_id"] in ann["basis_detail"]
    assert hits[0][0] == pid and reg.get_paper(hits[1][0])["title"] == "Only found by a search"
    assert report["evidence"]["destination"] == {"verified": 1}
    [d] = report["dossiers"]
    assert d["confirmed"] and d["now_in_destination"]["quotes"] == {"verified": 1}
    assert d["now_in_destination"]["strict_problems"] == 0
    assert d["now_in_destination"]["read_scopes"]["full_text"] == 1
    got = dossiers.get_dossier(dest, LABEL, "problem_inventory", "confirmed")
    assert got["revision"] == 1 and got["text"] == TEXT


def test_a_second_run_copies_nothing(source: Library, dest: Library) -> None:
    src = src_conn(source)
    run_all(src, dest)
    again = T.transfer_papers(src, dest, "transfer:test")
    assert again["already_there"] == again["source_papers"]
    report = T.copy_rows(src, dest)
    assert all(t["inserted"] == 0 for t in report["rows"].values())
    assert report["evidence"]["destination"] == {"verified": 1}


def test_a_clash_stops_the_copy_before_anything_is_written(source: Library, dest: Library) -> None:
    src = src_conn(source)
    T.transfer_papers(src, dest, "transfer:test")
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        T.transfer_fetch(src, dest, 0)
        drain(dest)
    parsed_text(dest.ragflow())  # type: ignore[arg-type]
    dossiers.save_dossier(dest, LABEL, "problem_inventory", "# Other\n", cutoff_date="2026-12-01")
    with dest.registry.read() as c:
        before = c.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    with pytest.raises(T.TransferError, match="already has revisions"):
        T.copy_rows(src, dest)
    with dest.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == before
        assert c.execute("SELECT COUNT(*) FROM search_runs").fetchone()[0] == 0


def test_a_row_with_other_content_rolls_the_whole_copy_back(source: Library, dest: Library) -> None:
    src = src_conn(source)
    T.transfer_papers(src, dest, "transfer:test")
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        T.transfer_fetch(src, dest, 0)
        drain(dest)
    parsed_text(dest.ragflow())  # type: ignore[arg-type]
    run_id = src.execute("SELECT run_id FROM search_runs").fetchone()[0]
    with dest.registry.write() as c:
        c.execute(
            "INSERT INTO search_runs (run_id,query,mode,sources_json,created_at) "
            "VALUES (?,'another query','online','[]','2026-01-01T00:00:00Z')",
            (run_id,),
        )
    with pytest.raises(T.TransferError, match="search_runs .* other"):
        T.copy_rows(src, dest)
    with dest.registry.read() as c:
        assert (
            c.execute("SELECT COUNT(*) FROM observations WHERE event_id='read:1'").fetchone()[0]
            == 0
        )


def test_the_copy_waits_for_every_version_to_be_indexed(source: Library, dest: Library) -> None:
    src = src_conn(source)
    T.transfer_papers(src, dest, "transfer:test")
    with pytest.raises(T.TransferError, match="not indexed"):  # not fetched at all
        T.copy_rows(src, dest)
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        T.transfer_fetch(src, dest, 0)
        drain(dest)
    with dest.registry.write() as c:  # archived, still parsing
        c.execute("UPDATE versions SET state='parsing'")
    with pytest.raises(T.TransferError, match="not indexed"):
        T.copy_rows(src, dest)


def test_quotes_are_checked_against_the_destination_s_own_text(
    source: Library, dest: Library
) -> None:
    src = src_conn(source)
    T.transfer_papers(src, dest, "transfer:test")
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        T.transfer_fetch(src, dest, 0)
        drain(dest)  # its parse lacks the sentence the source verified
    report = T.copy_rows(src, dest)
    [changed] = report["evidence"]["changed"]
    assert (changed["source"], changed["destination"]) == ("verified", "not_found")
    assert report["dossiers"][0]["now_in_destination"]["quotes"] == {"not_found": 1}
