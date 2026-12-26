"""Offline workflow contracts. Synthetic fixtures are not claims about published results."""

from pathlib import Path

import pytest
from fastmcp import Client
from pydantic import ValidationError

from agent_native_research_library import dossiers, mcp_server, novelty, search_receipts
from agent_native_research_library.config import AgentsConfig, load_config
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.research_policy import research_policy
from agent_native_research_library.worker import Worker
from tests.unit.test_survey_intake import item

ROOT = Path(__file__).resolve().parents[2]
DOMAIN = "domain-b.muon"
DAY = "2025-12-31"
QUERY = {
    "receipt_id": "R1-Q1",
    "task_id": "R1/RQ1/main",
    "query": "Muon 优化器",
    "purpose": "survey",
    "source": "fixture",
    "cutoff_date": DAY,
    "status": "ok",
    "count": 0,
}


def test_model_at_cli_and_cross_family_priority(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "library.yaml").write_text("{}\n")
    monkeypatch.setenv("RESEARCH_LIBRARY_CONFIG", str(tmp_path / "library.yaml"))
    cfg = tmp_path / ".config/research-library/user.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        "agents:\n  scout: {max_parallel: 3, models: [cheap]}\n  review: {models: [gpt-test@claude, opus-5.5@claude, sonnet@pi], allow_scout: false}\n"
    )
    cfg.chmod(0o600)
    policy = research_policy(load_config().agents, "openai/gpt-main", "deep-research")
    assert policy["scout"]["max_parallel"] == 3
    assert not policy["review"]["allow_scout"]
    choices = policy["review"]["candidates"]
    assert [c["model"] for c in choices] == ["opus-5.5", "sonnet", "gpt-test"]
    assert choices[0]["argv"][0] == "claude" and not choices[2]["cross_family"]
    assert choices[1]["argv"][0] == "pi"
    assert "claude-opus-5-5" in choices[0]["argv"] and "--strict-mcp-config" in choices[0]["argv"]
    assert "read,grep,find,ls" in choices[1]["argv"] and all(c["stdin"] for c in choices)
    for bad in ("opus", "opus@sh", "--help@pi", "opus;ls@claude"):
        with pytest.raises(ValidationError):
            AgentsConfig.model_validate({"review": {"models": [bad]}})


@pytest.mark.parametrize("request_text", ["深度研究Muon优化器家族"], ids=["Muon-family"])
async def test_deep_research_muon_family(
    request_text: str, lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Run a host-scripted search, intake, verified reread, paired publication and patch."""
    monkeypatch.setattr(mcp_server, "_lib", lib)
    quote = "仅对矩阵参数使用此更新。"
    doc = item(lib, body=(quote + "\n").encode())
    doc["title"] = "Muon fixture"
    doc["note"]["content"] = {
        "one_line": "Muon fixture",
        "problem": "Parameter selection",
        "main_method": "Apply the update to matrices only.",
        "key_claims": [
            {"kind": "method", "text": "Matrix scope only.", "quote": quote, "locator": "L1"}
        ],
    }
    async with Client(mcp_server.mcp) as c:

        async def call(name, **args):
            return (await c.call_tool(name, args)).data

        policy = await call(
            "get_research_policy", main_model="claude-opus-5-5", workflow="deep-research"
        )
        assert policy["review"]["candidates"][0]["cli"] == "pi"
        assert policy["scout"]["max_parallel"] == 0
        assert not (await call("list_dossiers", prefix=DOMAIN))["dossiers"]
        query = dict(QUERY, query=request_text.removeprefix("深度研究"))
        first = await call("record_search_receipt", project=DOMAIN, receipt=query)
        retry = await call("record_search_receipt", project=DOMAIN, receipt=query)
        assert retry["duplicate"] and first["run_id"] == retry["run_id"]
        assert (await call("get_search_receipts", project=DOMAIN, task_prefix="R1/"))["receipts"][
            0
        ]["receipt"]["query"] == "Muon优化器家族"
        received = await call("submit_survey", submission_id="muon-1", project=DOMAIN, items=[doc])
        [entry] = received["items"]
        assert entry["status"] == "accepted"
        assert Worker(lib).run_once([entry["job_id"]])
        [saved] = (await call("get_survey_status", submission_id="muon-1"))["items"]
        pid, vid = saved["paper_id"], saved["version_id"]
        original = await call(
            "read_paper", paper_id=pid, version_id=vid, line_start=1, line_end=1, project=DOMAIN
        )
        assert quote in original["text"]
        [note] = (await call("search_annotations", query="Muon", project=DOMAIN))["hits"]
        assert note["content"]["main_method"] == "Apply the update to matrices only."
        assert note["content"]["key_claims"][0]["quote"] == quote
        survey = f"# Muon family\nRQ1: Matrix parameters only. {pid} {vid} L1\nRQ2: Matched time to loss is unknown."
        base = dossiers.save_dossier(
            lib, DOMAIN, "survey", survey, cutoff_date=DAY, confirmed=True, checkpoint=True
        )
        inv = f"Survey r{base['revision']} {base['digest']}\nP01 exploratory: only one implementation; no measured penalty."
        dossiers.save_dossier(
            lib,
            DOMAIN,
            "problem_inventory",
            inv,
            cutoff_date=DAY,
            confirmed=True,
            checkpoint=True,
            base_survey=f"{base['revision']}:{base['digest']}",
            expected_latest=0,
        )
        dossiers.save_dossier(
            lib,
            DOMAIN,
            "survey",
            survey + "\nPatch: check a second implementation.",
            cutoff_date=DAY,
            strict=True,
        )
        confirmed = await call("get_dossier", label=DOMAIN, kind="survey", revision="confirmed")
        inventory = await call(
            "get_dossier", label=DOMAIN, kind="problem_inventory", revision="confirmed"
        )
        assert confirmed["digest"] in inventory["text"]
        assert inventory["pair_state"] == "confirmed_pair"
        assert inventory["base_survey"]["digest"] == confirmed["digest"]
        [pair] = {
            d["label"]: d["latest_confirmed_pair"]
            for d in (await call("list_dossiers", prefix=DOMAIN))["dossiers"]
        }.values()
        assert pair["survey"]["revision"] == 1 and pair["inventory"]["revision"] == 1
        assert (await call("get_dossier", label=DOMAIN, kind="survey", revision="latest"))[
            "revision"
        ] == 2
        second = await call("read_paper", paper_id=pid, version_id=vid, project="second")
        assert second["text"] == original["text"]


def test_completed_review_needs_packet_and_subset_is_partial(lib: Library) -> None:
    novelty.save_claims(
        lib,
        "p",
        [
            {"claim_id": cid, "kind": "mechanism", "text": cid, "conditions": ["drift"]}
            for cid in ("C1", "C2")
        ],
    )
    packet = novelty.export_review_packet(lib, "p", ["C1"])

    def save(**scope):
        novelty.save_review(
            lib,
            project="p",
            status="completed",
            session_family="gpt",
            reviewer_family="claude",
            reviewer_model="opus",
            reviewer_effort="high",
            **scope,
        )

    with pytest.raises(LibraryError, match="packet"):
        save()
    with pytest.raises(LibraryError, match="packet"):
        save(claim_revisions=packet["claim_revisions"])
    save(claim_revisions=packet["claim_revisions"], proposal_revision=packet["proposal_revision"])
    state = novelty.get_novelty_state(lib, "p")
    assert state["reviews"][0]["partial"] and state["proposals"][0]["review"] == "partial"
    assert "partial packet" in novelty.export_novelty_report(lib, "p")["text"]


def test_novelty_replay_and_revision_isolation(lib: Library) -> None:
    claim = {
        "claim_id": "H1.C1",
        "kind": "mechanism",
        "text": "Trigger an update",
        "conditions": ["drift"],
    }
    novelty.save_claims(lib, "p", [claim], proposal_id="H1")

    def record(**changes):
        payload = dict(
            QUERY, task_id="R2/H1/C1/r1", claim_id="H1.C1", claim_revision=1, purpose="unbounded"
        )
        return search_receipts.record(
            lib, "p", search_receipts.SearchReceipt.model_validate(payload | changes)
        )

    def assess(revision=1):
        return novelty.save_assessment(
            lib,
            project="p",
            claim_id="H1.C1",
            expected_claim_revision=revision,
            verdict="no_equivalent_found",
            cutoff_date=DAY,
        )["warnings"]

    with pytest.raises(ValidationError, match="start year"):
        record(purpose="window")
    with pytest.raises(ValidationError, match="invalid_argument"):
        record(task_id="!")
    record(receipt_id="cited", purpose="citation")
    record(receipt_id="old", cutoff_date="2025-11-30")
    assert any("no unbounded" in w for w in assess())
    assert "different cut-off" in novelty.export_novelty_report(lib, "p", "H1")["text"]
    record()
    with pytest.raises(LibraryError, match="different content"):
        record(count=1)
    assert any("two-year" in w for w in assess())
    record(receipt_id="recent", purpose="window", window_from=2024)
    record(receipt_id="rephrased", purpose="rephrase", query="alternate trigger")
    assert not assess()
    record(receipt_id="failed", source="archive", status="failed", count=None, detail="timeout")
    record(receipt_id="skipped", source="catalog", status="not_run", count=None, detail="no access")
    assert any("failed" in w for w in assess())
    report = novelty.export_novelty_report(lib, "p", "H1")["text"]
    assert "ok (count=0)" in report and "not_run" in report and "archive: failed" in report
    packet = novelty.export_review_packet(lib, "p", proposal_id="H1")

    def review():
        novelty.save_review(
            lib,
            project="p",
            proposal_id="H1",
            status="completed",
            session_family="gpt",
            reviewer_family="claude",
            reviewer_model="opus",
            reviewer_effort="high",
            claim_revisions=packet["claim_revisions"],
            proposal_revision=packet["proposal_revision"],
        )

    review()
    novelty.save_claims(lib, "p", [claim], proposal_id="H1", proposal="A revised proposal")
    with pytest.raises(LibraryError, match="packet"):
        review()
    assert novelty.get_novelty_state(lib, "p", "H1")["reviews"][0]["stale"]
    packet = novelty.export_review_packet(lib, "p", proposal_id="H1")
    review()
    novelty.save_claims(lib, "p", [dict(claim, conditions=["relative drift"])], proposal_id="H1")
    assert record()["duplicate"]
    with pytest.raises(LibraryError, match="stale"):
        record(receipt_id="late")
    with pytest.raises(LibraryError, match="packet"):
        review()
    state = novelty.get_novelty_state(lib, "p", "H1")
    assert state["claims"][0]["queries_run"] == 0 and state["reviews"][0]["stale"]
    assert all(q["stale"] for q in state["queries"])
    with pytest.raises(LibraryError, match="stale"):
        assess()
    assert any("no online search" in w for w in assess(2))
    assert "completed by" not in novelty.export_novelty_report(lib, "p", "H1")["text"]
