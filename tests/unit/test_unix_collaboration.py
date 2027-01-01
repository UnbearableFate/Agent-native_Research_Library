import errno
import os
import shutil
import sqlite3
import stat
import subprocess
from contextlib import closing
from copy import copy
from datetime import datetime
from pathlib import Path

import pytest

from agent_native_research_library import dossiers, novelty, registry, storage, survey_intake
from agent_native_research_library import maintenance as core
from agent_native_research_library.acquisition import ledger, maintenance, supervisor
from agent_native_research_library.config import Config
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.library import Library
from agent_native_research_library.worker import Worker
from scripts.upgrade_unix import upgrade
from tests.unit.test_acquisition import grant, start  # noqa: F401
from tests.unit.test_novelty import assess, claim, ev, index_version, make_paper
from tests.unit.test_save_pair import LABEL, SURVEY
from tests.unit.test_survey_intake import item


def actor(lib, uid):
    other = copy(lib)
    other.registry = copy(lib.registry)
    other.actor_uid = other.registry.actor_uid = uid
    return other


def test_submitters_and_worker(lib):
    doc = item(lib)
    a, b = actor(lib, 101), actor(lib, 202)
    jobs = []
    for user in (a, b):

        def submit(user=user):
            return survey_intake.submit_survey(user, "same", "demo", [doc])["items"][0]["job_id"]

        jobs.append(submit())
        assert submit() == jobs[-1]
    assert jobs[0] != jobs[1]
    assert not b.registry.requeue_job(jobs[0], states=("queued",))
    for _ in range(6):
        Worker(lib).run_once()
    assert lib.actor_uid == lib.registry.actor_uid == os.getuid()
    assert survey_intake.get_survey_status(b, "same", 101)["items"][0]["job_id"] == jobs[0]
    with lib.registry.read() as c:
        for table in ("annotations", "observations", "survey_items"):
            assert {r[0] for r in c.execute(f"SELECT DISTINCT owner_uid FROM {table}")} == {
                101,
                202,
            }
        assert c.execute("SELECT count(*) FROM versions").fetchone()[0] == 1
        assert not c.execute("PRAGMA foreign_key_check").fetchall()


def test_refresh_follows_base_author(lib):
    from tests.unit.test_refresh_plan import confirmed_pair, make, rec, record

    a, b = actor(lib, 101), actor(lib, 202)
    confirmed_pair(a)
    record(a, rec("same", "R1/RQ1/main"))
    record(b, rec("same", "R1/RQ1/main", query="Unrelated query"))
    plan = make(b)
    assert plan["scope"]["receipts"] == 1
    assert plan["items"][0]["origins"][0]["owner_uid"] == 101


def test_local_claims_shared_revisions(lib):
    a, b = actor(lib, 101), actor(lib, 202)
    for user in (a, b):
        novelty.save_claims(user, "demo", [claim("C")], proposal=str(user.actor_uid))
    novelty.save_review(b, project="demo", status="not_completed", reason="offline", target_uid=101)
    result = novelty.get_novelty_state(b, "demo", owner_uid=101)
    assert result["proposal"]["text"] == "101" and result["reviews"][0]["owner_uid"] == 202
    assert not novelty.get_novelty_state(b, "demo")["reviews"]

    def save(user, head):
        return dossiers.save_dossier(
            user,
            LABEL,
            "survey",
            SURVEY + str(user.actor_uid),
            cutoff_date="2026-01-01",
            expected_latest=head,
        )

    assert save(a, 0)["author_uid"] == 101
    with pytest.raises(LibraryError):
        save(b, 0)
    assert save(b, 1)["author_uid"] == 202
    assert dossiers.get_dossier(a, LABEL, "survey")["revision"] == 2


@pytest.mark.usefixtures("grant")
def test_run_namespace(lib):
    ledger.install(lib, lib.registry.library_id())
    a, b = actor(lib, 101), actor(lib, 202)
    run = start(a)
    assert start(a) == run and start(b) != run
    with pytest.raises(LibraryError):
        ledger.control(b, run, "cancel")
    with supervisor.provider.lock(a, "owner-pump:101"):
        assert supervisor.connected(a) and not supervisor.connected(b)


def single_author_store(tmp_path, older_release):
    """A library of the time before the Unix users, with its ledger."""
    cfg = Config.model_validate({"library": {"home": str(tmp_path)}})
    with older_release(15):
        old = registry.Registry(cfg.registry_file)
    lid = old.library_id()
    root = tmp_path / "acquisition-v2"
    root.mkdir(mode=0o700)
    (root / "staging").mkdir(mode=0o700)
    with closing(sqlite3.connect(root / "ledger.sqlite")) as c:
        c.executescript(
            ledger.SCHEMA.replace("owner_uid INTEGER NOT NULL,", "").replace("basis TEXT,", "")
        )
        c.execute("INSERT INTO installation VALUES(?,2)", (lid,))
        c.execute("INSERT INTO accounts(id,spent) VALUES('old',38)")
        c.commit()
    return cfg, lid


def test_existing_store_upgrade(tmp_path, older_release):
    cfg, lid = single_author_store(tmp_path, older_release)
    with pytest.raises(ValueError, match="Wrong"):
        upgrade(cfg, "wrong", 101, tmp_path / "bk")
    assert not (tmp_path / "bk").exists()
    upgrade(cfg, lid, 101, tmp_path / "bk")
    [kept] = (tmp_path / "bk").iterdir()
    with closing(sqlite3.connect(kept / "registry.sqlite3")) as c:
        assert c.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0] == 15
    told = " ".join(core.restore(kept, tmp_path / "back")["next"])
    assert "docs/unix-upgrade.md" in told and "upgrade-registry" not in told
    lib = Library(cfg)
    with pytest.raises(LibraryError, match="wrong installation"), ledger.transaction(lib):
        pytest.fail("the Unix upgrade must not enable protocol 5 by itself")
    maintenance.upgrade_ledger(lib, lid)
    with ledger.transaction(lib) as c:
        assert tuple(c.execute("SELECT id,owner_uid,spent FROM accounts").fetchone()) == (
            "old",
            101,
            38,
        )


def test_the_unix_upgrade_stops_if_its_copy_may_not_be_on_the_disk(
    tmp_path, older_release, monkeypatch
):
    cfg, lid = single_author_store(tmp_path, older_release)
    sync, asked = os.fsync, []

    def state():
        with (
            closing(sqlite3.connect(cfg.registry_file)) as c,
            closing(sqlite3.connect(tmp_path / "acquisition-v2" / "ledger.sqlite")) as tasks,
        ):
            return (
                c.execute("SELECT max(version) FROM schema_migrations").fetchone()[0],
                tasks.execute("SELECT format FROM installation").fetchone()[0],
                [r[1] for r in tasks.execute("PRAGMA table_info(accounts)")][:2],
            )

    before = state()
    assert before == (15, 2, ["id", "closed"])
    for failing in range(1, 6):

        def failed(fd, failing=failing):
            asked.append(fd)
            if len(asked) == failing:
                raise OSError(errno.EIO, "Input/output error")
            sync(fd)

        asked.clear()
        with monkeypatch.context() as patch:
            patch.setattr(os, "fsync", failed)
            with pytest.raises(OSError, match="Input/output"):
                upgrade(cfg, lid, 101, tmp_path / f"bk{failing}")
        assert len(asked) == failing and state() == before
    upgrade(cfg, lid, 101, tmp_path / "bk")
    assert state() == (18, 3, ["id", "owner_uid"])


def test_two_upgrades_cannot_share_one_copy(tmp_path, older_release, monkeypatch):
    """Started in the same second for the same directory: one of them stops, unchanged."""
    first, second = (Config(library={"home": tmp_path / x}) for x in ("first", "second"))
    with older_release(16):
        ids = [Library(x).registry.library_id() for x in (first, second)]

    class Fixed(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 1, 1, tzinfo=tz)

    whole = core.copy_registry

    def overtaken(db, dest):
        monkeypatch.setattr(core, "copy_registry", whole)
        upgrade(second, ids[1], 101, tmp_path / "bk")
        whole(db, dest)

    monkeypatch.setattr(core, "datetime", Fixed)
    monkeypatch.setattr(core, "copy_registry", overtaken)
    with pytest.raises(OSError, match="not empty"):
        upgrade(first, ids[0], 101, tmp_path / "bk")

    def state(path):
        with closing(sqlite3.connect(path)) as c:
            return (
                c.execute("SELECT max(version) FROM schema_migrations").fetchone()[0],
                c.execute("SELECT value FROM library_meta WHERE key='library_id'").fetchone()[0],
            )

    assert [state(x.registry_file) for x in (first, second)] == [(16, ids[0]), (18, ids[1])]
    assert [state(x / "registry.sqlite3") for x in (tmp_path / "bk").iterdir()] == [(16, ids[1])]


@pytest.mark.skipif(not shutil.which("setfacl"), reason="requires POSIX ACLs")
def test_provisioned_team_root(tmp_path):
    root = tmp_path / "team"
    root.mkdir()
    root.chmod(0o2770)
    cfg = Config.model_validate({"library": {"home": str(root)}})
    with pytest.raises(PermissionError, match="default ACL"):
        Library(cfg)
    assert not list(root.iterdir())
    subprocess.run(["/usr/bin/setfacl", "-d", "-m", "u::rwx,g::rwx,o::---", str(root)], check=True)  # noqa: S603
    cfg = Config.model_validate({"library": {"home": str(root), "import_dirs": [str(tmp_path)]}})
    previous = os.umask(0o077)
    try:
        lib = Library(cfg)
        with pytest.raises(LibraryError, match="expected-latest"):
            dossiers.save_dossier(lib, LABEL, "survey", SURVEY, cutoff_date="2026-01-01")
        assert stat.S_IMODE(cfg.registry_file.stat().st_mode) == 0o660
        doc = item(lib)
        assert survey_intake.submit_survey(lib, "s", "p", [doc])["items"][0]["status"] == "accepted"
        Worker(lib).run_once()
        assert stat.S_IMODE(next(cfg.archive_dir.rglob("*.txt")).stat().st_mode) == 0o440
    finally:
        os.umask(previous)


def test_assessment_warnings_follow_the_author_s_records(lib, fake_rf):
    a, b = actor(lib, 101), actor(lib, 202)
    pid, vid = make_paper(lib, first_public="2024-01-05")
    index_version(lib, fake_rf, vid)
    for user in (a, b):
        novelty.save_claims(user, "demo", [claim("C1")])
        assess(user, verdict="prior_art", closest_paper_id=pid)
    ev(a, pid)  # the evidence of one member supports only that member's assessment

    def warnings(reader, owner):
        [row] = novelty.get_novelty_state(reader, "demo", owner_uid=owner)["assessments"]
        return row["warnings"]

    assert warnings(a, 101) == warnings(b, 101) == []
    [gap] = warnings(b, 202)
    assert "no recorded evidence" in gap and warnings(a, 202) == [gap]


def team(home):
    home.mkdir()
    home.chmod(0o2770)
    subprocess.run(  # noqa: S603, S607 -- local ACL test
        ["setfacl", "-m", "d:u::rwx,d:g::rwx,d:m::rwx,d:o::---", str(home)], check=True
    )
    return home


@pytest.mark.skipif(not shutil.which("setfacl"), reason="requires POSIX ACLs")
def test_an_upgrade_leaves_the_registry_to_the_team(tmp_path, older_release):
    home, store = team(tmp_path / "team"), team(tmp_path / "store")
    cfg = Config(library={"home": home})
    apart = Config(library={"home": tmp_path / "own", "registry_path": store / "registry.sqlite3"})
    with older_release(17):
        own, other = (Library(x).registry.library_id() for x in (cfg, apart))
    (tmp_path / "link").symlink_to(home)
    link = Config(library={"home": tmp_path / "link"})

    def state(cfg):
        with closing(sqlite3.connect(cfg.registry_file)) as c:
            schema = c.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
        return stat.S_IMODE(cfg.registry_file.stat().st_mode), schema

    with pytest.raises(PermissionError, match="no team home"):
        core.upgrade_registry(link, own, tmp_path / "bk")
    for folder in (home, store):
        folder.chmod(0o2775)
    for use in (
        lambda: core.upgrade_registry(cfg, own, tmp_path / "bk"),
        lambda: core.upgrade_registry(apart, other, tmp_path / "bk"),
        lambda: Library(apart),  # nor does a program that merely opens it
    ):
        with pytest.raises(PermissionError, match="2770"):
            use()
    assert state(cfg) == state(apart) == (0o660, 17) and not (tmp_path / "bk").exists()
    home.chmod(0o2770)
    done = core.upgrade_registry(cfg, own, tmp_path / "bk")
    assert state(cfg) == (0o660, 18)
    assert stat.S_IMODE((Path(done["backup"]) / "registry.sqlite3").stat().st_mode) == 0o600


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


@pytest.mark.skipif(not shutil.which("setfacl"), reason="requires POSIX ACLs")
def test_a_folder_of_a_team_home_needs_no_acl_of_its_own(tmp_path):
    """As one that was opened to the team by its mode only: its data files get theirs explicitly."""
    root = team(tmp_path / "team")
    cfg = Config(library={"home": root, "import_dirs": [str(tmp_path)]})
    Library(cfg)
    survey_intake.data_dir(root / "archive" / survey_intake.INBOX, root)
    folders = [root / "tmp", root / "archive", root / "archive" / survey_intake.INBOX]
    for folder in folders:
        subprocess.run(["/usr/bin/setfacl", "-k", str(folder)], check=True)  # noqa: S603
    previous = os.umask(0o077)
    try:
        made = root / "tmp" / "made"
        made.touch()
        storage.data_file(made, 0o600)
        assert mode(made) == 0o660
        receipt = survey_intake.submit_survey(Library(cfg), "s", "p", [item(Library(cfg))])
    finally:
        os.umask(previous)
    assert receipt["items"][0]["status"] == "accepted"
    [accepted] = [x for x in folders[-1].iterdir() if not x.name.startswith(".")]
    assert mode(accepted) == 0o440


@pytest.mark.parametrize("apart", [False, True])
def test_a_registry_that_a_group_writes_is_not_made_private(tmp_path, older_release, apart):
    """A team's library in a copy that lost the marks of a team home, setgid and default ACL."""
    folder = tmp_path / "copy"
    place = {"registry_path": folder / "registry.sqlite3"} if apart else {}
    cfg = Config(library={"home": tmp_path / "own" if apart else folder} | place)
    with older_release(17):
        own = Library(cfg).registry.library_id()
    cfg.registry_file.chmod(0o660)
    folder.chmod(0o770)
    for use in (lambda: core.upgrade_registry(cfg, own, tmp_path / "bk"), lambda: Library(cfg)):
        with pytest.raises(PermissionError, match="no team home"):
            use()
        assert (mode(folder), mode(cfg.registry_file)) == (0o770, 0o660)
    assert not (tmp_path / "bk").exists()
    cfg.registry_file.chmod(0o600)  # its owner decides that it is private
    core.upgrade_registry(cfg, own, tmp_path / "bk")
    assert Library(cfg).registry.library_id() == own and mode(cfg.registry_file) == 0o600


@pytest.mark.skipif(not shutil.which("setfacl"), reason="requires POSIX ACLs")
def test_a_refused_registry_keeps_its_mode(tmp_path, older_release):
    store = team(tmp_path / "store")
    cfg = Config(library={"home": tmp_path / "own", "registry_path": store / "registry.sqlite3"})
    with older_release(17):
        own = Library(cfg).registry.library_id()
    cfg.registry_file.chmod(0o600)
    for use in (
        lambda: core.upgrade_registry(cfg, "another", tmp_path / "bk"),
        lambda: Library(cfg),
    ):
        with pytest.raises(LibraryError, match="is library|lacks schema"):
            use()
        assert mode(cfg.registry_file) == 0o600
    subprocess.run(["/usr/bin/setfacl", "-k", str(store)], check=True)  # noqa: S603
    with pytest.raises(PermissionError, match="default ACL"):
        core.upgrade_registry(cfg, own, tmp_path / "bk")
    fresh = Config(library={"home": tmp_path / "own", "registry_path": store / "new.sqlite3"})
    with pytest.raises(PermissionError, match="default ACL"):
        Library(fresh)
    assert mode(cfg.registry_file) == 0o600 and not fresh.registry_file.exists()
    subprocess.run(["/usr/bin/setfacl", "-d", "-m", "u::rwx,g::rwx,o::---", str(store)], check=True)  # noqa: S603
    with closing(sqlite3.connect(cfg.registry_file)) as c:  # what the last migration makes
        c.execute("CREATE TABLE withdrawals(x)")
        c.commit()
    with pytest.raises(sqlite3.OperationalError, match="already exists"):
        core.upgrade_registry(cfg, own, tmp_path / "bk")
    assert mode(cfg.registry_file) == 0o600
    with closing(sqlite3.connect(cfg.registry_file)) as c:
        c.execute("DROP TABLE withdrawals")
        c.commit()
    core.upgrade_registry(cfg, own, tmp_path / "bk2")
    assert mode(cfg.registry_file) == 0o600  # the next program that uses it opens it to the team
    assert Library(cfg).registry.library_id() == own and mode(cfg.registry_file) == 0o660


@pytest.mark.skipif(not shutil.which("setfacl"), reason="requires POSIX ACLs")
@pytest.mark.parametrize("journal", ["WAL", "DELETE"])
def test_an_upgrade_leaves_a_directory_put_in_its_place_alone(
    tmp_path, older_release, monkeypatch, journal
):
    here, there = team(tmp_path / "here"), team(tmp_path / "there")
    cfg = Config(
        library={
            "home": tmp_path / "own",
            "registry_path": here / "registry.sqlite3",
            "journal_mode": journal,
        }
    )
    cfg.home.mkdir(mode=0o700)
    with older_release(17):
        own = registry.Registry(cfg.registry_file, journal).library_id()
        other = registry.Registry(there / "registry.sqlite3", journal).library_id()
    (there / "registry.sqlite3").chmod(0o600)
    copy = core.copy_registry

    def exchanged(db, dest):
        copy(db, dest)
        here.rename(tmp_path / "away")
        there.rename(here)

    monkeypatch.setattr(core, "copy_registry", exchanged)
    # With a rollback journal SQLite itself does not write to a file that has moved.
    with pytest.raises((LibraryError, sqlite3.OperationalError), match="another file|readonly"):
        core.upgrade_registry(cfg, own, tmp_path / "bk")
    for path, library, had in (
        (cfg.registry_file, other, 0o600),
        (tmp_path / "away" / "registry.sqlite3", own, 0o660),
    ):
        assert core._library_id(path) == library and mode(path) == had
        with closing(sqlite3.connect(path)) as c:
            assert c.execute("SELECT max(version) FROM schema_migrations").fetchone()[0] == 17


@pytest.mark.parametrize("mask", [0o000, 0o022, 0o077])
def test_a_private_registry_beside_a_group(tmp_path, monkeypatch, mask):
    """In a folder whose files inherit its group: private from the start, whatever the umask."""
    folder = tmp_path / "apart"
    folder.mkdir()
    folder.chmod(0o2755)
    cfg = Config(library={"home": tmp_path / "own", "registry_path": folder / "r.sqlite3"})
    made, migrate = [], registry.Registry._migrate

    def seen(self, *args):
        made.append(mode(self.path))
        migrate(self, *args)

    monkeypatch.setattr(registry.Registry, "_migrate", seen)
    previous = os.umask(mask)
    try:
        own = Library(cfg).registry.library_id()
        assert made == [0o600] and mode(cfg.registry_file) == 0o600
        cfg.registry_file.chmod(0o644)  # put back by hand from a copy
        assert Library(cfg).registry.library_id() == own and mode(cfg.registry_file) == 0o600
    finally:
        os.umask(previous)


@pytest.mark.skipif(not shutil.which("setfacl"), reason="requires POSIX ACLs")
def test_a_team_home_is_never_made_private(tmp_path, monkeypatch):
    """Opened through a link, with another mode or moved elsewhere, it stays the team's."""
    root = team(tmp_path / "team")
    lib = Library(Config(library={"home": root}))
    lib.registry.library_id()
    lib.cfg.native_dir.mkdir(exist_ok=True)
    link = tmp_path / "link"
    link.symlink_to(root)
    with pytest.raises(PermissionError, match="no team home"):
        storage.ensure_dirs(link)
    assert stat.S_IMODE(root.stat().st_mode) == 0o2770
    root.chmod(0o2775)
    with pytest.raises(PermissionError, match="2770"):
        storage.ensure_dirs(root)
    assert stat.S_IMODE(root.stat().st_mode) == 0o2775
    root.chmod(0o0770)  # its default ACL still names the team
    with pytest.raises(PermissionError, match="2770"):
        storage.ensure_dirs(root)
    assert stat.S_IMODE(root.stat().st_mode) == 0o0770
    root.chmod(0o2770)

    saved = core.backup(lib, tmp_path / "bk", include_archive=True, include_native=True)
    backup = Path(saved["path"])
    given = team(tmp_path / "given")
    for mode in (0o2775, 0o0770):  # neither replaces a directory that a team was given
        given.chmod(mode)
        inode, acl = given.stat().st_ino, os.getxattr(given, "system.posix_acl_default")
        for replace in (lambda: core.restore(backup, given), lambda: core.relocate(lib, given)):
            with pytest.raises(PermissionError, match="2770"):
                replace()
            assert (given.stat().st_ino, stat.S_IMODE(given.stat().st_mode)) == (inode, mode)
            assert os.getxattr(given, "system.posix_acl_default") == acl
    given.chmod(0o2770)  # but the folders of a private library stay private
    plain = Library(Config(library={"home": tmp_path / "plain"}))
    copy = Path(core.backup(plain, tmp_path / "bk2", include_archive=True)["path"])
    for replace in (lambda: core.restore(copy, given), lambda: core.relocate(plain, given)):
        with pytest.raises(core.LibraryError, match="archive is private"):
            replace()
    assert not lib.registry.relocation() and not plain.registry.relocation()
    assert not list(given.iterdir()) and not list(tmp_path.glob(".given*"))
    with pytest.raises(core.LibraryError, match="create .*nobody first"):
        core.relocate(lib, tmp_path / "nobody" / "moved")  # made here, it would be private
    assert not lib.registry.relocation() and not (tmp_path / "nobody").exists()
    monkeypatch.setattr(ledger.policy, "read", lambda _: None)  # no personal settings here
    ledger.install(lib, lib.registry.library_id())
    new = tmp_path / "moved"
    core.relocate(lib, new)
    assert stat.S_IMODE((new / "acquisition-v2/staging").stat().st_mode) == 0o2770
    assert stat.S_IMODE((new / "acquisition-v2/ledger.sqlite").stat().st_mode) == 0o660
    # before its owner opens it: another member may be the first
    assert stat.S_IMODE((new / "registry.sqlite3").stat().st_mode) == 0o660
    assert stat.S_IMODE((backup / "registry.sqlite3").stat().st_mode) == 0o600
    again = team(tmp_path / "again")
    core.restore(backup, again)
    assert stat.S_IMODE((again / "registry.sqlite3").stat().st_mode) == 0o660
    for name in ("archive", "metadata", "native"):
        assert stat.S_IMODE((again / name).stat().st_mode) == 0o2770
    moved = Library(Config(library={"home": new}))
    assert storage.shared(new)
    for folder in (new, new / "archive", moved.cfg.native_dir):
        assert stat.S_IMODE(folder.stat().st_mode) == 0o2770
