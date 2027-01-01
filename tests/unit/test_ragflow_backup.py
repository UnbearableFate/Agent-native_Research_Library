"""The weekly cold copy of the search stack: what it removes, publishes and always starts again."""

import json
import os
import pwd
import subprocess

import pytest

from scripts import ragflow_backup as backup_job

PNG = b"\x89PNG\r\n"


class Host:
    """Real rsync, du and sync on temporary folders; docker, systemd and mounts are stand-ins."""

    def __init__(self, up=("a", "b"), every=("a", "b"), fail: str = ""):
        self.up, self.every, self.fail = list(up), list(every), fail
        self.worker, self.calls = "active", []

    def __call__(self, *cmd, check=True):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        name, out = cmd[0].rsplit("/", 1)[-1], ""
        if self.fail and self.fail in " ".join(cmd):
            raise subprocess.CalledProcessError(1, cmd)
        if name in ("rsync", "du", "sync"):
            return subprocess.run(cmd, check=check, capture_output=True, text=True)
        if name == "findmnt":
            out = "disk-2" if "backups" in cmd[-1] else "disk-1"
        elif name == "docker" and cmd[1] == "ps":
            out = "\n".join(self.up if cmd[2] == "-q" else self.every)
        elif name == "docker" and cmd[1] == "exec":
            out = "0"
        elif name == "docker" and cmd[1] == "compose":
            self.up = [] if cmd[4] == "stop" else list(self.every)
        elif name == "systemctl":
            verb = cmd[-2]
            out = self.worker
            self.worker = {"stop": "inactive", "start": "active"}.get(verb, self.worker)
        elif name == "runuser":
            inner = cmd[cmd.index("--") + 3 :]
            if inner[0].endswith("anrl"):
                checks = [
                    {"check": "ragflow", "level": "ok", "detail": ""},
                    {"check": "embedding_runtime", "level": "ok", "detail": "golden=ok"},
                ]
                out = json.dumps({"checks": checks})
            else:
                return subprocess.run(inner, check=check, capture_output=True, text=True)
        return subprocess.CompletedProcess(cmd, 0, out, "")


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
    for name, body in (("1" * 16, PNG), ("2" * 16, b"text"), ("v-ab.pdf", b"%PDF")):
        (data / "minio/bucket" / name).mkdir(parents=True)
        (data / "minio/bucket" / name / "xl.meta").write_bytes(body)
    stack.mkdir()
    (stack / "golden.json").write_text("{}")
    etc.mkdir()
    (tmp_path / "backups").mkdir()
    (tmp_path / "state").mkdir()
    (etc / "stack.env").write_text(
        f"LIB_COMPOSE_PROJECT=p\nLIB_DATA_DIR={data}\nRAGFLOW_STACK_DIR={stack}\n"
    )
    (etc / "storage.json").write_text('{"primary": "disk-1", "secondary": "disk-2"}')
    (etc / "backups.env").write_text(f"ANRL_LOCAL_BACKUP={tmp_path}/backups\n")
    (etc / "config.yaml").write_text(f"library:\n  home: {tmp_path}/library\n")

    def site(host):
        return backup_job.Site(etc, me.pw_name, run=host, state=tmp_path / "state")

    return site


def test_publishes_a_compared_copy_without_previews_and_restarts(make_site):
    host = Host()
    site = make_site(host)
    point = backup_job.backup(site)
    assert sorted(p.name for p in (point / "ragflow/minio/bucket").iterdir()) == [
        "2" * 16,
        "v-ab.pdf",
    ]
    assert (point / "stack/golden.json").is_file() and (point / "etc-anrl/stack.env").is_file()
    assert (point / "secrets.env").read_text() == "KEY=1\n"
    assert json.loads((point / "verified.json").read_text())["previews_removed"] == 1
    assert host.up == ["a", "b"] and host.worker == "active" and not site.marker.exists()


def test_a_failed_copy_publishes_nothing_and_still_restarts(make_site):
    host = Host(fail="rsync -aHAX --numeric-ids --checksum")
    site = make_site(host)
    with pytest.raises(subprocess.CalledProcessError):
        backup_job.backup(site)
    assert list(site.dest.iterdir()) == []
    assert host.up == ["a", "b"] and host.worker == "active" and not site.marker.exists()


def test_a_partly_stopped_stack_is_left_alone(make_site):
    host = Host(up=("a",))
    with pytest.raises(RuntimeError, match="partly stopped"):
        backup_job.backup(make_site(host))
    assert not any("compose" in call or "stop" in call for call in host.calls)


def test_the_wrong_disk_stops_nothing(make_site):
    host = Host()
    site = make_site(host)
    site.storage["secondary"] = "other"
    with pytest.raises(RuntimeError, match="Wrong filesystem"):
        backup_job.backup(site)
    assert not any("compose" in call for call in host.calls)


def test_recover_starts_only_what_a_run_had_stopped(make_site):
    host = Host(up=())
    site = make_site(host)
    site.recover()
    assert host.calls == []
    site.marker.write_text('{"stack": true, "worker": false}')
    site.recover()
    assert host.up == ["a", "b"] and not site.marker.exists()
    assert not any("systemctl" in call[0] for call in host.calls)


def test_only_the_newest_published_points_are_kept(make_site):
    host = Host()
    site = make_site(host)
    site.dest.mkdir()
    for day in range(1, 7):
        old = site.dest / f"2020010{day}T000000Z"
        old.mkdir()
        (old / "verified.json").write_text("{}")
    (site.dest / "manual-note").mkdir()
    new = backup_job.backup(site)
    left = sorted(p.name for p in site.dest.iterdir())
    assert left == [
        "20200104T000000Z",
        "20200105T000000Z",
        "20200106T000000Z",
        new.name,
        "manual-note",
    ]
