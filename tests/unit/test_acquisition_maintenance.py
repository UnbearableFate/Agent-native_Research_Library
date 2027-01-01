import errno
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
from pathlib import Path
from threading import Event

import pytest
import yaml

from agent_native_research_library import maintenance as core
from agent_native_research_library.acquisition import (
    binding,
    ledger,
    maintenance,
    policy,
    provider,
    service,
    supervisor,
    transfer,
)
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.library import Library
from agent_native_research_library.storage import hash_file
from tests.unit.test_acquisition import grant as grant


@pytest.fixture
def finished(lib, grant):
    settings = yaml.safe_load(grant.read_text())
    settings["research"]["workflows"]["research-prefill"] = {"min_papers": 10}
    grant.write_text(yaml.safe_dump(settings))
    ledger.install(lib, lib.registry.library_id())
    spec = binding.Bind(op="bind", protocol=5, workflow="research-prefill", topic="recognition")
    run = binding.bind(lib, spec)["run"]
    answer = json.dumps(dict(epoch=3, summary="Historical", limitations="in progress", refs=[]))
    with ledger.transaction(lib) as c:
        c.execute("UPDATE runs SET state='finished',answer=?,epoch=3,local=1", (answer,))
    return run, spec, answer


def test_reopen_preserves_history(lib, finished):
    run, spec, answer = finished
    ledger.observe(lib, run, "old", "main", ledger.Usage(inputs=5, outputs=4))
    assert binding.bind(lib, spec)["state"] == "finished"
    with pytest.raises(LibraryError, match="not running"):
        supervisor.discover(supervisor.attach(lib, run)[0], [])
    with pytest.raises(LibraryError, match="invalid reason"):
        maintenance.reopen_prefill(lib, run, "   ")
    maintenance.reopen_prefill(lib, run, "Owner requests continued selection")
    assert binding.bind(lib, spec)["run"] == run
    with ledger.transaction(lib) as c:
        row = ledger.access(lib, c, run, "explore")
        assert row["epoch"] == 4 and row["spent"] == 9 and row["answer"] is None
        saved = c.execute("SELECT payload FROM events WHERE kind='prefill_reopened'").fetchone()
        assert json.loads(saved[0])["answer"] == json.loads(answer)
    with pytest.raises(LibraryError, match="not finished"):
        maintenance.reopen_prefill(lib, run, "Must not reopen twice")


@pytest.mark.parametrize("stop", ["paused", "cancelled", "revoked", "budget_reached"])
def test_reopen_cannot_escape_stop(lib, grant, finished, stop):
    run, _, answer = finished
    if stop == "revoked":
        cfg = yaml.safe_load(grant.read_text())
        cfg["research"]["providers"] = []
        grant.write_text(yaml.safe_dump(cfg))
    elif stop == "budget_reached":
        ledger.observe(lib, run, "old", "main", ledger.Usage(inputs=1001, outputs=0))
    else:
        with ledger.transaction(lib) as c:
            c.execute("UPDATE runs SET state=?", (stop,))
    with pytest.raises(LibraryError):
        maintenance.reopen_prefill(lib, run, "Owner request")
    with ledger.transaction(lib) as c:
        assert c.execute("SELECT answer FROM runs").fetchone()[0] == answer
        assert not c.execute("SELECT 1 FROM events WHERE kind='prefill_reopened'").fetchone()


def test_upgrade_is_atomic_and_preserves_records(lib, finished, monkeypatch):
    run, spec, answer = finished
    expected = lib.registry.library_id()
    path = policy.root(lib) / "ledger.sqlite"
    ledger.observe(lib, run, "old", "main", ledger.Usage(inputs=1200, outputs=0))
    with ledger.transaction(lib) as c:
        c.execute("DROP INDEX works_run")
        c.execute("DROP INDEX events_run_kind")
        c.execute("ALTER TABLE works DROP COLUMN basis")
        c.execute("UPDATE installation SET format=3")
        account = c.execute("SELECT account FROM runs").fetchone()[0]
        c.execute("INSERT INTO grants(id,run,account) VALUES('grant',?,?)", (run, account))
        for i in range(3):
            w = service.Work(identifier=f"arxiv:2101.1234{i}", title=f"Article {i}")
            c.execute(
                "INSERT INTO works(run,id,metadata,local,reason,state,error) "
                "VALUES(?,?,?,0,'legacy','unavailable','provider_denied')",
                (run, w.key(), w.model_dump_json()),
            )
        c.execute(
            "UPDATE works SET state='verified',intake='accepted',job='original',error=NULL WHERE rowid=1"
        )
        ledger.log(c, run, "dispatch", work_key=w.key(), mode="transfer", provider="arxiv")
        prior = c.execute("SELECT id,metadata FROM works ORDER BY rowid").fetchall()
    with pytest.raises(LibraryError, match="wrong installation"):
        ledger.install(lib, expected)
    with pytest.raises(LibraryError, match="wrong installation"):
        binding.bind(lib, spec)
    with pytest.raises(LibraryError, match="wrong library"):
        maintenance.upgrade_ledger(lib, "wrong")
    with pytest.raises(LibraryError, match="live grant"):
        maintenance.upgrade_ledger(lib, expected)
    with closing(sqlite3.connect(path)) as c:
        c.execute("UPDATE grants SET ended=1")
        c.commit()
    with (
        provider.lock(lib, f"owner-pump:{lib.actor_uid}"),
        pytest.raises(LibraryError, match="Attempt still running"),
    ):
        maintenance.upgrade_ledger(lib, expected)
    orphan = maintenance.transfer.stage(lib, run, prior[1][0])
    orphan.write_bytes(b"interrupted")
    with pytest.raises(LibraryError, match="unreconciled staging"):
        maintenance.upgrade_ledger(lib, expected)
    assert orphan.read_bytes() == b"interrupted"
    orphan.unlink()
    with monkeypatch.context() as m:

        def fail(_):
            raise RuntimeError("interrupted after adding column")

        m.setattr(maintenance, "_denials", fail)
        with pytest.raises(RuntimeError, match="interrupted"):
            maintenance.upgrade_ledger(lib, expected)
    with closing(sqlite3.connect(path)) as c:
        assert c.execute("SELECT format FROM installation").fetchone()[0] == 3
        assert "basis" not in {x[1] for x in c.execute("PRAGMA table_info(works)")}
    assert maintenance.upgrade_ledger(lib, expected) == {
        "format": 4,
        "denials": {"source_not_configured": 1, "unknown_denial": 1},
    }
    with ledger.transaction(lib) as c:
        indexes = {x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='index'")}
        assert {"works_run", "events_run_kind"} <= indexes
        assert c.execute("SELECT id,metadata FROM works ORDER BY rowid").fetchall() == prior
        assert not c.execute("SELECT 1 FROM works WHERE basis IS NOT NULL").fetchone()
        assert (
            c.execute("SELECT job FROM works WHERE intake='accepted'").fetchone()[0] == "original"
        )
        assert c.execute("SELECT ended FROM grants").fetchone()[0] == 1
        row = ledger.access(lib, c, run, "read")
        assert (
            row["answer"] == answer and row["spent"] == 1200 and row["closed"] == "budget_reached"
        )
    assert supervisor.attach(lib, run)[0].run == run
    with pytest.raises(LibraryError, match="wrong installation"):
        maintenance.upgrade_ledger(lib, expected)


@pytest.fixture
def staged(lib, finished):
    """A finished run with one verified original that the intake has not taken yet."""
    run, spec, _ = finished
    w = service.Work(identifier="arxiv:2101.12340", title="Article")
    path = transfer.stage(lib, run, w.key())
    path.write_bytes(b"%PDF original")
    with ledger.transaction(lib) as c:
        c.execute(
            "INSERT INTO works(run,id,metadata,local,reason,state,hash) "
            "VALUES(?,?,?,1,'chosen','verified',?)",
            (run, w.key(), w.model_dump_json(), hash_file(path)),
        )
    path.chmod(0o400)
    path.with_suffix(".part").write_bytes(b"cut")
    return run, spec, path


def moved_to(lib, home):
    """The library opened with ``home`` configured."""
    cfg = lib.cfg.model_copy(deep=True)
    cfg.library.home = home
    return Library(cfg)


def rows(lib):
    with ledger.transaction(lib) as c:
        tables = [
            t for (t,) in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY 1")
        ]
        return {t: [tuple(r) for r in c.execute(f"SELECT * FROM {t}")] for t in tables}  # noqa: S608


def test_the_ledger_and_its_originals_move_with_the_library(lib, staged, tmp_path):
    run, spec, path = staged
    before = rows(lib)
    mover = moved_to(lib, lib.cfg.home)
    mover.cfg.library.import_dirs = [tmp_path / "imports", policy.root(lib) / "staging"]
    out = core.relocate(mover, tmp_path / "moved")
    new = moved_to(lib, tmp_path / "moved")
    assert rows(new) == before and before["runs"] and before["works"]
    copied = policy.root(new) / "staging" / path.name
    assert copied.read_bytes() == b"%PDF original" and copied.stat().st_mode & 0o777 == 0o400
    assert [p.name for p in copied.parent.iterdir()] == [path.name]  # no unfinished download
    assert not list(policy.root(new).glob("lock-*"))
    assert not {"acquisition-v2", ".relocate.lock"} & set(out["left_in_old_home"])
    assert out["staged_damage_carried_over"] == []
    assert [x for x in out["config_change"] if "import_dirs" in x] == [
        f"library.import_dirs: {policy.root(new)}/staging for {policy.root(lib)}/staging"
    ]
    assert closed(lib)
    # Nobody keeps the books in the old home: not an agent, a host or an installation.
    for write in (
        lambda: binding.bind(lib, spec),
        lambda: ledger.install(lib, lib.registry.library_id()),
        lambda: supervisor.sync(lib),
    ):
        with pytest.raises(LibraryError) as e:
            write()
        assert e.value.code == "library_moved"
    ledger.observe(new, run, "after", "main", ledger.Usage(inputs=1, outputs=0))


def test_a_writer_that_began_before_the_mark_is_still_copied(lib, staged, tmp_path, monkeypatch):
    """The ledger is copied only once the writer that was at work has finished."""
    run, *_ = staged
    began, mark = Event(), Event()
    idle, verify = core._require_idle, core.verify_archive

    def late():
        with ledger.transaction(lib) as c:
            began.set()
            assert mark.wait(10)
            ledger.log(c, run, "last words")

    with ThreadPoolExecutor() as pool:

        def before(c):  # just before the mark is set
            idle(c)
            pool.submit(late)
            assert began.wait(10)

        def after(one):
            assert one.registry.relocation()
            mark.set()
            return verify(one)

        monkeypatch.setattr(core, "_require_idle", before)
        monkeypatch.setattr(core, "verify_archive", after)
        core.relocate(lib, tmp_path / "moved")
    events = rows(moved_to(lib, tmp_path / "moved"))["events"]
    assert "last words" in {e[1] for e in events}


@pytest.mark.parametrize(
    "trouble", ["host", "grant", "unreadable", "unknown", "changed", "damaged"]
)
def test_a_move_that_cannot_take_the_ledger_changes_nothing(
    lib, staged, tmp_path, monkeypatch, trouble
):
    run, _, path = staged
    with ExitStack() as held:
        if trouble == "host":
            held.enter_context(provider.lock(lib, f"owner-pump:{lib.actor_uid}"))
        elif trouble == "grant":
            with ledger.transaction(lib) as c:
                c.execute("INSERT INTO grants(id,run) VALUES('g',?)", (run,))
        elif trouble == "unreadable":
            path.chmod(0)
        elif trouble == "unknown":  # a disk error is not an absent ledger
            root, lstat = policy.root(lib), Path.lstat

            def failing(path):
                if path == root:
                    raise OSError(errno.EIO, "Input/output error")
                return lstat(path)

            monkeypatch.setattr(Path, "lstat", failing)
        elif trouble == "changed":
            hashes = iter(["a", "b"])
            monkeypatch.setattr(maintenance, "hash_file", lambda _: next(hashes))
        else:
            with closing(sqlite3.connect(policy.root(lib) / "ledger.sqlite")) as c:
                c.execute("UPDATE installation SET library='other'")
                c.commit()
        with pytest.raises(OSError if trouble == "unknown" else LibraryError) as e:
            core.relocate(lib, tmp_path / "moved")
    monkeypatch.undo()
    assert (
        getattr(e.value, "code", "error")
        == {
            "host": "host_running",
            "grant": "live_grant",
            "unreadable": "copy_failed",
            "unknown": "error",
            "changed": "copy_failed",
            "damaged": "wrong_installation",
        }[trouble]
    )
    assert lib.registry.relocation() is None
    assert not (tmp_path / "moved").exists() and not list(tmp_path.glob(".moved.relocating*"))
    if trouble != "damaged":
        assert rows(lib)["works"]  # the library and its ledger keep working


def test_an_interrupted_move_closes_the_ledger_until_it_is_resumed(lib, staged, tmp_path):
    before = rows(lib)
    lib.registry.set_meta("moving_to", str(tmp_path / "moved"))  # as a killed relocate leaves it
    with pytest.raises(LibraryError) as e, ledger.transaction(lib):
        pytest.fail("ledger write allowed")
    assert e.value.code == "library_moved"
    core.relocate(lib, tmp_path / "moved")
    assert rows(moved_to(lib, tmp_path / "moved")) == before


def test_stores_of_a_retired_release_still_stop_a_move(lib, staged, tmp_path):
    (lib.cfg.home / "foreground").mkdir()
    with pytest.raises(LibraryError, match="retired release: foreground"):
        core.relocate(lib, tmp_path / "moved")
    assert lib.registry.relocation() is None


def test_another_relocate_cannot_disturb_one_that_runs(lib, staged, tmp_path, monkeypatch):
    verify, tried = core.verify_archive, []

    def meanwhile(one):
        for other in (dict(cancel=True), {}):
            with pytest.raises(LibraryError) as e:
                core.relocate(Library(lib.cfg), tmp_path / "moved", **other)
            tried.append(e.value.code)
        return verify(one)

    monkeypatch.setattr(core, "verify_archive", meanwhile)
    core.relocate(lib, tmp_path / "moved")
    assert tried == ["busy", "busy"]
    assert rows(moved_to(lib, tmp_path / "moved"))["works"]


def closed(lib):
    """What a program of an older release sees: it looks only for its library's name."""
    with closing(sqlite3.connect(policy.root(lib) / "ledger.sqlite")) as c:
        return c.execute("SELECT library FROM installation").fetchone()[0].startswith("moved to ")


@pytest.mark.parametrize("cut", ["at the rename", "after the rename", "at the note", "at the mark"])
def test_a_complete_copy_keeps_the_old_library_closed(lib, staged, tmp_path, monkeypatch, cut):
    """Whatever stops the command once the copy is complete: the same command finishes the move."""
    new = tmp_path / "moved # 1"
    replace, write_text, stage = os.replace, Path.write_text, core._stage

    def renamed(src, dst):
        if cut == "after the rename":
            replace(src, dst)
        raise KeyboardInterrupt

    def noted(path, *args, **kwargs):
        if path.name == "MOVED_TO":
            raise OSError(errno.ENOSPC, "No space left on device")
        return write_text(path, *args, **kwargs)

    def marked(lib, **marks):
        if "moved_to" in marks:
            raise sqlite3.OperationalError("disk I/O error")
        stage(lib, **marks)

    with monkeypatch.context() as m:
        if "rename" in cut:
            m.setattr(core.os, "replace", renamed)
        elif cut == "at the note":
            m.setattr(Path, "write_text", noted)
        else:
            m.setattr(core, "_stage", marked)
        with pytest.raises(KeyboardInterrupt if "rename" in cut else LibraryError) as e:
            core.relocate(lib, new)
    if "rename" not in cut:
        assert e.value.code == "unfinished_move" and "again" in e.value.message
    assert lib.registry.relocation() == {"state": "placing", "target": str(new)}
    with pytest.raises(LibraryError) as e, ledger.transaction(lib):
        pytest.fail("ledger write allowed")
    assert e.value.code == "library_moved" and closed(lib)
    if cut != "at the rename":
        with pytest.raises(LibraryError, match="again to finish the move"):
            core.relocate(lib, new, cancel=True)
    assert core.relocate(lib, new)["resumed"]
    assert lib.registry.relocation() == {"state": "moved", "target": str(new)}
    assert (lib.cfg.home / "MOVED_TO").read_text() == f"{new}\n"
    assert rows(moved_to(lib, new))["works"]


@pytest.mark.parametrize("way", ["failed", "cancelled", "killed"])
def test_a_move_given_up_before_the_rename_opens_the_old_library(
    lib, staged, tmp_path, monkeypatch, way
):
    new, before = tmp_path / "moved", rows(lib)
    stage = core._stage

    def die(*_, **__):
        raise KeyboardInterrupt

    def failing(lib, **marks):
        if "move_stage" in marks:
            assert closed(lib)
            raise sqlite3.OperationalError("disk I/O error")
        stage(lib, **marks)

    with monkeypatch.context() as m:
        if way == "cancelled":  # complete, but not in its place
            m.setattr(core.os, "replace", die)
        else:
            m.setattr(core, "_stage", failing)
        if way == "killed":  # with the ledger closed already, and no time to undo that
            m.setattr(core, "_undo_move", die)
        with pytest.raises(sqlite3.OperationalError if way == "failed" else BaseException):
            core.relocate(lib, new)
    if way == "cancelled":
        core.relocate(lib, new, cancel=True)
    if way == "killed":
        assert lib.registry.relocation()["state"] == "moving" and closed(lib)
    else:
        assert lib.registry.relocation() is None
        assert rows(lib) == before
        assert not new.exists() and not list(tmp_path.glob(".moved.relocating*"))
    core.relocate(lib, new)
    assert rows(moved_to(lib, new)) == before


@pytest.mark.parametrize(
    "damage",
    [
        "registry",
        "no registry",
        "ledger",
        "older ledger",
        "original",
        "no staging",
        "no copy",
        "disk",
        "namesake",
    ],
)
def test_a_damaged_or_hidden_copy_never_opens_the_old_library(
    lib, staged, tmp_path, monkeypatch, damage
):
    new = tmp_path / "disk" / "moved"
    *_, path = staged

    def die(*_, **__):
        raise KeyboardInterrupt

    with monkeypatch.context() as m:
        m.setattr(core, "_what_next", die)
        with pytest.raises(KeyboardInterrupt):
            core.relocate(lib, new)
    target, staging = tmp_path / "away", new / "acquisition-v2/staging"
    if damage == "registry":
        (new / "registry.sqlite3").write_bytes(b"unreadable" * 200)
    elif damage == "ledger":
        (new / "acquisition-v2/ledger.sqlite").write_bytes(b"")
    elif damage == "older ledger":  # sound and of this library, as in a weekly backup
        with closing(sqlite3.connect(new / "acquisition-v2/ledger.sqlite")) as c:
            c.execute("PRAGMA user_version=0")
    elif damage == "namesake":
        core._scratch(lib, new).mkdir()
    else:
        {
            "no registry": new / "registry.sqlite3",
            "original": staging / path.name,
            "no staging": staging,
            "no copy": new,
            "disk": new.parent,
        }[damage].rename(target)
    for other, code in ((dict(cancel=True), "invalid_state"), ({}, "unfinished_move")):
        with pytest.raises(LibraryError) as e:
            core.relocate(lib, new, **other)
        assert e.value.code == code
        assert lib.registry.relocation() == {"state": "placing", "target": str(new)}
        assert closed(lib) and not (lib.cfg.home / "MOVED_TO").exists()


def test_a_copy_of_an_earlier_attempt_is_never_placed(lib, staged, tmp_path, monkeypatch):
    """Its disk was away while the move was given up, the library used and moved again."""
    run, *_ = staged
    disk, other, away = (tmp_path / name for name in ("disk", "other", "away"))
    disk.mkdir()
    other.mkdir()

    def die(*_, **__):
        raise KeyboardInterrupt

    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(core.os, "replace", die)
        core.relocate(lib, disk / "moved")
    core._stage(lib, move_stage=None)  # as if it was killed a moment earlier
    disk.rename(away)
    other.rename(disk)
    core.relocate(lib, disk / "moved", cancel=True)
    with ledger.transaction(lib) as c:
        ledger.log(c, run, "last words")
    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(core.os, "replace", die)
        core.relocate(lib, disk / "moved")
    disk.rename(other)
    away.rename(disk)
    for cancel, code in ((True, "invalid_state"), (False, "unfinished_move")):
        with pytest.raises(LibraryError) as e:
            core.relocate(lib, disk / "moved", cancel=cancel)
        assert e.value.code == code and not (disk / "moved").exists() and closed(lib)
    disk.rename(away)
    other.rename(disk)
    core.relocate(lib, disk / "moved")
    assert "last words" in {e[1] for e in rows(moved_to(lib, disk / "moved"))["events"]}


def test_a_damaged_copy_put_back_under_its_temporary_name_can_be_given_up(
    lib, staged, tmp_path, monkeypatch
):
    new, before = tmp_path / "moved", rows(lib)

    def die(*_, **__):
        raise KeyboardInterrupt

    with monkeypatch.context() as m, pytest.raises(KeyboardInterrupt):
        m.setattr(core, "_what_next", die)
        core.relocate(lib, new)
    with pytest.raises(LibraryError, match="rename it back to .*relocating-") as e:
        core.relocate(lib, new, cancel=True)
    assert str(core._scratch(lib, new)) in e.value.message
    new.rename(core._scratch(lib, new))
    core.relocate(lib, new, cancel=True)
    assert rows(lib) == before and not list(tmp_path.glob(".moved.relocating*"))


def test_a_move_deletes_only_its_own_temporary_folder(lib, staged, tmp_path):
    home = tmp_path / ".moved.relocating" / "old"
    home.parent.mkdir()
    lib.cfg.home.rename(home)
    old = moved_to(lib, home)
    before = rows(old)
    core.relocate(old, tmp_path / "moved")
    assert rows(moved_to(lib, tmp_path / "moved")) == before and (home / "MOVED_TO").exists()


def test_a_cancelled_task_misses_no_original(lib, staged, tmp_path):
    run, _, path = staged
    path.unlink()  # as its reconciliation does
    with ledger.transaction(lib) as c:
        c.execute("UPDATE runs SET state='cancelled' WHERE id=?", (run,))
    assert core.relocate(lib, tmp_path / "moved")["staged_damage_carried_over"] == []


def test_a_folder_that_cannot_be_listed_is_not_taken_as_flushed(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "b").chmod(0)
    try:
        with pytest.raises(PermissionError):
            core._fsync_tree(tmp_path)
    finally:
        (tmp_path / "a" / "b").chmod(0o700)


def test_a_missing_original_is_reported_and_the_library_still_moves(lib, staged, tmp_path):
    *_, path = staged
    path.unlink()
    out = core.relocate(lib, tmp_path / "moved")
    assert out["staged_damage_carried_over"] == [path.name]


def test_only_import_folders_that_were_copied_get_a_new_name(lib, staged, tmp_path):
    old, new = lib.cfg.home.resolve(), tmp_path / "moved"
    inboxes = [old / "inbox", old / "native/inbox", old / "acquisition-v2/inbox"]
    mover = moved_to(lib, lib.cfg.home)
    mover.cfg.library.import_dirs = [*inboxes, old.parent]
    for inbox in inboxes:
        inbox.mkdir(parents=True)
    out = core.relocate(mover, new)
    # tmp_path itself holds the old and the new home: staging stays approved
    assert [x for x in out["config_change"] if "import_dirs" in x] == [
        f"library.import_dirs: {inbox} was not moved: keep it or move it" for inbox in inboxes
    ]
    assert {"inbox", "native", "acquisition-v2"} <= set(out["left_in_old_home"])
    assert any("delete its archive, metadata but keep" in x for x in out["next"])
    mover.cfg.library.import_dirs = [old]
    assert (
        f"library.import_dirs: add {new}/acquisition-v2/staging"
        in (core._what_next(mover, old, new)["config_change"])
    )
