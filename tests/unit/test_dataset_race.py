"""RAGFlow's duplicate-name check is not atomic: concurrent first-time creation of the same
dataset produced several datasets with one name (found by the live load/kill test)."""

from __future__ import annotations

import contextlib
import threading
import time
from typing import Any

import pytest

from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.ragflow import RagflowError
from tests.conftest import FakeRagflow


def _slow_create(fake: FakeRagflow) -> None:
    original = fake.create_dataset

    def slow(name: str, ref: str, *, parser_config: Any = None) -> dict[str, Any]:
        time.sleep(0.2)  # everyone who passed find_dataset() is inside create() together
        return original(name, ref, parser_config=parser_config)

    fake.create_dataset = slow  # type: ignore[method-assign]


def _race(lib: Library, n: int = 4) -> list[BaseException | dict[str, Any]]:
    start = threading.Barrier(n)
    out: list[BaseException | dict[str, Any]] = []

    def go() -> None:
        start.wait()
        try:
            out.append(lib.ensure_dataset("papers-race"))
        except BaseException as e:  # noqa: BLE001
            out.append(e)

    ts = [threading.Thread(target=go) for _ in range(n)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    return out


def test_concurrent_first_creation_makes_exactly_one_dataset(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    _slow_create(fake_rf)
    out = _race(lib)
    assert all(isinstance(o, dict) for o in out), out
    assert len(fake_rf.datasets) == 1
    assert len({o["ragflow_id"] for o in out if isinstance(o, dict)}) == 1


def test_control_without_the_lock_the_race_does_create_duplicates(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    _slow_create(fake_rf)
    monkeypatch.setattr(
        Library, "_dataset_creation_lock", lambda self, name: contextlib.nullcontext()
    )
    _race(lib)
    assert len(fake_rf.datasets) > 1  # proves the test above exercises the real hazard


def test_duplicate_named_datasets_are_an_error_not_a_guess(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    fake_rf.create_dataset("papers-dup", "x")
    fake_rf.create_dataset("papers-dup", "x")
    with pytest.raises(RagflowError):
        fake_rf.find_dataset("papers-dup")
    with pytest.raises(LibraryError) as e:
        lib.ensure_dataset("papers-dup")
    assert e.value.code == "ragflow_unavailable" and "2 datasets" in e.value.message


def test_the_real_ragflow_client_refuses_duplicate_named_datasets() -> None:
    """The fake re-implements this check; pin the *client's* own behaviour with a mocked API."""
    import httpx
    import respx

    from agent_native_research_library.ragflow import RagflowClient

    two = {"code": 0, "data": [{"id": "a", "name": "papers-x"}, {"id": "b", "name": "papers-x"}]}
    one = {"code": 0, "data": [{"id": "a", "name": "papers-x"}, {"id": "c", "name": "papers-x-2"}]}
    with respx.mock(base_url="http://rf.test") as m:
        route = m.get("/api/v1/datasets")
        rf = RagflowClient("http://rf.test", "k", client=httpx.Client(base_url="http://rf.test"))
        route.mock(return_value=httpx.Response(200, json=two))
        with pytest.raises(RagflowError) as e:
            rf.find_dataset("papers-x")
        assert "2 datasets named" in str(e.value) and "a, b" in str(e.value)
        route.mock(return_value=httpx.Response(200, json=one))
        found = rf.find_dataset("papers-x")  # a different name with a shared prefix is not a clash
        assert found is not None and found["id"] == "a"
