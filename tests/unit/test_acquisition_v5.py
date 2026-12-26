"""Offline contract and incident-shape checks. No provider calls or live MCP host."""

import concurrent.futures
import json
import sqlite3
import time
from collections import Counter
from itertools import groupby

import pytest
from pydantic import ValidationError

from agent_native_research_library.acquisition import api, ledger, service
from agent_native_research_library.errors import LibraryError
from tests.unit.test_acquisition import grant, start  # noqa: F401
from tests.unit.test_acquisition import run as managed_run  # noqa: F401


def apply(lib, run, **payload):
    return api.apply(lib, run, api.commands.validate_python(payload))


def group(items, reason="public selection"):
    return dict(basis="judgment", reason=reason, items=items)


def test_batch(lib, run, monkeypatch):
    def fail(*args, **kwargs):
        pytest.fail("screen must not contact a provider")

    monkeypatch.setattr("httpx.Client.send", fail)
    lib.registry.mark_withdrawn("arxiv", "2101.11111", "withdrawn")
    a = dict(identifier="2101.12345v1", title="A title")
    groups = [
        group(
            [
                a,
                "arxiv:2101.12345v1",
                a | dict(title="Wrong"),
                "2101.12345v2",
                None,
                7,
                {"identifier": "2101.12345"},
            ]
        ),
        dict(
            basis="title_match",
            reason="title names the topic",
            items=[
                "bad id",
                "doi:10.1234/title",
                "2101.11111",
                dict(identifier="local:" + "a" * 64, title="no such holding"),
                a | dict(identifier="2101.00001", year=2026),
                a | dict(facts={}),
                "2101.12345",
            ],
        ),
    ]
    out = apply(lib, run, op="screen", groups=groups)
    assert (out["submitted"], out["registered"], out["repeat"], out["rejected"]) == (14, 3, 1, 10)
    assert [(x["group"], x["item"], x.get("code")) for x in out["exceptions"]] == [
        (0, 1, None),
        (0, 2, "metadata_conflict"),
        (0, 4, "invalid_item"),
        (0, 5, "invalid_item"),
        (0, 6, "title_required"),
        (1, 0, "invalid_identifier"),
        (1, 1, "title_required"),
        (1, 2, "withdrawn"),
        (1, 3, "invalid_identifier"),
        (1, 4, "outside_cutoff"),
        (1, 5, "invalid_item"),
    ]
    status = service.progress(lib, run)
    assert status["selection"]["by_basis"] == dict(judgment=2, title_match=1)
    assert status["breadth"]["relevant"] == 1
    assert (
        status["epoch"] == 3 and status["label"].startswith("aq-") and run not in json.dumps(status)
    )
    # A subsequent current-record title doesn't change the submitted hints or a replay.
    with ledger.transaction(lib) as c:
        c.execute(
            "UPDATE works SET metadata=json_set(metadata,'$.facts',json_object('title','New title','source','fixture','edition','arxiv:2101.12345v2')) WHERE run=?",
            (run,),
        )
    assert apply(lib, run, op="screen", groups=groups)["repeat"] == 4
    assert service.progress(lib, run)["epoch"] == 3
    [item] = apply(lib, run, op="details", identifiers=["https://arxiv.org/abs/2101.12345v1"])[
        "items"
    ]
    assert item["submitted_title"] == "A title" and item["resolved_title"] == "New title"
    assert apply(lib, run, op="details", keys=[item["key"]])["items"] == [item]
    for bad in [[], [group([])], [group(["x"], "  ")], [group(["x"] * 50), group(["y"] * 51)]]:
        with pytest.raises(ValidationError):
            apply(lib, run, op="screen", groups=bad)
    assert service.progress(lib, run)["registered"] == 3
    lib.registry.mark_withdrawn("arxiv", "2101.12345", "withdrawn after registration")
    replay = apply(lib, run, op="screen", groups=[group([a])])
    assert replay["exceptions"] == [
        dict(group=0, item=0, outcome="rejected", code="withdrawn", previously_registered=True)
    ]
    assert service.progress(lib, run)["withdrawn"] == 3


def test_racing_replays_and_rollback(lib, run):
    groups = [group(["2101.88888", "2101.99999"])]

    def register(_):
        return apply(lib, run, op="screen", groups=groups)

    with concurrent.futures.ThreadPoolExecutor(2) as pool:
        assert sorted(out["repeat"] for out in pool.map(register, range(2))) == [0, 2]
    assert service.progress(lib, run)["epoch"] == 2
    with ledger.transaction(lib) as c:
        c.execute(
            "CREATE TRIGGER fail_second BEFORE INSERT ON works WHEN json_extract(new.metadata,'$.identifier')='arxiv:2101.55555' BEGIN SELECT RAISE(ABORT,'fault'); END"
        )
    with pytest.raises(sqlite3.IntegrityError):
        apply(lib, run, op="screen", groups=[group(["2101.44444", "2101.55555"])])
    assert service.progress(lib, run)["epoch"] == 2
    other = start(lib, "other")
    with pytest.raises(LibraryError, match="local required"):
        apply(lib, other, op="screen", groups=groups)
    assert not service.progress(lib, other)["registered"]


def test_live_issues(lib, run):
    groups = [group([f"2101.{10000 + i}"], str(i) + "文" * 450) for i in range(60)]
    apply(lib, run, op="screen", groups=groups)
    with ledger.transaction(lib) as c:
        c.execute("UPDATE works SET state='unavailable',error='not_open' WHERE run=?", (run,))
        c.execute("UPDATE works SET state='conflict',error='metadata_conflict' WHERE rowid=1")
        c.execute("UPDATE works SET state='ineligible',error='outside_cutoff' WHERE rowid=2")
    status = service.progress(lib, run)
    assert status["issues"]["total"] == 60 and status["selection"]["rules"]["total"] == 60
    assert status["ineligible"] == 1 and status["originals"]["unavailable"] == 59
    assert status["issues"]["items"][0]["code"] == "metadata_conflict"
    assert status["issues"]["items"][1]["code"] == "outside_cutoff"
    assert len(status["selection"]["rules"]["items"]) < 20
    for view, first in [
        ("issues", status["issues"]),
        ("rules", status["selection"]["rules"]),
        ("items", service.details(lib, run)),
    ]:
        seen = []
        while True:
            assert len(json.dumps(first["items"]).encode()) <= 24 * 1024
            seen.extend(x["key"] for x in first["items"])
            if first["next_after"] is None:
                break
            first = service.details(lib, run, view=view, after=first["next_after"])
        assert len(seen) == len(set(seen)) == 60
    service.adjudicate(lib, run, seen[1], None, True, "not relevant")
    assert service.progress(lib, run)["dropped"] == 1
    lib.registry.mark_withdrawn("arxiv", "2101.10001", "withdrawn")
    status = service.progress(lib, run)
    assert status["withdrawn"] == 1 and status["dropped"] == status["ineligible"] == 0
    assert status["selection"]["by_basis"] == dict(judgment=60)


def test_incident_shape(lib, run, monkeypatch):
    """Synthetic client payloads; delivery and index state are simulated, not benchmarked."""
    metrics = Counter()
    start_time = time.perf_counter()
    for n in range(0, 1025, 100):
        groups = []
        for rule, positions in groupby(range(n, min(n + 100, 1025)), lambda i: i * 12 // 1025):
            groups.append(group([f"arxiv:2101.{10000 + i}" for i in positions], f"rule {rule}"))
        request = dict(op="screen", groups=groups)
        response = apply(lib, run, **request)
        assert not response["exceptions"]
        metrics.update(
            calls=1,
            registered=response["registered"],
            request_bytes=len(json.dumps(request).encode()),
            response_bytes=len(json.dumps(response).encode()),
        )
    elapsed = time.perf_counter() - start_time
    assert metrics["calls"] == 11 and metrics["registered"] == 1025
    with ledger.transaction(lib) as c:
        c.execute(
            "UPDATE works SET state='reused',intake='not_needed',hash=id,version=id WHERE rowid<=1009"
        )
        c.execute("UPDATE works SET state='unavailable',error='not_open' WHERE rowid>1009")
    for i in range(1018, 1025):
        lib.registry.mark_withdrawn("arxiv", f"2101.{10000 + i}", "withdrawn")
    monkeypatch.setattr(
        service,
        "index_facts",
        lambda _, ids: {v: dict(digest=v, stage="indexed", retryable=False) for v in ids},
    )
    report = service.progress(lib, run)
    assert report["registered"] == 1025 and report["withdrawn"] == 7
    assert report["originals"] == dict(ready=1009, waiting=0, unavailable=9)
    assert report["live"] == report["breadth"]["relevant"] == 1018
    assert report["issues"]["total"] == len(report["issues"]["items"]) == 16
    assert report["issues"]["next_after"] is None and report["index"] == dict(indexed=1009)
    assert report["selection"]["rules"]["total"] == 12
    assert all(v == 1018 for v in report["missing_metadata"].values())
    print(
        json.dumps(
            dict(
                metrics,
                registration_seconds=elapsed,
                progress_bytes=len(json.dumps(report).encode()),
                missing_metadata=report["missing_metadata"],
                issue_pages=1,
            )
        )
    )
