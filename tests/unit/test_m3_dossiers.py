"""ADR 0011 D8: domain dossiers are append-only, audited at save time and when read, and linked from
the papers they cite."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agent_native_research_library import (
    audit,
    cli,
    dossiers,
    novelty,
    research_reviews,
    search_receipts,
    service,
)
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.search_receipts import SearchReceipt
from tests.conftest import FakeRagflow
from tests.historical_search import record_search_papers, record_search_run
from tests.unit.test_novelty import claim, ev, index_version, make_paper
from tests.unit.test_release_b import review

runner = CliRunner()
LABEL = "domain-b.video-world-models"
QUOTE = '"The decoder halts retrieval when the score exceeds a learned threshold"'
TEXT = f"""# Problem inventory

P1. Gating is learned: {QUOTE} [arxiv:2401.00001, p. 1].

## References
[1] A. Author, "Confidence-gated retrieval," 2024. arXiv:2401.00001
"""


@pytest.fixture
def cited(lib: Library, fake_rf: FakeRagflow) -> tuple[str, str]:
    pid, vid = make_paper(lib, "2401.00001", first_public="2024-01-02")
    index_version(lib, fake_rf, vid)
    return pid, vid


def save(lib: Library, text: str = TEXT, **kw: object) -> dict[str, object]:
    kw.setdefault("cutoff_date", "2026-12-01")
    return dossiers.save_dossier(lib, LABEL, "survey", text, **kw)  # type: ignore[arg-type]


def test_revisions_are_append_only_and_confirmation_is_a_new_revision(
    lib: Library, cited: tuple[str, str]
) -> None:
    r1 = save(lib, agent="main", model="claude-opus-5-5", project="repo", task_id="R261210/inv")
    assert r1["revision"] == 1 and not r1["duplicate"] and r1["confirmed"] is False
    assert r1["audit"]["quotes"] == {"verified": 1}  # type: ignore[index]
    assert save(lib)["duplicate"] is True  # same text, same cut-off
    r2 = save(lib, confirmed=True, checkpoint=True)  # the owner confirmed it: a revision
    assert (r2["revision"], r2["confirmed"], r2["duplicate"]) == (2, True, False)
    assert save(lib, confirmed=False)["revision"] == 2  # a weaker declaration changes nothing
    r3 = save(lib, TEXT + "\nP2. More.\n")
    assert r3["revision"] == 3
    assert save(lib, cutoff_date="2026-12-05")["revision"] == 4  # same text, later cut-off
    got = dossiers.get_dossier(lib, LABEL, "survey", "confirmed")
    assert got["revision"] == 2 and got["text"] == TEXT
    assert [r["revision"] for r in got["revisions"]] == [1, 2, 3, 4]
    [item] = dossiers.list_dossiers(lib, "domain-b.")["dossiers"]
    assert item["latest"]["revision"] == 4 and item["confirmed"]["revision"] == 2
    assert dossiers.list_dossiers(lib, "domain-a.")["dossiers"] == []
    diff = dossiers.diff_dossier(lib, LABEL, "survey", 2, 3)
    assert "+P2. More." in diff


def test_citations_link_the_paper_and_record_the_version(
    lib: Library, cited: tuple[str, str]
) -> None:
    pid, vid = cited
    save(lib)
    d = dossiers.get_dossier(lib, LABEL, "survey")
    [c] = d["citations"]
    assert (c["ref"], c["paper_id"], c["version_id"]) == ("arxiv:2401.00001", pid, vid)
    assert c["detail"]["quotes"] == {"verified": 1} and c["detail"]["title"] == "exact"
    [link] = service.get_paper(lib, pid)["dossiers"]
    assert (link["label"], link["kind"], link["revision"]) == (LABEL, "survey", 1)


def test_staleness_facts(lib: Library, cited: tuple[str, str]) -> None:
    pid, _ = cited
    save(lib)
    reg = lib.registry
    newer, _ = make_paper(lib, "2612.00002", first_public="2026-12-05")
    reg.record_observation("f1", action="fetched", paper_id=newer, project=LABEL)
    other, _ = make_paper(lib, "2612.00003", first_public="2026-12-06")
    reg.record_observation("f2", action="fetched", paper_id=other, project="elsewhere")
    v2 = reg.ensure_pending_version(pid, "arxiv", "v2", None, {})
    reg.attach_artifact(
        v2,
        digest="c" * 64,
        path="x",
        size=1,
        final_url="u",
        retrieved_at="2026-12-07T00:00:00Z",
        warnings=[],
        license_=None,
    )
    st = dossiers.get_dossier(lib, LABEL, "survey")["staleness"]
    assert st["days_since_cutoff"] >= 9 and st["papers_published_after_cutoff"] == 1
    assert [p["paper_id"] for p in st["published_after_cutoff_not_cited"]] == [newer]
    [nv] = st["cited_papers_with_newer_version"]
    assert nv["ref"] == "arxiv:2401.00001" and nv["latest_label"] == "v2"


def test_staleness_counts_every_historical_search_hit(lib: Library) -> None:
    save(lib)
    x, _ = make_paper(lib, "2612.00005", archived=False)
    y, _ = make_paper(lib, "2612.00006", archived=False)
    run = record_search_run(lib.registry, "refresh", "online", [], project=LABEL)
    record_search_papers(lib.registry, run, [x, y])
    with lib.registry.write() as c:  # both first public after the cut-off
        c.execute(
            "UPDATE papers SET first_public_date='2026-12-05' WHERE paper_id IN (?,?)", (x, y)
        )
    st = dossiers.get_dossier(lib, LABEL, "survey")["staleness"]
    assert st["papers_seen_under_label_after_cutoff"] == 2
    assert {p["paper_id"] for p in st["published_after_cutoff_not_cited"]} == {x, y}


def test_the_audit_is_recomputed_when_read(lib: Library, fake_rf: FakeRagflow) -> None:
    _, vid = make_paper(lib, "2401.00001")  # archived, not yet indexed
    r = save(lib)
    assert r["audit"]["quotes"] == {"pending": 1}  # type: ignore[index]
    index_version(lib, fake_rf, vid)
    d = dossiers.get_dossier(lib, LABEL, "survey")
    assert d["audit_at_save"]["quotes"] == {"pending": 1}
    assert d["audit_now"]["quotes"] == {"verified": 1}


def test_strict_save_refuses_and_stores_nothing(lib: Library, cited: tuple[str, str]) -> None:
    bad = TEXT + '[2] C. Someone, "Lost," NeurIPS, 2022.\n'
    with pytest.raises(LibraryError) as e:
        save(lib, bad, strict=True)
    assert e.value.code == "audit_failed" and "reference_without_identifier" in e.value.message
    assert dossiers.list_dossiers(lib)["dossiers"] == []
    assert save(lib, bad)["revision"] == 1  # without --strict the facts are stored with it


@pytest.mark.parametrize(
    "kw",
    [
        {"kind": "notes"},
        {"cutoff_date": "2999-01-01"},
        {"cutoff_date": "2026-02-30"},
        {"label": "bad label"},
        {"text": "   "},
    ],
)
def test_invalid_input_is_refused(lib: Library, kw: dict[str, str]) -> None:
    args = {"label": LABEL, "kind": "survey", "text": TEXT, "cutoff_date": "2026-12-01", **kw}
    with pytest.raises(LibraryError) as e:
        dossiers.save_dossier(lib, args.pop("label"), args.pop("kind"), args.pop("text"), **args)
    assert e.value.code == "invalid_argument"


def test_cli_round_trip(
    lib: Library, cited: tuple[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    f = tmp_path / "inv.md"
    f.write_text(TEXT)
    args = [
        "dossier",
        "save",
        LABEL,
        "--kind",
        "survey",
        "--file",
        str(f),
        "--cutoff",
        "2026-12-01",
    ]
    res = runner.invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    assert "revision 1" in res.output
    out = tmp_path / "back.md"
    exp = runner.invoke(
        cli.app, ["dossier", "export", LABEL, "--kind", "survey", "--out", str(out)]
    )
    assert exp.exit_code == 0 and out.read_text() == TEXT
    show = runner.invoke(cli.app, ["dossier", "show", LABEL, "--kind", "survey"])
    assert show.exit_code == 0 and "cut-off 2026-12-01" in show.output
    assert "survey: latest 1" in runner.invoke(cli.app, ["dossier", "list"]).output


def test_every_cli_command_exists_under_python_dash_m(tmp_path: Path) -> None:
    """``python -m agent_native_research_library.cli`` runs ``main()`` while the module is still
    executing: a command defined after that point exists for the console script but not here."""
    import subprocess
    import sys

    import typer

    root = typer.main.get_command(cli.app)
    subs: dict[str, Any] = getattr(root, "commands", {})
    groups = {"": root} | {n: c for n, c in subs.items() if hasattr(c, "commands")}
    assert {"dossier", "annotation", "novelty", "export"} <= groups.keys()
    assert {"fetch", "fetch-many", "ledger", "capture", "note-hint"}.isdisjoint(subs)
    for name, group in groups.items():
        out = subprocess.run(  # noqa: S603
            [
                sys.executable,
                "-m",
                "agent_native_research_library.cli",
                *([name] if name else []),
                "--help",
            ],
            capture_output=True,
            text=True,
            check=True,
            env={"COLUMNS": "200", "PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        ).stdout
        missing = [c for c in group.commands if c not in out]
        assert not missing, (name or "top level", missing)


def test_an_older_edition_archived_later_is_no_newer_version(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """A task with an earlier cut-off archives an older edition after the current one."""
    pid, _ = make_paper(lib, "2401.00001", archived=False)
    vids = {}
    for label, day in (("v2", "2026-12-01"), ("v1", "2026-12-02")):
        vid = lib.registry.ensure_pending_version(pid, "arxiv", label, None, {})
        vids[label], _ = lib.registry.attach_artifact(
            vid,
            digest=label[1] * 64,
            path="x",
            size=1,
            final_url="u",
            retrieved_at=f"{day}T00:00:00Z",
            warnings=[],
            license_=None,
        )
        with lib.registry.write() as c:
            c.execute("UPDATE versions SET created_at=? WHERE version_id=?", (day, vids[label]))

    def newer(label: str) -> list[str]:
        cite = {"ref": "r", "paper_id": pid, "version_id": vids[label]}
        found = dossiers._staleness(lib, LABEL, {"cutoff_date": "2026-12-01"}, [cite])
        return [v["latest_label"] for v in found["cited_papers_with_newer_version"]]

    assert newer("v2") == [] and newer("v1") == ["v2"]
    novelty.save_claims(lib, "demo", [claim("C1")])
    for label in ("v1", "v2"):
        ev(lib, pid, version_id=vids[label], locator={"section": label})
    flagged = {
        e["locator"]["section"]: "newer_version_archived" in e["flags"]
        for e in novelty.get_novelty_state(lib, "demo")["evidence"]
    }
    assert flagged == {"v1": True, "v2": False}
    assert audit._paper_facts(lib, lib.registry.get_paper(pid))["latest_version_id"] == vids["v2"]


def test_the_authors_searches_are_shown_to_every_member(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    pid, _ = make_paper(lib, "2601.00009", first_public="2026-12-03")
    receipt = SearchReceipt(
        receipt_id="r1",
        task_id="R1/main",
        query="gated retrieval",
        source="arxiv",
        purpose="survey",
        cutoff_date="2026-12-01",
        status="ok",
        count=2,
        hits=["https://arxiv.org/abs/2601.00009v1", "https://example.org/blog"],
    )
    search_receipts.record(lib, LABEL, receipt)
    save(lib, "# Survey\n")
    monkeypatch.setattr(lib.registry, "actor_uid", 4242)
    got = dossiers.get_dossier(lib, LABEL, "survey")
    assert [t["task"] for t in got["search_ledger"]["tasks"]] == ["R1/main"]
    [missed] = got["staleness"]["published_after_cutoff_not_cited"]
    assert missed["paper_id"] == pid


@pytest.mark.parametrize("named", [False, True])
def test_a_review_of_the_same_bytes_in_another_project(lib: Library, named: bool) -> None:
    """It read this text as a draft nobody had saved, or it names the other project's document."""
    text, other = "# Survey\n", "another.label"
    digest = audit.text_digest(text)
    save(lib, text)
    dossiers.save_dossier(lib, other, "survey", text, cutoff_date="2026-12-01")
    read = {"name": "survey", "digest": digest}
    read |= {"label": other, "kind": "survey", "revision": 1} if named else {}
    rid = review(lib, digest, project=other, inputs=[read])["review_id"]
    assert (
        research_reviews.link_review(lib, rid, other, "survey", 1)["relation"] == "reviewed_input"
    )
    if named:
        with pytest.raises(LibraryError, match=f"belongs to project {other}"):
            research_reviews.link_review(lib, rid, LABEL, "survey", 1)
    else:
        linked = research_reviews.link_review(lib, rid, LABEL, "survey", 1)
        assert linked["relation"] == "reviewed_input"


def test_a_review_of_a_named_document_is_none_of_its_copy(lib: Library) -> None:
    text, copy = "# Survey\n", "another.label"
    save(lib, text, project="repo")
    dossiers.save_dossier(lib, copy, "survey", text, cutoff_date="2026-12-01", project="repo")
    read = dict(
        name="survey", digest=audit.text_digest(text), label=LABEL, kind="survey", revision=1
    )
    rid = review(lib, read["digest"], project="repo", inputs=[read])["review_id"]
    for label, relation, state in (
        (LABEL, "reviewed_input", "reviewed_input"),
        (copy, "author_resolved", "none"),
    ):
        assert research_reviews.link_review(lib, rid, label, "survey", 1)["relation"] == relation
        assert dossiers.get_dossier(lib, label, "survey")["reviews"]["state"] == state


def test_a_review_of_something_else_does_not_count(lib: Library) -> None:
    text = "# Survey\n"
    save(lib, text)
    foreign = review(lib, "a" * 64, project="another.label")["review_id"]
    with pytest.raises(LibraryError, match="belongs to project another.label"):
        research_reviews.link_review(lib, foreign, LABEL, "survey", 1)
    only_survey = review(lib, audit.text_digest(text), project=LABEL)["review_id"]
    dossiers.save_dossier(
        lib,
        LABEL,
        "problem_inventory",
        f"Base survey: {LABEL} {audit.text_digest(text)}\n\nP01.\n",
        cutoff_date="2026-12-01",
        base_survey=f"1:{audit.text_digest(text)}",
        review_id=only_survey,
    )
    got = dossiers.get_dossier(lib, LABEL, "problem_inventory")["reviews"]
    assert got["state"] == "none" and [x["relation"] for x in got["linked"]] == ["author_resolved"]
    research_reviews.link_review(lib, only_survey, LABEL, "survey", 1)
    save(lib, text + "Changed.\n", review_id=only_survey)
    save(lib, text + "Changed again.\n")
    states = [dossiers.get_dossier(lib, LABEL, "survey", n)["reviews"]["state"] for n in (1, 2, 3)]
    assert states == ["reviewed_input", "author_resolved", "stale_review"]
