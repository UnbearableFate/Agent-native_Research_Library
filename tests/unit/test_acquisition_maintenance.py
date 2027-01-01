import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing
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
    with ledger.transaction(lib) as c:
        c.execute(
            "INSERT INTO works(run,id,metadata,local,reason,state,hash) "
            "VALUES(?,?,?,1,'chosen','verified','h')",
            (run, w.key(), w.model_dump_json()),
        )
    path = transfer.stage(lib, run, w.key())
    path.write_bytes(b"%PDF original")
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
    assert "acquisition-v2" not in out["left_in_old_home"]
    assert [x for x in out["config_change"] if "import_dirs" in x] == [
        f"library.import_dirs: {policy.root(new)}/staging for {policy.root(lib)}/staging"
    ]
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
    copy = core.copy_store

    def late():
        with ledger.transaction(lib) as c:
            began.set()
            assert mark.wait(10)
            ledger.log(c, run, "last words")

    def marked(*args):
        assert lib.registry.relocation()
        mark.set()
        return copy(*args)

    monkeypatch.setattr(core, "copy_store", marked)
    with ThreadPoolExecutor() as pool:
        writer = pool.submit(late)
        assert began.wait(10)
        core.relocate(lib, tmp_path / "moved")
        writer.result()
    events = rows(moved_to(lib, tmp_path / "moved"))["events"]
    assert "last words" in {e[1] for e in events}


@pytest.mark.parametrize("trouble", ["host", "grant", "unreadable", "changed", "damaged"])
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
        elif trouble == "changed":
            hashes = iter(["a", "b"])
            monkeypatch.setattr(maintenance, "hash_file", lambda _: next(hashes))
        else:
            with closing(sqlite3.connect(policy.root(lib) / "ledger.sqlite")) as c:
                c.execute("UPDATE installation SET library='other'")
                c.commit()
        with pytest.raises(LibraryError) as e:
            core.relocate(lib, tmp_path / "moved")
    assert (
        e.value.code
        == {
            "host": "host_running",
            "grant": "live_grant",
            "unreadable": "copy_failed",
            "changed": "copy_failed",
            "damaged": "wrong_installation",
        }[trouble]
    )
    assert lib.registry.relocation() is None
    assert not (tmp_path / "moved").exists() and not (tmp_path / ".moved.relocating").exists()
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
