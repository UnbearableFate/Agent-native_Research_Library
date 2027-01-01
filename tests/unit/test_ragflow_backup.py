"""The weekly cold copy of the search stack: what it removes, publishes and always starts again."""

import json
import os
import pwd
import sqlite3
import subprocess
from pathlib import Path

import pytest

from agent_native_research_library.acquisition.ledger import FORMAT
from scripts import ragflow_backup as backup_job

PNG = b"\x89PNG\r\n\x1a\n"
ALL = backup_job.SERVICES
IDENTITY = "library-1"
UUID = "0a1b2c3d-0000-1111-2222-333344445555"


def inline(content: bytes) -> bytes:
    """An xl.meta that carries its object: the null key, a bin16 header, a checksum, the bytes."""
    body = b"c" * 32 + content
    return b"XL2 meta\xa4null\xc5" + len(body).to_bytes(2, "big") + body


class Host:
    """Real rsync, du, sync and the ledger script on temporary folders; docker, systemd and mounts
    are stand-ins. A container is named after its service."""

    def __init__(self, data=None, fail: str = ""):
        self.data, self.fail = data, fail
        self.containers = dict.fromkeys(ALL, "running")
        self.worker, self.calls, self.doctor, self.stays, self.hangs = "active", [], 0, {}, ""

    def __call__(self, *cmd, check=True, timeout=0):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        name, out, code = cmd[0].rsplit("/", 1)[-1], "", 0
        if self.fail and self.fail in " ".join(cmd):
            raise subprocess.CalledProcessError(1, cmd)
        if self.hangs and self.hangs in " ".join(cmd):
            raise subprocess.TimeoutExpired(cmd, timeout)
        if name in ("rsync", "du", "sync"):
            return subprocess.run(cmd, check=check, capture_output=True, text=True)
        if name == "findmnt":
            out = "disk-2" if "backups" in cmd[-1] else "disk-1"
        elif name == "docker" and cmd[1] == "ps":
            if "-a" in cmd:
                out = "\n".join(f"{n} {n} {state}" for n, state in self.containers.items())
            else:
                up = [n for n, state in self.containers.items() if state not in backup_job.STOPPED]
                out = "\n".join(up)
        elif name == "docker" and cmd[1] == "volume":
            out = str(self.data / cmd[3].removeprefix("p_").removesuffix("_dir"))
        elif name == "docker" and cmd[1] == "exec":
            out = "0"
        elif name == "docker" and cmd[1] == "compose":
            state = "exited" if cmd[4] == "stop" else "running"
            self.containers = dict.fromkeys(self.containers, state)
            if cmd[4] == "start":
                self.containers.update(self.stays)
        elif name == "systemctl":
            out = self.worker
            self.worker = {"stop": "inactive", "start": "active"}.get(cmd[-2], self.worker)
        elif name == "runuser":
            inner = cmd[next(i for i, part in enumerate(cmd) if part.startswith("/") and i > 5) :]
            if "doctor" not in inner:
                return subprocess.run(inner, check=check, capture_output=True, text=True)
            checks = [
                {"check": "ragflow", "level": "ok", "detail": ""},
                {"check": "embedding_runtime", "level": "ok", "detail": "golden=ok"},
            ]
            out, code = json.dumps({"checks": checks}), self.doctor
        return subprocess.CompletedProcess(cmd, code, out, "")


def write_ledger(path, library, form=None):
    path.unlink(missing_ok=True)
    with sqlite3.connect(path) as c:
        c.execute("create table installation(library text primary key, format integer)")
        c.execute("insert into installation values(?,?)", (library, form or FORMAT))


@pytest.fixture
def make_site(tmp_path, monkeypatch):
    me = pwd.getpwuid(os.getuid())
    home = tmp_path / "home"
    (home / ".config/research-library").mkdir(parents=True)
    (home / ".config/research-library/secrets.env").write_text("KEY=1\n")
    monkeypatch.setattr(
        backup_job.pwd,
        "getpwnam",
        lambda _: pwd.struct_passwd((*me[:5], str(home), me.pw_shell)),
    )
    data, stack, etc = tmp_path / "data", tmp_path / "stack", tmp_path / "etc"
    for mark in backup_job.MARKS:
        (data / mark).parent.mkdir(parents=True, exist_ok=True)
        (data / mark).write_text("x")
    bucket = data / "minio/bucket"
    for name, body in (("1" * 16, inline(PNG)), ("v-ab.pdf", inline(b"%PDF"))):
        (bucket / name).mkdir(parents=True)
        (bucket / name / "xl.meta").write_bytes(body)
    stack.mkdir()
    (stack / "golden.json").write_text("{}")
    etc.mkdir()
    (tmp_path / "backups").mkdir()
    (tmp_path / "state").mkdir()
    (tmp_path / "library#1/acquisition-v2").mkdir(parents=True)
    write_ledger(tmp_path / "library#1/acquisition-v2/ledger.sqlite", IDENTITY)
    (etc / "stack.env").write_text(
        f"LIB_COMPOSE_PROJECT=p\nLIB_DATA_DIR={data}\nRAGFLOW_STACK_DIR={stack}\n"
    )
    (etc / "storage.json").write_text(
        json.dumps({"primary": "disk-1", "secondary": "disk-2", "identity": IDENTITY})
    )
    (etc / "backups.env").write_text(
        f"ANRL_LOCAL_BACKUP={tmp_path}/backups\nANRL_BACKUP_STATE={tmp_path}/state\n"
    )
    (etc / "config.yaml").write_text(f"library:\n  home: {tmp_path}/library#1\n")

    def site(host, **settings):
        host.data = data
        return backup_job.Site(
            etc / "config.yaml",
            backup_job.env_file(etc / "backups.env") | settings,
            me.pw_name,
            run=host,
            pause=0,
        )

    return site


def old_points(site, days=range(1, 5)):
    site.dest.mkdir(exist_ok=True)
    names = [f"2020010{day}T000000Z" for day in days]
    for name in names:
        (site.dest / name).mkdir()
        (site.dest / name / "verified.json").write_text("{}")
    return names


def running(host):
    return set(host.containers.values()) == {"running"}


def test_publishes_a_compared_copy_without_previews_and_restarts(make_site):
    host = Host()
    site = make_site(host)
    point = backup_job.backup(site)
    assert [p.name for p in (point / "ragflow/minio/bucket").iterdir()] == ["v-ab.pdf"]
    assert (point / "stack/golden.json").is_file() and (point / "etc-anrl/stack.env").is_file()
    assert (point / "secrets.env").read_text() == "KEY=1\n"
    assert (point / "acquisition-ledger.sqlite").is_file()
    assert json.loads((point / "verified.json").read_text())["previews_removed"] == 1
    assert sorted(p.name for p in site.dest.iterdir()) == [point.name]
    assert running(host) and host.worker == "active" and not site.marker.exists()
    doctor = next(call for call in host.calls if "doctor" in call)
    assert (
        "/usr/local/bin/anrl" not in doctor and f"RESEARCH_LIBRARY_CONFIG={site.config}" in doctor
    )


@pytest.mark.parametrize(
    ("name", "files", "preview"),
    [
        ("a" * 16, {"xl.meta": inline(PNG)}, True),
        ("a" * 16, {"xl.meta": b"XL2 m", f"{UUID}/part.1": b"c" * 32 + PNG}, True),
        ("a" * 16, {"xl.meta": inline(b"%PDF with " + PNG)}, False),
        ("a" * 16, {"xl.meta": b"XL2 note " + PNG}, False),
        ("a" * 16, {"xl.meta": b"XL2 m", f"{UUID}/part.1": b"c" * 32 + b"x" + PNG}, False),
        ("a" * 16, {"xl.meta": inline(PNG), "child/xl.meta": inline(b"%PDF")}, False),
        ("v-ab.pdf", {"xl.meta": inline(PNG)}, False),
    ],
)
def test_only_a_whole_image_under_a_chunk_id_is_a_preview(tmp_path, name, files, preview):
    for path, body in files.items():
        (tmp_path / name / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name / path).write_bytes(body)
    assert backup_job.is_preview(tmp_path / name) is preview


def test_a_failed_copy_publishes_nothing_and_still_restarts(make_site):
    host = Host(fail="rsync -aHAX --numeric-ids --checksum")
    site = make_site(host)
    with pytest.raises(subprocess.CalledProcessError):
        backup_job.backup(site)
    assert list(site.dest.iterdir()) == []
    assert running(host) and host.worker == "active" and not site.marker.exists()


def test_a_failing_doctor_publishes_nothing_and_keeps_every_older_point(make_site, monkeypatch):
    host = Host()
    host.doctor = 1
    site = make_site(host)
    names = old_points(site)
    monkeypatch.setattr(backup_job.time, "monotonic", iter(range(0, 10**6, 400)).__next__)
    with pytest.raises(RuntimeError, match="doctor"):
        backup_job.backup(site)
    assert sorted(p.name for p in backup_job.points(site.dest)) == names


@pytest.mark.parametrize(
    "change",
    [{"mineru": None}, {"mineru": "exited"}, {"minio": "restarting"}, dict.fromkeys(ALL)],
)
def test_a_stack_that_is_not_fully_running_is_left_alone(make_site, change):
    host = Host()
    for name, state in change.items():
        host.containers.pop(name)
        if state:
            host.containers[name] = state
    with pytest.raises(RuntimeError, match="not fully running"):
        backup_job.backup(make_site(host))
    assert not any("compose" in call or call[-2:-1] == ["stop"] for call in host.calls)
    assert (host.data / "minio/bucket" / ("1" * 16)).is_dir()


@pytest.mark.parametrize(("library", "form"), [("other", None), (IDENTITY, -1), (None, None)])
def test_another_librarys_or_an_empty_ledger_stops_nothing(make_site, library, form):
    host = Host()
    site = make_site(host)
    names = old_points(site)
    if library:
        write_ledger(site.ledger, library, form)
    else:
        site.ledger.write_bytes(b"")
    with pytest.raises(subprocess.CalledProcessError):
        backup_job.backup(site)
    assert sorted(p.name for p in backup_job.points(site.dest)) == names
    assert not any("compose" in call for call in host.calls)


def test_the_wrong_disk_or_a_missing_ledger_stops_nothing(make_site):
    host = Host()
    site = make_site(host)
    site.ledger.unlink()
    with pytest.raises(RuntimeError, match="ledger"):
        backup_job.backup(site)
    site.storage["secondary"] = "other"
    with pytest.raises(RuntimeError, match="Wrong filesystem"):
        backup_job.backup(site)
    assert not any("compose" in call for call in host.calls)


def test_recovery_keeps_its_note_until_everything_runs(make_site):
    host = Host()
    site = make_site(host)
    site.recover()
    assert host.calls == []
    host.containers = dict.fromkeys(ALL, "exited")
    host.worker, host.stays = "inactive", {"mineru": "restarting"}
    site.mark({"containers": sorted(ALL), "worker": True})
    with pytest.raises(RuntimeError, match="containers not running"):
        site.recover()
    assert site.marker.exists() and host.worker == "active"
    host.stays = {}
    site.recover()
    assert running(host) and not site.marker.exists()


@pytest.mark.parametrize("trouble", ["fail", "hangs"])
def test_a_stack_start_that_fails_or_hangs_still_starts_the_worker(make_site, trouble):
    host = Host()
    setattr(host, trouble, "compose -p p start")
    host.containers, host.worker = dict.fromkeys(ALL, "exited"), "inactive"
    site = make_site(host)
    site.mark({"containers": ["mysql"], "worker": True})
    with pytest.raises(RuntimeError, match="stack start"):
        site.recover()
    assert host.worker == "active" and site.marker.exists()


@pytest.mark.parametrize("state", ["", "unknown"])
def test_an_unknown_worker_state_stops_nothing(make_site, state):
    host = Host()
    host.worker = state
    with pytest.raises(RuntimeError, match="state of the worker"):
        backup_job.backup(make_site(host))
    assert not any("compose" in call for call in host.calls)


def test_only_the_newest_published_points_are_kept(make_site):
    host = Host()
    site = make_site(host)
    names = old_points(site, range(1, 7))
    (site.dest / "manual-note").mkdir()
    new = backup_job.backup(site)
    left = sorted(p.name for p in site.dest.iterdir())
    assert left == [*names[-3:], new.name, "manual-note"]


def test_the_secrets_file_and_the_state_folder_are_settings(make_site, tmp_path):
    (tmp_path / "keys.env").write_text("KEY=2\n")
    host = Host()
    site = make_site(
        host, RESEARCH_LIBRARY_SECRETS=f"{tmp_path}/keys.env", ANRL_BACKUP_STATE=f"{tmp_path}/note"
    )
    (tmp_path / "note").mkdir()
    assert site.marker == tmp_path / "note/stopped"
    point = backup_job.backup(site)
    assert (point / "secrets.env").read_text() == "KEY=2\n"
    doctor = next(call for call in host.calls if "doctor" in call)
    assert f"RESEARCH_LIBRARY_SECRETS={tmp_path}/keys.env" in doctor
    (tmp_path / "keys.env").unlink()
    host.calls.clear()
    with pytest.raises(RuntimeError, match="cannot read .*keys.env"):
        backup_job.backup(site)
    assert running(host) and not any("stop" in call for call in host.calls)  # nobody was disturbed
    with pytest.raises(RuntimeError, match="RESEARCH_LIBRARY_SECRETS is not an absolute path"):
        make_site(host, RESEARCH_LIBRARY_SECRETS="~/keys.env")


def test_recovery_reads_the_state_folder_from_the_settings(make_site, tmp_path, monkeypatch):
    host = Host()
    make_site(host)
    host.containers, host.worker = dict.fromkeys(ALL, "exited"), "inactive"
    state = tmp_path / "state"
    state.chmod(0o700)
    (state / "stopped").write_text(json.dumps({"containers": sorted(ALL), "worker": True}))
    etc = tmp_path / "etc"
    args = ["job", "--operator", "me", "--recover", "--config", f"{etc}/config.yaml"]
    monkeypatch.setattr("sys.argv", [*args, "--backups-env", f"{etc}/backups.env"])
    services = backup_job.Services
    monkeypatch.setattr(backup_job, "Services", lambda *a: services(*a, run=host, pause=0))
    for name in ("storage.json", "config.yaml"):  # only a backup needs them
        (etc / name).unlink()
    monkeypatch.setattr(backup_job.signal, "signal", lambda *_: None)
    old = os.umask(0o077)
    try:
        assert backup_job.main() == 0
        assert running(host) and host.worker == "active" and not (state / "stopped").exists()
        (etc / "stack.env").unlink()
        assert backup_job.main() == 0  # nothing to start: a boot needs no settings
        state.chmod(0o770)
        with pytest.raises(RuntimeError, match="Others can write"):
            backup_job.main()
    finally:
        os.umask(old)


def test_the_units_name_no_state_folder():
    """It is set in backups.env alone, so a change there needs no new units."""
    for unit in Path("ops/system").glob("*.service"):
        assert "StateDirectory" not in unit.read_text() and "/var/lib" not in unit.read_text()
