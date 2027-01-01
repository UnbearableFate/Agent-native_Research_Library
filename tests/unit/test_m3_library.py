"""Library identity, dataset ownership, relocation and worker retry budgets."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

import pytest

from agent_native_research_library import maintenance, retrieval, service
from agent_native_research_library.config import Config
from agent_native_research_library.errors import DatasetNotOurs, LibraryMoved
from agent_native_research_library.library import Library, LibraryError, dataset_marker
from agent_native_research_library.worker import Worker
from tests.conftest import FakeRagflow, submit_pdf
from tests.historical_search import record_search_run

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


def test_an_index_job_into_a_foreign_dataset_fails_for_good(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    fake_rf.create_dataset(lib.cfg.ragflow.primary_dataset, REF)  # someone else's, unmarked
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    assert r["index_state"] == "permanent_failure"  # not retried as an outage
    assert r["index_error_code"] == "dataset_not_ours"
    assert fake_rf.upload_calls == 0


# -- D9: relocate -------------------------------------------------------------------------------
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
    record_search_run(lib2.registry, "after the move", "online", [])
    # the old home: reads still work, every write fails, in every process
    assert service.get_paper(lib, pid)["paper_id"] == pid
    read = retrieval.read_paper(lib, pid, project="repo")
    assert read["text"] and "library moved" in read["read_not_recorded"]
    for one in (lib, bystander):
        with pytest.raises(LibraryMoved) as e:
            record_search_run(one.registry, "too late", "online", [])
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
    record_search_run(lib.registry, "still here", "online", [])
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
    assert not (tmp_path / "moved").exists() and not list(tmp_path.glob(".moved.relocating*"))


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
        record_search_run(lib.registry, "q", "online", [])
    checks = {c["check"]: c for c in service.doctor(lib)["checks"]}
    assert (
        checks["relocation"]["level"] == "fail" and "interrupted" in checks["relocation"]["detail"]
    )
    with pytest.raises(LibraryError) as e:
        maintenance.relocate(lib, tmp_path / "elsewhere")
    assert e.value.code == "invalid_state"
    maintenance.relocate(lib, tmp_path, cancel=True)
    record_search_run(lib.registry, "q", "online", [])


def test_a_move_that_stopped_after_the_copy_was_in_place_is_finished_by_a_rerun(
    indexed: tuple[Library, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib, _ = indexed

    def die(*a: object, **kw: object) -> None:
        raise KeyboardInterrupt  # the process dies after the rename, before the final mark

    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(maintenance, "_what_next", die)
        maintenance.relocate(lib, tmp_path / "moved")
    new = (tmp_path / "moved").resolve()
    assert (new / "registry.sqlite3").is_file() and lib.registry.relocation() == {
        "state": "placing",
        "target": str(new),
    }
    with pytest.raises(LibraryError) as e:  # cancelling would leave two writable copies
        maintenance.relocate(lib, tmp_path, cancel=True)
    assert e.value.code == "invalid_state" and "finish the move" in e.value.message
    [original] = (new / "archive").rglob("*.pdf")
    original.rename(tmp_path / "lost.pdf")
    with pytest.raises(LibraryError, match="copy these again") as e:
        maintenance.relocate(lib, tmp_path / "moved")
    assert e.value.code == "unfinished_move" and lib.registry.relocation()["state"] == "placing"  # type: ignore[index]
    [held] = lib.cfg.home.rglob(original.name)
    held.rename(tmp_path / "held.pdf")  # missing in the old home too: nothing was lost by the move
    out = maintenance.relocate(lib, tmp_path / "moved")
    assert out["resumed"] is True and out["archived_pdfs"] == 1
    assert len(out["archive_damage_carried_over"]) == 1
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


@pytest.mark.usefixtures("lib")  # Stub embedding health for the manually constructed libraries too.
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
    Registry(copy_cfg.registry_file, upgrade=nullcontext)
    copy = Library(copy_cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    checks = {c["check"]: c for c in service.doctor(copy)["checks"]}
    assert checks["dataset_owner"]["level"] == "warn"  # unmarked, and left unmarked
    assert all(ds["description"] is None for ds in fake_rf.datasets.values())

    Registry(db, upgrade=nullcontext)
    upgraded = Library(cfg, ragflow=fake_rf)  # type: ignore[arg-type]
    first_id = upgraded.registry.library_id()
    upgraded.ensure_dataset("papers-prod")  # first use marks the dataset
    shutil.copyfile(backup, db)  # rollback: restore the pre-upgrade backup
    Registry(db, upgrade=nullcontext)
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


# -- dependency outages and job retries ------------------------------------------------------


def test_outages_do_not_spend_the_retries_of_the_job_s_own_failures(lib: Library) -> None:
    """An index job that waited out a parser outage keeps its own retry budget."""
    from agent_native_research_library.ingest import Outage, Retry

    script: list[Exception] = [Outage("ragflow_error", "RAGFlow unavailable", 60.0)] * 5
    script.append(Retry("index_row_missing", "index row removed during reindex", 30.0))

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
    assert (done["state"], done["error_code"]) == ("retry_wait", "index_row_missing")
    assert (done["attempts"], done["outages"]) == (1, 5)
