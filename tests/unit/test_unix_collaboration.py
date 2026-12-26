import os
import shutil
import sqlite3
import stat
import subprocess
from contextlib import closing
from copy import copy
from pathlib import Path

import pytest

from agent_native_research_library import dossiers, novelty, registry, survey_intake
from agent_native_research_library.acquisition import ledger, maintenance, supervisor
from agent_native_research_library.config import Config
from agent_native_research_library.errors import LibraryError
from agent_native_research_library.library import Library
from agent_native_research_library.worker import Worker
from scripts.upgrade_unix import upgrade
from tests.unit.test_acquisition import grant, start  # noqa: F401
from tests.unit.test_novelty import claim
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


def test_existing_store_upgrade(tmp_path, monkeypatch):
    cfg = Config.model_validate({"library": {"home": str(tmp_path)}})
    migrations = tmp_path / "migrations"
    migrations.mkdir()
    for sql in Path(registry.__file__).with_name("migrations").glob("*.sql"):
        if int(sql.name[:4]) <= 15:
            (migrations / sql.name).symlink_to(sql)
    with monkeypatch.context() as patch:
        patch.setattr(registry.resources, "files", lambda _: tmp_path)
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
    with pytest.raises(ValueError):
        upgrade(cfg, "wrong", 101)
    upgrade(cfg, lid, 101)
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
