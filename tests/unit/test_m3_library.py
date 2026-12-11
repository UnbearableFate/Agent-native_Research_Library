"""ADR 0011 D9 (a home and its dataset belong together; relocate) and D10 (provider limits shared
across processes)."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import httpx
import pytest
import respx

from agent_native_research_library import maintenance, retrieval, service
from agent_native_research_library.config import Config
from agent_native_research_library.errors import DatasetNotOurs, LibraryMoved
from agent_native_research_library.library import Library, LibraryError, dataset_marker
from agent_native_research_library.search import base
from agent_native_research_library.search.base import (
    ProviderError,
    SharedIntervalLimiter,
    get_with_retry,
)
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
    read = retrieval.read_paper(lib, pid, project="repo")
    assert read["text"] and "library moved" in read["read_not_recorded"]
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


def test_a_move_that_stopped_after_the_copy_was_in_place_is_finished_by_a_rerun(
    indexed: tuple[Library, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib, _ = indexed
    finish = maintenance._finish_relocation

    def die(*a: object, **kw: object) -> None:
        raise KeyboardInterrupt  # the process dies after the rename, before the final mark

    monkeypatch.setattr(maintenance, "_finish_relocation", die)
    with pytest.raises(KeyboardInterrupt):
        maintenance.relocate(lib, tmp_path / "moved")
    monkeypatch.setattr(maintenance, "_finish_relocation", finish)
    new = (tmp_path / "moved").resolve()
    assert (new / "registry.sqlite3").is_file() and lib.registry.relocation() == {
        "state": "moving",
        "target": str(new),
    }
    with pytest.raises(LibraryError) as e:  # cancelling would leave two writable copies
        maintenance.relocate(lib, tmp_path, cancel=True)
    assert e.value.code == "invalid_state" and "complete" in e.value.message
    out = maintenance.relocate(lib, tmp_path / "moved")
    assert out["resumed"] is True and out["archived_pdfs"] == 1
    assert lib.registry.relocation() == {"state": "moved", "target": str(new)}


def test_a_stale_config_is_turned_away_after_the_old_home_was_cleaned_up(
    indexed: tuple[Library, str], fake_rf: FakeRagflow, tmp_path: Path
) -> None:
    """Even with the old registry deleted, the old home's MOVED_TO keeps a process started with
    the old config from creating an empty library there."""
    import shutil

    lib, _ = indexed
    old = lib.cfg.home
    maintenance.relocate(lib, tmp_path / "moved")
    for p in old.iterdir():  # the owner cleans up more than the next steps say
        if p.name != "MOVED_TO":
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    with pytest.raises(LibraryMoved) as e:
        Library(lib.cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    assert e.value.target == str((tmp_path / "moved").resolve())
    assert sorted(p.name for p in old.iterdir()) == ["MOVED_TO"]  # nothing recreated


def test_a_relocate_that_raced_with_another_is_refused(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib.registry.set_meta("moving_to", str((tmp_path / "first").resolve()))  # the other run
    monkeypatch.setattr(lib.registry, "relocation", lambda: None)  # read before it marked
    with pytest.raises(LibraryError) as e:
        maintenance.relocate(lib, tmp_path / "second")
    assert e.value.code == "invalid_state" and not (tmp_path / "second").exists()
    monkeypatch.undo()
    assert lib.registry.relocation() == {
        "state": "moving",
        "target": str((tmp_path / "first").resolve()),
    }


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


def test_a_pre_upgrade_backup_upgraded_again_still_owns_its_dataset(
    tmp_path: Path, fake_rf: FakeRagflow
) -> None:
    """Rollback after migration 0008, then upgrade again: the restored backup (version 7) gets the
    id the first upgrade gave the registry, so it is not refused by the marker that upgrade wrote.
    ``doctor`` on such a copy writes no marker."""
    import shutil

    from agent_native_research_library.registry import Registry
    from tests.unit.test_novelty import undo_0008

    def at_version_7(lib: Library) -> Path:  # production before the upgrade: no id, no marker
        with lib.registry.write() as c:
            undo_0008(c)
        for ds in fake_rf.datasets.values():
            ds["description"] = None
        return lib.registry.path

    cfg = Config.model_validate({"library": {"home": str(tmp_path / "prod")}})
    prod = Library(cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    prod.ensure_dataset("papers-prod")
    db = at_version_7(prod)
    backup = tmp_path / "backup.sqlite3"
    shutil.copyfile(db, backup)

    copy_cfg = Config.model_validate(
        {"library": {"home": str(tmp_path / "copy")}, "ragflow": {"primary_dataset": "papers-prod"}}
    )
    (tmp_path / "copy").mkdir()
    shutil.copyfile(backup, tmp_path / "copy" / "registry.sqlite3")
    copy = Library(copy_cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    checks = {c["check"]: c for c in service.doctor(copy)["checks"]}
    assert checks["dataset_owner"]["level"] == "warn"  # unmarked, and left unmarked
    assert all(ds["description"] is None for ds in fake_rf.datasets.values())

    upgraded = Library(cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    first_id = upgraded.registry.library_id()
    upgraded.ensure_dataset("papers-prod")  # first use marks the dataset
    shutil.copyfile(backup, db)  # rollback: restore the pre-upgrade backup
    again = Library(cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    assert again.registry.library_id() == first_id == copy.registry.library_id()
    again.ensure_dataset("papers-prod")  # not refused
    assert Registry(tmp_path / "other.sqlite3").library_id() != first_id  # no datasets: random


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


def test_each_process_keeps_its_own_interval_and_zero_still_honours_a_push(tmp_path: Path) -> None:
    """Libraries may configure different intervals for one key: a process never starts within its
    own interval of anyone's latest request, and an interval of 0 still waits out a 429 push."""
    now = [1000.0]

    def clock() -> float:
        return now[0]

    fast = SharedIntervalLimiter("s2", 0.2, clock=clock, state_dir=tmp_path)
    slow = SharedIntervalLimiter("s2", 1.1, clock=clock, state_dir=tmp_path)
    a = fast.reserve()
    b = slow.reserve()
    assert b - a >= 1.1  # the slow process's spacing holds after the fast one's request
    assert fast.reserve() - b >= 0.2
    waited: list[float] = []

    async def sleep(d: float) -> None:
        waited.append(d)

    async def one_request() -> None:
        async with SharedIntervalLimiter("s2", 0.0, clock=clock, sleep=sleep, state_dir=tmp_path):
            pass

    slow.push(30.0)
    asyncio.run(one_request())
    assert waited and waited[0] >= 30 - 1e-6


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


@respx.mock
async def test_a_long_retry_after_is_reported_and_still_pauses_every_process(
    tmp_path: Path,
) -> None:
    respx.get("https://api.example.org/x").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "300"})
    )

    async def sleep(d: float) -> None:
        pass

    lim = SharedIntervalLimiter("s2", 0.0001, state_dir=tmp_path, sleep=sleep)
    async with httpx.AsyncClient() as client:
        with pytest.raises(ProviderError) as e:
            await get_with_retry(
                client, "https://api.example.org/x", limiter=lim, sleep=sleep, provider="t"
            )
    assert e.value.retry_after == 300.0
    other = SharedIntervalLimiter("s2", 0.0001, state_dir=tmp_path)
    assert other.reserve() >= time.time() + 290


@respx.mock
async def test_a_search_does_not_wait_out_another_process_s_long_pause(tmp_path: Path) -> None:
    """The pilot's failure: one 429 with a long Retry-After pushed OpenAlex's shared slot ten
    minutes ahead, and every later search waited for it until its 80 s cap cut it off, with an
    empty error. Inside a deadline the request fails at once, says why, and takes no slot."""
    route = respx.get("https://api.example.org/x").mock(return_value=httpx.Response(200))
    slept: list[float] = []

    async def sleep(d: float) -> None:
        slept.append(d)

    SharedIntervalLimiter("oa", 0.25, state_dir=tmp_path).push(300.0)  # another process's 429
    lim = SharedIntervalLimiter("oa", 0.25, state_dir=tmp_path, sleep=sleep)
    stored = lim.path().read_text()
    async with httpx.AsyncClient() as client:
        with base.wait_deadline(60), pytest.raises(ProviderError) as e:
            await get_with_retry(
                client, "https://api.example.org/x", limiter=lim, sleep=sleep, provider="t"
            )
    assert e.value.code == "rate_limited" and e.value.retry_after is not None
    assert e.value.retry_after > 290 and "queue" in str(e.value)
    assert not route.called and not slept
    assert lim.path().read_text() == stored  # the slot it would not reach in time stays free


@respx.mock
async def test_a_retry_after_past_the_deadline_is_not_waited_but_still_shared(
    tmp_path: Path,
) -> None:
    respx.get("https://api.example.org/x").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "90"})
    )
    slept: list[float] = []

    async def sleep(d: float) -> None:
        slept.append(d)

    lim = SharedIntervalLimiter("s2", 0.0001, state_dir=tmp_path, sleep=sleep)
    async with httpx.AsyncClient() as client:
        with base.wait_deadline(60), pytest.raises(ProviderError) as e:
            await get_with_retry(
                client, "https://api.example.org/x", limiter=lim, sleep=sleep, provider="t"
            )
    assert "Retry-After 90 s" in str(e.value) and "not retried" in str(e.value)
    assert not slept
    assert SharedIntervalLimiter("s2", 0.0001, state_dir=tmp_path).reserve() >= time.time() + 85


async def test_search_online_reports_why_a_source_failed(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A source paused by an earlier refusal fails at once with the reason; a source that does not
    answer is cut off with a timeout that says so (it used to be an empty error)."""
    from agent_native_research_library.search import openalex
    from agent_native_research_library.search.semantic_scholar import SemanticScholarProvider

    openalex.OPENALEX_LIMITER.push(300.0)

    async def hang(*_: object) -> None:
        await asyncio.sleep(30)

    monkeypatch.setattr(SemanticScholarProvider, "search", hang)
    monkeypatch.setattr(lib.cfg.search, "per_source_timeout_s", 0.1)
    monkeypatch.setattr(service, "SEARCH_WAIT_S", 0.1)
    out = await asyncio.wait_for(
        service.search_online(lib, "q", sources=["openalex", "semantic_scholar"]), timeout=10
    )
    st = {s["source"]: s for s in out["sources"]}
    assert st["openalex"]["status"] == "failed" and "queue" in st["openalex"]["error"]
    assert st["semantic_scholar"]["error"] == "semantic_scholar: timeout: no answer within 0.2 s"


async def test_related_papers_does_not_wait_out_a_pause_either(lib: Library) -> None:
    """get_related_papers is an agent's tool too (the literature-search agent asks it for the
    closest papers' references): a paused OpenAlex fails it at once, with the reason."""
    from agent_native_research_library.search import openalex

    openalex.OPENALEX_LIMITER.push(500.0)
    with pytest.raises(LibraryError) as e:
        await asyncio.wait_for(service.get_related_papers(lib, "10.1234/abc"), timeout=10)
    assert e.value.code == "provider_error" and "queue" in str(e.value)


@pytest.mark.parametrize("stored_pause", [True, False])
@respx.mock
def test_the_worker_waits_for_a_paused_openalex_as_an_outage(
    lib: Library, monkeypatch: pytest.MonkeyPatch, stored_pause: bool
) -> None:
    """A DOI fetch while OpenAlex is paused (by an earlier refusal, or refused now) is put back in
    the queue as an outage: no 600 s hold of the worker, and no fall-over to Crossref, which would
    archive metadata only without OpenAlex's arXiv alias and open-access link."""
    from agent_native_research_library import ingest
    from agent_native_research_library.ingest import Outage
    from agent_native_research_library.schemas import Namespace, PaperIdentifier
    from agent_native_research_library.search import openalex

    slept: list[float] = []

    async def sleep(d: float) -> None:
        slept.append(d)

    monkeypatch.setattr(openalex.OPENALEX_LIMITER, "_sleep", sleep)
    if stored_pause:
        openalex.OPENALEX_LIMITER.push(500.0)
    oa = respx.get(url__regex=r"https://api\.openalex\.org/works/doi:.*").mock(
        return_value=httpx.Response(429, headers={"Retry-After": "3600"})
    )
    cr = respx.get(url__regex=r"https://api\.crossref\.org/works/.*").mock(
        return_value=httpx.Response(200, json={"message": {"DOI": "10.1234/abc", "title": ["t"]}})
    )
    ident = PaperIdentifier(namespace=Namespace.DOI, value="10.1234/abc")
    with pytest.raises(Outage) as e:
        ingest._resolve_via_metadata(lib, ident)
    assert e.value.code == "rate_limited" and e.value.delay_s >= 60
    assert not cr.called and not slept
    assert oa.called is not stored_pause  # a stored pause is not even probed


def test_outages_do_not_spend_the_retries_of_the_job_s_own_failures(lib: Library) -> None:
    """A fetch that waited out a long OpenAlex pause keeps its retry budget for its own next
    failure: outages and attempts are counted apart (migration 0009)."""
    from agent_native_research_library.ingest import Outage, Retry

    script: list[Exception] = [Outage("rate_limited", "openalex paused", 60.0)] * 5
    script.append(Retry("download_timeout", "publisher slow", 30.0))

    def handler(lib: Library, job: dict[str, object]) -> dict[str, object]:
        raise script.pop(0)

    lib.cfg.library.max_attempts = 2
    job, _ = lib.registry.enqueue_job("scripted", "scripted:1", {})
    worker = Worker(lib, handlers={"scripted": handler})
    for _ in range(6):
        with lib.registry.write() as c:
            c.execute(
                "UPDATE jobs SET next_run='2000-01-01T00:00:00Z' WHERE job_id=?", (job["job_id"],)
            )
        assert worker.run_once([job["job_id"]])
    done = lib.registry.get_job(job["job_id"])
    assert done is not None
    assert (done["state"], done["error_code"]) == ("retry_wait", "download_timeout")
    assert (done["attempts"], done["outages"]) == (1, 5)


@respx.mock
def test_an_openalex_out_of_budget_is_an_outage_too(lib: Library) -> None:
    """OpenAlex's 402 ("budget exhausted") is waited for like its 429, not answered from
    Crossref as metadata only."""
    from agent_native_research_library import ingest
    from agent_native_research_library.ingest import Outage
    from agent_native_research_library.schemas import Namespace, PaperIdentifier

    respx.get(url__regex=r"https://api\.openalex\.org/works/doi:.*").mock(
        return_value=httpx.Response(402)
    )
    cr = respx.get(url__regex=r"https://api\.crossref\.org/works/.*").mock(
        return_value=httpx.Response(200, json={"message": {"DOI": "10.1234/abc", "title": ["t"]}})
    )
    with pytest.raises(Outage) as e:
        ingest._resolve_via_metadata(
            lib, PaperIdentifier(namespace=Namespace.DOI, value="10.1234/abc")
        )
    assert e.value.code == "budget_exhausted" and e.value.delay_s >= 600 and not cr.called


@respx.mock
async def test_a_time_limit_spent_by_earlier_requests_is_a_timeout_not_a_queue(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OpenAlex's references take two requests under one limit; when the first one uses it up,
    the second is not sent and the reason is the time, not a rate limit."""

    def slow(request: httpx.Request) -> httpx.Response:
        time.sleep(0.3)
        return httpx.Response(200, json={"id": "https://openalex.org/W1", "title": "t"})

    respx.get(url__regex=r"https://api\.openalex\.org/works/doi:.*").mock(side_effect=slow)
    listing = respx.get("https://api.openalex.org/works").mock(
        return_value=httpx.Response(200, json={"results": [], "meta": {"count": 0}})
    )
    monkeypatch.setattr(service, "SEARCH_WAIT_S", 0.2)
    with pytest.raises(LibraryError) as e:
        await service.get_related_papers(lib, "10.1234/abc")
    assert "timeout" in str(e.value) and "earlier requests" in str(e.value)
    assert not listing.called


def test_agent_calls_build_providers_with_the_contact_and_the_request_timeout(
    tmp_path: Path, fake_rf: FakeRagflow
) -> None:
    cfg = Config.model_validate(
        {
            "library": {"home": str(tmp_path / "h"), "contact": "owner@example.org"},
            "search": {"per_source_timeout_s": 7.5},
        }
    )
    lib = Library(cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    for name in ("arxiv", "openalex", "semantic_scholar", "crossref", "openreview"):
        prov = service._agent_provider(lib, name)
        assert prov._client.timeout.read == 7.5, name
    assert service._agent_provider(lib, "openalex")._contact == "owner@example.org"
    assert service._agent_provider(lib, "nonesuch") is None


def test_a_queue_behind_a_full_length_pause_is_not_read_as_clock_skew(tmp_path: Path) -> None:
    now = [1000.0]

    def clock() -> float:
        return now[0]

    def lim() -> SharedIntervalLimiter:
        return SharedIntervalLimiter("oa", 0.25, clock=clock, state_dir=tmp_path)

    lim().push(3600.0)  # capped: next free start 1600
    now[0] = 1000.05
    assert lim().reserve() == 1600.0  # a waiter without a deadline queues behind the pause
    now[0] = 1000.10
    with pytest.raises(base.SlotTooLate):  # the pause still holds for everyone else
        lim().reserve(latest=1060.10)
    assert lim().reserve() == 1600.25


@pytest.mark.parametrize(
    "responses",
    [
        [("1", 429), ("1", 429), ("3600", 429)],  # a long Retry-After on the last attempt
        [(None, 429)] * 3,  # bare refusals: the last back-off is shared too
    ],
)
@respx.mock
async def test_the_refusal_that_ends_a_request_is_shared(
    tmp_path: Path, responses: list[tuple[str | None, int]]
) -> None:
    respx.get("https://api.example.org/x").mock(
        side_effect=[
            httpx.Response(code, headers={"Retry-After": ra} if ra else {})
            for ra, code in responses
        ]
    )

    async def sleep(d: float) -> None:
        pass

    lim = SharedIntervalLimiter("s2", 0.0001, state_dir=tmp_path, sleep=sleep)
    async with httpx.AsyncClient() as client:
        with pytest.raises(ProviderError):
            await get_with_retry(
                client, "https://api.example.org/x", limiter=lim, sleep=sleep, provider="t"
            )
    ahead = SharedIntervalLimiter("s2", 0.0001, state_dir=tmp_path).reserve() - time.time()
    assert ahead >= (590 if responses[-1][0] == "3600" else 3.9)  # the third back-off: 4-5 s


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
