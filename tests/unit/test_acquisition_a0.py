"""A0 feasibility fixtures only. No managed release can pass on these checks."""

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from agent_native_research_library import prefill, retrieval, survey_intake
from agent_native_research_library.prefill import Start
from agent_native_research_library.worker import Worker
from tests.scenarios.a0 import (
    FIXTURE,
    FixtureGateway,
    charge,
    mock_model,
    provider_replay,
    walk,
    windows,
    workload,
)
from tests.scenarios.replay_autonomy import REPLAY


def test_keep_v1_and_new_routing_expectations_distinct():
    start = FIXTURE["legacy_start"]
    assert Start.model_validate_json(json.dumps(start)).budget.files == 1
    with pytest.raises(ValidationError):
        Start.model_validate_json(json.dumps({k: v for k, v in start.items() if k != "deadline"}))
    overlay = FIXTURE["v2_routing_overlay"]
    assert overlay.keys() <= REPLAY["cases"].keys()
    assert REPLAY["cases"]["limits"]["allowed_questions"]
    assert not overlay["limits"]["allowed_questions"]
    assert "blocked" in overlay["limits"]["unmetered"]
    assert not overlay["ordinary"]["nested_prefill"]


def test_v1_manifest_compatibility(lib, tmp_path):
    root = tmp_path / "legacy"
    root.mkdir(mode=0o700)
    prefill.apply(
        lib,
        root,
        "R",
        json.dumps(FIXTURE["legacy_start"]).encode(),
        now=datetime(2025, 1, 2, tzinfo=UTC),
    )
    actual = json.loads((root / "R/run.json").read_text())
    frozen = json.loads((Path(__file__).parents[1] / "scenarios/a0-v1-run.json").read_text())
    assert actual == frozen | {"library": lib.registry.library_id()}


def test_cached_tokens_every_time_and_reasoning_only_once():
    trace = [charge(layout, usage) for layout, usage, _ in FIXTURE["usage"]]
    assert trace == [expected for _, _, expected in FIXTURE["usage"]]
    assert sum(trace[:3]) == 360 == sum(trace[:2] + trace[3:])
    layout, usage, _ = FIXTURE["usage"][2]
    for patch in (
        {"cached_tokens": 101},
        {"output_tokens": False},
        {"reasoning_tokens": 41},
        {"extra": 1},
    ):
        with pytest.raises(ValueError):
            charge(layout, usage | patch)
    with pytest.raises(ValueError):
        charge("unknown", {})


def test_three_calls_share_one_balance_and_deny_before_forward():
    gateway = FixtureGateway(360)
    for (layout, usage, expected), n in zip(FIXTURE["usage"][:3], (100, 90, 100), strict=True):
        assert gateway.invoke("x" * (n - 8), expected - n, lambda *_: (layout, usage)) == expected
    assert gateway.remaining == 0
    with pytest.raises(ValueError, match="before dispatch"):
        gateway.invoke("", 1, mock_model)
    assert gateway.forwarded == 3


def test_untrusted_or_lost_usage_fences_gateway():
    for response, excess in (
        (("unknown", {}), 0),
        (mock_model("longer", 10), 5),
        (mock_model("x", 12), 2),
        (mock_model("", 11), 0),
    ):
        gateway = FixtureGateway(100)
        with pytest.raises(ValueError):
            gateway.invoke("x", 10, lambda *_: response)
        assert gateway.stopped and gateway.remaining == 81 - excess
        assert gateway.overshoot == excess
    gateway = FixtureGateway(100)
    with pytest.raises(TimeoutError):
        gateway.invoke("x", 10, lambda *_: (_ for _ in ()).throw(TimeoutError()))
    with pytest.raises(ValueError):
        gateway.invoke("x", 1, mock_model)
    assert gateway.forwarded == 1 and gateway.remaining == 81


def test_input_slack_refunded_on_known_usage_only():
    gateway = FixtureGateway(30)
    assert gateway.invoke("汉", 19, lambda *_: mock_model("x", 19)) == 28
    assert gateway.remaining == 2 and gateway.overshoot == 0


def test_exact_fit_and_short_response():
    gateway = FixtureGateway(30)
    assert gateway.invoke("汉", 19, lambda *_: mock_model("汉", 8)) == 19
    assert gateway.remaining == 11
    assert gateway.invoke("", 3, mock_model) == 11
    assert gateway.remaining == 0


def test_fixture_recovers_missed_work_without_alias_credit():
    delta, included, usable = provider_replay()
    oracle = FIXTURE["oracle"]
    assert included == oracle["included"] and usable == oracle["usable"]
    assert delta["base"] == ["control", "trial"]
    assert oracle["decisive"] in delta["historical-alias"]
    assert delta["challenge"] == []


def test_failed_and_cyclic_pages_do_not_mean_exhaustion():
    def fail(route, cursor):
        if cursor:
            raise TimeoutError
        return {"records": ["first"], "next": "later"}

    stream = walk(fail, "base")
    assert next(stream) == "first"
    with pytest.raises(TimeoutError):
        next(stream)
    with pytest.raises(ValueError, match="cursor loop"):
        list(walk(lambda *_: {"records": [], "next": "again"}, "base"))


def test_calibration_inputs_are_pinned_disjoint_library_reads(lib, tmp_path):
    lib.cfg.library.import_dirs = [tmp_path]
    items = []
    for i in range(1, 41):
        path = tmp_path / f"trial-{i}.md"
        path.write_text("Abstract only\n" + "\n".join(windows(i, 48)) + "\n")
        items.append(
            dict(
                item_id=f"trial-{i}",
                source_kind="web_doc",
                source_url=f"https://example.org/trial/{i}",
                version_label="a0",
                path=str(path),
                media_type="text/markdown",
            )
        )
    batch = survey_intake.submit_survey(lib, "calibration", "survey", items)["items"]
    ids = {item["item_id"]: item["job_id"] for item in batch}
    jobs = Worker(lib).run_until(list(ids.values()), timeout_s=30)
    works = set()
    for i in range(1, 41):
        result = jobs[ids[f"trial-{i}"]]["result"]
        works.add(result["paper_id"])
        for start, expected in zip((2, 51), windows(i, 48), strict=True):
            read = retrieval.read_paper(
                lib,
                result["paper_id"],
                version_id=result["version_id"],
                project="survey",
                line_start=start,
                line_end=start + 48,
            )
            assert read["locator"] == f"L{start}-L{start + 48}"
            assert read["text"].splitlines() == expected.splitlines()
    assert len(works) == 40
    exercise = FIXTURE["examination"]
    assert set(exercise["reject_patches"]) == set(FIXTURE["oracle"]["traps"])
    assert exercise["passages"] == [[2, 50], [51, 99]]


def test_cost_curve_preserves_each_original_but_replays_prior_context():
    full = workload(str.encode, 12, 2)
    compact = workload(str.encode, 12, 2, compact=True)
    assert full[0] == compact[0]
    assert full[-1]["n"] == 40 and full[-1]["total"] == sum(row["increment"] for row in full)
    assert full[-1]["increment"] > compact[-1]["increment"] > compact[0]["increment"]
