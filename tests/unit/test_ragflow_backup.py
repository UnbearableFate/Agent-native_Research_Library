"""The weekly cold copy of the search stack: what it removes, publishes and always starts again."""

import json
import os
import pwd
import subprocess

import pytest

from scripts import ragflow_backup as backup_job

PNG = b"\x89PNG\r\n\x1a\n"
UUID = "0a1b2c3d-0000-1111-2222-333344445555"


def inline(content: bytes) -> bytes:
    """An xl.meta that carries its object: the null key, a bin16 header, a checksum, the bytes."""
    body = b"c" * 32 + content
    return b"XL2 meta\xa4null\xc5" + len(body).to_bytes(2, "big") + body


class Host:
    """Real rsync, du, sync and the ledger copy on temporary folders; docker, systemd and mounts
    are stand-ins."""

    def __init__(self, data=None, up=("a", "b"), every=("a", "b"), fail: str = ""):
        self.data, self.up, self.every, self.fail = data, list(up), list(every), fail
        self.worker, self.calls, self.doctor, self.stays_down = "active", [], 0, set()

    def __call__(self, *cmd, check=True):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        name, out, code = cmd[0].rsplit("/", 1)[-1], "", 0
        if self.fail and self.fail in " ".join(cmd):
            raise subprocess.CalledProcessError(1, cmd)
        if name in ("rsync", "du", "sync"):
            return subprocess.run(cmd, check=check, capture_output=True, text=True)
        if name == "findmnt":
            out = "disk-2" if "backups" in cmd[-1] else "disk-1"
        elif name == "docker" and cmd[1] == "ps":
            if cmd[-1].startswith("volume="):
                out = "\n".join(self.up[:1])
            else:
                out = "\n".join(self.every if "-a" in cmd else self.up)
        elif name == "docker" and cmd[1] == "volume":
            out = str(self.data / cmd[3].removeprefix("p_").removesuffix("_dir"))
        elif name == "docker" and cmd[1] == "exec":
            out = "0"
        elif name == "docker" and cmd[1] == "compose":
            stopping = cmd[4] == "stop"
            self.up = [] if stopping else [c for c in self.every if c not in self.stays_down]
        elif name == "systemctl":
            out = self.worker
            self.worker = {"stop": "inactive", "start": "active"}.get(cmd[-2], self.worker)
        elif name == "runuser":
            inner = cmd[cmd.index("--") + 3 :]
            if not inner[0].endswith("anrl"):
                return subprocess.run(inner, check=check, capture_output=True, text=True)
            checks = [
                {"check": "ragflow", "level": "ok", "detail": ""},
                {"check": "embedding_runtime", "level": "ok", "detail": "golden=ok"},
            ]
            out, code = json.dumps({"checks": checks}), self.doctor
        return subprocess.CompletedProcess(cmd, code, out, "")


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
    (tmp_path / "library/acquisition-v2").mkdir(parents=True)
    import sqlite3

    sqlite3.connect(tmp_path / "library/acquisition-v2/ledger.sqlite").execute("create table t(x)")
    (etc / "stack.env").write_text(
        f"LIB_COMPOSE_PROJECT=p\nLIB_DATA_DIR={data}\nRAGFLOW_STACK_DIR={stack}\n"
    )
    (etc / "storage.json").write_text('{"primary": "disk-1", "secondary": "disk-2"}')
    (etc / "backups.env").write_text(f"ANRL_LOCAL_BACKUP={tmp_path}/backups\n")
    (etc / "config.yaml").write_text(f"library:\n  home: {tmp_path}/library\n")

    def site(host):
        host.data = data
        return backup_job.Site(
            etc / "config.yaml",
            etc / "backups.env",
            me.pw_name,
            run=host,
            state=tmp_path / "state",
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
    assert host.up == ["a", "b"] and host.worker == "active" and not site.marker.exists()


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
    assert host.up == ["a", "b"] and host.worker == "active" and not site.marker.exists()


def test_a_failing_doctor_publishes_nothing_and_keeps_every_older_point(make_site, monkeypatch):
    host = Host()
    host.doctor = 1
    site = make_site(host)
    names = old_points(site)
    monkeypatch.setattr(backup_job.time, "monotonic", iter(range(0, 10**6, 400)).__next__)
    with pytest.raises(RuntimeError, match="doctor"):
        backup_job.backup(site)
    assert sorted(p.name for p in backup_job.points(site.dest)) == names


@pytest.mark.parametrize("up", [(), ("a",)])
def test_a_stack_that_is_not_fully_running_is_left_alone(make_site, up):
    host = Host(up=up, every=("a", "b") if up else ())
    with pytest.raises(RuntimeError, match="not fully running"):
        backup_job.backup(make_site(host))
    assert not any("compose" in call or call[-2:-1] == ["stop"] for call in host.calls)
    assert (host.data / "minio/bucket" / ("1" * 16)).is_dir()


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
    host = Host(up=())
    site = make_site(host)
    site.recover()
    assert host.calls == []
    host.worker, host.stays_down = "inactive", {"b"}
    site.mark({"containers": ["a", "b"], "worker": True})
    with pytest.raises(RuntimeError, match="containers not running"):
        site.recover()
    assert site.marker.exists() and host.worker == "active"
    host.stays_down = set()
    site.recover()
    assert host.up == ["a", "b"] and not site.marker.exists()


def test_a_failing_stack_start_still_starts_the_worker(make_site):
    host = Host(up=(), fail="compose -p p start")
    host.worker = "inactive"
    site = make_site(host)
    site.mark({"containers": ["a"], "worker": True})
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
