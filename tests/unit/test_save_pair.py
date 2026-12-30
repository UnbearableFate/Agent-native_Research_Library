"""One command for a draft survey/inventory pair (plan item 2): both revisions or neither, an
exact replay without an audit, both heads and both audits checked even when the survey row is
reused, and a revision-free base declaration. Confirmation stays two separate saves."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agent_native_research_library import audit, cli, dossiers
from agent_native_research_library.library import Library, LibraryError
from tests import native_fixtures as F
from tests.conftest import FakeRagflow
from tests.unit.test_native_evidence import ARX, cite, page_chunks
from tests.unit.test_native_extraction import ingest
from tests.unit.test_novelty import index_version
from tests.unit.test_release_b import review

LABEL = "domain-b.muon"
DAY = "2026-12-01"
SURVEY = "# Survey\n\nRQ1: matrices only.\n"
runner = CliRunner()


def inventory_of(survey: str, label: str = LABEL, extra: str = "") -> str:
    return f"Base survey: {label} {audit.text_digest(survey)}\n\n# Inventory\n\nP01 exploratory.\n{extra}"


def save(lib: Library, survey: str = SURVEY, inventory: str | None = None, **kw: Any) -> Any:
    kw.setdefault("cutoff_date", DAY)
    kw.setdefault("expected_survey", 0)
    kw.setdefault("expected_inventory", 0)
    return dossiers.save_pair(
        lib, LABEL, survey, inventory if inventory is not None else inventory_of(survey), **kw
    )


def counts(lib: Library) -> dict[str, int]:
    with lib.registry.read() as c:
        return {
            t: c.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: S608 -- fixed names
            for t in ("dossiers", "dossier_citations", "dossier_pins", "research_review_links")
        }


def test_a_pair_is_saved_together_and_replayed_without_an_audit(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = save(lib)
    assert (out["survey"]["revision"], out["inventory"]["revision"]) == (1, 1)
    assert not out["duplicate"] and not out["survey"]["reused"]
    assert out["pair_state"] == "inventory_draft"
    assert out["inventory"]["base_survey"]["dossier_id"] == out["survey"]["dossier_id"]
    d = dossiers.get_dossier(lib, LABEL, "problem_inventory")
    assert d["pair_state"] == "inventory_draft" and d["base_survey"]["revision"] == 1

    def no_audit(*a: Any, **k: Any) -> Any:
        raise AssertionError("a replay must not audit (the index may be down)")

    monkeypatch.setattr(audit, "audit_text", no_audit)
    again = save(lib)  # the same call after a lost acknowledgement
    assert again["duplicate"] and again["survey"]["dossier_id"] == out["survey"]["dossier_id"]
    for key in ("survey", "inventory"):  # the stored audits, since nothing was audited now
        stored = again[key]["audit_at_save"]
        assert stored["summary"] == out[key]["audit"] and stored["checkpoint"] is False
    assert again["inventory"]["dossier_id"] == out["inventory"]["dossier_id"]
    assert counts(lib)["dossiers"] == 2


def test_a_replay_needs_the_pin_to_name_the_stored_survey_row(lib: Library) -> None:
    out = save(lib)
    with lib.registry.write() as c:  # a tampered pin: the pair no longer replays
        c.execute(
            "UPDATE dossier_pins SET digest=? WHERE dossier_id=?",
            ("e" * 64, out["inventory"]["dossier_id"]),
        )
    with pytest.raises(LibraryError) as e:
        save(lib)
    assert e.value.code == "stale_head" and counts(lib)["dossiers"] == 2


def test_a_failure_in_the_second_row_rolls_back_the_first(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    rid = review(lib, audit.text_digest(SURVEY))["review_id"]
    before = counts(lib)
    real = dossiers._pinned_survey

    def failing(*a: Any, **k: Any) -> Any:
        real(*a, **k)
        raise LibraryError("base_survey_mismatch", "injected after the survey row was written")

    monkeypatch.setattr(dossiers, "_pinned_survey", failing)
    with pytest.raises(LibraryError):
        save(lib, review_id=rid)
    assert counts(lib) == before


def test_a_failure_in_the_second_review_link_rolls_back_everything(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    rid = review(lib, audit.text_digest(SURVEY))["review_id"]
    before = counts(lib)
    real = dossiers._link
    calls: list[str] = []

    def second_fails(c: Any, rid_: str, row: dict[str, Any], now: str) -> Any:
        calls.append(row["kind"])
        if len(calls) == 2:
            raise LibraryError("invalid_argument", "injected at the inventory's link")
        return real(c, rid_, row, now)

    monkeypatch.setattr(dossiers, "_link", second_fails)
    with pytest.raises(LibraryError):
        save(lib, review_id=rid)
    assert calls == ["survey", "problem_inventory"] and counts(lib) == before


def test_a_stopped_two_command_flow_resumes_with_the_observed_head(lib: Library) -> None:
    s1 = dossiers.save_dossier(lib, LABEL, "survey", SURVEY, cutoff_date=DAY)
    with pytest.raises(LibraryError) as e:  # the head before the interrupted survey save
        save(lib)
    assert e.value.code == "stale_head"
    out = save(lib, expected_survey=1)
    assert out["survey"]["reused"] and out["survey"]["dossier_id"] == s1["dossier_id"]
    assert out["inventory"]["revision"] == 1 and counts(lib)["dossiers"] == 2


def test_a_stale_head_is_never_answered_by_a_repeated_survey(lib: Library) -> None:
    other = SURVEY + "RQ2.\n"
    for text in (SURVEY, other, SURVEY):  # A r1, B r2, A r3
        dossiers.save_dossier(lib, LABEL, "survey", text, cutoff_date=DAY)
    with pytest.raises(LibraryError) as e:
        save(lib, expected_survey=1)
    assert e.value.code == "stale_head" and counts(lib)["dossiers"] == 3


def test_a_peer_write_during_the_audit_refuses_the_pair(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = audit.audit_text

    def peer(lib_: Library, text: str, **k: Any) -> Any:
        out = real(lib_, text, **k)
        if k.get("name", "").endswith("problem_inventory"):
            dossiers.save_dossier(lib, LABEL, "survey", SURVEY + "peer\n", cutoff_date=DAY)
        return out

    monkeypatch.setattr(audit, "audit_text", peer)
    with pytest.raises(LibraryError) as e:
        save(lib)
    assert e.value.code == "stale_head"
    assert [d["kind"] for d in dossiers.list_dossiers(lib, LABEL)["dossiers"]] == ["survey"]


def test_a_reused_survey_whose_fresh_checkpoint_fails_refuses_the_pair(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    r = ingest(lib, F.paper_pdf("v3"), extract=False)
    index_version(lib, fake_rf, r["version_id"], page_chunks())
    survey = cite(F.ABSENT[0], f"{ARX}v3")  # a misquote of an indexed version
    dossiers.save_dossier(
        lib, LABEL, "survey", survey, cutoff_date=DAY, evidence_mode="local_only"
    )  # the draft: pending, not cleared
    before = counts(lib)
    with pytest.raises(LibraryError) as e:
        save(lib, survey, expected_survey=1, checkpoint=True)
    assert e.value.code == "audit_failed" and "survey" in e.value.message
    assert counts(lib) == before


def test_the_base_declaration_is_exact(lib: Library) -> None:
    sd = audit.text_digest(SURVEY)
    body = "# Inventory\n\nP01.\n"
    cases = {
        body: "base_survey_undeclared",
        f"Base survey: {LABEL} {sd}\nBase survey: {LABEL} {sd}\n{body}": "base_survey_contradicts",
        f"Base survey: other.label {sd}\n{body}": "base_survey_contradicts",
        f"Base survey: {LABEL} {'e' * 64}\n{body}": "base_survey_contradicts",
        f"Base survey: {LABEL} r1 {sd}\n{body}": "base_survey_contradicts",  # legacy revision
    }
    for text, code in cases.items():
        with pytest.raises(LibraryError) as e:
            save(lib, inventory=text)
        assert e.value.code == code, text
    assert counts(lib)["dossiers"] == 0
    s1 = dossiers.save_dossier(lib, LABEL, "survey", SURVEY, cutoff_date=DAY)
    with pytest.raises(LibraryError) as e:  # a single save whose declaration contradicts its pin
        dossiers.save_dossier(
            lib,
            LABEL,
            "problem_inventory",
            f"Base survey: {LABEL} {'e' * 64}\n{body}",
            cutoff_date=DAY,
            base_survey=f"1:{s1['digest']}",
        )
    assert e.value.code == "base_survey_contradicts"
    ok = dossiers.save_dossier(
        lib,
        LABEL,
        "problem_inventory",
        inventory_of(SURVEY),
        cutoff_date=DAY,
        base_survey=f"1:{s1['digest']}",
    )
    assert ok["revision"] == 1


def test_a_review_is_linked_to_both_rows(lib: Library) -> None:
    inv = inventory_of(SURVEY)
    rid = review(
        lib,
        audit.text_digest(SURVEY),
        inputs=[
            {"name": "survey.md", "digest": audit.text_digest(SURVEY)},
            {"name": "problem_inventory.md", "digest": audit.text_digest(inv)},
        ],
    )["review_id"]
    out = save(lib, review_id=rid)
    assert [lk["relation"] for lk in out["review_links"]] == ["reviewed_input"] * 2
    again = save(lib, review_id=rid)  # idempotent on replay
    assert again["duplicate"] and counts(lib)["research_review_links"] == 2


def test_confirmation_stays_two_saves_and_needs_no_regeneration(lib: Library) -> None:
    inv = inventory_of(SURVEY)
    save(lib, inventory=inv)
    s2 = dossiers.save_dossier(
        lib, LABEL, "survey", SURVEY, cutoff_date=DAY, confirmed=True, checkpoint=True
    )
    assert s2["revision"] == 2
    with pytest.raises(LibraryError) as e:  # the draft r1 pin is still no consent
        dossiers.save_dossier(
            lib,
            LABEL,
            "problem_inventory",
            inv,
            cutoff_date=DAY,
            confirmed=True,
            checkpoint=True,
            base_survey=f"1:{s2['digest']}",
        )
    assert e.value.code == "base_survey_unconfirmed"
    i2 = dossiers.save_dossier(  # the same bytes: the declaration names the digest, not r1
        lib,
        LABEL,
        "problem_inventory",
        inv,
        cutoff_date=DAY,
        confirmed=True,
        checkpoint=True,
        base_survey=f"2:{s2['digest']}",
    )
    assert i2["revision"] == 2
    assert dossiers.get_dossier(lib, LABEL, "problem_inventory")["pair_state"] == "confirmed_pair"


def test_the_cli_saves_canonical_text_and_refuses_invalid_utf8(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    s, i = tmp_path / "survey.md", tmp_path / "problem_inventory.md"
    s.write_bytes(SURVEY.replace("\n", "\r\n").encode())
    i.write_bytes(inventory_of(SURVEY).encode())  # declares the canonical (LF) digest
    base = [
        "dossier",
        "save-pair",
        LABEL,
        "--survey",
        str(s),
        "--inventory",
        str(i),
        "--cutoff",
        DAY,
        "--expected-survey",
        "0",
        "--expected-inventory",
        "0",
        "--json",
    ]
    res = runner.invoke(cli.app, base)
    assert res.exit_code == 0, res.output
    out = json.loads(res.output)
    assert (
        out["survey"]["digest"] == audit.text_digest(SURVEY) and out["inventory"]["revision"] == 1
    )
    again = runner.invoke(cli.app, base)
    assert again.exit_code == 0 and json.loads(again.output)["duplicate"]
    s.write_bytes(b"# Survey\n\n\xff broken\n")
    res = runner.invoke(cli.app, [*base[:-4], "1", "--expected-inventory", "1", "--json"])
    assert res.exit_code == 1 and counts(lib)["dossiers"] == 2  # refused, not a usage error
    i.write_text("# no declaration\n")
    s.write_text(SURVEY + "more\n")
    res = runner.invoke(cli.app, [*base[:-4], "1", "--expected-inventory", "1", "--json"])
    assert res.exit_code != 0 and "base_survey_undeclared" in res.output


def test_the_documented_cli_sequence_reaches_a_refresh_plan(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The skill's commands in order: save-pair, confirm the survey, repin and confirm the
    inventory (two approvals), record a receipt, plan the refresh."""
    from agent_native_research_library import search_receipts

    monkeypatch.setattr(cli, "_lib", lambda: lib)
    s, i = tmp_path / "survey.md", tmp_path / "problem_inventory.md"
    s.write_text(SURVEY)
    i.write_text(inventory_of(SURVEY))
    common = ["--cutoff", DAY, "--project", LABEL, "--task-id", "R1/survey", "--json"]

    def run(*args: str) -> dict[str, Any]:
        res = runner.invoke(cli.app, [*args, *common])
        assert res.exit_code == 0, res.output
        return json.loads(res.output)

    out = run("dossier", "save-pair", LABEL, "--survey", str(s), "--inventory", str(i),
              "--expected-survey", "0", "--expected-inventory", "0")  # fmt: skip
    survey_head, inventory_head = out["survey"]["revision"], out["inventory"]["revision"]
    s2 = run("dossier", "save", LABEL, "--kind", "survey", "--file", str(s),
             "--expected-latest", str(survey_head), "--confirmed", "--checkpoint")  # fmt: skip
    i2 = run("dossier", "save", LABEL, "--kind", "problem_inventory", "--file", str(i),
             "--base-survey", f"{s2['revision']}:{s2['digest']}",
             "--expected-latest", str(inventory_head), "--confirmed", "--checkpoint")  # fmt: skip
    assert (s2["revision"], i2["revision"]) == (2, 2)
    search_receipts.record_many(
        lib,
        LABEL,
        [{"receipt_id": "a1", "task_id": "R1/RQ1/main", "query": "Muon", "source": "arxiv",
          "purpose": "survey", "cutoff_date": DAY, "status": "ok", "count": 0, "hits": []}],
    )  # fmt: skip
    res = runner.invoke(
        cli.app,
        ["refresh", "plan", LABEL, "--run", "R2", "--cutoff", DAY, "--project", LABEL, "--json"],
    )
    assert res.exit_code == 0, res.output
    plan = json.loads(res.output)
    assert plan["base_runs"] == ["R1"] and plan["counts"]["pending"] == 1


def test_a_reused_survey_is_checked_fresh_when_a_new_inventory_is_pinned(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_native_research_library import native_text
    from tests.unit.test_native_extraction import version

    r = ingest(lib, F.paper_pdf("v3"))  # native text only
    survey = cite(F.PRESENT[1][0], f"{ARX}v3")
    first = save(lib, survey, checkpoint=True)
    assert first["survey"]["audit"]["strict_problems"] == 0
    real = audit.audit_text

    def withdraw_after_survey(lib_: Library, text: str, **k: Any) -> Any:
        out = real(lib_, text, **k)
        if k["name"].endswith("/survey"):  # between the two audits of one save
            v = version(lib, r["version_id"])
            native_text.revoke(lib, v["digest"])
            native_text.extract(lib, v)
        return out

    monkeypatch.setattr(audit, "audit_text", withdraw_after_survey)
    before = counts(lib)
    with pytest.raises(LibraryError) as e:
        save(lib, survey, inventory_of(survey, extra="P02.\n"), expected_survey=1,
             expected_inventory=1, checkpoint=True)  # fmt: skip
    assert e.value.code == "stale_checkpoint" and counts(lib) == before


def test_the_skill_commands_run_as_written(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The deep-research skill's own save, confirm and refresh commands, with its variables
    filled in: a skill edit that drops an argument the chain needs fails here."""
    import re
    import shlex

    from agent_native_research_library import search_receipts

    skill = (Path(__file__).resolve().parents[2] / "skills/deep-research/SKILL.md").read_text()
    assert "[save-pair.md](save-pair.md)" in skill
    protocol = (
        Path(__file__).resolve().parents[2] / "skills/deep-research/save-pair.md"
    ).read_text()
    pair_cmd = re.search(r"^research-library dossier save-pair .*$", protocol, re.M)
    confirm_cmd = re.search(
        r'`(research-library dossier save "\$label" --kind survey [^`]*)`', protocol
    )
    refresh_cmd = re.search(r"`(research-library refresh plan [^`]*)`", skill)
    assert pair_cmd and confirm_cmd and refresh_cmd
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    monkeypatch.chdir(tmp_path)
    Path("survey.md").write_text(SURVEY)
    Path("problem_inventory.md").write_text(inventory_of(SURVEY))
    env = {"label": LABEL, "cutoff": DAY, "run": "R1", "run_dir": str(tmp_path),
           "survey_head": "0", "inventory_head": "0"}  # fmt: skip

    def run(command: str, drop: tuple[str, ...] = ()) -> dict[str, Any]:
        args = shlex.split(re.sub(r"\$(\w+)", lambda m: env[m.group(1)], command))
        assert args[0] == "research-library"
        args = args[1:]
        for flag in drop:  # an optional flag the skill says to omit here
            i = args.index(flag)
            del args[i : i + 2]
        res = runner.invoke(cli.app, args)
        assert res.exit_code == 0, (args, res.output)
        return json.loads(res.output)

    out = run(pair_cmd.group(0).replace('--review-id "$review" ', ""))
    env["survey_head"] = str(out["survey"]["revision"])  # as the skill says: the returned heads
    env["inventory_head"] = str(out["inventory"]["revision"])
    s2 = run(confirm_cmd.group(1))
    inv_cmd = (
        confirm_cmd.group(1)
        .replace(
            "--kind survey --file survey.md", "--kind problem_inventory --file problem_inventory.md"
        )
        .replace('"$survey_head"', '"$inventory_head"')
        + f" --base-survey {s2['revision']}:{s2['digest']}"
    )
    i2 = run(inv_cmd)
    assert dossiers.get_dossier(lib, LABEL, "problem_inventory")["pair_state"] == "confirmed_pair"
    assert i2["revision"] == 2
    search_receipts.record_many(
        lib,
        LABEL,
        [{"receipt_id": "a1", "task_id": "R1/RQ1/main", "query": "Muon", "source": "arxiv",
          "purpose": "survey", "cutoff_date": DAY, "status": "ok", "count": 0, "hits": []}],
    )  # fmt: skip
    env["run"] = "R2"
    plan = run(refresh_cmd.group(1))
    assert plan["base_runs"] == ["R1"] and plan["counts"]["pending"] == 1
