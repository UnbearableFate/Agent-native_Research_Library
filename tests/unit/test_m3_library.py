"""ADR 0011 D9 (a home and its dataset belong together; relocate) and D10 (provider limits shared
across processes)."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import httpx
import pytest
import respx

from agent_native_research_library import maintenance, service
from agent_native_research_library.config import Config
from agent_native_research_library.errors import DatasetNotOurs, LibraryMoved
from agent_native_research_library.library import Library, LibraryError, dataset_marker
from agent_native_research_library.search import base
from agent_native_research_library.search.base import SharedIntervalLimiter, get_with_retry
from agent_native_research_library.worker import Worker
from tests.conftest import FakeRagflow, make_pdf
from tests.unit.test_ingest import mock_arxiv

REF = Config().ragflow.embedding_model_ref


def other_library(tmp_path: Path, fake_rf: FakeRagflow, name: str = "other") -> Library:
    cfg = Config.model_validate({"library": {"home": str(tmp_path / name)}})
    return Library(cfg, ragflow=fake_rf)  # type: ignore[arg-type]


# -- D9: the dataset marker ---------------------------------------------------------------------
def test_a_new_dataset_carries_the_library_marker(lib: Library, fake_rf: FakeRagflow) -> None:
    row = lib.ensure_dataset("papers-new")
    remote = fake_rf.datasets[row["ragflow_id"]]
    assert remote["description"] == dataset_marker(lib.registry.library_id())


def test_another_home_on_the_same_dataset_name_is_refused(
    lib: Library, fake_rf: FakeRagflow, tmp_path: Path
) -> None:
    lib.ensure_dataset("papers-shared")
    other = other_library(tmp_path, fake_rf)
    assert other.registry.library_id() != lib.registry.library_id()
    with pytest.raises(DatasetNotOurs) as e:
        other.ensure_dataset("papers-shared")
    assert e.value.code == "dataset_not_ours" and e.value.owner == lib.registry.library_id()
    assert other.registry.get_dataset("papers-shared") is None  # nothing adopted
    assert len(fake_rf.datasets) == 1


def test_an_unknown_unmarked_dataset_is_refused(lib: Library, fake_rf: FakeRagflow) -> None:
    """The production dataset had no marker before 0008: a fresh home must not adopt it."""
    fake_rf.create_dataset("papers-passages-specter3-v1", REF)
    with pytest.raises(DatasetNotOurs) as e:
        lib.ensure_dataset("papers-passages-specter3-v1")
    assert e.value.owner is None and "papers-passages-specter3-v1" in e.value.message
    assert lib.registry.get_dataset("papers-passages-specter3-v1") is None


def test_an_interrupted_creation_with_our_marker_is_adopted(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    ds = fake_rf.create_dataset(
        "papers-half", REF, description=dataset_marker(lib.registry.library_id())
    )
    assert lib.ensure_dataset("papers-half")["ragflow_id"] == ds["id"]


def test_a_known_dataset_without_marker_is_marked_on_first_use_keeping_its_description(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    row = lib.ensure_dataset("papers-old")
    fake_rf.datasets[row["ragflow_id"]]["description"] = "the owner's words"  # as before 0008
    again = Library(lib.cfg, ragflow=fake_rf)  # type: ignore[arg-type]  # a new process
    again.ensure_dataset("papers-old")
    assert fake_rf.datasets[row["ragflow_id"]]["description"] == (
        "the owner's words\n" + dataset_marker(lib.registry.library_id())
    )


def test_a_known_dataset_with_another_marker_is_refused(lib: Library, fake_rf: FakeRagflow) -> None:
    row = lib.ensure_dataset("papers-taken")
    fake_rf.datasets[row["ragflow_id"]]["description"] = dataset_marker("f" * 32)
    again = Library(lib.cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    with pytest.raises(DatasetNotOurs):
        again.ensure_dataset("papers-taken")


@respx.mock
def test_an_index_job_into_a_foreign_dataset_fails_for_good(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    fake_rf.create_dataset(lib.cfg.ragflow.primary_dataset, REF)  # someone else's, unmarked
    mock_arxiv(respx.mock, {"2": make_pdf("v2")})
    r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
    assert r["index_state"] == "permanent_failure"  # not retried as an outage
    assert r["index_error_code"] == "dataset_not_ours"
    assert fake_rf.upload_calls == 0


# -- D9: relocate -------------------------------------------------------------------------------
@pytest.fixture
def indexed(lib: Library, fake_rf: FakeRagflow) -> tuple[Library, str]:
    with respx.mock:
        mock_arxiv(respx.mock, {"2": make_pdf("v2")})
        r = service.fetch_paper(lib, "arxiv:2402.12345", wait=True, wait_timeout_s=30)
    assert r["version_state"] == "indexed"
    return lib, r["paper_id"]


def test_relocate_copies_checks_and_stops_writes_to_the_old_home(
    indexed: tuple[Library, str], fake_rf: FakeRagflow, tmp_path: Path
) -> None:
    lib, pid = indexed
    lid = lib.registry.library_id()
    bystander = Library(lib.cfg, ragflow=fake_rf)  # type: ignore[arg-type]  # another process
    out = maintenance.relocate(lib, tmp_path / "moved")
    new = (tmp_path / "moved").resolve()
    assert out["moved_to"] == str(new) and out["archived_pdfs"] == 1
    assert any("library.home" in c for c in out["config_change"])
    # the new home is complete, keeps the library id and points at its own archive
    cfg2 = Config.model_validate(
        {
            "library": {"home": str(new)},
            "ragflow": {"primary_dataset": lib.cfg.ragflow.primary_dataset},
        }
    )
    lib2 = Library(cfg2, ragflow=fake_rf)  # type: ignore[arg-type]
    assert lib2.registry.library_id() == lid and lib2.registry.relocation() is None
    assert maintenance.verify_archive(lib2)["ok"]
    p2 = service.get_paper(lib2, pid)
    assert Path(p2["versions"][0]["path"]).is_relative_to(new)
    lib2.ensure_dataset(lib.cfg.ragflow.primary_dataset)  # the dataset follows the library id
    lib2.registry.record_search_run("after the move", "online", [])
    # the old home: reads still work, every write fails, in every process
    assert service.get_paper(lib, pid)["paper_id"] == pid
    for one in (lib, bystander):
        with pytest.raises(LibraryMoved) as e:
            one.registry.record_search_run("too late", "online", [])
        assert e.value.code == "library_moved" and str(new) in e.value.message
    with pytest.raises(LibraryError) as e2:
        maintenance.relocate(lib, tmp_path / "again")
    assert e2.value.code == "library_moved"


def test_relocate_refuses_while_a_worker_holds_a_lease(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, _ = indexed
    lib.registry.enqueue_job("noop", "noop-1", {})
    assert lib.registry.lease_job("w1", 300, types=["noop"]) is not None
    with pytest.raises(LibraryError) as e:
        maintenance.relocate(lib, tmp_path / "moved")
    assert e.value.code == "worker_busy"
    assert lib.registry.relocation() is None  # no mark left: the library keeps working
    lib.registry.record_search_run("still here", "online", [])
    assert not (tmp_path / "moved").exists()


def test_a_failed_copy_leaves_no_mark_and_no_new_home(
    indexed: tuple[Library, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib, _ = indexed
    monkeypatch.setattr(maintenance, "hash_file", lambda p: "0" * 64)  # every copy looks corrupt
    monkeypatch.setattr(maintenance, "verify_archive", lambda lib: {"missing": [], "corrupt": []})
    with pytest.raises(LibraryError) as e:
        maintenance.relocate(lib, tmp_path / "moved")
    assert e.value.code == "copy_failed"
    assert lib.registry.relocation() is None
    assert not (tmp_path / "moved").exists() and not (tmp_path / ".moved.relocating").exists()


def test_relocate_refuses_a_target_that_is_not_empty_or_inside_the_home(
    lib: Library, tmp_path: Path
) -> None:
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "x").write_text("x")
    with pytest.raises(LibraryError) as e:
        maintenance.relocate(lib, tmp_path / "full")
    assert e.value.code == "not_empty"
    with pytest.raises(LibraryError) as e:
        maintenance.relocate(lib, lib.cfg.home / "sub")
    assert e.value.code == "invalid_argument"
    assert lib.registry.relocation() is None


def test_an_interrupted_move_can_be_cancelled(lib: Library, tmp_path: Path) -> None:
    lib.registry.set_meta("moving_to", str(tmp_path / "half"))  # as a killed relocate leaves it
    with pytest.raises(LibraryMoved):
        lib.registry.record_search_run("q", "online", [])
    checks = {c["check"]: c for c in service.doctor(lib)["checks"]}
    assert (
        checks["relocation"]["level"] == "fail" and "interrupted" in checks["relocation"]["detail"]
    )
    with pytest.raises(LibraryError) as e:
        maintenance.relocate(lib, tmp_path / "elsewhere")
    assert e.value.code == "invalid_state"
    maintenance.relocate(lib, tmp_path, cancel=True)
    lib.registry.record_search_run("q", "online", [])


def test_the_worker_stops_when_the_library_has_moved(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, _ = indexed
    maintenance.relocate(lib, tmp_path / "moved")
    with pytest.raises(LibraryMoved):
        Worker(lib).run_forever(idle_sleep_s=0)


def test_doctor_names_the_library(lib: Library, fake_rf: FakeRagflow) -> None:
    lib.ensure_dataset(lib.cfg.ragflow.primary_dataset)
    checks = {c["check"]: c for c in service.doctor(lib)["checks"]}
    lib_check = checks["library"]
    assert lib_check["library_id"] == lib.registry.library_id()
    assert lib_check["home"] == str(lib.cfg.home)
    assert lib_check["dataset"] == lib.cfg.ragflow.primary_dataset
    assert checks["dataset_owner"]["level"] == "ok"
    assert "relocation" not in checks


def test_the_home_override_variable_is_gone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_native_research_library.config import load_config

    f = tmp_path / "c.yaml"
    f.write_text(f"library:\n  home: {tmp_path / 'h'}\n")
    monkeypatch.setenv("RESEARCH_LIBRARY_HOME", str(tmp_path / "elsewhere"))
    cfg = load_config(f)
    assert cfg.home == tmp_path / "h" and cfg.config_file == f.resolve()


# -- D10: one limiter per provider, shared by processes -------------------------------------
_CHILD = textwrap.dedent(
    """
    import asyncio, json, sys, time
    from pathlib import Path
    from agent_native_research_library.search.base import SharedIntervalLimiter

    lim = SharedIntervalLimiter("probe", float(sys.argv[2]), state_dir=Path(sys.argv[1]))

    async def main():
        starts = []
        for _ in range(int(sys.argv[3])):
            async with lim:
                starts.append(time.time())
        print(json.dumps(starts))

    asyncio.run(main())
    """
)


def test_processes_share_the_spacing(tmp_path: Path) -> None:
    interval, n = 0.25, 4
    procs = [
        subprocess.Popen(
            [sys.executable, "-c", _CHILD, str(tmp_path), str(interval), str(n)],
            stdout=subprocess.PIPE,
            text=True,
        )
        for _ in range(3)
    ]
    starts = sorted(t for p in procs for t in json.loads(p.communicate(timeout=60)[0]))
    assert len(starts) == 3 * n
    gaps = [b - a for a, b in zip(starts, starts[1:], strict=False)]
    assert min(gaps) >= interval - 0.02, gaps  # scheduling jitter only, never a shared slot


def test_a_refusal_holds_back_every_process(tmp_path: Path) -> None:
    a = SharedIntervalLimiter("s2", 1.1, state_dir=tmp_path)
    b = SharedIntervalLimiter("s2", 1.1, state_dir=tmp_path)  # another process: only the file
    a.push(30.0)
    assert b.reserve() >= time.time() + 29


def test_a_stored_time_far_ahead_is_reset(tmp_path: Path) -> None:
    lim = SharedIntervalLimiter("skew", 1.0, state_dir=tmp_path)
    lim.path().parent.mkdir(parents=True, exist_ok=True)
    lim.path().write_text(f"{time.time() + 10 * base.MAX_AHEAD_S}\n")
    assert lim.reserve() <= time.time() + 1


@respx.mock
async def test_a_429_pushes_the_shared_slot(tmp_path: Path) -> None:
    respx.get("https://api.example.org/x").mock(
        side_effect=[httpx.Response(429, headers={"Retry-After": "7"}), httpx.Response(200)]
    )
    waited: list[float] = []

    async def sleep(d: float) -> None:
        waited.append(d)

    lim = SharedIntervalLimiter("s2", 0.0001, state_dir=tmp_path, sleep=sleep)

    async with httpx.AsyncClient() as client:
        r = await get_with_retry(
            client, "https://api.example.org/x", limiter=lim, sleep=sleep, provider="t"
        )
    assert r.status_code == 200 and any(7.0 <= w < 9.0 for w in waited)  # Retry-After + jitter
    other = SharedIntervalLimiter("s2", 0.0001, state_dir=tmp_path)
    assert other.reserve() >= time.time() + 6


def test_configured_intervals_reach_providers_imported_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(base, "_LIMITERS", {})
    monkeypatch.setattr(base, "_OVERRIDES", {})
    base.configure_intervals({"semantic_scholar": 2.5})
    assert base.shared_limiter("semantic_scholar", 1.1).min_interval_s == 2.5
    assert base.shared_limiter("arxiv", 3.0).min_interval_s == 3.0
    with pytest.raises(ValueError):
        Config.model_validate({"search": {"min_interval_s": {"nope": 1}}})
    with pytest.raises(ValueError):
        Config.model_validate({"search": {"min_interval_s": {"arxiv": -1}}})
