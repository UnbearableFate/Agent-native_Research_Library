"""ADR 0011 D8: domain dossiers are append-only, audited at save time and when read, and linked from
the papers they cite."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agent_native_research_library import cli, dossiers, service
from agent_native_research_library.library import Library, LibraryError
from tests.conftest import FakeRagflow
from tests.unit.test_novelty import (
    fake_arxiv,  # noqa: F401 - fixture
    index_version,
    make_paper,
)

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
    return dossiers.save_dossier(lib, LABEL, "problem_inventory", text, **kw)  # type: ignore[arg-type]


def test_revisions_are_append_only_and_confirmation_is_a_new_revision(
    lib: Library, cited: tuple[str, str]
) -> None:
    r1 = save(lib, agent="main", model="claude-opus-5-5", project="repo", task_id="R261210/inv")
    assert r1["revision"] == 1 and not r1["duplicate"] and r1["confirmed"] is False
    assert r1["audit"]["quotes"] == {"verified": 1}  # type: ignore[index]
    assert save(lib)["duplicate"] is True  # same text, same cut-off
    r2 = save(lib, confirmed=True)  # the owner confirmed it: recorded as a revision
    assert (r2["revision"], r2["confirmed"], r2["duplicate"]) == (2, True, False)
    assert save(lib, confirmed=False)["revision"] == 2  # a weaker declaration changes nothing
    r3 = save(lib, TEXT + "\nP2. More.\n")
    assert r3["revision"] == 3
    assert save(lib, cutoff_date="2026-12-05")["revision"] == 4  # same text, later cut-off
    got = dossiers.get_dossier(lib, LABEL, "problem_inventory", "confirmed")
    assert got["revision"] == 2 and got["text"] == TEXT
    assert [r["revision"] for r in got["revisions"]] == [1, 2, 3, 4]
    [item] = dossiers.list_dossiers(lib, "domain-b.")["dossiers"]
    assert item["latest"]["revision"] == 4 and item["confirmed"]["revision"] == 2
    assert dossiers.list_dossiers(lib, "domain-a.")["dossiers"] == []
    diff = dossiers.diff_dossier(lib, LABEL, "problem_inventory", 2, 3)
    assert "+P2. More." in diff


def test_citations_link_the_paper_and_record_the_version(
    lib: Library, cited: tuple[str, str]
) -> None:
    pid, vid = cited
    save(lib)
    d = dossiers.get_dossier(lib, LABEL, "problem_inventory")
    [c] = d["citations"]
    assert (c["ref"], c["paper_id"], c["version_id"]) == ("arxiv:2401.00001", pid, vid)
    assert c["detail"]["quotes"] == {"verified": 1} and c["detail"]["title"] == "exact"
    [link] = service.get_paper(lib, pid)["dossiers"]
    assert (link["label"], link["kind"], link["revision"]) == (LABEL, "problem_inventory", 1)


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
    st = dossiers.get_dossier(lib, LABEL, "problem_inventory")["staleness"]
    assert st["days_since_cutoff"] >= 9 and st["papers_published_after_cutoff"] == 1
    assert [p["paper_id"] for p in st["published_after_cutoff_not_cited"]] == [newer]
    [nv] = st["cited_papers_with_newer_version"]
    assert nv["ref"] == "arxiv:2401.00001" and nv["latest_label"] == "v2"


@pytest.mark.asyncio
async def test_staleness_counts_every_hit_of_the_labels_searches_whoever_found_it_first(
    lib: Library,
    cited: tuple[str, str],
    fake_arxiv: dict[str, Any],  # noqa: F811
) -> None:
    """A paper first discovered by an unrelated search is still new for the label when the
    label's refresh search returns it."""
    from tests.unit.test_novelty import _arxiv_page

    save(lib)
    fake_arxiv["page"] = _arxiv_page("2612.00005")
    await service.search_online(lib, "elsewhere", sources=["arxiv"])  # no project: discovers X
    fake_arxiv["page"] = _arxiv_page("2612.00005", "2612.00006")
    out = await service.search_online(
        lib, "refresh", sources=["arxiv"], project=LABEL, task_id="R261220/survey-b/critics"
    )
    x, y = (r["paper_id"] for r in out["results"])
    with lib.registry.write() as c:  # both first public after the cut-off
        c.execute(
            "UPDATE papers SET first_public_date='2026-12-05' WHERE paper_id IN (?,?)", (x, y)
        )
    st = dossiers.get_dossier(lib, LABEL, "problem_inventory")["staleness"]
    assert st["papers_seen_under_label_after_cutoff"] == 2
    assert {p["paper_id"] for p in st["published_after_cutoff_not_cited"]} == {x, y}


def test_the_audit_is_recomputed_when_read(lib: Library, fake_rf: FakeRagflow) -> None:
    _, vid = make_paper(lib, "2401.00001")  # archived, not yet indexed
    r = save(lib)
    assert r["audit"]["quotes"] == {"pending": 1}  # type: ignore[index]
    index_version(lib, fake_rf, vid)
    d = dossiers.get_dossier(lib, LABEL, "problem_inventory")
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
    assert "dossier" in groups and len(subs) > 20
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
