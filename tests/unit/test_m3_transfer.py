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

from agent_native_research_library import annotations, dossiers, novelty
from agent_native_research_library.config import Config
from agent_native_research_library.library import Library
from agent_native_research_library.schemas import (
    Namespace,
    PaperDate,
    PaperIdentifier,
    PaperRecord,
)
from tests.conftest import FakeRagflow, submit_pdf
from tests.historical_search import record_search_papers, record_search_run
from tests.unit.test_annotations import note
from tests.unit.test_ingest import drain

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
    r = submit_pdf(lib, "arxiv:2402.12345v2", wait=True, timeout=30)
    parsed_text(fake_rf)
    pid, vid = r["paper_id"], r["version_id"]
    reg = lib.registry
    reg.record_dates(pid, "arxiv", [PaperDate(kind="publication", value="2024-02-19")])
    reg.record_observation(
        "read:1", action="read", read_scope="full_text", paper_id=pid, version_id=vid,
        project=LABEL, agent="cross-domain-ideation", task_id="R261210/survey-b",
    )  # fmt: skip
    annotations.save_annotation(
        lib, paper_id=pid, kind="summary", content=note(), basis="fulltext", model="m",
        version_id=vid, basis_detail=f"pages 1-3 of version {vid}", agent="literature-scout",
    )  # fmt: skip
    run = record_search_run(
        reg,
        "video world model optimizer",
        "online",
        [],
        project=LABEL,
        task_id="R261210/survey-b/x",
    )
    other = reg.upsert_paper(
        PaperRecord(
            identifiers=[PaperIdentifier(namespace=Namespace.DOI, value="10.1/only-found")],
            title="Only found by a search",
            source="openalex",
        ),
        "search:openalex",
    ).paper_id
    record_search_papers(reg, run, [pid, other])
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
        lib, project="m3-pilot", claim_id="R261210-H01.C1", expected_claim_revision=1, paper_id=pid,
        excerpt=SENTENCE, locator={"page": 2}, basis="fulltext", form="verbatim",
        agent="main", model="m",
    )  # fmt: skip
    survey = dossiers.save_dossier(
        lib, LABEL, "survey", TEXT, cutoff_date="2026-11-30", confirmed=True, checkpoint=True
    )
    saved = dossiers.save_dossier(
        lib,
        LABEL,
        "problem_inventory",
        TEXT,
        cutoff_date="2026-11-30",
        confirmed=True,
        checkpoint=True,
        base_survey=f"{survey['revision']}:{survey['digest']}",
    )
    assert saved["audit"]["quotes"] == {"verified": 1}
    return lib


@pytest.fixture
def dest(tmp_path: Path, fake_rf: FakeRagflow) -> Library:
    cfg = Config.model_validate(
        {
            "library": {
                "home": str(tmp_path / "prod"),
                "journal_mode": "WAL",
                "import_dirs": [str(tmp_path / "dest-inbox")],
            },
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
    return T.snapshot(lib.cfg.registry_file)  # type: ignore[no-any-return]


def run_all(src: sqlite3.Connection, dest: Library, source: Library) -> dict[str, Any]:
    T.transfer_papers(src, dest, "transfer:test")
    T.transfer_versions(src, dest, 0, source_home=source.cfg.home)
    drain(dest)
    parsed_text(dest.ragflow())  # type: ignore[arg-type]
    return T.copy_rows(src, dest)  # type: ignore[no-any-return]


def test_everything_moves_with_ids_mapped_and_quotes_checked_again(
    source: Library, dest: Library
) -> None:
    src = src_conn(source)
    report = run_all(src, dest, source)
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
    by_kind = {d["kind"]: d for d in report["dossiers"]}
    assert set(by_kind) == {"survey", "problem_inventory"}
    d = by_kind["problem_inventory"]
    assert d["pair_state_in_destination"] == "confirmed_pair"  # the pin moved with it
    assert d["confirmed"] and d["now_in_destination"]["quotes"] == {"verified": 1}
    assert d["now_in_destination"]["strict_problems"] == 0
    assert d["now_in_destination"]["read_scopes"]["full_text"] == 1
    got = dossiers.get_dossier(dest, LABEL, "problem_inventory", "confirmed")
    assert got["revision"] == 1 and got["text"] == TEXT
    found = annotations.search_annotations(dest, "Shampoo")  # the copied note is searchable
    assert [r["annotation_id"] for r in found["hits"]] == [ann["annotation_id"]]


def test_transfer_keeps_same_event_from_two_users(source: Library, dest: Library) -> None:
    with source.registry.write() as c:
        c.execute(
            "INSERT INTO observations(owner_uid,event_id,action,observed_at,created_at) "
            "VALUES (anrl_uid()+1,'read:1','discovered','fixture','fixture')"
        )
    run_all(src_conn(source), dest, source)
    with dest.registry.read() as c:
        assert (
            c.execute(
                "SELECT count(DISTINCT owner_uid) FROM observations WHERE event_id='read:1'"
            ).fetchone()[0]
            == 2
        )


def test_a_second_run_copies_nothing(source: Library, dest: Library) -> None:
    src = src_conn(source)
    run_all(src, dest, source)
    again = T.transfer_papers(src, dest, "transfer:test")
    assert again["existing"] == again["source_papers"] and again["created"] == 0
    assert again["dates_added"] == 0
    report = T.copy_rows(src, dest)
    assert all(t["inserted"] == 0 for t in report["rows"].values())
    assert report["evidence"]["destination"] == {"verified": 1}


def test_a_clash_stops_the_copy_before_anything_is_written(source: Library, dest: Library) -> None:
    src = src_conn(source)
    T.transfer_papers(src, dest, "transfer:test")
    T.transfer_versions(src, dest, 0, source_home=source.cfg.home)
    drain(dest)
    parsed_text(dest.ragflow())  # type: ignore[arg-type]
    dossiers.save_dossier(dest, LABEL, "survey", "# Other\n", cutoff_date="2026-12-01")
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
    T.transfer_versions(src, dest, 0, source_home=source.cfg.home)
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
    T.transfer_versions(src, dest, 0, source_home=source.cfg.home)
    drain(dest)
    with dest.registry.write() as c:  # archived, still parsing
        c.execute("UPDATE versions SET state='parsing'")
    with pytest.raises(T.TransferError, match="not indexed"):
        T.copy_rows(src, dest)


@pytest.mark.parametrize(
    "form",
    [
        '"{s}" [arxiv:2402.12345, version_id={v}, p. 2]',
        "As shown in arxiv:2402.12345, version_id={v}.",  # sentence punctuation is not the pin
        '"{s}" [arxiv:2402.12345,\nversion_id={v}, p. 2]',  # a soft wrap inside the bracket
    ],
)
def test_dossiers_with_version_id_pins_stop_the_copy_before_anything_is_written(
    source: Library, dest: Library, form: str
) -> None:
    with source.registry.read() as c:
        vid = c.execute("SELECT version_id FROM versions WHERE digest IS NOT NULL").fetchone()[0]
    pinned = form.format(s=SENTENCE, v=vid)
    dossiers.save_dossier(source, "domain-b.pinned", "survey", f"# S\n\n{pinned}\n",
                          cutoff_date="2026-11-30")  # fmt: skip
    src = src_conn(source)
    assert T.plan(src, dest.cfg.registry_file)["dossiers_with_version_id_pins"] == [
        {"label": "domain-b.pinned", "kind": "survey", "revision": 1, "pins": [vid]}
    ]
    T.transfer_papers(src, dest, "transfer:test")
    T.transfer_versions(src, dest, 0, source_home=source.cfg.home)
    drain(dest)
    parsed_text(dest.ragflow())  # type: ignore[arg-type]
    with dest.registry.read() as c:
        before = c.execute("SELECT COUNT(*) FROM observations").fetchone()[0]
    with pytest.raises(T.TransferError, match="pin versions by version_id"):
        T.copy_rows(src, dest)
    with dest.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == before
        assert c.execute("SELECT COUNT(*) FROM dossiers").fetchone()[0] == 0


def test_derived_records_name_destination_ids_only(source: Library, dest: Library) -> None:
    src = src_conn(source)
    source_ids = {r[0] for r in src.execute("SELECT paper_id FROM papers")} | {
        r[0] for r in src.execute("SELECT version_id FROM versions")
    }
    run_all(src, dest, source)
    with dest.registry.read() as c:
        dest_ids = {r[0] for r in c.execute("SELECT paper_id FROM papers")} | {
            r[0] for r in c.execute("SELECT version_id FROM versions")
        }
        assert not source_ids & dest_ids
        details = [r[0] for r in c.execute("SELECT detail_json FROM dossier_citations")]
        audits = [r[0] for r in c.execute("SELECT audit_json FROM dossiers")]
        [vid] = [r[0] for r in c.execute("SELECT version_id FROM versions WHERE state='indexed'")]
    blobs = [b for b in details + audits if b]
    assert blobs and any(vid in b for b in details)  # the checked edition, as the destination's
    leaked = {x for b in blobs for x in T._ID.findall(b) if x in source_ids}
    assert leaked == set()


def test_quotes_are_checked_against_the_destination_s_own_text(
    source: Library, dest: Library
) -> None:
    src = src_conn(source)
    T.transfer_papers(src, dest, "transfer:test")
    T.transfer_versions(src, dest, 0, source_home=source.cfg.home)
    drain(dest)  # its parse lacks the sentence the source verified
    report = T.copy_rows(src, dest)
    [changed] = report["evidence"]["changed"]
    assert (changed["source"], changed["destination"]) == ("verified", "not_found")
    assert report["dossiers"][0]["now_in_destination"]["quotes"] == {"not_found": 1}


def import_v3(dest: Library) -> None:
    submit_pdf(dest, "arxiv:2402.12345v3", wait=True, timeout=30)


def test_a_newer_version_in_the_destination_stops_the_import(
    source: Library, dest: Library
) -> None:
    src = src_conn(source)
    import_v3(dest)  # production already reads v3; the pilot read v2
    T.transfer_papers(src, dest, "transfer:test")
    behind = [{"identifier": "arxiv:2402.12345v2", "destination_has": ["v3"]}]
    assert T.plan(src, dest.cfg.registry_file)["versions_behind_the_destination"] == behind
    with pytest.raises(T.TransferError, match="newer arXiv version"):
        T.transfer_versions(src, dest, 0, source_home=source.cfg.home)
    pid = dest.registry.resolve_paper("arxiv", "2402.12345")
    assert [v["version_label"] for v in dest.registry.versions_of(pid)] == ["v3"]


def test_the_source_is_read_at_one_point_in_time(source: Library, dest: Library) -> None:
    src = src_conn(source)
    pid = source.registry.resolve_paper("arxiv", "2402.12345")
    novelty.save_claims(  # saved while a copy is under way: not part of this snapshot
        source,
        "m3-pilot",
        [{"claim_id": "R261210-H01.C9", "kind": "setup", "text": "Later.", "conditions": ["y"]}],
        proposal_id="R261210-H01",
    )
    novelty.save_evidence(
        source, project="m3-pilot", claim_id="R261210-H01.C9", expected_claim_revision=1,
        paper_id=pid, excerpt=SENTENCE,
        locator={"page": 2}, basis="fulltext", form="verbatim", agent="main", model="m",
    )  # fmt: skip
    run_all(src, dest, source)
    with dest.registry.read() as c:
        q = "SELECT COUNT(*) FROM {} WHERE claim_id='R261210-H01.C9'"
        assert [
            c.execute(q.format(t)).fetchone()[0] for t in ("novelty_claims", "novelty_evidence")
        ] == [0, 0]
    report = T.copy_rows(src_conn(source), dest)  # the next snapshot has both
    assert report["rows"]["novelty_claims"]["inserted"] == 1
    assert report["rows"]["novelty_evidence"]["inserted"] == 1


def test_papers_keeps_the_destination_s_dates_and_records_a_conflict_once(
    source: Library, dest: Library
) -> None:
    pid = source.registry.resolve_paper("arxiv", "2402.12345")
    source.registry.record_dates(
        pid, "openalex", [PaperDate(kind="publication", value="2024-03-01")]
    )
    dpid = dest.registry.resolve_paper("arxiv", "2402.12345")
    dest.registry.record_dates(
        dpid, "openalex", [PaperDate(kind="publication", value="2024-05-07")]
    )
    two = [("arxiv", "2501.00001"), ("doi", "10.1/two")]
    source.registry.upsert_paper(
        PaperRecord(
            identifiers=[PaperIdentifier(namespace=Namespace(n), value=v) for n, v in two],
            source="openalex",
        ),
        "search:openalex",
    )
    for n, v in two:  # production has them as two papers
        dest.registry.upsert_paper(
            PaperRecord(identifiers=[PaperIdentifier(namespace=Namespace(n), value=v)], source=n),
            "search",
        )
    src = src_conn(source)
    first = T.transfer_papers(src, dest, "transfer:test")
    second = T.transfer_papers(src, dest, "transfer:test")
    assert (first["identity_conflicts"], second["identity_conflicts"]) == (1, 0)
    with dest.registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM identity_conflicts").fetchone()[0] == 1
        kept = c.execute(
            "SELECT date FROM paper_dates WHERE paper_id=? AND source='openalex'", (dpid,)
        ).fetchone()[0]
        arxiv_dates = c.execute(
            "SELECT COUNT(*) FROM paper_dates WHERE paper_id=? AND source='arxiv'", (dpid,)
        ).fetchone()[0]
    assert kept == "2024-05-07" and arxiv_dates > 0  # kept its own, gained the ones it lacked


def test_two_source_papers_that_are_one_destination_paper(source: Library, dest: Library) -> None:
    reg = source.registry
    ids = [
        reg.upsert_paper(
            PaperRecord(
                identifiers=[PaperIdentifier(namespace=Namespace.DOI, value=f"10.1/s{i}")],
                source="openalex",
            ),
            "search:openalex",
        ).paper_id
        for i in (1, 2)
    ]
    run = record_search_run(
        reg, "merged", "online", [], project=LABEL, task_id="R261210/survey-b/y"
    )
    record_search_papers(reg, run, ids)
    dest.registry.upsert_paper(
        PaperRecord(
            identifiers=[
                PaperIdentifier(namespace=Namespace.DOI, value="10.1/s1"),
                PaperIdentifier(namespace=Namespace.DOI, value="10.1/s2"),
            ],
            source="crossref",
        ),
        "search:crossref",
    )
    report = run_all(src_conn(source), dest, source)
    with dest.registry.read() as c:
        hits = c.execute("SELECT rank FROM search_run_papers WHERE run_id=?", (run,)).fetchall()
    assert [h[0] for h in hits] == [1]
    assert report["rows"]["search_run_papers"]["merged"] == 1


def test_a_paper_read_in_two_versions_moves_with_its_highest_label_as_the_default(
    source: Library, dest: Library
) -> None:
    # The pilot read v2 first, then v1; its own default is v1.
    submit_pdf(source, "arxiv:2402.12345v1", wait=True, timeout=30)
    src = src_conn(source)
    T.transfer_papers(src, dest, "transfer:test")
    first = T.transfer_versions(src, dest, 0, source_home=source.cfg.home)
    drain(dest)
    again = T.transfer_versions(
        src, dest, 0, source_home=source.cfg.home
    )  # nothing left to ask, and no false "behind"
    assert first["asked"] == 2 and again["asked"] == 0
    assert again["default_version_not_newest"] == []
    assert T.plan(src, dest.cfg.registry_file)["versions_behind_the_destination"] == []
    pid = dest.registry.resolve_paper("arxiv", "2402.12345")
    assert [v["version_label"] for v in dest.registry.get_paper(pid)["versions"]] == ["v1", "v2"]
    with dest.registry.write() as c:  # had v1 been handled last (a retry), it would be the default
        c.execute("UPDATE versions SET created_at='2099-01-01T00:00:00Z' WHERE version_label='v1'")
    [wrong] = T.copy_rows(src, dest)["default_version_not_newest"]
    assert (wrong["default"], wrong["indexed"]) == ("v1", ["v2", "v1"])


def test_a_note_production_revised_does_not_stop_a_later_copy(
    source: Library, dest: Library
) -> None:
    src = src_conn(source)
    run_all(src, dest, source)
    with dest.registry.read() as c:
        copied = dict(c.execute("SELECT * FROM annotations").fetchone())
    annotations.save_annotation(  # the same author revises it in production
        dest, paper_id=copied["paper_id"], kind="summary", content=note(one_line="Revised."),
        basis="fulltext", model="m", version_id=copied["version_id"], agent="literature-scout",
    )  # fmt: skip
    report = T.copy_rows(src, dest)
    assert report["rows"]["annotations"] == {"source": 1, "inserted": 0, "present": 1}


def test_a_same_label_copy_with_other_bytes_cannot_satisfy_the_transfer(
    source: Library, dest: Library
) -> None:
    from tests.conftest import make_pdf

    different = submit_pdf(dest, data=make_pdf("different bytes"), wait=True)
    src = src_conn(source)
    T.transfer_papers(src, dest, "transfer:test")
    with pytest.raises(T.TransferError, match="not indexed"):
        T.copy_rows(src, dest)
    submitted = T.transfer_versions(src, dest, 0, source_home=source.cfg.home)
    assert submitted["asked"] == 1
    assert submitted["other_bytes"][0]["version_id"] == different["version_id"]
    drain(dest)
    T.copy_rows(src, dest)
    with dest.registry.read() as c:
        mapped = c.execute(
            "SELECT v.digest FROM versions v JOIN annotations a USING(version_id)"
        ).fetchone()[0]
    assert mapped == src.execute("SELECT digest FROM versions").fetchone()[0]


def test_corrupt_source_pdf_is_never_submitted(source: Library, dest: Library) -> None:
    src = src_conn(source)
    digest = src.execute("SELECT digest FROM versions").fetchone()[0]
    path = source.archive.pdf_path(digest)
    path.chmod(0o600)
    path.write_bytes(b"%PDF-corrupt")
    T.transfer_papers(src, dest, "transfer:test")
    with pytest.raises(T.TransferError, match="disagree with registry digest"):
        T.transfer_versions(src, dest, 0, source_home=source.cfg.home)
    with dest.registry.read() as c:
        assert c.execute("SELECT count(*) FROM survey_items").fetchone()[0] == 0
    assert list(dest.cfg.library.import_dirs[0].iterdir()) == []
