"""Gate B: batch receipts, the read-only progress snapshot, the structured inventory -> survey pin
and review records bound to their inputs, through the library, the CLI and MCP."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

import pytest
from fastmcp import Client
from typer.testing import CliRunner

from agent_native_research_library import (
    cli,
    dossiers,
    mcp_server,
    novelty,
    progress,
    research_reviews,
    search_receipts,
)
from agent_native_research_library.config import load_config
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.research_policy import research_policy
from agent_native_research_library.worker import Worker
from tests import native_fixtures as F
from tests.conftest import FakeRagflow, submit_pdf
from tests.unit.test_native_evidence import Forbidden

LABEL = "domain-b.muon"
DAY = "2026-12-01"
runner = CliRunner()


def receipt(rid: str, **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "receipt_id": rid,
        "task_id": "R1/RQ1/main",
        "query": "Muon optimizer",
        "source": "arxiv",
        "purpose": "survey",
        "cutoff_date": DAY,
        "window_from": 2024,
        "window_to": 2026,
        "status": "ok",
        "count": 0,
        "hits": [],
    }
    body.update(over)
    return body


# -- 1. batch receipts ----------------------------------------------------------------------------
def test_a_batch_records_each_item_on_its_own(lib: Library) -> None:
    novelty.save_claims(
        lib, LABEL, [{"claim_id": "C1", "kind": "mechanism", "text": "x", "conditions": ["c"]}]
    )
    batch = [
        receipt("R1"),  # a true zero
        receipt("R2", status="failed", count=None, detail="HTTP 429"),
        receipt("R3", status="not_run", count=None, detail="no API key"),
        receipt("R4", status="ok", count=None),  # invalid: a count is required
        receipt("R5", claim_id="C1", claim_revision=7, purpose="window"),  # stale revision
        {"receipt_id": "R6"},  # malformed
        "not an object",
    ]
    out = search_receipts.record_many(lib, LABEL, batch)
    ok = {r["receipt_id"]: r for r in out["results"] if r["ok"]}
    bad = {r["index"]: r for r in out["results"] if not r["ok"]}
    assert set(ok) == {"R1", "R2", "R3"} and out["recorded"] == 3
    assert bad[3]["error_code"] == "invalid_argument" and bad[4]["error_code"] == "conflict"
    assert bad[5]["receipt_id"] == "R6" and bad[6]["receipt_id"] is None
    again = search_receipts.record_many(lib, LABEL, batch)  # after a lost acknowledgement
    assert again["recorded"] == 0 and again["duplicates"] == 3 and again["errors"] == 4
    assert [r["run_id"] for r in again["results"] if r["ok"]] == [
        ok[k]["run_id"] for k in ("R1", "R2", "R3")
    ]
    changed = search_receipts.record_many(lib, LABEL, [receipt("R1", count=5)])
    assert changed["results"][0]["error_code"] == "conflict"  # same id, other content
    hist = search_receipts.history(lib, LABEL, "R1/")["receipts"]
    assert [h["receipt"]["status"] for h in hist] == ["ok", "failed", "not_run"]
    search_receipts.record_many(lib, LABEL, [receipt("other", task_id="R10/RQ1/main")])
    assert search_receipts.history(lib, LABEL, "R1")["receipts"] == hist
    with pytest.raises(LibraryError):
        search_receipts.record_many(lib, LABEL, [])
    with pytest.raises(LibraryError):
        search_receipts.record_many(lib, LABEL, [receipt(f"X{i}") for i in range(101)])


# -- 2. read-only progress ---------------------------------------------------------------------------
def table_state(lib: Library) -> dict[str, list[tuple[Any, ...]]]:
    with lib.registry.read() as c:
        return {
            t: [tuple(r) for r in c.execute(f"SELECT * FROM {t} ORDER BY rowid")]  # noqa: S608
            for t in ("jobs", "versions", "observations", "novelty_evidence", "search_runs")
        }


def test_progress_is_a_read_only_snapshot(lib: Library, monkeypatch: pytest.MonkeyPatch) -> None:
    data = F.paper_pdf()
    r = submit_pdf(lib, "arxiv:2402.12345v3", project=LABEL, data=data)
    with lib.registry.read() as c:
        sid = c.execute(
            "SELECT submission_id FROM survey_items WHERE job_id=?", (r["job_id"],)
        ).fetchone()[0]
    search_receipts.record_many(lib, LABEL, [receipt("R1", task_id="R1/RQ1/main")])
    spy = Forbidden()
    monkeypatch.setattr(lib, "_ragflow", spy)
    before = table_state(lib)
    snap = progress.get_progress(lib, LABEL, submission_ids=[sid, "nope"])
    assert table_state(lib) == before and spy.calls == []  # no lease, no job, no write
    [item] = snap["items"]
    assert item["import_state"] == "queued" and item["version_id"] is None
    assert item["native"] is None and item["index"] is None and item["evidence"] is None
    assert snap["unknown_submissions"] == ["nope"]
    Worker(lib, types=["survey_import"]).run_once()
    [item] = progress.get_progress(lib, LABEL, submission_ids=[sid])["items"]
    assert item["import_state"] == "succeeded" and item["version_id"]
    assert item["native"]["state"] == "pending" and item["index"]["job_state"] == "queued"
    Worker(lib, types=["native_extract"]).run_once()
    novelty.save_claims(
        lib, LABEL, [{"claim_id": "C1", "kind": "mechanism", "text": "x", "conditions": ["c"]}]
    )
    novelty.save_evidence(
        lib, project=LABEL, claim_id="C1", expected_claim_revision=1,
        paper_id=item["paper_id"], version_id=item["version_id"],
        excerpt=F.ABSENT[0], locator={"page": 1}, basis="fulltext", evidence_mode="local_only",
    )  # fmt: skip
    before = table_state(lib)
    [item] = progress.get_progress(lib, LABEL, submission_ids=[sid])["items"]
    assert table_state(lib) == before
    assert item["native"]["state"] == "ready"
    assert item["evidence"] == {
        "quote_states": {"pending": 1},
        "pending_reasons": {"native_miss": 1},
    }
    by_task = progress.get_progress(lib, LABEL, task_prefix="R1/")
    assert by_task["search_receipts"] == {"by_status": {"ok": 1}, "tasks": 1, "receipts": 1}
    assert by_task["items"] == []  # the item had no task id: unknown, not counted
    assert progress.get_progress(lib, "other-project", submission_ids=[sid])["items"] == []
    with pytest.raises(LibraryError):
        progress.get_progress(lib, LABEL)
    assert spy.calls == []


# -- 3. structured inventory pin ----------------------------------------------------------------------
SURVEY = "# Survey\n\nRQ1: matrices only.\n"
INVENTORY = "# Inventory\n\nP01 exploratory.\n"


def survey(lib: Library, text: str = SURVEY, **kw: Any) -> dict[str, Any]:
    kw.setdefault("cutoff_date", DAY)
    if kw.get("confirmed"):
        kw.setdefault("checkpoint", True)
    return dossiers.save_dossier(lib, LABEL, "survey", text, **kw)


def inventory(
    lib: Library, base: dict[str, Any] | str, text: str = INVENTORY, **kw: Any
) -> dict[str, Any]:
    kw.setdefault("cutoff_date", DAY)
    if kw.get("confirmed"):
        kw.setdefault("checkpoint", True)
    pin = base if isinstance(base, str) else f"{base['revision']}:{base['digest']}"
    return dossiers.save_dossier(lib, LABEL, "problem_inventory", text, base_survey=pin, **kw)


def pair(lib: Library) -> dict[str, Any] | None:
    items = dossiers.list_dossiers(lib, LABEL)["dossiers"]
    pairs = {json.dumps(i["latest_confirmed_pair"], sort_keys=True) for i in items}
    assert len(pairs) == 1  # one value per label, on every kind's entry
    return items[0]["latest_confirmed_pair"]


def test_the_pin_is_validated_in_the_write(lib: Library) -> None:
    s1 = survey(lib)
    with pytest.raises(LibraryError) as e:
        dossiers.save_dossier(lib, LABEL, "problem_inventory", INVENTORY, cutoff_date=DAY)
    assert e.value.code == "base_survey_required"
    for pin, code in (
        (f"1:{'0' * 64}", "base_survey_mismatch"),
        (f"9:{s1['digest']}", "base_survey_not_found"),
        ("1:abc", "invalid_argument"),
    ):
        with pytest.raises(LibraryError) as e:
            inventory(lib, pin)
        assert e.value.code == code
    with pytest.raises(LibraryError) as e:
        inventory(lib, s1, cutoff_date="2026-11-30")
    assert e.value.code == "base_survey_cutoff_mismatch"
    with pytest.raises(LibraryError) as e:
        dossiers.save_dossier(
            lib, LABEL, "survey", SURVEY, cutoff_date=DAY, base_survey=f"1:{s1['digest']}"
        )
    assert e.value.code == "invalid_argument"
    assert dossiers.list_dossiers(lib, LABEL)["dossiers"][0]["kind"] == "survey"  # nothing else


def test_confirmation_never_transfers_to_identical_bytes_and_pairs_change_atomically(
    lib: Library,
) -> None:
    s1 = survey(lib)  # a draft
    i1 = inventory(lib, s1)
    d = dossiers.get_dossier(lib, LABEL, "problem_inventory")
    assert d["pair_state"] == "inventory_draft" and d["base_survey"]["revision"] == 1
    assert pair(lib) is None
    s2 = survey(lib, confirmed=True)  # confirming creates r2 with the same bytes
    assert (s2["revision"], s2["digest"]) == (2, s1["digest"])
    with pytest.raises(LibraryError) as e:  # the draft r1 pin is not consent, even for equal bytes
        inventory(lib, s1, confirmed=True)
    assert e.value.code == "base_survey_unconfirmed"
    assert pair(lib) is None
    i2 = inventory(lib, s2, confirmed=True)  # explicit repin to the confirmed revision
    assert i2["revision"] == 2 and i2["base_survey"]["revision"] == 2
    assert dossiers.get_dossier(lib, LABEL, "problem_inventory")["pair_state"] == "confirmed_pair"
    p = pair(lib)
    assert p is not None
    assert (p["survey"]["revision"], p["inventory"]["revision"]) == (2, 2)
    assert (p["survey"]["digest"], p["inventory"]["digest"]) == (s2["digest"], i2["digest"])
    # between approvals: a new draft survey and a draft inventory on it leave the old pair
    s3 = survey(lib, SURVEY + "RQ2 added.\n")
    inventory(lib, s3, INVENTORY + "P02 draft.\n")
    assert pair(lib) == p
    old = dossiers.get_dossier(lib, LABEL, "problem_inventory", 1)
    assert old["pair_state"] == "inventory_draft" and i1["revision"] == 1


def test_retries_dedupe_stale_writers_rebase_and_concurrent_writers_conflict(lib: Library) -> None:
    s1 = survey(lib, expected_latest=0)
    first = inventory(lib, s1, expected_latest=0)
    again = inventory(lib, s1, expected_latest=0)  # the same save after a lost acknowledgement
    assert again["duplicate"] and again["revision"] == first["revision"] == 1
    with pytest.raises(LibraryError) as e:  # a writer that has not seen revision 1
        inventory(lib, s1, INVENTORY + "P02.\n", expected_latest=0)
    assert e.value.code == "stale_head"
    s2 = survey(lib, SURVEY + "more\n")
    moved = inventory(lib, s2, expected_latest=1)  # same bytes, new pin: a new revision
    assert moved["revision"] == 2 and not moved["duplicate"]
    results: list[Any] = []

    def write(n: int) -> None:
        try:
            results.append(inventory(lib, s2, INVENTORY + f"writer {n}\n", expected_latest=2))
        except LibraryError as err:
            results.append(err.code)

    threads = [threading.Thread(target=write, args=(n,)) for n in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for r in results if isinstance(r, dict)) == 1
    assert sorted(r for r in results if isinstance(r, str)) == ["stale_head"] * 3


def test_legacy_and_tampered_links_never_qualify(lib: Library) -> None:
    s = survey(lib, confirmed=True)
    with lib.registry.write() as c:  # an inventory saved before pins existed
        c.execute(
            "INSERT INTO dossiers (dossier_id,label,kind,revision,text,digest,cutoff_date,"
            "confirmed,audit_json,created_at) VALUES ('legacy',?,'problem_inventory',1,?,?,?,1,?,?)",
            (LABEL, INVENTORY, "f" * 64, DAY, json.dumps({"summary": {}, "problems": []}), "x"),
        )
    d = dossiers.get_dossier(lib, LABEL, "problem_inventory")
    assert d["pair_state"] == "legacy_unpaired" and d["base_survey"] is None
    assert pair(lib) is None
    good = inventory(lib, s, confirmed=True)
    assert pair(lib)["inventory"]["revision"] == good["revision"]
    with lib.registry.write() as c:
        c.execute(
            "UPDATE dossier_pins SET digest=? WHERE dossier_id=?", ("e" * 64, good["dossier_id"])
        )
    assert dossiers.get_dossier(lib, LABEL, "problem_inventory")["pair_state"] == "invalid_pin"
    assert pair(lib) is None


def test_pairs_through_the_cli_and_mcp(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    monkeypatch.setattr(mcp_server, "_lib", lib)
    sf, inv = tmp_path / "survey.md", tmp_path / "inv.md"
    sf.write_text(SURVEY)
    inv.write_text(INVENTORY)
    base = ["dossier", "save", LABEL, "--file"]
    res = runner.invoke(cli.app, [*base, str(sf), "--kind", "survey", "--cutoff", DAY, "--confirmed",
                                  "--checkpoint", "--expected-latest", "0", "--json"])  # fmt: skip
    assert res.exit_code == 0, res.output
    s = json.loads(res.output)
    res = runner.invoke(cli.app, [*base, str(inv), "--kind", "problem_inventory", "--cutoff", DAY])
    assert res.exit_code == 1 and "base_survey_required" in res.output
    res = runner.invoke(cli.app, [*base, str(inv), "--kind", "problem_inventory", "--cutoff", DAY,
                                  "--base-survey", f"{s['revision']}:{s['digest']}", "--confirmed",
                                  "--checkpoint", "--json"])  # fmt: skip
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["base_survey"]["revision"] == 1
    show = runner.invoke(cli.app, ["dossier", "show", LABEL, "--kind", "problem_inventory"])
    assert "pair: confirmed_pair (survey revision 1" in show.output
    listing = runner.invoke(cli.app, ["dossier", "list"]).output
    assert f"{LABEL} latest confirmed pair: survey 1 + inventory 1" in listing

    async def via_mcp() -> None:
        async with Client(mcp_server.mcp) as c:
            got = (
                await c.call_tool("get_dossier", {"label": LABEL, "kind": "problem_inventory"})
            ).data
            assert got["pair_state"] == "confirmed_pair"
            assert got["base_survey"]["digest"] == s["digest"]
            items = (await c.call_tool("list_dossiers", {"prefix": LABEL})).data["dossiers"]
            assert items[0]["latest_confirmed_pair"]["survey"]["digest"] == s["digest"]

    import asyncio

    asyncio.run(via_mcp())


# -- 4. bound review records ------------------------------------------------------------------------
def review(lib: Library, digest: str, **over: Any) -> dict[str, Any]:
    args: dict[str, Any] = {
        "project": LABEL,
        "inputs": [{"name": "survey.md", "digest": digest}],
        "status": "completed",
        "session_model": "claude-opus-5-5",
        "reviewer_model": "gpt-6.3-astra",
        "reviewer_cli": "pi",
        "reviewer_effort": "high",
        "identity_evidence": "model id echoed in the run's JSON events",
        "observed_models": ["gpt-6.3-astra"],
        "cutoff_date": DAY,
        "capability_gaps": ["no web search in the reviewer argv"],
        "search_attempted": ["local library"],
        "search_unavailable": ["web"],
        "dispositions": [{"finding": "RQ1 lacks a counterexample", "disposition": "accepted"}],
        "unresolved": ["matched wall time unknown"],
    }
    args.update(over)
    return research_reviews.record_review(lib, **args)


def test_a_completed_review_needs_an_attributable_other_family_reviewer(lib: Library) -> None:
    digest = "a" * 64
    ok = review(lib, digest)
    assert (ok["status"], ok["identity"]) == ("completed", "verified")
    same = review(
        lib, digest, reviewer_model="claude-sonnet-5-5", observed_models=["claude-sonnet-5-5"]
    )
    assert same["status"] == "not_completed" and "own family" in same["why"][0]
    mixed = review(lib, digest, observed_models=["gpt-6.3-astra", "claude-opus-5-5"])
    assert (mixed["status"], mixed["identity"]) == ("not_completed", "unverified")
    attributed = review(
        lib, digest, observed_models=["gpt-6.3-astra", "claude-opus-5-5"], role_attributed=True
    )
    assert attributed["status"] == "completed"
    cli_only = review(lib, digest, reviewer_model=None, observed_models=[])
    assert cli_only["status"] == "not_completed" and cli_only["identity"] == "unverified"
    unknown = review(lib, digest, reviewer_model="mystery-1", observed_models=["mystery-1"])
    assert unknown["status"] == "not_completed"
    no_evidence = review(lib, digest, identity_evidence=None)
    assert no_evidence["identity"] == "unverified"
    with pytest.raises(LibraryError):  # Scouts the host did not permit
        review(lib, digest, scouts_used=2, allow_scout=True, host_scout_permitted=False)
    with pytest.raises(LibraryError):
        review(lib, digest, dispositions=[{"finding": "x", "disposition": "maybe"}])
    stored = research_reviews.get_reviews(lib, LABEL, review_id=mixed["review_id"])["reviews"][0]
    assert stored["status"] == "not_completed" and "several families" in stored["reason"]
    assert stored["capabilities"]["search_unavailable"] == ["web"]


def test_reviewed_inputs_author_resolutions_and_stale_reviews(lib: Library) -> None:
    s1 = survey(lib)
    bound = review(lib, s1["digest"], inputs=[{"name": "survey", "digest": s1["digest"],
                                               "label": LABEL, "kind": "survey", "revision": 1}])  # fmt: skip
    with pytest.raises(LibraryError) as e:  # an input that names a revision must match its bytes
        review(lib, "b" * 64, inputs=[{"name": "s", "digest": "b" * 64, "label": LABEL,
                                       "kind": "survey", "revision": 1}])  # fmt: skip
    assert e.value.code == "conflict"
    link = research_reviews.link_review(lib, bound["review_id"], LABEL, "survey", 1)
    assert link["relation"] == "reviewed_input"
    assert dossiers.get_dossier(lib, LABEL, "survey")["reviews"]["state"] == "reviewed_input"
    # the author resolves findings: the confirmed revision has changed bytes
    s2 = survey(
        lib, SURVEY + "Counterexample added.\n", confirmed=True, review_id=bound["review_id"]
    )
    d2 = dossiers.get_dossier(lib, LABEL, "survey", s2["revision"])
    assert d2["reviews"]["state"] == "author_resolved"
    assert d2["reviews"]["linked"][0]["relation"] == "author_resolved"
    s3 = survey(lib, SURVEY + "Later edit.\n")
    assert (
        dossiers.get_dossier(lib, LABEL, "survey", s3["revision"])["reviews"]["state"]
        == "stale_review"
    )
    # a local draft reviewed before it had a revision: the same bytes saved later are its input
    draft = SURVEY + "Draft reviewed locally.\n"
    import hashlib

    local = review(lib, hashlib.blake2b(draft.encode(), digest_size=32).hexdigest())
    s4 = survey(lib, draft, review_id=local["review_id"])
    assert (
        dossiers.get_dossier(lib, LABEL, "survey", s4["revision"])["reviews"]["state"]
        == "reviewed_input"
    )


def test_reviews_through_the_cli_and_mcp(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    monkeypatch.setattr(mcp_server, "_lib", lib)
    s = survey(lib)
    body = {
        "project": LABEL,
        "inputs": [{"name": "survey.md", "digest": s["digest"]}],
        "status": "completed",
        "session_model": "claude-opus-5-5",
        "reviewer_model": "gpt-6.3-astra",
        "identity_evidence": "reported model",
        "observed_models": ["gpt-6.3-astra"],
    }
    f = tmp_path / "review.json"
    f.write_text(json.dumps(body))
    res = runner.invoke(cli.app, ["review", "record", "--file", str(f), "--json"])
    assert res.exit_code == 0, res.output
    rid = json.loads(res.output)["review_id"]
    res = runner.invoke(
        cli.app, ["review", "link", rid, LABEL, "--kind", "survey", "--revision", "1"]
    )
    assert res.exit_code == 0 and "reviewed_input" in res.output
    assert rid in runner.invoke(cli.app, ["review", "show", LABEL]).output
    f.write_text(json.dumps({**body, "surprise": 1}))
    assert runner.invoke(cli.app, ["review", "record", "--file", str(f)]).exit_code == 1

    async def via_mcp() -> None:
        async with Client(mcp_server.mcp) as c:
            out = (
                await c.call_tool(
                    "record_research_review",
                    {**body, "observed_models": ["gpt-6.3-astra", "claude-opus-5-5"]},
                )
            ).data
            assert out["status"] == "not_completed"
            got = (await c.call_tool("get_research_reviews", {"project": LABEL})).data
            assert len(got["reviews"]) == 2

    import asyncio

    asyncio.run(via_mcp())


def test_the_policy_marks_argv_as_a_hint(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yaml"
    cfg.write_text(f"library:\n  home: {tmp_path / 'home'}\n")
    policy = research_policy(load_config(cfg).agents, "claude-opus-5-5", "deep-research")
    assert "not a guarantee" in policy["note"] and "allow_scout" in policy["note"]
    for cand in policy["review"]["candidates"]:
        assert set(cand["argv_enables"]) >= {"web_search", "mcp", "delegation"}
        assert cand["argv_enables"]["delegation"] is False


def test_progress_shows_the_index_as_it_is_now(lib: Library, fake_rf: FakeRagflow) -> None:
    r = submit_pdf(lib, "arxiv:2402.12345v3", project=LABEL, wait=True, timeout=20)
    with lib.registry.read() as c:
        sid = c.execute("SELECT submission_id FROM survey_items").fetchone()[0]

    def shown() -> str:
        [item] = progress.get_progress(lib, LABEL, submission_ids=[sid])["items"]
        return item["index"]["state"]

    assert shown() == "indexed"
    row = lib.registry.index_documents_for_version(r["version_id"])[0]
    lib.registry.update_index_document(row["id"], state="failed")
    assert shown() != "indexed"  # the document was lost after it had been indexed
