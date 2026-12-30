from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from agent_native_research_library import cli, maintenance, service, survey_intake
from agent_native_research_library.config import Config
from agent_native_research_library.errors import LibraryMoved
from agent_native_research_library.library import Library, LibraryError
from agent_native_research_library.registry import Registry
from agent_native_research_library.schemas import VersionState
from agent_native_research_library.storage import hash_file
from agent_native_research_library.worker import Worker
from tests.conftest import FakeRagflow, submit_pdf


@pytest.fixture
def indexed(lib: Library, fake_rf: FakeRagflow) -> tuple[Library, str]:
    r = submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)
    assert r["version_state"] == "indexed"
    return lib, r["paper_id"]


def test_verify_archive_detects_corruption_and_missing(indexed: tuple[Library, str]) -> None:
    lib, pid = indexed
    assert maintenance.verify_archive(lib)["ok"]
    v = service.get_paper(lib, pid)["versions"][0]
    f = lib.archive.pdf_path(v["digest"])
    f.chmod(0o644)
    f.write_bytes(b"%PDF-1.4 tampered")
    assert maintenance.verify_archive(lib)["corrupt"] == [v["digest"]]
    f.unlink()
    assert maintenance.verify_archive(lib)["missing"] == [v["digest"]]


def test_backup_restore_roundtrip_preserves_registry_and_archive(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, pid = indexed
    b = maintenance.backup(lib, tmp_path / "bk", include_archive=True)
    assert b["archive_ok_at_backup"] and b["includes_archive"]
    assert "RAGFLOW" not in json.dumps(b)  # no secrets
    new_home = tmp_path / "restored"
    maintenance.restore(Path(b["path"]), new_home)
    lib2 = Library(Config(library={"home": new_home, "journal_mode": "delete"}))  # type: ignore[arg-type]
    p2 = service.get_paper(lib2, pid)
    assert p2["title"] == service.get_paper(lib, pid)["title"]
    assert maintenance.verify_archive(lib2)["ok"]
    assert Path(p2["versions"][0]["path"]).is_relative_to(new_home)  # paths repointed


def test_restore_and_backup_never_overwrite(indexed: tuple[Library, str], tmp_path: Path) -> None:
    lib, _ = indexed
    b = maintenance.backup(lib, tmp_path / "bk")
    with pytest.raises(LibraryError) as e:
        maintenance.restore(Path(b["path"]), lib.cfg.home)  # live home is not empty
    assert e.value.code == "not_empty"
    with pytest.raises(LibraryError):
        maintenance.restore(tmp_path, tmp_path / "x")  # not a backup


def test_restore_refuses_future_schema_before_copy(lib: Library, tmp_path: Path) -> None:
    source = Path(maintenance.backup(lib, tmp_path / "bk")["path"])
    with closing(sqlite3.connect(source / "registry.sqlite3")) as db:
        db.execute("INSERT INTO schema_migrations VALUES (999, 'future')")
        db.commit()
    target = tmp_path / "restored"
    with pytest.raises(LibraryError) as exc:
        maintenance.restore(source, target)
    assert exc.value.code == "schema_mismatch" and not target.exists()


def older_library(tmp_path: Path, older_release: Any) -> tuple[Config, Library]:
    cfg = Config.model_validate({"library": {"home": str(tmp_path / "home")}})
    with older_release(17):
        lib = Library(cfg)
        lib.registry.record_observation("kept", action="read")
        return cfg, lib


LEASED = (
    "INSERT INTO jobs(job_id,idempotency_key,type,payload_json,state,lease_owner,"
    "lease_expires,next_run,created_at,updated_at) "
    "VALUES('j','k','index','{}','leased','w','9999','','','')"
)


def test_an_operator_upgrades_a_registry_and_can_go_back(
    tmp_path: Path, older_release: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, old = older_library(tmp_path, older_release)
    own = old.registry.library_id()
    config = tmp_path / "config.yaml"
    config.write_text(json.dumps({"library": {"home": str(cfg.home)}}))

    def run(*args: str) -> tuple[int, dict[str, Any]]:
        r = CliRunner().invoke(cli.app, ["--config", str(config), *args, "--json"])
        return r.exit_code, json.loads(r.stdout or r.stderr)

    for command in (
        ["doctor"],
        ["backup", str(tmp_path / "bk")],
        ["worker", "--once"],
        ["withdrawals", "list"],
        ["withdrawals", "check"],
    ):
        code, out = run(*command)
        assert code == 1 and out["error"]["code"] == "migration_required"
    code, out = run("upgrade-registry", "another", "--backup", str(tmp_path / "bk"))
    assert code == 1 and out["error"]["code"] == "wrong_library" and own in out["error"]["message"]
    assert not (tmp_path / "bk").exists()
    code, out = run("upgrade-registry", own, "--backup", str(tmp_path / "bk"))
    assert code == 0 and (out["from"], out["to"], out["library_id"]) == (17, 18, own)
    assert Library(cfg).registry.library_id() == own

    # What it kept is a backup for the previous release, or for this one after another upgrade.
    home = tmp_path / "back"
    told = maintenance.restore(Path(out["backup"]), home)
    assert any("upgrade-registry" in step for step in told["next"])
    back = Config.model_validate({"library": {"home": str(home)}})
    with pytest.raises(LibraryError, match="upgrade-registry"):
        Library(back)
    maintenance.upgrade_registry(back, own, tmp_path / "again")
    with Library(back).registry.read() as c:
        assert c.execute("SELECT COUNT(*) FROM observations").fetchone()[0] == 1
    current = maintenance.backup(Library(cfg), tmp_path / "bk2")["path"]
    told = maintenance.restore(Path(current), tmp_path / "same")
    assert not any("upgrade-registry" in step for step in told["next"])


@pytest.mark.parametrize(
    "change,code",
    [
        ("INSERT INTO library_meta VALUES('moving_to','/elsewhere','')", "library_moved"),
        (LEASED, "worker_busy"),
        ("DELETE FROM schema_migrations WHERE version=17", "migration_required"),
    ],
)
def test_an_upgrade_is_refused_before_anything_changes(
    tmp_path: Path, older_release: Any, change: str, code: str
) -> None:
    cfg, old = older_library(tmp_path, older_release)
    with closing(sqlite3.connect(cfg.registry_file)) as db:
        db.execute(change)
        db.commit()
    with pytest.raises(LibraryError) as exc:
        maintenance.upgrade_registry(cfg, old.registry.library_id(), tmp_path / "bk")
    assert exc.value.code == code and not (tmp_path / "bk").exists()
    with closing(sqlite3.connect(cfg.registry_file)) as db:
        assert not db.execute("SELECT 1 FROM schema_migrations WHERE version=18").fetchone()


@pytest.mark.parametrize("meanwhile", ["another upgrade", "file moved", "job taken"])
def test_an_upgrade_judges_the_registry_that_it_changes(
    tmp_path: Path, older_release: Any, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    """Whatever happens until nobody else can write any more."""
    cfg, old = older_library(tmp_path, older_release)
    own, path = old.registry.library_id(), cfg.registry_file

    def locked(*args: Any, **kw: Any) -> Registry:
        monkeypatch.setattr(maintenance, "Registry", Registry)
        if meanwhile == "another upgrade":
            maintenance.upgrade_registry(cfg, own, tmp_path / "first")
        elif meanwhile == "file moved":
            path.rename(tmp_path / "aside")
        else:
            with old.registry.write() as c:
                c.execute(LEASED)
        return Registry(*args, **kw)

    monkeypatch.setattr(maintenance, "Registry", locked)
    expected = {
        "another upgrade": (LibraryError, "already"),
        "file moved": (FileNotFoundError, "registry"),
        "job taken": (LibraryError, "lease"),
    }[meanwhile]
    with pytest.raises(expected[0], match=expected[1]):
        maintenance.upgrade_registry(cfg, own, tmp_path / "bk")
    assert not (tmp_path / "bk").exists() and path.exists() == (meanwhile != "file moved")
    if meanwhile == "another upgrade":  # whose copy is whole
        [copy] = (tmp_path / "first").iterdir()
        assert maintenance.restore(copy, tmp_path / "back")


def contents(registry: Path) -> tuple[int, list[str]]:
    """The schema of a registry and what was recorded in it."""
    with closing(sqlite3.connect(registry)) as db:
        return (
            db.execute("SELECT max(version) FROM schema_migrations").fetchone()[0],
            [r[0] for r in db.execute("SELECT event_id FROM observations ORDER BY rowid")],
        )


@pytest.mark.parametrize("journal", ["WAL", "DELETE"])
@pytest.mark.parametrize("meanwhile", ["write", "another library", "an old copy", "to and fro"])
def test_an_upgrade_changes_only_what_it_has_copied(
    tmp_path: Path,
    older_release: Any,
    monkeypatch: pytest.MonkeyPatch,
    meanwhile: str,
    journal: str,
) -> None:
    """The name of the registry may lead elsewhere while it is copied, or only while it is opened,
    and a forgotten program may write to it. Either way nothing has changed afterwards, and no
    copy is of anything else."""
    here, there = tmp_path / "here", tmp_path / "there"
    for folder in (here, tmp_path / "home"):
        folder.mkdir(mode=0o700)
    link = tmp_path / "current"
    link.symlink_to(here)
    cfg = Config(
        library={
            "home": tmp_path / "home",
            "registry_path": link / "r.sqlite3",
            "journal_mode": journal,
        }
    )
    with older_release(17):
        old = Registry(cfg.registry_file, journal)
        own = old.library_id()
        if meanwhile == "another library":
            there.mkdir(mode=0o700)
            Registry(there / "r.sqlite3", journal)
        else:
            shutil.copytree(here, there)
        old.record_observation("latest", action="read")
    copy, connect = maintenance.copy_registry, Registry._open

    def point(folder: Path) -> None:
        link.unlink()
        link.symlink_to(folder)

    def meantime(db: sqlite3.Connection, dest: Path) -> None:
        if meanwhile == "write":
            copy(db, dest)
            old.record_observation("late", action="read")
            return
        point(there)
        copy(db, dest)
        assert contents(dest) == (17, ["latest"])

    def astray(self: Registry) -> sqlite3.Connection:
        point(there)
        try:
            return connect(self)
        finally:
            point(here)

    if meanwhile == "to and fro":
        monkeypatch.setattr(Registry, "_open", astray)
    else:
        monkeypatch.setattr(maintenance, "copy_registry", meantime)
    with pytest.raises(LibraryError) as exc:
        maintenance.upgrade_registry(cfg, own, tmp_path / "bk")
    copies = list((tmp_path / "bk").glob("*"))
    if meanwhile == "write":
        assert exc.value.code == "registry_in_use" and not copies
        assert contents(here / "r.sqlite3") == (17, ["latest", "late"])
    else:
        assert exc.value.code == "registry_moved"
        assert contents(here / "r.sqlite3") == (17, ["latest"])
        assert contents(there / "r.sqlite3") == (17, [])
        kept = [(17, ["latest"])] if meanwhile != "to and fro" else []
        assert [contents(x / "registry.sqlite3") for x in copies] == kept


def test_the_copy_is_on_the_disk_before_the_registry_changes(
    tmp_path: Path, older_release: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A power cut must not leave an upgraded registry without the way back."""
    cfg, old = older_library(tmp_path, older_release)
    own, sync = old.registry.library_id(), os.fsync
    synced: list[tuple[Path, int]] = []

    def noted(fd: int) -> None:
        sync(fd)
        path = Path(os.readlink(f"/proc/self/fd/{fd}"))
        synced.append((path, contents(cfg.registry_file)[0]))

    monkeypatch.setattr(os, "fsync", noted)
    maintenance.upgrade_registry(cfg, own, tmp_path / "new" / "bk")
    assert [path.suffix for path, _ in synced[:3]] == [".sqlite3", ".json", ".partial"]
    named = [path for path, _ in synced[3:]]  # what lists the copy and the folders made for it
    assert named == [tmp_path / "new" / "bk", tmp_path / "new", tmp_path]
    assert {schema for _, schema in synced} == {17} and contents(cfg.registry_file)[0] == 18


@pytest.mark.parametrize("failing", range(5))
def test_an_upgrade_stops_if_its_copy_may_not_be_on_the_disk(
    tmp_path: Path, older_release: Any, monkeypatch: pytest.MonkeyPatch, failing: int
) -> None:
    cfg, old = older_library(tmp_path, older_release)
    own, sync = old.registry.library_id(), os.fsync
    asked: list[int] = []

    def failed(fd: int) -> None:
        asked.append(fd)
        if len(asked) == failing + 1:
            raise OSError(errno.EIO, "Input/output error")
        sync(fd)

    monkeypatch.setattr(os, "fsync", failed)
    with pytest.raises(OSError, match="Input/output"):
        maintenance.upgrade_registry(cfg, own, tmp_path / "bk")
    assert len(asked) == failing + 1 and contents(cfg.registry_file) == (17, ["kept"])
    copies = list((tmp_path / "bk").iterdir())  # one that has got its name stays
    assert [contents(x / "registry.sqlite3") for x in copies] == [(17, ["kept"])] * (failing > 2)
    maintenance.upgrade_registry(cfg, own, tmp_path / "again")
    assert contents(cfg.registry_file) == (18, ["kept"])


def test_a_copy_that_is_not_whole_stops_the_upgrade(
    tmp_path: Path, older_release: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg, old = older_library(tmp_path, older_release)
    own, copy = old.registry.library_id(), maintenance.copy_registry

    def full(db: sqlite3.Connection, dest: Path) -> None:
        raise OSError(28, "No space left on device")

    def bad(db: sqlite3.Connection, dest: Path) -> None:
        copy(db, dest)
        torn(dest)

    def empty(db: sqlite3.Connection, dest: Path) -> None:
        copy(db, dest)
        dest.write_bytes(b"")  # to SQLite a sound database

    def changed(sql: str) -> Callable[..., None]:
        def fault(db: sqlite3.Connection, dest: Path) -> None:
            copy(db, dest)
            with closing(sqlite3.connect(dest)) as c:
                c.execute(sql)
                c.commit()

        return fault

    for fault, error in (
        (full, "space"),
        (bad, "damaged"),
        (empty, "damaged: no such table"),
        (changed("UPDATE library_meta SET value='x' WHERE key='library_id'"), "another registry"),
        (changed("DELETE FROM schema_migrations WHERE version=17"), "another registry"),
        (changed("DELETE FROM schema_migrations"), "no registry"),
    ):
        monkeypatch.setattr(maintenance, "copy_registry", fault)
        with pytest.raises((OSError, LibraryError), match=error):
            maintenance.upgrade_registry(cfg, own, tmp_path / "bk")
        assert not list((tmp_path / "bk").iterdir()) and contents(cfg.registry_file)[0] == 17

    def looked_for(db: sqlite3.Connection, dest: Path) -> None:
        copy(db, dest)
        assert not list(dest.parent.parent.glob("[!.]*"))  # it has no name until it is complete
        assert dest.stat().st_mode & 0o777 == 0o600

    monkeypatch.setattr(maintenance, "copy_registry", looked_for)
    monkeypatch.chdir(tmp_path)
    cfg.library.home = Path("home")  # a relative path is as good
    done = maintenance.upgrade_registry(cfg, own, tmp_path / "bk")
    assert (Path(done["backup"]) / maintenance.MANIFEST).is_file()


def test_only_the_owner_upgrades_and_only_once(
    lib: Library, tmp_path: Path, older_release: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = lib.registry.library_id()
    with pytest.raises(LibraryError, match="already"):
        maintenance.upgrade_registry(lib.cfg, own, tmp_path / "bk")
    absent = Config.model_validate({"library": {"home": str(tmp_path)}})
    with pytest.raises(LibraryError, match="does not exist"):  # and makes no library
        maintenance.upgrade_registry(absent, own, tmp_path / "bk")
    assert not absent.registry_file.exists() and not (tmp_path / "bk").exists()
    monkeypatch.setattr(maintenance, "unix_uid", lambda: os.getuid() + 1)
    with pytest.raises(LibraryError) as exc:
        maintenance.upgrade_registry(lib.cfg, own, tmp_path / "bk")
    assert exc.value.code == "wrong_owner"


def test_reindex_is_noop_when_remote_is_intact(indexed: tuple[Library, str]) -> None:
    lib, _ = indexed
    r = maintenance.reindex(lib)
    assert r["remote_verified"] and r["candidates"] == 0 and r["newly_queued"] == 0


def test_reindex_rebuilds_after_ragflow_data_loss(
    indexed: tuple[Library, str], fake_rf: FakeRagflow
) -> None:
    lib, pid = indexed
    fake_rf.docs.clear()  # RAGFlow lost its documents, the registry still says "indexed"
    r = maintenance.reindex(lib)
    assert r["candidates"] == 1 and r["requeued"] == 1 and r["stale_index_rows"] == 1
    Worker(lib).run_until(
        [
            j["job_id"]
            for j in [
                lib.registry.find_job_by_key(
                    f"index:{service.get_paper(lib, pid)['versions'][0]['version_id']}:"
                    f"{lib.cfg.ragflow.primary_dataset}"
                )
            ]
            if j
        ],
        60,
        poll_s=0.01,
    )
    v = service.get_paper(lib, pid)["versions"][0]
    assert v["state"] == "indexed" and v["index"][0]["state"] == "indexed"
    assert len(fake_rf.docs) == 1  # re-uploaded exactly once


def test_reindex_rebuilds_after_whole_dataset_loss(
    indexed: tuple[Library, str], fake_rf: FakeRagflow
) -> None:
    lib, pid = indexed
    old = lib.registry.get_dataset(lib.cfg.ragflow.primary_dataset)["ragflow_id"]
    fake_rf.datasets.clear()
    fake_rf.docs.clear()
    r = maintenance.reindex(lib)
    assert r["dataset_lost"] and r["requeued"] == 1
    vid = service.get_paper(lib, pid)["versions"][0]["version_id"]
    job = lib.registry.find_job_by_key(f"index:{vid}:{lib.cfg.ragflow.primary_dataset}")
    Worker(lib).run_until([job["job_id"]], 60, poll_s=0.01)
    new = lib.registry.get_dataset(lib.cfg.ragflow.primary_dataset)["ragflow_id"]
    assert new != old and service.get_paper(lib, pid)["versions"][0]["state"] == "indexed"


def _import_with_parse_outcome(lib: Library, fake_rf: FakeRagflow, outcome: str) -> dict[str, Any]:
    fake_rf.parse_outcome = outcome
    return submit_pdf(lib, "arxiv:2402.12345", wait=True, timeout=30)


def test_reindex_retries_a_first_parse_failure_and_sidelines_the_second(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """A first parse failure may be the parser being down (outage victims were sidelined for good
    in an earlier version: review round 2). A second one is the PDF. ``--retry-failed`` overrides."""
    r = _import_with_parse_outcome(lib, fake_rf, "FAILED")
    assert r["index_state"] == "permanent_failure"
    vid = lib.registry.get_job(r["index_job_id"])["payload"]["version_id"]  # type: ignore[index]
    assert lib.registry.index_documents_for_version(vid)[0]["parse_failures"] == 1
    fake_rf.parse_outcome = "COMPLETED"  # the parser is back
    first = maintenance.reindex(lib)
    assert first["requeued"] == 1 and first["skipped_known_failures"] == 0
    fake_rf.parse_outcome = "FAILED"  # ... but it is the PDF after all
    Worker(lib).run_until([r["index_job_id"]], 60, poll_s=0.01)
    assert lib.registry.index_documents_for_version(vid)[0]["parse_failures"] == 2
    fake_rf.parse_outcome = "COMPLETED"
    quiet = maintenance.reindex(lib)  # twice is a verdict: it would eat the staging window
    assert (
        quiet["requeued"] == 0 and quiet["skipped_known_failures"] == 1 and quiet["candidates"] == 0
    )
    out = maintenance.reindex(lib, retry_failed=True)
    assert out["requeued"] == 1
    Worker(lib).run_until([r["index_job_id"]], 60, poll_s=0.01)
    assert service.get_paper(lib, r["paper_id"])["versions"][0]["state"] == "indexed"


def test_reindex_requeues_a_queue_verdict_failure_at_once(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    """A stalled or never-started parse says nothing about the document."""
    from tests.unit.test_parse_queue import ago, park, row_of

    job, row = park(lib, fake_rf, "SCHEDULED")
    lib.registry.update_index_document(row["id"], parse_started_at=ago(6000))
    Worker(lib).run_once()
    j = lib.registry.get_job(job["job_id"])
    assert j is not None and j["error_code"] == "parse_queue_stalled"
    out = maintenance.reindex(lib)
    assert out["requeued"] == 1 and out["skipped_known_failures"] == 0
    assert row_of(lib, job)["state"] == "uploaded"


def _meanwhile(monkeypatch: pytest.MonkeyPatch, act: Any) -> None:
    """Run ``act`` right after ``reindex`` has judged the failed job, before it writes."""
    real = maintenance.index_facts

    def judged(*a: Any) -> dict[str, dict[str, Any]]:
        seen = real(*a)
        monkeypatch.setattr(maintenance, "index_facts", real)
        act()
        return seen

    monkeypatch.setattr(maintenance, "index_facts", judged)


def test_reindex_does_not_start_a_third_parse_on_a_stale_judgement(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = _import_with_parse_outcome(lib, fake_rf, "FAILED")
    job = r["index_job_id"]

    def second_failure() -> None:  # an agent retries it and the parser fails it again
        service.retry_index(lib, [r["version_id"]])
        Worker(lib).run_until([job], 60, poll_s=0.01)

    _meanwhile(monkeypatch, second_failure)
    out = maintenance.reindex(lib)
    assert out["requeued"] == 0 and out["skipped_known_failures"] == 1
    assert lib.registry.get_job(job)["state"] == "permanent_failure"  # type: ignore[index]
    row = lib.registry.index_documents_for_version(r["version_id"])[0]
    assert (row["state"], row["parse_failures"]) == ("parse_failed", 2)


def test_reindex_leaves_a_parse_a_worker_started_meanwhile(
    lib: Library, fake_rf: FakeRagflow, monkeypatch: pytest.MonkeyPatch
) -> None:
    r = _import_with_parse_outcome(lib, fake_rf, "FAILED")
    job = r["index_job_id"]

    def a_worker_parses_it() -> None:
        service.retry_index(lib, [r["version_id"]])
        fake_rf.polls_until_done = 99
        Worker(lib).run_once()  # starts the parse
        with lib.registry.write() as c:
            c.execute("UPDATE jobs SET state='leased' WHERE job_id=?", (job,))

    _meanwhile(monkeypatch, a_worker_parses_it)
    out = maintenance.reindex(lib)
    assert out["requeued"] == 0 and out["already_in_flight"] == 1
    row = lib.registry.index_documents_for_version(r["version_id"])[0]
    assert row["state"] == "parsing" and row["parse_started_at"]  # the worker's clock is intact
    assert lib.registry.get_version(r["version_id"])["state"] == "parsing"  # type: ignore[index]


def test_reindex_leaves_the_version_state_of_in_flight_work_alone(
    lib: Library, fake_rf: FakeRagflow
) -> None:
    r = _import_with_parse_outcome(lib, fake_rf, "FAILED")
    vid = lib.registry.get_job(r["index_job_id"])["payload"]["version_id"]  # type: ignore[index]
    fake_rf.parse_outcome = "COMPLETED"
    assert maintenance.reindex(lib)["requeued"] == 1  # the job is queued now
    lib.registry.set_version_state(vid, VersionState.PARSING)  # a worker has moved it along
    out = maintenance.reindex(lib)
    assert out["already_in_flight"] == 1 and out["requeued"] == 0
    assert lib.registry.get_version(vid)["state"] == "parsing"  # type: ignore[index]


def test_reindex_refuses_unconfigured_secondary_dataset(indexed: tuple[Library, str]) -> None:
    lib, _ = indexed
    with pytest.raises(LibraryError) as e:
        maintenance.reindex(lib, "papers-passages-qwen3-v1")
    assert e.value.code == "dataset_not_configured"  # would mix vector spaces under another name


def test_reindex_skips_corrupt_artifacts(
    indexed: tuple[Library, str], fake_rf: FakeRagflow
) -> None:
    lib, pid = indexed
    fake_rf.docs.clear()
    v = lib.registry.get_paper(pid)["versions"][0]
    f = lib.archive.pdf_path(v["digest"])
    f.chmod(0o644)
    f.write_bytes(b"%PDF-1.4 bad")
    assert maintenance.reindex(lib)["skipped_missing_or_corrupt"] == 1


def test_reindex_limit_stages_the_work(indexed: tuple[Library, str], fake_rf: FakeRagflow) -> None:
    lib, pid = indexed
    fake_rf.datasets.clear()
    fake_rf.docs.clear()
    assert maintenance.reindex(lib, limit=0)["requeued"] == 0  # nothing queued yet
    vid = service.get_paper(lib, pid)["versions"][0]["version_id"]
    key = f"index:{vid}:{lib.cfg.ragflow.primary_dataset}"
    job = lib.registry.find_job_by_key(key)
    assert job is not None and job["state"] == "succeeded"  # untouched by the empty stage
    assert maintenance.reindex(lib, limit=5)["requeued"] == 1
    job = lib.registry.find_job_by_key(key)
    assert job is not None and job["state"] == "queued"


def point(lib: Library, root: Path, stamp: str, full: bool = False) -> Path:
    """A backup made at that time."""
    out = maintenance.backup(lib, root, include_archive=full)
    return Path(out["path"]).rename(root / stamp)


def test_backup_keep_prunes_only_this_tools_old_backups(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, _ = indexed
    root = tmp_path / "bk"
    for stamp in ("20250101T000000Z", "20250102T000000Z", "20250103T000000Z"):
        point(lib, root, stamp)
    (root / "20240101T000000Z").mkdir()  # timestamp name but not ours (no manifest): untouched
    (root / "notes").mkdir()
    out = maintenance.backup(lib, root, keep=2)
    names = sorted(p.name for p in root.iterdir())
    assert out["pruned"] == ["20250101T000000Z", "20250102T000000Z"]
    assert "20250103T000000Z" in names and Path(out["path"]).name in names
    assert "20240101T000000Z" in names and "notes" in names
    before = sorted(p.name for p in root.iterdir())
    with pytest.raises(LibraryError) as e:
        maintenance.backup(lib, root, keep=0)
    assert e.value.code == "invalid_argument"
    assert sorted(p.name for p in root.iterdir()) == before  # rejected before doing anything
    assert "pruned" not in maintenance.backup(lib, tmp_path / "bk2")  # no --keep: nothing deleted


def test_backup_keep_rotates_full_and_registry_only_backups_separately(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, _ = indexed
    root = tmp_path / "bk"
    point(lib, root, "20250101T000000Z", full=True)  # the only full backup, oldest of all
    for n in range(2, 6):
        point(lib, root, f"2025010{n}T000000Z")  # four small nightly backups after it
    out = maintenance.backup(lib, root, keep=2)  # a fifth registry-only one
    assert "20250101T000000Z" not in out["pruned"]  # the full backup survives the nightlies
    left = sorted(p.name for p in root.iterdir())
    assert "20250101T000000Z" in left
    assert sum(1 for n in left if n != "20250101T000000Z") == 2  # two registry-only kept


def test_backup_keep_never_deletes_the_backup_it_just_made(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, _ = indexed
    root = tmp_path / "bk"
    for stamp in ("20990101T000000Z", "20990102T000000Z", "20990103T000000Z"):  # clock skew
        point(lib, root, stamp)
    out = maintenance.backup(lib, root, keep=2)
    assert Path(out["path"]).is_dir() and Path(out["path"]).name not in out["pruned"]


def config_of(lib: Library, home: Path) -> Config:
    return lib.cfg.model_copy(update={"library": lib.cfg.library.model_copy(update={"home": home})})


def test_restore_takes_no_directory_with_a_leftover_journal(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, _ = indexed
    old = maintenance.backup(lib, tmp_path / "bk", include_archive=True)
    home = tmp_path / "again"
    with contextlib.closing(sqlite3.connect(lib.registry.path)) as c:
        c.execute("PRAGMA wal_autocheckpoint=0")
        c.execute("UPDATE papers SET title='written after the backup'")
        c.commit()
        home.mkdir()
        shutil.copy2(f"{lib.registry.path}-wal", home / "registry.sqlite3-wal")
    assert (home / "registry.sqlite3-wal").stat().st_size
    with pytest.raises(LibraryError) as e:
        maintenance.restore(Path(old["path"]), home)
    assert e.value.code == "not_empty" and "registry.sqlite3-wal" in str(e.value)
    assert [p.name for p in home.iterdir()] == ["registry.sqlite3-wal"]


def test_a_restore_that_fails_leaves_nothing_behind(
    indexed: tuple[Library, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib, pid = indexed
    src = Path(maintenance.backup(lib, tmp_path / "bk", include_archive=True)["path"])
    home = tmp_path / "again"
    with monkeypatch.context() as patch:
        copytree = shutil.copytree

        def full(a: Any, b: Any, *args: Any, **kw: Any) -> Any:
            if Path(a) == src / "archive":  # not the calls copytree makes for its own children
                raise OSError(28, "No space left on device")
            return copytree(a, b, *args, **kw)

        patch.setattr(maintenance.shutil, "copytree", full)
        with pytest.raises(OSError, match="No space"):
            maintenance.restore(src, home)
    assert not [p.name for p in tmp_path.iterdir() if "again" in p.name]
    out = maintenance.restore(src, home)
    assert out["archive_damage_at_backup"] == [] and "registry_path" in out["next"][0]
    restored = Library(config_of(lib, home))
    assert service.get_paper(restored, pid)["title"] and maintenance.verify_archive(restored)["ok"]


@pytest.mark.parametrize("overtaken", ["before the copy", "during the copy"])
def test_overlapping_restores_never_remove_each_others_files(
    indexed: tuple[Library, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, overtaken: str
) -> None:
    lib, _ = indexed
    src = Path(maintenance.backup(lib, tmp_path / "bk", include_archive=True)["path"])
    home = tmp_path / "again"
    before = overtaken == "before the copy"
    target, name = (maintenance, "_damage") if before else (maintenance.shutil, "copytree")
    real = getattr(target, name)
    refused = []

    def paused(*args: Any, **kw: Any) -> Any:
        """Another restore into the same directory runs to its end in the middle of this one."""
        monkeypatch.setattr(target, name, real)
        try:
            maintenance.restore(src, home)
        except LibraryError as exc:
            refused.append(exc.code)
        return real(*args, **kw)

    monkeypatch.setattr(target, name, paused)
    try:
        maintenance.restore(src, home)
    except LibraryError as exc:
        refused.append(exc.code)
    assert refused == ["not_empty"]  # one of the two
    assert sorted(p.name for p in home.iterdir()) == ["archive", "metadata", "registry.sqlite3"]
    assert maintenance.verify_archive(Library(config_of(lib, home)))["ok"]


@pytest.mark.parametrize("opened", ["during the copy", "just before the end"])
def test_a_restore_never_takes_a_library_opened_there_meanwhile(
    indexed: tuple[Library, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, opened: str
) -> None:
    lib, _ = indexed
    src = Path(maintenance.backup(lib, tmp_path / "bk", include_archive=True)["path"])
    home = tmp_path / "again"
    target, name = (os, "rename") if "end" in opened else (shutil, "copyfile")
    real = getattr(target, name)
    ids = []

    def paused(*args: Any, **kw: Any) -> Any:
        if not ids:
            other = Library(config_of(lib, home))
            ids.append(other.registry.library_id())
            with survey_intake._inbox(other) as inbox:
                (inbox / "accepted").write_bytes(b"the only copy")
        return real(*args, **kw)

    monkeypatch.setattr(target, name, paused)
    with pytest.raises(LibraryError) as e:
        maintenance.restore(src, home)
    assert e.value.code == "not_empty"
    assert Library(config_of(lib, home)).registry.library_id() == ids[0]
    assert (home / "archive" / survey_intake.INBOX / "accepted").read_bytes() == b"the only copy"
    assert [p.name for p in tmp_path.iterdir() if "again" in p.name] == ["again"]


def test_two_backups_in_one_second_do_not_share_their_work(
    indexed: tuple[Library, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib, _ = indexed
    root = tmp_path / "bk"
    copytree = shutil.copytree
    made = []

    class Fixed(datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return datetime(2026, 1, 1, tzinfo=tz)

    def paused(*args: Any, **kw: Any) -> Any:
        if not made:
            made.append("")
            made.append(maintenance.backup(lib, root)["path"])  # another timer's
        return copytree(*args, **kw)

    monkeypatch.setattr(maintenance, "datetime", Fixed)
    monkeypatch.setattr(maintenance.shutil, "copytree", paused)
    with pytest.raises(OSError, match="not empty"):
        maintenance.backup(lib, root, include_archive=True)
    assert [str(p) for p in root.iterdir()] == made[1:]
    assert maintenance._damage(Path(made[1]) / "registry.sqlite3") is None


def torn(registry: Path) -> None:
    """Overwrite the last page, as a bad disk does."""
    with registry.open("r+b") as f:
        f.seek(-4096, 2)
        f.write(b"\xff" * 4096)


def test_only_a_sound_backup_replaces_older_ones(
    indexed: tuple[Library, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lib, pid = indexed
    root = tmp_path / "bk"
    good = Path(maintenance.backup(lib, root, include_archive=True)["path"])
    good = good.rename(root / "20250101T000000Z")
    foreign = root / "20240101T000000Z"  # another library uses the same directory
    Registry(tmp_path / "other.sqlite3").backup_to(foreign / "registry.sqlite3")
    (foreign / maintenance.MANIFEST).write_text(json.dumps({"includes_archive": True}))
    copy = lib.registry.backup_to

    def damaged(dest: Path) -> None:
        copy(dest)
        torn(dest)

    with monkeypatch.context() as patch:
        patch.setattr(lib.registry, "backup_to", damaged)
        out = maintenance.backup(lib, root, include_archive=True, keep=1)
    assert (out["ok"], out["pruned"]) == (False, []) and out["registry_damage"]
    with pytest.raises(LibraryError) as e:
        maintenance.restore(Path(out["path"]), tmp_path / "again")
    assert e.value.code == "invalid_backup"
    shutil.rmtree(out["path"])

    pdf = lib.archive.pdf_path(service.get_paper(lib, pid)["versions"][0]["digest"])
    pdf.rename(tmp_path / "aside.pdf")
    monkeypatch.setattr(cli, "_lib", lambda: lib)
    args = ["backup", str(root), "--include-archive", "--keep", "1", "--json"]
    r = CliRunner().invoke(cli.app, args)
    assert r.exit_code == 1 and json.loads(r.stdout)["archive_missing"]
    assert good.is_dir()
    shutil.rmtree(json.loads(r.stdout)["path"])
    (tmp_path / "aside.pdf").rename(pdf)

    r = CliRunner().invoke(cli.app, args)
    assert r.exit_code == 0 and json.loads(r.stdout)["pruned"] == [good.name]
    assert foreign.is_dir()


def test_a_damaged_backup_never_pushes_out_one_that_holds_more(
    indexed: tuple[Library, str], tmp_path: Path
) -> None:
    lib, pid = indexed
    root = tmp_path / "bk"
    pdf = lib.archive.pdf_path(service.get_paper(lib, pid)["versions"][0]["digest"])
    day = 0

    def back_up(full: bool) -> tuple[bool, list[str]]:
        nonlocal day
        day += 1
        out = maintenance.backup(lib, root, include_archive=full, keep=1)
        Path(out["path"]).rename(root / f"202501{day:02}T000000Z")
        return out["ok"], out["pruned"]

    assert back_up(full=True) == (True, [])
    pdf.rename(tmp_path / "aside.pdf")
    assert back_up(full=True) == (False, [])
    assert back_up(full=False) == (False, [])  # nor does the next one of the other kind
    assert back_up(full=True) == (False, ["20250102T000000Z"])  # both lack the same file
    (tmp_path / "aside.pdf").rename(pdf)
    assert back_up(full=False) == (True, ["20250103T000000Z"])
    assert back_up(full=True) == (True, ["20250101T000000Z", "20250104T000000Z"])


def test_rotation_never_takes_the_only_copy_of_a_file(lib: Library, tmp_path: Path) -> None:
    root = tmp_path / "bk"
    submit_pdf(lib, data=b"%PDF-1.4 the first file")

    def back_up(of: Library, stamp: str, full: bool = True, **kw: Any) -> list[str]:
        out = maintenance.backup(of, root, include_archive=full, **kw)
        assert out["ok"]
        Path(out["path"]).rename(root / stamp)
        return out.get("pruned", [])

    back_up(lib, "20250101T000000Z")
    submit_pdf(lib, "arxiv:2403.00001", data=b"%PDF-1.4 the second file")
    back_up(lib, "20250102T000000Z")
    # The first point is restored: the library goes on without the second file.
    maintenance.restore(root / "20250101T000000Z", tmp_path / "again")
    again = Library(config_of(lib, tmp_path / "again"))
    assert back_up(again, "20250103T000000Z", keep=1) == ["20250101T000000Z"]
    # A backup that says it is sound, as an earlier release did, but lacks a file.
    [first] = (root / "20250103T000000Z" / "archive" / "survey-inbox").iterdir()
    first.unlink()
    assert back_up(again, "20250104T000000Z", keep=1) == ["20250103T000000Z"]
    [first] = (root / "20250104T000000Z" / "archive" / "survey-inbox").iterdir()
    first.rename(tmp_path / "aside")
    assert back_up(again, "20250105T000000Z", keep=2) == []
    (tmp_path / "aside").rename(first)
    # One whose manifest cannot be read any more: who knows what it holds.
    (root / "20250105T000000Z" / maintenance.MANIFEST).write_text("{")
    assert back_up(lib, "20250106T000000Z", full=False, keep=1) == []
    assert back_up(lib, "20250107T000000Z", keep=1) == ["20250102T000000Z", "20250104T000000Z"]


def damaged_backup(lib: Library, root: Path) -> None:
    """An index in the copy of the registry is damaged, the file is not."""
    copy = lib.registry.backup_to

    def damaged(dest: Path) -> None:
        copy(dest)
        with closing(sqlite3.connect(dest)) as db:
            find = "SELECT rootpage FROM sqlite_master WHERE name='jobs_due'"
            (page,), (size,) = (
                db.execute(find).fetchone(),
                db.execute("PRAGMA page_size").fetchone(),
            )
        with dest.open("r+b") as f:
            f.seek((page - 1) * size)
            f.write(b"\xff" * size)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(lib.registry, "backup_to", damaged)
        out = maintenance.backup(lib, root, include_archive=True)
    assert not out["ok"] and out["registry_damage"]


def adopted_between_the_copies(lib: Library, root: Path) -> None:
    """A worker archives the file after its first copy, which a bad disk cuts short."""
    copytree = shutil.copytree

    def copier(a: Any, b: Any, *args: Any, **kw: Any) -> Any:
        if Path(a) == lib.cfg.archive_dir:
            Worker(lib).run_once()
            [first] = (Path(b) / "survey-inbox").glob("[0-9a-f]*")
            first.chmod(0o600)
            first.write_bytes(first.read_bytes()[:-1])
        return copytree(a, b, *args, **kw)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(maintenance.shutil, "copytree", copier)
        out = maintenance.backup(lib, root, include_archive=True)
    assert (out["ok"], len(out["archive_corrupt"])) == (False, 1)


def repaired_since(lib: Library, root: Path) -> None:
    """The damaged copy has been removed; the report on it stays in the manifest."""
    adopted_between_the_copies(lib, root)
    [damaged] = root.glob("*/archive/survey-inbox/[0-9a-f]*")
    damaged.unlink()


def accepted_between_the_copies(lib: Library, root: Path) -> None:
    """The registry was copied before the file was accepted, the archive after it."""
    copy = lib.registry.backup_to

    def earlier(dest: Path) -> None:
        copy(dest)
        with closing(sqlite3.connect(dest)) as db:
            db.execute("DELETE FROM survey_items")
            db.commit()

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(lib.registry, "backup_to", earlier)
        out = maintenance.backup(lib, root, include_archive=True)
    assert out["ok"] and maintenance.verify_archive(lib)["pending"] == 1


def unlike_ours(lib: Library, root: Path) -> None:
    out = maintenance.backup(lib, root, include_archive=True)
    (Path(out["path"]) / maintenance.MANIFEST).write_text("{}")


@pytest.mark.parametrize(
    "make",
    [
        damaged_backup,
        adopted_between_the_copies,
        repaired_since,
        accepted_between_the_copies,
        unlike_ours,
    ],
)
def test_a_damaged_backup_stays_while_it_has_the_only_copy(
    lib: Library, tmp_path: Path, make: Callable[[Library, Path], None]
) -> None:
    root = tmp_path / "bk"
    submit_pdf(lib)
    make(lib, root)
    [first] = root.iterdir()
    first = first.rename(root / "20250101T000000Z")

    def sound_copies() -> int:
        return sum(hash_file(p) == p.stem for p in root.rglob("*") if len(p.stem) == 64)

    assert sound_copies() == 1
    [original] = [p for p in lib.cfg.archive_dir.rglob("*") if len(p.stem) == 64]
    original.rename(tmp_path / "aside")
    for full in (True, False):
        out = maintenance.backup(lib, root, include_archive=full, keep=1)
        assert (out["ok"], out["pruned"]) == (False, [])
        shutil.rmtree(out["path"])
    assert sound_copies() == 1
    (tmp_path / "aside").rename(original)
    out = maintenance.backup(lib, root, include_archive=True, keep=1)
    assert out["ok"] and out["pruned"] == ([] if make is unlike_ours else [first.name])


def test_rotation_keeps_an_original_that_no_registry_names(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It was accepted while a backup ran, and the library went on from an earlier one."""
    root = tmp_path / "bk"
    empty = point(lib, root, "20250101T000000Z", full=True)
    copytree = shutil.copytree

    def copier(a: Any, b: Any, *args: Any, **kw: Any) -> Any:
        if Path(a) == lib.cfg.archive_dir:
            submit_pdf(lib, wait=True)
        return copytree(a, b, *args, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(maintenance.shutil, "copytree", copier)
        second = point(lib, root, "20250102T000000Z", full=True)
    [copy] = second.rglob("*.pdf")
    maintenance.restore(empty, tmp_path / "again")
    again = Library(config_of(lib, tmp_path / "again"))
    out = maintenance.backup(again, root, include_archive=True, keep=1)
    assert out["ok"] and out["pruned"] == [empty.name]

    put_back = again.cfg.home / copy.relative_to(second)
    put_back.parent.mkdir(parents=True)
    for data, pruned in (
        (copy.read_bytes()[:-1], []),
        (copy.read_bytes(), [second.name]),
    ):
        shutil.rmtree(out["path"])
        put_back.write_bytes(data)
        out = maintenance.backup(again, root, include_archive=True, keep=1)
        assert out["pruned"] == pruned


@pytest.mark.parametrize("full", [False, True])
def test_no_backup_is_made_of_a_library_that_has_just_moved(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, full: bool
) -> None:
    """Restored, it would refuse every write."""
    root = tmp_path / "bk"
    first = point(lib, root, "20250101T000000Z", full=full)
    copy = lib.registry.backup_to

    def moved(dest: Path) -> None:
        maintenance.relocate(Library(lib.cfg), tmp_path / "new")
        copy(dest)

    monkeypatch.setattr(lib.registry, "backup_to", moved)
    with pytest.raises(LibraryMoved):
        maintenance.backup(lib, root, include_archive=full, keep=1)
    assert list(root.iterdir()) == [first]


def test_a_backup_that_cannot_be_listed_stays(lib: Library, tmp_path: Path) -> None:
    root = tmp_path / "bk"
    submit_pdf(lib)
    folder = point(lib, root, "20250101T000000Z", full=True) / "archive" / "survey-inbox"
    [original] = (lib.cfg.archive_dir / "survey-inbox").glob("[0-9a-f]*")
    original.unlink()
    folder.chmod(0)
    try:
        out = maintenance.backup(lib, root, include_archive=True, keep=1)
    finally:
        folder.chmod(0o700)
    assert (out["ok"], out["pruned"]) == (False, []) and (folder / original.name).is_file()


def test_a_backup_nobody_checked_replaces_no_other(lib: Library, tmp_path: Path) -> None:
    """As an earlier release made them: it did not check the files that waited for a worker."""
    root = tmp_path / "bk"
    submit_pdf(lib)

    for stamp in ("20250101T000000Z", "20250102T000000Z"):
        manifest = point(lib, root, stamp, full=True) / maintenance.MANIFEST
        written = json.loads(manifest.read_text())
        del written["registry_damage"]
        manifest.write_text(json.dumps(written))
    [second] = (manifest.parent / "archive" / "survey-inbox").glob("[0-9a-f]*")
    second.chmod(0o600)
    second.write_bytes(second.read_bytes()[:-1])
    out = maintenance.backup(lib, root, include_archive=True, keep=2)
    assert out["pruned"] == []
    shutil.rmtree(out["path"])
    out = maintenance.backup(lib, root, include_archive=True, keep=1)
    assert out["pruned"] == ["20250101T000000Z", "20250102T000000Z"]


@pytest.mark.parametrize("repairing", [True, False])
def test_a_rotation_relies_on_the_backup_just_made(
    lib: Library, tmp_path: Path, repairing: bool
) -> None:
    """Nobody knows what has happened to the others since they were made."""
    root = tmp_path / "bk"
    submit_pdf(lib)
    old, newer = (point(lib, root, f"2025010{n}T000000Z", full=True) for n in (1, 2))
    [copy] = (newer / "archive" / "survey-inbox").iterdir()
    copy.chmod(0o600)
    copy.write_bytes(copy.read_bytes()[:-1])
    if repairing:  # the damaged file is set aside, the sound one not copied yet
        copy.rename(copy.with_suffix(".bad"))
    [original] = (lib.cfg.archive_dir / "survey-inbox").glob("[0-9a-f]*")
    original.rename(tmp_path / "aside")
    for full in (False, True):
        out = maintenance.backup(lib, root, include_archive=full, keep=1)
        assert (out["ok"], out["pruned"]) == (False, []) and old.is_dir()
        shutil.rmtree(out["path"])
    (tmp_path / "aside").rename(original)
    if repairing:
        out = maintenance.backup(lib, root, include_archive=True, keep=2)
        assert out["pruned"] == []  # only one of the newer two holds the file
        shutil.rmtree(out["path"])
    out = maintenance.backup(lib, root, include_archive=True, keep=1)
    assert out["ok"] and out["pruned"] == [old.name, newer.name]


def test_a_full_backup_is_checked_as_it_was_copied(
    lib: Library, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    submit_pdf(lib, wait=True)
    other = b"%PDF-1.4 accepted, and no worker has run since"
    submit_pdf(lib, "arxiv:2403.00001", data=other)
    root = tmp_path / "bk"
    good = Path(maintenance.backup(lib, root, include_archive=True)["path"])
    good = good.rename(root / "20250101T000000Z")
    check = maintenance.verify_archive(lib)
    assert (check["ok"], check["artifacts"], check["pending"]) == (True, 1, 1)

    [waiting] = [p for p in (lib.cfg.archive_dir / "survey-inbox").iterdir() if len(p.name) == 64]
    waiting.rename(tmp_path / "aside")
    out = maintenance.backup(lib, root, include_archive=True, keep=1)
    assert (out["ok"], out["archive_missing"], out["pruned"]) == (False, [waiting.name], [])
    shutil.rmtree(out["path"])
    (tmp_path / "aside").rename(waiting)

    copytree = shutil.copytree

    def bad_disk(a: Any, b: Any, *args: Any, **kw: Any) -> Any:
        copied = copytree(a, b, *args, **kw)
        if Path(a) == lib.cfg.archive_dir:
            [pdf] = Path(b).glob("blake2b/*/*.pdf")
            pdf.chmod(0o600)
            pdf.write_bytes(b"%PDF-1.4 something else")
        return copied

    monkeypatch.setattr(maintenance.shutil, "copytree", bad_disk)
    out = maintenance.backup(lib, root, include_archive=True, keep=1)
    assert (out["ok"], len(out["archive_corrupt"]), out["pruned"]) == (False, 1, [])
    assert good.is_dir() and maintenance.verify_archive(lib)["ok"]


def test_an_accepted_file_is_checked_where_a_worker_takes_it(
    lib: Library, monkeypatch: pytest.MonkeyPatch
) -> None:
    submit_pdf(lib)
    inbox = lib.cfg.archive_dir / "survey-inbox"
    [waiting] = [p for p in inbox.iterdir() if len(p.name) == 64]
    archived = lib.archive.pdf_path(waiting.name)
    archived.parent.mkdir(parents=True)
    shutil.copyfile(waiting, archived)  # a crash came between its archiving and the rest
    data = waiting.read_bytes()
    waiting.chmod(0o600)
    waiting.write_bytes(data[:-1])
    assert maintenance.verify_archive(lib)["corrupt"] == [waiting.name]  # the import would fail
    waiting.write_bytes(data)
    archived.unlink()

    def adopted_meanwhile(path: Path) -> str:
        monkeypatch.undo()
        assert path == waiting
        Worker(lib).run_once()
        return hash_file(path)

    monkeypatch.setattr(maintenance, "hash_file", adopted_meanwhile)
    check = maintenance.verify_archive(lib)
    assert archived.is_file() and not waiting.exists()
    assert (check["ok"], check["pending"]) == (True, 1)


def test_a_file_accepted_again_is_checked_until_it_is_imported(lib: Library) -> None:
    data = b"%PDF-1.4 the archived copy was damaged, and the file handed in again"
    submit_pdf(lib, data=data, wait=True)
    archived = next(lib.cfg.archive_dir.glob("blake2b/*/*.pdf"))
    archived.chmod(0o600)
    archived.write_bytes(data[:-1])
    again = submit_pdf(lib, "arxiv:2403.02345v1", data=data)  # in another submission
    waiting = lib.cfg.archive_dir / "survey-inbox" / archived.stem
    check = maintenance.verify_archive(lib)
    assert (check["corrupt"], check["pending"]) == ([archived.stem], 1)
    archived.write_bytes(data)
    assert maintenance.verify_archive(lib)["ok"]
    waiting.chmod(0o600)
    waiting.write_bytes(data[:-1])  # with this one the import would fail
    assert maintenance.verify_archive(lib)["corrupt"] == [archived.stem]
    waiting.write_bytes(data)
    assert Worker(lib).run_once([again["job_id"]])
    check = maintenance.verify_archive(lib)
    assert (check["ok"], check["pending"]) == (True, 0)


@pytest.mark.parametrize("other", [Path.mkdir, os.mkfifo])
def test_what_is_no_file_is_passed_over_as_a_worker_does(
    lib: Library, monkeypatch: pytest.MonkeyPatch, other: Callable[[Path], None]
) -> None:
    def hashed(path: Path) -> str:
        assert path.is_file()  # a pipe would block, a directory raise
        return hash_file(path)

    monkeypatch.setattr(maintenance, "hash_file", hashed)
    submit_pdf(lib)
    [waiting] = (lib.cfg.archive_dir / "survey-inbox").glob("[0-9a-f]*")
    archived = lib.archive.pdf_path(waiting.name)
    archived.parent.mkdir(parents=True)
    waiting.rename(archived)
    other(waiting)
    assert maintenance.verify_archive(lib)["ok"]
    archived.unlink()
    other(archived)
    assert maintenance.verify_archive(lib)["missing"] == [waiting.name]


def test_a_moved_library_is_not_backed_up_from_its_old_home(lib: Library, tmp_path: Path) -> None:
    lib.registry.library_id()
    maintenance.relocate(lib, tmp_path / "new")
    with pytest.raises(LibraryError) as e:
        maintenance.backup(lib, tmp_path / "bk", keep=1)
    assert e.value.code == "library_moved"
    assert not list((tmp_path / "bk").glob("2*"))
