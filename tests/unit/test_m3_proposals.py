"""ADR 0011 D1: the hypotheses of one run are proposals inside one project.

Claims of different proposals cannot collide, each proposal has its own proposal text, review
packet and review, the state reads one proposal (with an index of all), and the report covers
all proposals unless one is named. Omitting ``proposal_id`` is the default proposal ``""``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_native_research_library import novelty
from agent_native_research_library.config import Config
from agent_native_research_library.library import Library, LibraryError
from tests.conftest import FakeRagflow
from tests.unit.test_novelty import claim, ev, index_version, make_paper

H1, H2 = "R261210-H01", "R261210-H02"


def _two_proposals(lib: Library) -> None:
    novelty.save_claims(
        lib, "repo", [claim(f"{H1}.C1")], proposal="Hypothesis one.", proposal_id=H1
    )
    novelty.save_claims(
        lib,
        "repo",
        [claim(f"{H2}.C1", text="A second, different mechanism.")],
        proposal="Hypothesis two.",
        proposal_id=H2,
    )


def test_a_claim_id_of_another_proposal_is_refused_not_revised(lib: Library) -> None:
    novelty.save_claims(lib, "repo", [claim("C1")], proposal="one", proposal_id=H1)
    with pytest.raises(LibraryError) as e:
        novelty.save_claims(lib, "repo", [claim("C1", text="other")], proposal_id=H2)
    assert e.value.code == "claim_in_other_proposal"
    assert f"belongs to proposal {H1}" in e.value.message
    # nothing of the refused call was written: H1's claim keeps revision 1, H2 has no proposal
    st = novelty.get_novelty_state(lib, "repo", proposal_id=H1)
    assert [(c["claim_id"], c["revision"]) for c in st["claims"]] == [("C1", 1)]
    assert {p["proposal_id"] for p in st["proposals"]} == {H1}
    # the default proposal cannot take it over either
    with pytest.raises(LibraryError):
        novelty.save_claims(lib, "repo", [claim("C1")])


def test_proposals_keep_their_own_text_and_revisions(lib: Library) -> None:
    _two_proposals(lib)
    again = novelty.save_claims(lib, "repo", [], proposal="Hypothesis one.", proposal_id=H1)
    assert again["proposal_revision"] == 1  # unchanged text: same revision
    rev = novelty.save_claims(lib, "repo", [], proposal="Hypothesis one, narrowed.", proposal_id=H1)
    assert rev["proposal_revision"] == 2
    st2 = novelty.get_novelty_state(lib, "repo", proposal_id=H2)
    assert st2["proposal"]["text"] == "Hypothesis two." and st2["proposal"]["revision"] == 1
    st1 = novelty.get_novelty_state(lib, "repo", proposal_id=H1)
    assert st1["proposal"]["text"] == "Hypothesis one, narrowed."


def test_state_reads_one_proposal_and_indexes_all(lib: Library, fake_rf: FakeRagflow) -> None:
    _two_proposals(lib)
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)
    ev(lib, pid, project="repo", claim_id=f"{H1}.C1")
    lib.registry.record_search_run(
        "q one",
        "online",
        [{"source": "arxiv", "status": "ok"}],
        project="repo",
        claim_id=f"{H1}.C1",
        purpose="window",
        cutoff_date="2026-12-10",
    )
    lib.registry.record_search_run(
        "q two",
        "online",
        [{"source": "arxiv", "status": "ok"}],
        project="repo",
        claim_id=f"{H2}.C1",
        purpose="window",
        cutoff_date="2026-12-10",
    )
    lib.registry.record_search_run(
        "survey q",
        "online",
        [{"source": "arxiv", "status": "ok"}],
        project="repo",
        task_id="R261210/f1/I01",
        cutoff_date="2026-12-10",
    )
    novelty.save_assessment(
        lib,
        project="repo",
        claim_id=f"{H1}.C1",
        verdict="partial_overlap",
        closest_paper_id=pid,
        cutoff_date="2026-12-10",
    )
    novelty.save_review(lib, project="repo", proposal_id=H2, status="not_completed", reason="x")

    st = novelty.get_novelty_state(lib, "repo", proposal_id=H2)
    assert [c["claim_id"] for c in st["claims"]] == [f"{H2}.C1"]
    assert st["evidence"] == [] and st["assessments"] == []
    assert [q["query"] for q in st["queries"]] == ["q two"]  # no other claim, no task entries
    assert [r["status"] for r in st["reviews"]] == ["not_completed"]
    index = {p["proposal_id"]: p for p in st["proposals"]}
    assert set(index) == {H1, H2}
    assert index[H1]["claims"] == 1 and index[H1]["verdicts"] == {f"{H1}.C1": "partial_overlap"}
    assert index[H1]["review"] is None and index[H2]["review"] == "not_completed"
    assert index[H1]["revision"] == 1

    st1 = novelty.get_novelty_state(lib, "repo", proposal_id=H1)
    assert [e["claim_id"] for e in st1["evidence"]] == [f"{H1}.C1"]
    assert st1["reviews"] == []
    # the default proposal of this project is empty
    st0 = novelty.get_novelty_state(lib, "repo")
    assert st0["proposal_id"] == "" and st0["claims"] == [] and st0["proposal"] is None


def test_packet_and_review_are_per_proposal(lib: Library, fake_rf: FakeRagflow) -> None:
    _two_proposals(lib)
    pid, vid = make_paper(lib)
    index_version(lib, fake_rf, vid)
    ev(lib, pid, project="repo", claim_id=f"{H1}.C1")
    p2 = novelty.export_review_packet(lib, "repo", proposal_id=H2)
    assert "Hypothesis two." in p2["text"] and "Hypothesis one." not in p2["text"]
    assert f"{H1}.C1" not in p2["text"] and p2["evidence"] == 0
    p1 = novelty.export_review_packet(lib, "repo", proposal_id=H1)
    assert p1["evidence"] == 1 and "Hypothesis two." not in p1["text"]
    with pytest.raises(LibraryError) as e:  # a claim of another proposal cannot be asked for
        novelty.export_review_packet(lib, "repo", [f"{H1}.C1"], proposal_id=H2)
    assert e.value.code == "not_found"
    with pytest.raises(LibraryError) as e:
        novelty.save_review(
            lib, project="repo", proposal_id="R261210-H09", status="not_completed", reason="x"
        )
    assert e.value.code == "not_found"


def test_report_covers_all_proposals_unless_one_is_named(lib: Library) -> None:
    _two_proposals(lib)
    full = novelty.export_novelty_report(lib, "repo")
    assert "| Proposal | Claim | Verdict |" in full["text"]
    assert f"## Proposal {H1}" in full["text"] and f"## Proposal {H2}" in full["text"]
    one = novelty.export_novelty_report(lib, "repo", proposal_id=H2)
    assert f"{H1}.C1" not in one["text"] and f"{H2}.C1" in one["text"]


def test_default_proposal_is_todays_behaviour(lib: Library) -> None:
    novelty.save_claims(lib, "demo", [claim("C1")], proposal="text")
    st = novelty.get_novelty_state(lib, "demo")
    assert st["proposal_id"] == "" and st["proposal"]["text"] == "text"
    assert [p["proposal_id"] for p in st["proposals"]] == [""]
    rep = novelty.export_novelty_report(lib, "demo")
    assert "| Claim | Verdict |" in rep["text"] and "| Proposal |" not in rep["text"]


@pytest.mark.parametrize("bad", ["x" * 21, "a b", "../x", "-x"])
def test_proposal_id_is_a_short_label(lib: Library, bad: str) -> None:
    with pytest.raises(LibraryError) as e:
        novelty.save_claims(lib, "repo", [claim("C1")], proposal_id=bad)
    assert e.value.code == "invalid_argument"


def test_migration_0008_keeps_existing_novelty_records_in_the_default_proposal(
    tmp_path: Path,
) -> None:
    """A registry at version 7 with a proposal, claims, a review and searches upgrades in place."""
    from agent_native_research_library.registry import Registry

    db = tmp_path / "r.sqlite3"
    reg = Registry(db)
    with reg.write() as c:  # back to version 7: drop what 0008 added, restore the old table
        for tbl in ("dossier_citations", "dossiers", "library_meta"):
            c.execute(f"DROP TABLE {tbl}")
        c.execute("DROP INDEX search_runs_task")
        c.execute("ALTER TABLE search_runs DROP COLUMN task_id")
        for tbl in ("novelty_claims", "novelty_reviews"):
            c.execute(f"DROP INDEX {tbl}_proposal")
            c.execute(f"ALTER TABLE {tbl} DROP COLUMN proposal_id")
        c.execute("DROP TABLE novelty_proposals")
        c.execute(
            "CREATE TABLE novelty_proposals (project TEXT NOT NULL, revision INTEGER NOT NULL, "
            "text TEXT NOT NULL, agent TEXT, model TEXT, created_at TEXT NOT NULL, "
            "PRIMARY KEY (project, revision))"
        )
        c.execute("DELETE FROM schema_migrations WHERE version=8")
        for rev, text in ((1, "first"), (2, "second")):
            c.execute(
                "INSERT INTO novelty_proposals VALUES ('demo', ?, ?, 'a', 'm', '2026-12-01T00:00:00Z')",
                (rev, text),
            )
        c.execute(
            "INSERT INTO novelty_claims (project,claim_id,revision,kind,hypothesis,text,"
            "conditions_json,agent,model,created_at) VALUES ('demo','C1',1,'mechanism',0,'t',"
            "'[\"c\"]','a','m','2026-12-01T00:00:00Z')"
        )
        c.execute(
            "INSERT INTO novelty_reviews (review_id,project,session_family,reviewer_family,"
            "reviewer_model,reviewer_effort,status,reason,unresolved_json,created_at) VALUES "
            "('r1','demo','claude','gpt','g','high','completed',NULL,'[]','2026-12-01T00:00:00Z')"
        )
        c.execute(
            "INSERT INTO search_runs (run_id,query,mode,sources_json,created_at,project,claim_id,"
            "purpose) VALUES ('s1','q','online','[]','2026-12-01T00:00:00Z','demo','C1','window')"
        )
    again = Registry(db)
    lid = again.library_id()
    assert len(lid) == 32 and Registry(db).library_id() == lid  # created once, then kept
    lib = Library(
        Config.model_validate({"library": {"home": str(tmp_path / "h"), "registry_path": str(db)}})
    )
    st = novelty.get_novelty_state(lib, "demo")
    assert st["proposal"]["revision"] == 2 and st["proposal"]["text"] == "second"
    assert [c["claim_id"] for c in st["claims"]] == ["C1"] and len(st["queries"]) == 1
    assert st["reviews"][0]["status"] == "completed"
    assert [(p["proposal_id"], p["revision"], p["claims"]) for p in st["proposals"]] == [("", 2, 1)]
    novelty.save_claims(lib, "demo", [claim("C1"), claim("C2")], proposal="third")
    assert novelty.get_novelty_state(lib, "demo")["proposal"]["revision"] == 3
